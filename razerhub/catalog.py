"""Every Razer device plugged in, including those nothing can configure yet, and what each one needs.

data/catalog.json names the devices OpenRazer supports (tools/make_catalog.py). For the rest the kind
is worked out from the USB interfaces, so a device from tomorrow is still shown as what it is.
"""
from __future__ import annotations

import grp
import importlib.util
import json
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlencode

from . import direct
from .devices.base import RAZER_VID, Device
from .i18n import tr

USB = Path("/sys/bus/usb/devices")
BOOTLOADER = 0x110E  # what a device calls itself while it waits for firmware
# Wireless headsets that are a second USB device while their cable is in: product -> its dongle, name.
ON_CABLE = {0x0573: (0x0574, "Razer Barracuda X Chroma")}


@dataclass(frozen=True)
class UsbDevice:
    port: str
    product_id: int
    name: str
    kind: str


@lru_cache(maxsize=1)
def openrazer_devices() -> dict[int, tuple[str, str]]:
    data = json.loads((Path(__file__).parent / "data/catalog.json").read_text())
    return {int(pid, 16): (kind, name) for pid, (kind, name) in data.items()}


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except (OSError, UnicodeDecodeError):
        return ""


def kind_from_interfaces(interfaces: list[tuple[str, str, str]]) -> str:
    """Device kind from (class, subclass, protocol) of its USB interfaces, as sysfs writes them."""
    classes = {c for c, _, _ in interfaces}
    if "0e" in classes:
        return "webcam"
    if "01" in classes:
        return "headset"
    # Gaming mice also have a keyboard interface and keyboards a mouse one: the first one says what it is.
    for c, _, protocol in interfaces:
        if c == "03" and protocol in ("01", "02"):
            return "keyboard" if protocol == "01" else "mouse"
    return "accessory"


def plugged_in(root: Path = USB) -> list[UsbDevice]:
    found = []
    for d in sorted(root.glob("*")):
        if _read(d / "idVendor").lower() != f"{RAZER_VID:04x}":
            continue
        try:
            pid = int(_read(d / "idProduct"), 16)
        except ValueError:
            continue
        kind, name = openrazer_devices().get(pid, ("", ""))
        if not kind:
            kind = kind_from_interfaces([tuple(_read(i / f"bInterface{part}") for part in ("Class", "SubClass", "Protocol"))
                                         for i in sorted(d.glob(f"{d.name}:*"))])
            name = re.sub(r"\s+", " ", _read(d / "product")) or f"Razer device {pid:04x}"
            if not name.lower().startswith("razer"):
                name = f"Razer {name}"
        if pid in ON_CABLE:
            kind, name = "headset", ON_CABLE[pid][1]
        found.append(UsbDevice(d.name, pid, name, kind))
    here = {u.product_id for u in found}
    return [u for u in found if u.product_id not in ON_CABLE or ON_CABLE[u.product_id][0] not in here]


# --- what stands between a device and its settings

@dataclass(frozen=True)
class Need:
    title: str  # fits a tile
    text: str
    action: str = ""  # "report" | ""


def _reachable(pid: int) -> bool:
    nodes = [Path("/dev", n.name) for n in Path("/sys/bus/hid/devices").glob(f"*:1532:{pid:04X}.*/hidraw/hidraw*")]
    return bool(nodes) and all(os.access(n, os.R_OK | os.W_OK) for n in nodes)


def _in_group(name: str) -> bool:
    try:
        return grp.getgrnam(name).gr_gid in {*os.getgroups(), os.getegid()}
    except KeyError:
        return True  # this system does not use the group


def need(pid: int) -> Need:
    """Why a plugged-in device cannot be configured, most basic reason first."""
    if pid in ON_CABLE:
        return Need(tr("Plug in its dongle"),
                    tr("RazerHub reaches this headset through its wireless dongle, also while it charges. Plug the "
                       "dongle into the computer to change its settings."))
    if pid not in openrazer_devices():
        return Need(tr("Not supported yet"),
                    tr("RazerHub found this device but does not know how to talk to it yet. Sending its details "
                       "helps to add it."), "report")
    if direct.in_use():
        if not direct.available():
            return Need(tr("Driver missing"),
                        tr("The part of RazerHub that talks to keyboards, mice and mousepads is not here. Run "
                           "RazerHub's installer again, or `make -C native` if you are running it from its source."))
        if not _reachable(pid):
            return Need(tr("No access to this device"),
                        tr("Your user may not use this device yet. Unplug it and plug it in again. If that does not "
                           "help, restart the computer or run RazerHub's installer again."))
        return Need(tr("The device does not answer"),
                    tr("RazerHub knows this device but could not read its settings. Unplug it and plug it in again; "
                       "if it is wireless, turn it on. If that does not help, send us its details."), "report")
    if importlib.util.find_spec("openrazer") is None:
        return Need(tr("Needs OpenRazer"),
                    tr("OpenRazer's kernel driver is running here, but the rest of OpenRazer is not installed. Run "
                       "RazerHub's installer again and choose OpenRazer's kernel driver, or remove that driver."))
    if not (_in_group("plugdev") and _in_group("openrazer")):  # the second one on Arch
        return Need(tr("Log out to finish"),
                    tr("Your user has not been given access to Razer devices yet. Log out and back in."))
    return Need(tr("Not recognized by OpenRazer"),
                tr("OpenRazer knows this device but the version installed here does not offer it. Updating "
                   "OpenRazer, or unplugging the device and plugging it in again, usually helps."), "report")


class PendingDevice(Device):
    """A Razer device that is plugged in but cannot be configured (yet)."""

    pending = True

    def __init__(self, usb: UsbDevice):
        super().__init__(usb.name, RAZER_VID, usb.product_id)
        self.kind, self.port = usb.kind, usb.port
        self.need = need(usb.product_id)

    @property
    def key(self) -> str:
        return f"pending:{self.product_id:04x}:{self.port}"

    def report(self) -> str:
        """What a developer needs to add the device. No serial number or anything else personal."""
        from .backends.hidraw import enumerate_hidraw

        lines = [f"Device: {self.name}", f"USB ID: {self.vendor_id:04x}:{self.product_id:04x}", f"Kind: {self.kind}",
                 "Interfaces:"]
        for i in sorted((USB / self.port).glob(f"{self.port}:*")):
            lines.append("  " + "/".join(_read(i / f"bInterface{part}") for part in ("Class", "SubClass", "Protocol")))
        for h in enumerate_hidraw(self.vendor_id, self.product_id):
            lines.append(f"HID interface {h.interface}: {h.report_descriptor.hex()}")
        return "\n".join(lines)


def report_url(device: PendingDevice, repository: str) -> str:
    """The project's hardware form with this device filled in. Nothing is sent until the user submits it."""
    details = device.report()
    while True:
        url = f"{repository}/issues/new?" + urlencode({
            "template": "hardware.yml", "title": f"[Hardware] {device.name} ({device.vendor_id:04x}:{device.product_id:04x})",
            "details": details})
        if len(url) <= 7500 or "\n" not in details:  # GitHub refuses longer addresses
            return url
        details = details.rsplit("\n", 1)[0]


def pending(claimed: set[int]) -> list[PendingDevice]:
    """Plugged-in Razer devices no driver took. One in the middle of a firmware update is not one of them."""
    return [PendingDevice(u) for u in plugged_in() if u.product_id not in claimed | {BOOTLOADER}]
