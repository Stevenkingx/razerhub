"""Thin hidraw access layer (Linux) — the equivalent of Synapse's node-rz-hid.

Synapse 4 device modules call `hid.sendFeatureReport`, `hid.getFeatureReport`,
`hid.write` and `hid.read` through Electron IPC (see
electron/UsbRzDeviceAction.js in app.asar). On Linux the same operations map to
the hidraw ioctls below, so device drivers in razerhub.devices can be written
against the same primitives.
"""
from __future__ import annotations

import fcntl
import os
import select
import struct
from dataclasses import dataclass, field
from pathlib import Path

_IOC_WRITE, _IOC_READ = 1, 2


def _ioc(direction: int, typ: str, nr: int, size: int) -> int:
    return (direction << 30) | (size << 16) | (ord(typ) << 8) | nr


def HIDIOCSFEATURE(n: int) -> int:
    return _ioc(_IOC_WRITE | _IOC_READ, "H", 0x06, n)


def HIDIOCGFEATURE(n: int) -> int:
    return _ioc(_IOC_WRITE | _IOC_READ, "H", 0x07, n)


def HIDIOCGINPUT(n: int) -> int:
    return _ioc(_IOC_WRITE | _IOC_READ, "H", 0x0A, n)


@dataclass
class HidInterface:
    """One /dev/hidrawN node and what sysfs says about it."""

    path: str
    vendor_id: int
    product_id: int
    name: str
    interface: int
    usb_path: str
    report_descriptor: bytes = field(repr=False, default=b"")

    @property
    def usage_pages(self) -> set[int]:
        return _usage_pages(self.report_descriptor)

    def report_ids(self) -> set[int]:
        return _report_ids(self.report_descriptor)

    def feature_bytes(self) -> int:
        """Size of the feature report without a number, 0 if there is none."""
        return _feature_bytes(self.report_descriptor)


def enumerate_hidraw(vendor_id: int | None = None, product_id: int | None = None) -> list[HidInterface]:
    found = []
    for node in sorted(Path("/sys/class/hidraw").glob("hidraw*")):
        try:
            uevent = dict(
                line.split("=", 1)
                for line in (node / "device" / "uevent").read_text().splitlines()
                if "=" in line
            )
            _, vid, pid = uevent["HID_ID"].split(":")
            vid, pid = int(vid, 16), int(pid, 16)
            if vendor_id is not None and vid != vendor_id:
                continue
            if product_id is not None and pid != product_id:
                continue
            phys = uevent.get("HID_PHYS", "")
            iface = int(phys.rsplit("input", 1)[1]) if "input" in phys else -1
            desc = (node / "device" / "report_descriptor").read_bytes()
            found.append(
                HidInterface(
                    path=f"/dev/{node.name}",
                    vendor_id=vid,
                    product_id=pid,
                    name=uevent.get("HID_NAME", ""),
                    interface=iface,
                    usb_path=phys.rsplit("/", 1)[0],
                    report_descriptor=desc,
                )
            )
        except (OSError, KeyError, ValueError):
            continue
    return found


class HidDevice:
    """Open hidraw node. Report buffers include the report id as byte 0."""

    def __init__(self, path: str):
        self.path = path
        self.fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)

    def close(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    def __enter__(self) -> "HidDevice":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def send_feature_report(self, data: bytes) -> int:
        buf = bytearray(data)
        return fcntl.ioctl(self.fd, HIDIOCSFEATURE(len(buf)), buf)

    def get_feature_report(self, report_id: int, length: int) -> bytes:
        buf = bytearray(length)
        buf[0] = report_id
        n = fcntl.ioctl(self.fd, HIDIOCGFEATURE(length), buf, True)
        return bytes(buf[:n])

    def get_input_report(self, report_id: int, length: int) -> bytes:
        buf = bytearray(length)
        buf[0] = report_id
        n = fcntl.ioctl(self.fd, HIDIOCGINPUT(length), buf, True)
        return bytes(buf[:n])

    def write(self, data: bytes) -> int:
        return os.write(self.fd, bytes(data))

    def read(self, size: int = 64, timeout: float = 0.5) -> bytes | None:
        r, _, _ = select.select([self.fd], [], [], timeout)
        if not r:
            return None
        try:
            return os.read(self.fd, size)
        except BlockingIOError:
            return None

    def drain(self) -> None:
        while self.read(256, 0) is not None:
            pass

    def transact(self, data: bytes, match, timeout: float = 1.0, size: int = 64) -> bytes | None:
        """Write an output report and wait for an input report accepted by `match`."""
        import time

        self.drain()
        self.write(data)
        deadline = time.monotonic() + timeout
        while (left := deadline - time.monotonic()) > 0:
            resp = self.read(size, left)
            if resp is not None and match(resp):
                return resp
        return None


# --- minimal report-descriptor parsing (enough to pick the right interface) ---

def _items(desc: bytes):
    i = 0
    while i < len(desc):
        prefix = desc[i]
        if prefix == 0xFE:  # long item
            size = desc[i + 1]
            i += 3 + size
            continue
        size = (0, 1, 2, 4)[prefix & 0x03]
        value = int.from_bytes(desc[i + 1 : i + 1 + size], "little")
        yield prefix & 0xFC, value
        i += 1 + size


def _usage_pages(desc: bytes) -> set[int]:
    return {v for tag, v in _items(desc) if tag == 0x04}


def _report_ids(desc: bytes) -> set[int]:
    return {v for tag, v in _items(desc) if tag == 0x84}


def _feature_bytes(desc: bytes) -> int:
    size = count = number = bits = 0
    for tag, v in _items(desc):
        if tag == 0x74:
            size = v
        elif tag == 0x94:
            count = v
        elif tag == 0x84:
            number = v
        elif tag == 0xB0 and not number:
            bits += size * count
    return bits // 8


def hexdump(data: bytes) -> str:
    return " ".join(f"{b:02x}" for b in data)


def u16le(b: bytes, off: int) -> int:
    return struct.unpack_from("<H", b, off)[0]
