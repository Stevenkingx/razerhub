"""Writing firmware to a Razer device whose bootloader speaks version 2.0, over HID.

The bootloader is a small program of its own that stays in the device. It takes the same 90-byte messages as the
settings and shows up as 1532:110e, whatever the product it belongs to. The order, the messages and the
figures are those of Razer's updater:

    00/04 1,0                     restart in the bootloader (sent to the device itself)
    10/80                         which product is this
    10/01 start, end              erase
    10/02 length, address, data   write 64 bytes
    10/83 length, address         read them back
    10/05                         leave, start the new firmware

Until 10/05 the device stays in the bootloader, so an update that was cut short can be started again.
"""
from __future__ import annotations

import errno
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from ..backends.hidraw import HidDevice, enumerate_hidraw
from ..catalog import BOOTLOADER
from ..devices.base import RAZER_VID
from ..i18n import tr
from . import FirmwareError

METHOD = "hid-2.0"
CHUNK, ATTEMPTS = 64, 10
NEW, BUSY, DONE = 0, 1, 2
ENTER_SECONDS, RETURN_SECONDS, ERASE_SECONDS = 35, 30, 20


class NoAnswer(Exception):
    """The device did not reply, or replied that it could not."""


class Interrupted(FirmwareError):
    """It stopped after erasing: the device waits in its bootloader until an update finishes."""


def message(group: int, command: int, size: int, arguments: bytes = b"") -> bytes:
    m = bytearray(90)
    m[5], m[6], m[7] = size, group, command
    m[8:8 + len(arguments)] = arguments
    for b in m[2:88]:
        m[88] ^= b
    return bytes(m)


class Port:
    """One open HID interface that takes the 90-byte messages."""

    def __init__(self, device):
        self.device = device

    def close(self) -> None:
        self.device.close()

    def send(self, group: int, command: int, size: int, arguments: bytes = b"") -> None:
        self.device.send_feature_report(b"\0" + message(group, command, size, arguments))

    def ask(self, group: int, command: int, size: int, arguments: bytes = b"", seconds: float = 0.5) -> bytes:
        """Send a message and return the arguments of its reply."""
        self.send(group, command, size, arguments)
        limit = time.monotonic() + seconds
        while True:
            time.sleep(0.002)
            try:
                reply = self.device.get_feature_report(0, 91)[1:]
            except OSError as e:
                if e.errno not in (errno.EPIPE, errno.ETIMEDOUT, errno.EPROTO):  # those: not ready yet
                    raise
                reply = b""
            if len(reply) == 90 and reply[1] == 0 and (reply[6], reply[7]) == (group, command) \
                    and reply[0] not in (NEW, BUSY):
                if reply[0] != DONE:
                    raise NoAnswer(f"status {reply[0]} to {group:02x}/{command:02x}")
                return reply[8:88]
            if time.monotonic() > limit:
                raise NoAnswer(f"no reply to {group:02x}/{command:02x}")


# --- finding devices

def _usb(node: str) -> Path:
    path = Path("/sys/class/hidraw", Path(node).name, "device").resolve()
    while not (path / "bcdDevice").exists():
        if path == path.parent:
            raise OSError(errno.ENODEV, "unplugged", node)
        path = path.parent
    return path


def _one(nodes: list[str]) -> str:
    """The interface to talk to. With two devices of the same model there is no telling which one is meant."""
    if not nodes:
        raise OSError(errno.ENODEV, tr("not connected"))
    if len({_usb(n) for n in nodes}) > 1:
        raise FirmwareError(tr("Two devices of the same model are connected. Leave only the one to update."))
    return nodes[0]


@contextmanager
def alone(node: str):
    """Nobody else in RazerHub, in this program or another, uses the device meanwhile."""
    from ..direct.native import Usb

    usb = Usb.get(_usb(node))
    try:
        with usb:
            yield
    finally:
        usb.put()


@contextmanager
def _alone(node: str):
    """A port of a device that is only ours."""
    with alone(node):
        port = Port(HidDevice(node))
        try:
            yield port
        finally:
            port.close()


class HidBus:
    """The real devices. simulator.py has the same methods for a made-up one."""

    _known: dict[tuple[str, str], int] = {}

    def _nodes(self, product_id: int):
        return [h.path for h in enumerate_hidraw(RAZER_VID, product_id) if h.feature_bytes() == 90]

    def _bootloaders(self) -> list[tuple[int, str]]:
        """Each one is asked only once which product it is: later it may be in the middle of an update."""
        found = []
        for node in self._nodes(BOOTLOADER):
            try:
                usb = _usb(node)
                plug = str(usb), (usb / "devnum").read_text().strip()  # another number each time it is plugged in
                if plug not in self._known:
                    with _alone(node) as port:
                        self._known[plug] = product_in_bootloader(port)
                found.append((self._known[plug], node))
            except (OSError, NoAnswer):
                continue  # just plugged in, or one that speaks another version
        return found

    def waiting(self) -> set[int]:
        """Products that are in their bootloader now."""
        return {product for product, _ in self._bootloaders()}

    def connected(self, product_id: int) -> bool:
        return bool(self._nodes(product_id))

    def device(self, product_id: int):
        """The device as it normally is."""
        return _alone(_one(self._nodes(product_id)))

    def bootloader(self, product_id: int):
        return _alone(_one([n for product, n in self._bootloaders() if product == product_id]))

    def version(self, product_id: int, dongle: bool = False) -> str:
        with self.device(product_id) as port:
            return read_version(port, dongle)


def product_in_bootloader(port: Port) -> int:
    return int.from_bytes(port.ask(0x10, 0x80, 9)[7:9], "big")


def read_version(port: Port, dongle: bool) -> str:
    """As Razer's updater writes it. A dongle has its own command: 00/87 would ask the mouse behind it."""
    major, minor, patch = port.ask(0x00, 0x93 if dongle else 0x87, 8)[:3]
    return f"{major}.{minor:02}.{patch:02}"


# --- updating

@contextmanager
def awake():
    """Keep the computer from sleeping or shutting down meanwhile."""
    try:
        guard = subprocess.Popen(["systemd-inhibit", "--what=sleep:shutdown:idle:handle-lid-switch", "--who=RazerHub",
                                  "--why=Updating the firmware of a device", "cat"],
                                 stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        guard = None  # no systemd: go on without it
    try:
        yield
    finally:
        if guard:
            guard.stdin.close()  # ends it, as our own death would
            guard.wait()


def on_battery(root: Path = Path("/sys/class/power_supply")) -> bool:
    """A laptop running from its battery. The batteries of mice and headsets say scope=Device."""
    def read(path):
        try:
            return path.read_text().strip()
        except OSError:
            return ""

    return any(read(s / "type") == "Battery" and read(s / "scope") != "Device" and read(s / "status") == "Discharging"
               for s in root.glob("*"))


def _wait(condition, seconds: float) -> bool:
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        if condition():
            return True
        time.sleep(0.25)
    return False


def _insist(what, seconds: float):
    """Open something that was just plugged in: its permissions arrive a moment after it does."""
    limit = time.monotonic() + seconds
    while True:
        try:
            return what()
        except (OSError, NoAnswer):
            if time.monotonic() > limit:
                raise
            time.sleep(0.25)


def _address(n: int) -> bytes:
    return n.to_bytes(4, "big")


def _retry(what):
    for left in reversed(range(ATTEMPTS)):
        try:
            return what()
        except NoAnswer:
            if not left:
                raise
            time.sleep(0.001)


def _write(port: Port, image, progress) -> None:
    progress("erase", 0.0)
    port.ask(0x10, 0x01, 8, _address(image.start) + _address(image.end), ERASE_SECONDS)
    total = len(image.data)
    for step in ("write", "check"):
        for at in range(0, total, CHUNK):
            block = image.data[at:at + CHUNK]
            where = bytes([len(block)]) + _address(image.start + at)
            if step == "write":
                _retry(lambda: port.ask(0x10, 0x02, 8, where + block))
            elif _retry(lambda: port.ask(0x10, 0x83, 5, where))[5:5 + len(block)] != block:
                raise NoAnswer(f"different contents at {image.start + at:#x}")
            progress(step, min(1.0, (at + CHUNK) / total))


def _enter(bus, product_id: int) -> None:
    if product_id in bus.waiting():
        return  # an earlier update did not finish
    try:
        with bus.device(product_id) as port:
            try:
                port.ask(0x00, 0x04, 2, b"\x01\x00")
            except (OSError, NoAnswer):
                pass  # it may restart before it answers
    except OSError as e:
        raise FirmwareError(tr("The device is not connected. Nothing was changed.")) from e
    if not _wait(lambda: product_id in bus.waiting(), ENTER_SECONDS):
        raise FirmwareError(tr("The device did not go into update mode. Nothing was changed. Unplug it, plug it in "
                               "again and try once more."))


def install(image, dongle: bool = False, progress=lambda step, fraction: None, bus=None) -> str:
    """Update one device and return the version it says it has afterwards.

    Before erasing, a problem is a FirmwareError and the device is as it was. After it, an Interrupted.
    """
    bus = bus or HidBus()
    progress("enter", 0.0)
    with awake():
        _enter(bus, image.product_id)

        def identify():
            with bus.bootloader(image.product_id) as port:
                return product_in_bootloader(port)
        try:
            product = _insist(identify, 5)
        except (OSError, NoAnswer) as e:
            raise Interrupted(tr("The device is in update mode but does not answer. Unplug it, plug it in again and "
                                 "start again.")) from e
        if product != image.product_id:
            raise FirmwareError(tr("The device in update mode is another one ({product:04x}). Nothing was written.",
                                   product=product))
        for left in (1, 0):  # written wrong once: do it all again before bothering the user
            try:
                with bus.bootloader(image.product_id) as port:
                    _write(port, image, progress)
                break
            except NoAnswer as e:
                if not left:
                    raise Interrupted(tr("The firmware could not be written ({reason}).", reason=e)) from e
            except OSError as e:
                raise Interrupted(tr("The connection with the device was lost during the update.")) from e
        progress("restart", 0.0)
        try:
            with bus.bootloader(image.product_id) as port:
                try:
                    port.ask(0x10, 0x05, 0)
                except (OSError, NoAnswer):
                    pass  # it may restart before it answers
        except OSError as e:
            raise Interrupted(tr("The connection with the device was lost at the end of the update.")) from e
        if not _wait(lambda: bus.connected(image.product_id), RETURN_SECONDS):
            raise Interrupted(tr("The new firmware was written and checked, but the device has not come back."))
        try:
            return _insist(lambda: bus.version(image.product_id, dongle), 10)
        except (OSError, NoAnswer):
            return ""


Bus = HidBus
