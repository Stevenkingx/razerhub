"""Made-up devices, to rehearse an update without touching a real one. First, one with a version 2.0 bootloader.

It is as strict as it can be: it refuses to write what was not erased, and it only starts firmware that is complete.
"""
from __future__ import annotations

import errno
from contextlib import contextmanager

from . import FirmwareError
from .bootloader import BUSY, DONE, Port, read_version
from .camera import read_version as camera_version

FAILED = 3


class SimulatedDevice:
    def __init__(self, image, version: str, dongle: bool = False):
        self.product_id, self.image, self.dongle = image.product_id, image, dongle
        self.old, self.version = version, version
        self.flash = bytearray(b"\xAA" * len(image.data))  # the firmware it has now
        self.intact = True  # it can start: what is in the flash is a whole firmware
        self.in_bootloader = False
        self.plugged = True
        self.unplug_after: int | None = None  # writes until somebody pulls the cable
        self.ignore_enter = False
        self.spoil: set[int] = set()  # addresses that are written wrong, once each
        self.busy = 0  # replies that say "wait" before the real one
        self.log: list[str] = []
        self._reply = bytes(90)

    # what HidDevice offers

    def close(self) -> None:
        pass

    def send_feature_report(self, data: bytes) -> int:
        self._connected()
        m = data[1:]
        checksum = 0
        for b in m[2:88]:
            checksum ^= b
        if len(data) != 91 or checksum != m[88]:
            raise OSError(errno.EPIPE, "refused")
        result = self._do(m[6], m[7], m[8:88])
        status, arguments = (DONE, result) if result is not None else (FAILED, b"")
        self._reply = bytes([status]) + m[1:8] + arguments.ljust(80, b"\0") + bytes(2)
        self._wait = self.busy
        return len(data)

    def get_feature_report(self, _number: int, _length: int) -> bytes:
        self._connected()
        if self._wait:
            self._wait -= 1
            return b"\0" + bytes([BUSY]) + self._reply[1:]
        return b"\0" + self._reply

    # what the device does

    def _connected(self) -> None:
        if not self.plugged:
            raise OSError(errno.ENODEV, "unplugged")

    def _do(self, group: int, command: int, a: bytes) -> bytes | None:
        self.log.append(f"{group:02x}/{command:02x}")
        if not self.in_bootloader:
            if (group, command) == (0x00, 0x93 if self.dongle else 0x87):
                return bytes(int(n) for n in self.version.split("."))
            if (group, command) == (0x00, 0x04) and a[:2] == b"\x01\x00":
                self.in_bootloader = not self.ignore_enter
                return a
            return None
        size, base, end = len(self.flash), self.image.start, self.image.end
        if (group, command) == (0x10, 0x80):
            return bytes(7) + self.product_id.to_bytes(2, "big")
        if (group, command) == (0x10, 0x01):
            if (int.from_bytes(a[:4], "big"), int.from_bytes(a[4:8], "big")) != (base, end):
                return None
            self.flash[:], self.intact = b"\xFF" * size, False
            return a
        at = int.from_bytes(a[1:5], "big") - base
        if (group, command) == (0x10, 0x02):
            if self.unplug_after is not None:
                self.unplug_after -= 1
                if self.unplug_after < 0:
                    self.unplug_after, self.plugged = None, False
                    raise OSError(errno.ENODEV, "unplugged")
            block = a[5:5 + a[0]]
            if a[0] > 64 or not 0 <= at <= size - a[0] or self.flash[at:at + a[0]].strip(b"\xFF"):
                return None
            if at in self.spoil:
                self.spoil.discard(at)
                block = bytes([block[0] ^ 1]) + block[1:]
            self.flash[at:at + a[0]] = block
            return a
        if (group, command) == (0x10, 0x83):
            return a[:5] + bytes(self.flash[at:at + a[0]]) if 0 <= at <= size - a[0] else None
        if (group, command) == (0x10, 0x05):
            self.intact = bytes(self.flash) == self.image.data
            self.in_bootloader = not self.intact
            self.version = self.image.version if self.intact else self.version
            return a
        return None


class SimulatedBus:
    """Stands in for bootloader.HidBus."""

    def __init__(self, *devices: SimulatedDevice):
        self.devices = {d.product_id: d for d in devices}

    def waiting(self) -> set[int]:
        return {p for p, d in self.devices.items() if d.plugged and d.in_bootloader}

    def connected(self, product_id: int) -> bool:
        d = self.devices.get(product_id)
        return bool(d and d.plugged and not d.in_bootloader)

    @contextmanager
    def device(self, product_id: int):
        if not self.connected(product_id):
            raise OSError(errno.ENODEV, "not connected")
        yield Port(self.devices[product_id])

    @contextmanager
    def bootloader(self, product_id: int):
        if product_id not in self.waiting():
            raise OSError(errno.ENODEV, "not in its bootloader")
        yield Port(self.devices[product_id])

    def version(self, product_id: int, dongle: bool = False) -> str:
        with self.device(product_id) as port:
            return read_version(port, dongle)




class SimulatedCamera:
    """A made-up camera that takes its firmware while it runs. It only saves a file that is complete and as announced."""

    def __init__(self, image, version: str):
        self.product_id, self.image, self.version = image.product_id, image, version
        self.plugged, self.in_use = True, False
        self.unplug_after: int | None = None  # pieces until somebody pulls the cable
        self.refuse_to_save = False
        self.busy = 3  # answers that say "still saving"
        self.saved: list[bytes] = []
        self.log: list[tuple[int, bytes]] = []  # everything but the pieces
        self._coming, self._length, self._status, self._reply = None, 0, bytes(8), bytes(8)

    def set(self, selector: int, data: bytes) -> None:
        if not self.plugged:
            raise OSError(errno.ENODEV, "unplugged")
        if selector == 3:
            if self._coming is None or len(data) != 32 or len(self._coming) >= self._length:
                raise OSError(errno.EPIPE, "refused")
            if self.unplug_after is not None:
                self.unplug_after -= 1
                if self.unplug_after < 0:
                    self.unplug_after, self.plugged, self._coming, self.saved = None, False, None, []
                    raise OSError(errno.ENODEV, "unplugged")
            self._coming += data
            return
        self.log.append((selector, data))
        length = int.from_bytes(data[4:8], "little")
        if selector == 1 and data[:3] == b"\xC0\x03\x01":
            self._reply = bytes(2) + bytes(map(int, self.version.split("."))) + bytes(2)
        elif selector == 1 and data[:4] == b"\xC0\x0E\x07\x02":
            if tuple(self.saved) == self.image.files:
                self.version = self.image.version
            self.saved = []
        elif selector == 4 and data[:4] == b"\x01\x00\x03\x00" and self._coming is None:
            self._coming, self._length, self._status = bytearray(), length, bytes(8)
        elif selector == 4 and data[:4] == b"\x01\x01\x03\x00" and self._coming is not None:
            whole = length == self._length and len(self._coming) == -(-length // 32) * 32 and not self.refuse_to_save
            if whole:
                self.saved.append(bytes(self._coming[:length]))
            self._status, self._coming, self._wait = bytes([0 if whole else 0x82]) + bytes(7), None, self.busy
        elif selector == 4 and data[0] == 0x2C:
            self._coming = None
            raise OSError(errno.EPIPE, "refused")
        else:
            raise OSError(errno.EPIPE, "refused")

    def get(self, selector: int) -> bytes:
        if not self.plugged:
            raise OSError(errno.ENODEV, "unplugged")
        if selector == 2:
            return self._reply
        if self._coming is None and self._wait:
            self._wait -= 1
            return b"\x81" + bytes(7)
        return self._status


class SimulatedCameraBus:
    """Stands in for camera.CameraBus."""

    def __init__(self, camera: SimulatedCamera):
        self.camera = camera

    def waiting(self) -> set[int]:
        return set()

    def connected(self, product_id: int) -> bool:
        return self.camera.plugged and self.camera.product_id == product_id

    @contextmanager
    def device(self, product_id: int):
        if not self.connected(product_id):
            raise OSError(errno.ENODEV, "not connected")
        if self.camera.in_use:
            raise FirmwareError("in use")
        yield self.camera

    def version(self, product_id: int, dongle: bool = False) -> str:
        with self.device(product_id) as camera:
            return camera_version(camera)
