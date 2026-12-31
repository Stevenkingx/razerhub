"""The list of published firmware, the weekly look at it, and what the connected devices could get."""
from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .. import __version__, profiles
from ..catalog import plugged_in
from . import FirmwareError, bootloader, camera

LIST = Path(__file__).resolve().parent.parent / "data/firmware.json"
ADDRESS = "https://raw.githubusercontent.com/Stevenkingx/razerhub/main/razerhub/data/firmware.json"
SHARE = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "razerhub/firmware"
WEEK, DAY = 7 * 86400, 86400
MAX_LIST = 1 << 20
METHODS = {m.METHOD: m for m in (bootloader, camera)}  # each has a Bus and install()


@dataclass(frozen=True)
class Part:
    """One thing with its own firmware: a wireless mouse is two, the mouse and its dongle."""
    product_id: int
    name: str
    dongle: bool = False
    prepare: str = ""  # what the user has to do before this part is updated
    picture: str = ""  # and how to draw it: see gui/firmware_art.py


@dataclass(frozen=True)
class Entry:
    id: str
    name: str
    kind: str
    version: str
    parts: tuple[Part, ...]  # in the order Razer updates them
    released: str = ""
    notes: str = ""
    page: str = ""
    url: str = ""
    size: int = 0
    sha256: str = ""
    method: str = ""  # "" when RazerHub does not know how to install it
    tested: bool = False  # somebody updated a real one with RazerHub

    @property
    def installable(self) -> bool:
        return bool(self.method in METHODS and self.url and self.sha256
                    and (self.tested or os.environ.get("RAZERHUB_FIRMWARE_TEST")))


@dataclass(frozen=True)
class Offer:
    """A connected device that is behind the published version."""
    entry: Entry
    installed: dict[int, str]  # version of each part that could be read


def numbers(version: str) -> tuple[int, ...]:
    """'3.00.01' -> (3, 0, 1). Without trailing zeros, so that 1.4.0 and 1.4.0.0 are the same."""
    found = [int(n) for n in re.findall(r"\d+", version)]
    while found and not found[-1]:
        found.pop()
    return tuple(found)


def parse(data: bytes | str) -> dict[str, Entry]:
    entries = {}
    for raw in json.loads(data)["devices"]:
        raw = dict(raw)
        parts = tuple(Part(int(p["product"], 16), p["name"], bool(p.get("dongle")), p.get("prepare", ""),
                           p.get("picture", ""))
                      for p in raw.pop("parts"))
        known = {k: v for k, v in raw.items() if k in Entry.__dataclass_fields__}  # a newer list may say more
        entry = Entry(parts=parts, **known)
        if not parts or not numbers(entry.version):
            raise ValueError(f"incomplete entry {entry.id!r}")
        entries[entry.id] = entry
    return entries


def _serial(data: bytes) -> int:
    return int(json.loads(data)["serial"])


def entries() -> dict[str, Entry]:
    """The newest list at hand: the one that came with RazerHub or a later one it downloaded."""
    best = LIST.read_bytes()
    try:
        later = (SHARE / "firmware.json").read_bytes()
        if _serial(later) > _serial(best) and parse(later):
            best = later
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return parse(best)


def refresh(address: str = ADDRESS) -> None:
    """Download the list. The request carries nothing about the user or the devices."""
    request = urllib.request.Request(address, headers={"User-Agent": f"RazerHub/{__version__}"})
    with urllib.request.urlopen(request, timeout=20) as answer:
        data = answer.read(MAX_LIST + 1)
    if len(data) > MAX_LIST:
        raise ValueError("the list of firmware is too long")
    parse(data)
    _serial(data)
    SHARE.mkdir(parents=True, exist_ok=True)
    temporary = SHARE / "firmware.json.part"
    temporary.write_bytes(data)
    temporary.replace(SHARE / "firmware.json")


def due(now: float | None = None) -> bool:
    """Once a week; the day after when the last attempt had no network."""
    if not profiles.setting("firmware_check", True):
        return False
    if profiles.setting("firmware_looked_by", "") != __version__:
        return True  # a new RazerHub may know more devices, or how to install what the old one could not
    now = time.time() if now is None else now
    checked, tried = (float(profiles.setting(k, 0) or 0) for k in ("firmware_checked", "firmware_tried"))
    if checked > now or tried > now:  # the clock was wrong back then
        return True
    return now - checked >= WEEK and now - tried >= DAY


def check(refresh_list=refresh) -> bool:
    """Look for a newer list. False without network."""
    try:
        refresh_list()
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return True


def looked(online: bool) -> None:
    """The user has been told. Not earlier: RazerHub may be closed while it is still asking the devices."""
    now = time.time()
    profiles.set_setting("firmware_looked_by", __version__)
    profiles.set_setting("firmware_tried", now)
    if online:
        profiles.set_setting("firmware_checked", now)


def installed_version(entry: Entry, part: Part, devices=()) -> str:
    """What a part has now, or "" when it cannot be read."""
    if entry.method in METHODS:
        try:
            return METHODS[entry.method].Bus().version(part.product_id, part.dongle)
        except (OSError, FirmwareError, bootloader.NoAnswer):
            return ""
    for d in devices:
        if d.product_id == part.product_id:
            try:
                return str(d.info().get("Firmware", ""))
            except Exception:
                return ""
    return ""


def look(devices=(), read=installed_version) -> tuple[list[Offer], list[Offer]]:
    """The connected devices that are behind, and those that are up to date and could be installed again."""
    connected = {u.product_id for u in plugged_in()}
    behind, current = [], []
    for entry in entries().values():
        installed = {p.product_id: v for p in entry.parts if p.product_id in connected
                     and (v := read(entry, p, devices)) and numbers(v)}
        if any(numbers(v) < numbers(entry.version) for v in installed.values()):
            behind.append(Offer(entry, installed))
        elif installed and entry.installable:
            current.append(Offer(entry, installed))
    return behind, current


def to_announce(found: list[Offer]) -> list[Offer]:
    """Those to ask about now: not the versions the user skipped, and what RazerHub cannot install only once."""
    silent = profiles.setting("firmware_silent", {}) or {}
    return [o for o in found if silent.get(o.entry.id) != _what(o.entry)]


def _what(entry: Entry) -> list:
    return [entry.version, entry.installable]  # one that can be installed later is news again


def silence(entry: Entry) -> None:
    profiles.set_setting("firmware_silent",
                         {**(profiles.setting("firmware_silent", {}) or {}), entry.id: _what(entry)})


def waiting() -> list[tuple[Entry, Part]]:
    """Devices left in update mode by an update that did not finish."""
    stuck = bootloader.HidBus().waiting()
    return [(e, p) for e in entries().values() for p in e.parts if p.product_id in stuck]
