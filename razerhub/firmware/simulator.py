"""A made-up device with a version 2.0 bootloader, to rehearse an update without touching a real one.

It is as strict as it can be: it refuses to write what was not erased, and it only starts firmware that is complete.
"""
from __future__ import annotations

import errno
from contextlib import contextmanager

from .bootloader import BUSY, DONE, Port, read_version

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


