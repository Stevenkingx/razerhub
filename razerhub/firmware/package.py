"""Razer's updater: downloading it from Razer, checking it, and taking the firmware out without running it.

The .exe is a small unpacker followed by "Razer Customer Firmware Updater", the name of the program inside, and a
ZIP. In the ZIP, DeviceUpdater.resources (a .NET resource file) says which device it is for and has the firmware:
as the lines of an Intel HEX file, or for cameras as two files in numbered pieces.
"""
from __future__ import annotations

import hashlib
import io
import re
import struct
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from .. import __version__
from ..i18n import tr
from . import FirmwareError
from .index import SHARE, Entry, numbers

RAZER_HOST = "dl.razerzone.com"
MARK = b"Razer Customer Firmware Updater"
MAX_EXE, MAX_RESOURCES = 200 << 20, 64 << 20
SMALLEST, LARGEST = 4 << 10, 2 << 20  # bytes of firmware in one device
LARGEST_CAMERA, SECTOR, CAMERA_FILE = 16 << 20, 1024, bytes.fromhex("B0002000")


@dataclass(frozen=True)
class Image:
    product_id: int
    version: str
    start: int
    data: bytes

    @property
    def end(self) -> int:
        """The address after the last byte, which is how Razer's updater says it."""
        return self.start + len(self.data)


@dataclass(frozen=True)
class CameraImage:
    product_id: int
    version: str
    files: tuple[bytes, ...]  # in the order they are sent


# --- getting it

class _FromRazer(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_address(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _check_address(url: str) -> None:
    parts = urlparse(url)
    if parts.scheme != "https" or parts.hostname != RAZER_HOST:
        raise FirmwareError(tr("This firmware does not come from Razer's server, so RazerHub will not use it."))


def stored(entry: Entry) -> Path:
    return SHARE / f"{entry.id}-{entry.version}.exe".replace("/", "_")


def verified(entry: Entry, data: bytes) -> bool:
    return len(data) == entry.size and hashlib.sha256(data).hexdigest() == entry.sha256.lower()


def fetch(entry: Entry, progress=lambda fraction: None) -> bytes:
    """The updater, from the copy kept on this computer or from Razer. Nothing unverified gets past here."""
    path = stored(entry)
    try:
        data = path.read_bytes()
        if verified(entry, data):
            return data
    except OSError:
        pass
    _check_address(entry.url)
    if not 0 < entry.size <= MAX_EXE:
        raise FirmwareError(tr("The size of this firmware file is not valid."))
    request = urllib.request.Request(entry.url, headers={"User-Agent": f"RazerHub/{__version__}"})
    data = bytearray()
    try:
        with urllib.request.build_opener(_FromRazer).open(request, timeout=30) as answer:
            while len(data) <= entry.size and (block := answer.read(1 << 16)):
                data += block
                progress(min(1.0, len(data) / entry.size))
    except OSError as e:
        raise FirmwareError(tr("The firmware could not be downloaded from Razer ({reason}). Nothing was changed.",
                               reason=e)) from e
    if not verified(entry, data):
        raise FirmwareError(tr("The file Razer's server sent is not the one RazerHub knows. Razer may have replaced "
                               "it. Nothing was changed."))
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".part")  # kept, so that an interrupted update can be finished without network
    temporary.write_bytes(data)
    temporary.replace(path)
    return bytes(data)


# --- reading it

def _resources(exe: bytes) -> dict:
    at = exe.find(MARK)
    if at < 0:
        raise FirmwareError(tr("This is not a Razer firmware updater that RazerHub can read."))
    at += len(MARK)
    length = struct.unpack_from("<I", exe, at)[0]
    at += 4 + length
    size = struct.unpack_from("<Q", exe, at)[0]
    if length > 260 or size > len(exe):
        raise ValueError("unpacker header")
    with zipfile.ZipFile(io.BytesIO(exe[at + 8:at + 8 + size])) as z:
        info = z.getinfo("DeviceUpdater.resources")
        if info.file_size > MAX_RESOURCES:
            raise ValueError("resource file too large")
        return parse_resources(z.read(info))


def _length(b: bytes, at: int) -> tuple[int, int]:
    """.NET's 7-bit encoded integer."""
    value = 0
    for shift in range(0, 35, 7):
        byte = b[at]
        at += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, at
    raise ValueError("bad length")


def parse_resources(b: bytes) -> dict[str, str | int | bool | bytes]:
    """The text, whole numbers, yes/no values and pieces of data of a .NET .resources file (version 2)."""
    magic, _, skip = struct.unpack_from("<III", b, 0)
    if magic != 0xBEEFCACE:
        raise ValueError("not a resource file")
    at = 12 + skip
    version, count, types = struct.unpack_from("<III", b, at)
    at += 12
    if version != 2 or count > 1_000_000:
        raise ValueError("unknown resource file")
    for _ in range(types):
        n, at = _length(b, at)
        at += n
    at = (at + 7) & ~7
    at += 4 * count  # hashes of the names
    positions = struct.unpack_from(f"<{count}I", b, at)
    at += 4 * count
    values = struct.unpack_from("<I", b, at)[0]
    names = at + 4
    found: dict[str, str | int | bool | bytes] = {}
    for position in positions:
        n, p = _length(b, names + position)
        name = b[p:p + n].decode("utf-16-le")
        kind, p = _length(b, values + struct.unpack_from("<I", b, p + n)[0])
        if kind == 1:
            n, p = _length(b, p)
            if p + n > len(b):
                raise ValueError("cut short")
            found[name] = b[p:p + n].decode("utf-8")
        elif kind == 2:
            found[name] = bool(b[p])
        elif kind == 8:
            found[name] = struct.unpack_from("<i", b, p)[0]
        elif kind == 10:
            found[name] = struct.unpack_from("<q", b, p)[0]
        elif kind == 32:
            n = struct.unpack_from("<I", b, p)[0]
            if p + 4 + n > len(b):
                raise ValueError("cut short")
            found[name] = b[p + 4:p + 4 + n]
    return found


def read_hex(lines: list[str]) -> tuple[int, bytes]:
    """Start address and contents of an Intel HEX file. Strict: any oddity means not flashing it."""
    base, memory, ended = 0, {}, False
    for line in lines:
        line = line.strip()
        if ended or not re.fullmatch(r":(?:[0-9A-Fa-f]{2}){5,}", line):
            raise ValueError("bad line")
        record = bytes.fromhex(line[1:])
        size, address, kind, data = record[0], record[1] << 8 | record[2], record[3], record[4:-1]
        if size != len(data) or sum(record) & 0xFF:
            raise ValueError("bad checksum")
        if kind == 0:
            for i, value in enumerate(data):
                if base + address + i in memory:
                    raise ValueError("written twice")
                memory[base + address + i] = value
        elif kind == 1:
            ended = True
        elif kind in (2, 4) and size == 2:
            base = int.from_bytes(data, "big") << (4 if kind == 2 else 16)
        elif kind not in (3, 5):  # where the program starts: the device knows
            raise ValueError("unknown record")
    if not ended or not memory:
        raise ValueError("incomplete")
    start, end = min(memory), max(memory) + 1
    if not SMALLEST <= end - start <= LARGEST:
        raise ValueError("unlikely size")
    return start, bytes(memory.get(a, 0xFF) for a in range(start, end))


def _starts_here(start: int, data: bytes) -> bool:
    """An ARM program begins with its stack (in RAM) and the address where it starts (inside itself)."""
    stack, reset = struct.unpack_from("<II", data)
    return 0x10000000 <= stack < 0x30000000 and reset & 1 == 1 and start <= reset < start + len(data)


def _camera_file(values: dict, name: str) -> bytes:
    size = int(values[f"{name}FileSize"])
    if not SMALLEST <= size <= LARGEST_CAMERA:
        raise ValueError("unlikely size")
    data = b"".join(values[f"{name}Sector{i}"] for i in range(-(-size // SECTOR)))
    if len(data) != size or f"{name}Sector{-(-size // SECTOR)}" in values:
        raise ValueError("incomplete")
    if data[:4] != CAMERA_FILE or struct.unpack_from("<I", data, 16)[0] != size - 32:  # its header says how long it is
        raise ValueError("does not look like firmware")
    return data


def _camera(values: dict) -> CameraImage:
    def value(name):
        return str(values.get(name, "")).strip().upper()

    if [value(n) for n in ("VID", "SupportDevNum", "Mode", "ROMVID", "ROMPID", "UpdateIQFile")] \
            != ["1532", "1", "3", "114D", "8A03", "1"]:
        raise FirmwareError(tr("RazerHub does not know how to install this kind of firmware yet."))
    return CameraImage(int(value("PID"), 16), value("Dev1NewFWVer"),
                       (_camera_file(values, "Device1FW"), _camera_file(values, "IQFW")))


def images(exe: bytes) -> list[Image | CameraImage]:
    """The firmware for each device in an updater of the kinds that bootloader.py and camera.py can install."""
    try:
        values = _resources(exe)
        if "Device1FWFileSize" in values:
            return [_camera(values)]
        count = values.get("DeviceNum")
        found = []
        for n in ([""] if count is None else [str(i + 1) for i in range(int(count))]):
            def value(name):
                return str(values.get(name + n, "")).strip().upper()

            product = value("PID")
            if value("DevFWUpdate") != "1":
                continue
            if (value("VID"), value("BLVID"), value("BLPID"), value("BLVER")) != ("1532", "1532", "110E", "2.0") \
                    or value("BCDPID_BL") != product or value("FWType") != "2":
                raise FirmwareError(tr("RazerHub does not know how to install this kind of firmware yet."))
            prefix = f"Dev{n}FWLine"
            total = int(values.get(prefix + "Num", 0))
            start, data = read_hex([str(values[f"{prefix}{i}"]) for i in range(total)])
            if not _starts_here(start, data):
                raise ValueError("does not look like a program")
            found.append(Image(int(product, 16), value("DevFWVer"), start, data))
        if not found:
            raise ValueError("empty")
        return found
    except (ValueError, KeyError, IndexError, struct.error, zipfile.BadZipFile, UnicodeDecodeError, TypeError) as e:
        raise FirmwareError(tr("The firmware in this file could not be read ({reason}). Nothing was changed.",
                               reason=e)) from e


def images_for(entry: Entry, exe: bytes) -> dict[int, Image | CameraImage]:
    """The firmware of each part of a device, if the file really is for that device and version."""
    found = {i.product_id: i for i in images(exe)}
    if set(found) != {p.product_id for p in entry.parts} \
            or any(numbers(i.version) != numbers(entry.version) for i in found.values()):
        raise FirmwareError(tr("This file is for another device or another version. Nothing was changed."))
    return found
