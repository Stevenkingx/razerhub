"""What somebody who does not have a device needs to know about it: for the hardware form on GitHub.

`build` only reads what Linux already knows. `ask` talks to the device, when the user agrees to it, and shows which
of the known protocols it speaks. It only ever sends requests that read; serial numbers are never asked for.
"""
from __future__ import annotations

import errno
import platform
import re
import subprocess
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode

from . import __version__, direct
from .backends import alsa, v4l2
from .backends.hidraw import enumerate_hidraw
from .catalog import USB, plugged_in
from .devices.base import RAZER_VID, Device

LONGEST_LINK = 7500  # GitHub refuses longer addresses
CUT = "(cut: the link had no room for the rest)"

# --- the 90-byte messages of keyboards, mice, mousepads and older headsets

READ = 0x80  # this bit of a command means that the device answers with data instead of taking it
TRANSACTIONS = (0x1F, 0x3F, 0xFF, 0x9F)  # which one a model wants is the first thing to find out
FIRMWARE = (0x00, 0x81, 2, b"")
# group, command, size, arguments: the ones OpenRazer uses. 00/82, the serial number, is left out on purpose.
QUESTIONS = {
    "firmware (long)": (0x00, 0x87, 8, b""),
    "mode": (0x00, 0x84, 2, b""),
    "polling rate": (0x00, 0x85, 1, b""),
    "polling rate (new)": (0x00, 0xC0, 1, b""),
    "keyboard layout": (0x00, 0x86, 2, b""),
    "battery": (0x07, 0x80, 2, b""),
    "charging": (0x07, 0x84, 2, b""),
    "idle time": (0x07, 0x83, 2, b""),
    "dpi": (0x04, 0x85, 7, b"\x00"),
    "dpi stages": (0x04, 0x86, 0x26, b"\x01"),
    "wheel mode": (0x02, 0x94, 2, b"\x01"),
    **{f"brightness, light {led:02x}": (0x03, 0x83, 3, bytes([1, led])) for led in (0x01, 0x04, 0x05)},
    **{f"brightness (new), light {led:02x}": (0x0F, 0x84, 3, bytes([1, led])) for led in (0x00, 0x01, 0x04, 0x05)},
}
STATUS = {1: "busy", 3: "failed", 4: "the device behind the receiver did not answer", 5: "not supported"}

# --- the 64-byte messages of newer headsets: there the same bit means the opposite, a change

HEADSET_PAGE = 0xFF14
HEADSET_QUESTIONS = {
    "firmware": 0x02, "product": 0x03, "equalizer preset": 0x13, "equalizer bands": 0x15, "sidetone": 0x18,
    "sidetone level": 0x19, "battery": 0x21, "block calls": 0x27, "charging": 0x2A, "auto power-off": 0x2C,
    "effect": 0x40, "brightness": 0x41, "microphone muted": 0x55,
}


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except (OSError, UnicodeDecodeError):
        return ""


def _usb(device: Device) -> Path | None:
    return next((USB / u.port for u in plugged_in() if u.product_id == device.product_id), None)


# --- what Linux knows

def extension_units(descriptors: bytes) -> list[tuple[int, str, list[int]]]:
    """A webcam's own controls, beyond the standard: (unit, its GUID, selectors)."""
    found, at, video = [], 0, False
    while at + 2 <= len(descriptors) and (length := descriptors[at]) >= 2:
        d = descriptors[at:at + length]
        if len(d) < length:
            break
        if d[1] == 0x04 and length >= 9:
            video = (d[5], d[6]) == (0x0E, 0x01)
        elif video and d[1:3] == b"\x24\x06" and length >= 24:
            size_at = 22 + d[21]
            bits = int.from_bytes(d[size_at + 1:size_at + 1 + d[size_at]], "little") if size_at < length else 0
            found.append((d[3], str(uuid.UUID(bytes_le=d[4:20])), [i + 1 for i in range(bits.bit_length()) if bits >> i & 1]))
        at += length
    return found


def _units(usb: Path | None) -> list[tuple[int, str, list[int]]]:
    try:
        return extension_units((usb / "descriptors").read_bytes()) if usb else []
    except OSError:
        return []


def _interfaces(usb: Path) -> list[str]:
    lines = []
    for i in sorted(usb.glob(f"{usb.name}:*")):
        ends = [f"{_read(e / 'bEndpointAddress')} {_read(e / 'type')} {int(_read(e / 'wMaxPacketSize') or '0', 16)}"
                for e in sorted(i.glob("ep_*"))]
        lines.append(f"  {_read(i / 'bInterfaceNumber')}: " + "/".join(
            _read(i / f"bInterface{part}") for part in ("Class", "SubClass", "Protocol")) + "".join(f", {e}" for e in ends))
    return lines


def _camera(device: Device) -> list[str]:
    for node in v4l2.enumerate_video(device.vendor_id, device.product_id):
        try:
            with v4l2.V4L2Device(node.path) as camera:
                controls = camera.controls()
        except OSError:
            continue
        if controls:
            return ["Camera controls:"] + [f"  {c.id:08x} {c.name}: {c.minimum}..{c.maximum} step {c.step} default "
                                           f"{c.default}" for c in controls]
    return []


def _sound(device: Device) -> list[str]:
    card = alsa.find_card(device.vendor_id, device.product_id)
    if card is None:
        return []
    try:
        names = re.findall(r"Simple mixer control '(.*?)'", alsa._amixer(card, "scontrols"))
    except (OSError, subprocess.SubprocessError):
        return []
    return ["Sound controls: " + ", ".join(names)] if names else []


def _settings(device: Device) -> list[str]:
    """For a device RazerHub has settings for: which there are and which gave no answer. Not their values."""
    if device.pending:
        return []
    works, fails = [], []
    for f in device.features():
        if f.kind == "action":
            continue
        try:
            f.read()
            works.append(f.id)
        except Exception as e:
            fails.append(f"{f.id} ({type(e).__name__})")
    return [f"Driver: {device.backend}" + (", experimental" if device.experimental else ""),
            "Settings: " + ", ".join(works)] + (["Settings without an answer: " + ", ".join(fails)] if fails else [])


def build(device: Device, answers: list[str] = ()) -> str:
    """The most useful goes first: a link has room for about 7000 characters."""
    from .secureboot.system import os_release

    usb = _usb(device)
    lines = [f"Device: {device.name}", f"USB ID: {device.vendor_id:04x}:{device.product_id:04x}"
             + (f", revision {_read(usb / 'bcdDevice')}" if usb else ""), f"Kind: {device.kind}",
             f"RazerHub {__version__} on {os_release().get('PRETTY_NAME', 'Linux')}, kernel {platform.release()}, "
             f"driver {'in RazerHub' if direct.in_use() else 'in the kernel'}"]
    lines += _settings(device) + list(answers)
    if usb:
        lines += ["Interfaces:"] + _interfaces(usb)
        lines += [f"Camera unit {unit}: {guid}, selectors {' '.join(map(str, selectors))}"
                  for unit, guid, selectors in _units(usb)]
    lines += _camera(device) + _sound(device)
    lines += [f"HID interface {h.interface}: {h.report_descriptor.hex()}"
              for h in enumerate_hidraw(device.vendor_id, device.product_id)]
    return "\n".join(lines)


def link(device: Device, details: str, repository: str) -> tuple[str, bool]:
    """The project's hardware form, filled in, and whether everything fitted. Nothing is sent until the user does."""
    def address(text: str) -> str:
        return f"{repository}/issues/new?" + urlencode({
            "template": "hardware.yml", "title": f"[Hardware] {device.name} ({device.vendor_id:04x}:{device.product_id:04x})",
            "details": text})

    url, text = address(details), details
    while len(url) > LONGEST_LINK and "\n" in text:
        text = text.rsplit("\n", 1)[0]
        url = address(f"{text}\n{CUT}")
    return url, text == details


# --- asking the device

def _message_nodes(device: Device) -> list[str]:
    return [h.path for h in enumerate_hidraw(device.vendor_id, device.product_id) if h.feature_bytes() == 90]


def _headset_nodes(device: Device) -> list[str]:
    return [h.path for h in enumerate_hidraw(device.vendor_id, device.product_id)
            if HEADSET_PAGE in h.usage_pages and 0x02 in h.report_ids()]


def can_ask(device: Device) -> bool:
    return device.vendor_id == RAZER_VID and bool(
        _message_nodes(device) or _headset_nodes(device) or _units(_usb(device)))


def request(transaction: int, group: int, command: int, size: int, arguments: bytes = b"") -> bytes:
    if not command & READ or (group, command) == (0x00, 0x82) or group == 0x10:
        raise ValueError(f"{group:02x}/{command:02x} is not a question")
    m = bytearray(90)
    m[1], m[5], m[6], m[7] = transaction, size, group, command
    m[8:8 + len(arguments)] = arguments
    for b in m[2:88]:
        m[88] ^= b
    return bytes(m)


def exchange(hid, transaction: int, question: tuple, seconds: float = 0.4) -> tuple[int, bytes] | None:
    """(status, data) of the reply, None without one. `hid` is an open HidDevice."""
    group, command, size, arguments = question
    hid.send_feature_report(b"\0" + request(transaction, group, command, size, arguments))
    limit, last = time.monotonic() + seconds, None
    while time.monotonic() < limit:
        time.sleep(0.005)
        try:
            r = hid.get_feature_report(0, 91)[1:]
        except OSError as e:
            if e.errno not in (errno.EPIPE, errno.ETIMEDOUT, errno.EPROTO):  # those: not ready yet
                raise
            continue
        if len(r) == 90 and (r[1], r[6], r[7]) == (transaction, group, command) and r[0]:
            last = r[0], bytes(r[8:8 + min(r[5], 80)])
            if r[0] != 1:
                break
    return last


def _say(name: str, code: str, reply: tuple[int, bytes] | None) -> str:
    if reply is None:
        return f"  {code} {name}: no answer"
    status, data = reply
    return f"  {code} {name}: {data.hex(' ') if status == 2 else STATUS.get(status, f'status {status}')}"


def ask_messages(hid) -> list[str]:
    first = {t: exchange(hid, t, FIRMWARE) for t in TRANSACTIONS}
    lines = [_say("firmware", f"[{t:02x}] 00/81", r) for t, r in first.items()]
    if all(r and r[0] == 4 for r in first.values()):
        return [f"  {STATUS[4]}: is it off, or on its cable?"]
    good = next((t for t, r in first.items() if r and r[0] == 2), None) or next((t for t, r in first.items() if r), None)
    if good is None:
        return lines
    return lines + [_say(name, f"[{good:02x}] {q[0]:02x}/{q[1]:02x}", exchange(hid, good, q))
                    for name, q in QUESTIONS.items()]


def ask_headset(protocol) -> list[str]:
    lines = []
    for name, command in HEADSET_QUESTIONS.items():
        if command & READ:
            raise ValueError(f"{command:02x} is not a question")
        try:
            said = protocol.command(command, retries=1).hex(" ")
        except OSError as e:
            said = str(e).partition(": ")[2] or str(e)
        lines.append(f"  {command:02x} {name}: {said}")
    return lines


def ask_camera(camera, units) -> list[str]:
    """Size and abilities of each control of Razer's own. Not what is in them."""
    lines = []
    for unit, _guid, selectors in units:
        for s in selectors:
            try:
                info = camera.xu_query(unit, s, v4l2.UVC_GET_INFO, 1)[0]
                lines.append(f"  unit {unit} selector {s}: {camera.xu_len(unit, s)} bytes, "
                             + ("read " if info & 1 else "") + ("write" if info & 2 else ""))
            except OSError as e:
                lines.append(f"  unit {unit} selector {s}: {errno.errorcode.get(e.errno, 'error')}")
    return lines


def ask(device: Device) -> list[str]:
    """Which of the known questions the device answers. Takes a few seconds: not for the window's thread."""
    from .backends.hidraw import HidDevice
    from .devices.headset import MabelProtocol
    from .firmware.bootloader import alone

    lines = []

    def attempt(title, fn):
        try:
            lines.extend([title, *fn()])
        except OSError as e:
            lines.append(f"{title} {errno.errorcode.get(e.errno, str(e))}")

    def messages(node):
        with alone(node), HidDevice(node) as hid:
            return ask_messages(hid)

    def headset(node):
        protocol = MabelProtocol(node)
        try:
            return ask_headset(protocol)
        finally:
            protocol.close()

    def camera(node, units):
        with v4l2.V4L2Device(node) as c:
            return ask_camera(c, units)

    for node in _message_nodes(device):
        attempt("Answers to 90-byte messages:", lambda: messages(node))
    for node in _headset_nodes(device):
        attempt("Answers to headset messages:", lambda: headset(node))
    if units := _units(_usb(device)):
        for video in v4l2.enumerate_video(device.vendor_id, device.product_id)[:1]:
            attempt("Camera units:", lambda: camera(video.path, units))
    return lines
