"""OpenRazer's driver as a library (native/), attached to the HID interfaces of a Razer device.

An Interface offers the files the kernel module would show under /sys ("dpi", "matrix_effect_wave"...). They are
read and written through /dev/hidraw*, which needs no module, no key and no administrator.
"""
from __future__ import annotations

import ctypes
import errno
import fcntl
import os
import platform
import threading
import time
from functools import lru_cache
from pathlib import Path

RAZER = 0x1532
_ROOT = Path(__file__).resolve().parent.parent.parent
#: where the installer puts it, and where `make -C native` leaves it
PLACES = (_ROOT / "vendor" / f"librazer-{platform.machine()}.so", _ROOT / "native/librazer.so")


@lru_cache(maxsize=1)
def library() -> ctypes.CDLL | None:
    for path in PLACES:
        try:
            lib = ctypes.CDLL(str(path))
        except OSError:
            continue
        handle, num, text = ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p
        for name, result, *args in (
                ("rz_open", handle, num, num, num, num, num, ctypes.POINTER(num), num, text),
                ("rz_supported", num, num, num), ("rz_total", num), ("rz_close", None, handle),
                ("rz_driver", text, handle), ("rz_count", num, handle), ("rz_name", text, handle, num),
                ("rz_mode", num, handle, num), ("rz_show", num, handle, num, text),
                ("rz_store", num, handle, num, text, num)):
            f = getattr(lib, name)
            f.restype, f.argtypes = result, args
        return lib
    return None


def supported(product_id: int) -> bool:
    lib = library()
    return bool(lib and lib.rz_supported(RAZER, product_id))


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except (OSError, UnicodeDecodeError):
        return ""


def _runtime_dir() -> str:
    return os.environ.get("XDG_RUNTIME_DIR") or "/tmp"


class Usb:
    """The hidraw nodes of one plugged-in device, open while any of its interfaces is in use."""

    _open: dict[Path, "Usb"] = {}
    _guard = threading.Lock()

    def __init__(self, path: Path):
        self.path = path
        self.nodes: dict[int, int] = {}
        self.users = 0
        self.lock = threading.RLock()
        # Question and answer are two transfers: another process asking in between would get the wrong answer.
        self._file = os.open(f"{_runtime_dir()}/razerhub-usb-{path.name}.lock",
                             os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        try:
            for node in sorted(path.glob("*:*/*:*:*.*/hidraw/hidraw*")):
                number = int(_read(node.parent.parent.parent / "bInterfaceNumber") or "-1", 16)
                if number >= 0:
                    self.nodes[number] = os.open(f"/dev/{node.name}", os.O_RDWR | os.O_CLOEXEC)
        except OSError:
            self._close()
            raise

    @classmethod
    def get(cls, path: Path) -> "Usb":
        with cls._guard:
            usb = cls._open.get(path) or cls(path)
            cls._open[path] = usb
            usb.users += 1
            return usb

    def put(self) -> None:
        with self._guard:
            self.users -= 1
            if self.users <= 0:
                if self._open.get(self.path) is self:
                    del self._open[self.path]
                self._close()

    def _close(self) -> None:
        for fd in (*self.nodes.values(), self._file):
            os.close(fd)
        self.nodes = {}

    def __enter__(self):
        self.lock.acquire()
        fcntl.flock(self._file, fcntl.LOCK_EX)

    def __exit__(self, *_exc):
        fcntl.flock(self._file, fcntl.LOCK_UN)
        self.lock.release()


class Interface:
    """One HID interface (a directory such as .../0003:1532:00AA.000D) and its driver files."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        lib = library()
        interface, device = self.path.parent, self.path.parent.parent
        product = int(_read(device / "idProduct") or "0", 16)
        if lib is None or not supported(product):
            raise OSError(errno.ENODEV, "not a device OpenRazer knows", str(path))
        self._lib, self.product_id = lib, product
        self.usb = Usb.get(device)
        count = max(self.usb.nodes, default=-1) + 1
        nodes = (ctypes.c_int * max(count, 1))(*[self.usb.nodes.get(i, -1) for i in range(count)])
        number, subclass, protocol = (int(_read(interface / f"bInterface{part}") or "0", 16)
                                      for part in ("Number", "SubClass", "Protocol"))
        with self.usb:
            self._handle = lib.rz_open(RAZER, product, number, subclass, protocol, nodes, count,
                                       _read(device / "product").encode()[:120])
        if not self._handle:
            self.usb.put()
            raise OSError(errno.ENODEV, "OpenRazer does not use this interface", str(path))
        self.driver = lib.rz_driver(self._handle).decode()
        self._index = {lib.rz_name(self._handle, i).decode(): i for i in range(lib.rz_count(self._handle))}

    @property
    def files(self) -> list[str]:
        return list(self._index)

    def mode(self, name: str) -> int:
        return self._lib.rz_mode(self._handle, self._index[name])

    def _checked(self, n: int, name: str) -> int:
        if n < 0:
            raise OSError(-n, os.strerror(-n), f"{self.path}/{name}")
        return n

    def read(self, name: str) -> bytes:
        buffer = ctypes.create_string_buffer(8192)
        with self.usb:
            if not self._handle:
                raise OSError(errno.ENODEV, "closed", str(self.path))
            n = self._lib.rz_show(self._handle, self._index[name], buffer)
        return buffer.raw[:self._checked(n, name)]

    def write(self, name: str, data: bytes) -> None:
        if name == "device_mode" and self.driver in ("razerkbd", "razermouse"):  # some accessories need driver mode
            return self._normal_mode()
        self._store(name, data)

    def _normal_mode(self) -> None:
        """The daemon asks for "driver mode", where the device stops handling its own media and DPI keys because the
        kernel module does. Without the module it has to do it itself, also when the module left it in that mode."""
        if self.read("device_mode")[:1] != b"\x03":
            return
        rate = self.read("poll_rate").strip() if "poll_rate" in self._index else b""
        self._store("device_mode", b"\x00\x00")
        if rate.isdigit() and int(rate):  # some keyboards go back to 1000 Hz, a moment after changing the mode
            for _ in range(5):
                time.sleep(0.15)
                if self.read("poll_rate").strip() != rate:
                    self._store("poll_rate", rate)

    def _store(self, name: str, data: bytes) -> None:
        with self.usb:
            if not self._handle:
                raise OSError(errno.ENODEV, "closed", str(self.path))
            n = self._lib.rz_store(self._handle, self._index[name], data, len(data))
        self._checked(n, name)

    def close(self) -> None:
        with self.usb:
            handle, self._handle = self._handle, None
            if handle:
                self._lib.rz_close(handle)
        if handle:
            self.usb.put()


def interfaces(product_id: int | None = None):
    """Every interface that has settings, of one kind of device or of all."""
    for path in sorted(Path("/sys/bus/hid/devices").glob(f"*:{RAZER:04X}:*")):
        if product_id is not None and path.name[10:14] != f"{product_id:04X}":
            continue
        try:
            interface = Interface(path.resolve())
        except OSError:
            continue
        if "device_type" in interface.files:
            yield interface
        else:
            interface.close()
