"""OpenRazer's daemon, unchanged, on top of the driver library: `python -m razerhub.direct.daemon`.

The daemon expects the kernel module's files next to each device in /sys. In this process, and only here, looking
for one of those files is answered by razerhub.direct.native instead.
"""
from __future__ import annotations

import builtins
import errno
import io
import os
import sys
import threading
import time
import types
from pathlib import Path

from . import CONFIG, PERSISTENCE, VENDOR, native

_open, _listdir, _exists, _stat = builtins.open, os.listdir, os.path.exists, os.stat
_found: dict[str, native.Interface | None] = {}
_lock = threading.RLock()


def _interface(path: str) -> native.Interface | None:
    """The driver files of a HID device directory, None for anything else."""
    name = os.path.basename(path)
    if not (path.startswith("/sys/") and name[5:9] == "1532" and name.count(":") == 2):
        return None
    with _lock:
        for old in [p for p in _found if not _exists(p)]:
            gone = _found.pop(old)
            if gone:
                gone.close()
        if path not in _found:
            if not _exists(path):
                return None
            if not native.supported(int(name[10:14], 16)):
                _found[path] = None
                return None
            for attempt in range(12):  # just plugged in: its nodes and the right to use them take a moment
                try:
                    _found[path] = native.Interface(path)
                    break
                except OSError as e:
                    if e.errno == errno.ENODEV and attempt:
                        _found[path] = None
                        break
                    time.sleep(0.15)
            else:
                return None  # ask again the next time
        return _found[path]


def _file(path) -> tuple[native.Interface, str] | None:
    if isinstance(path, (str, os.PathLike)):
        folder, name = os.path.split(os.fspath(path))
        interface = _interface(folder) if folder.startswith("/sys/") else None
        if interface and name in interface.files:
            return interface, name
    return None


class _Write(io.BytesIO):
    def __init__(self, interface, name):
        super().__init__()
        self.target = (interface, name)

    def close(self):
        if not self.closed:
            interface, name = self.target
            data = self.getvalue()
            super().close()
            if data:
                interface.write(name, data)


def open_(file, mode="r", *args, **kwargs):
    found = _file(file)
    if not found:
        return _open(file, mode, *args, **kwargs)
    interface, name = found
    writing = "w" in mode
    if not interface.mode(name) & (0o200 if writing else 0o400):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(file))
    raw = _Write(interface, name) if writing else io.BytesIO(interface.read(name))
    return raw if "b" in mode else io.TextIOWrapper(raw, encoding="utf-8")


def listdir(path="."):
    names = _listdir(path)
    if str(path).startswith("/dev/input/by-id"):  # the ones the user may read
        return [n for n in names if os.access(os.path.join(path, n), os.R_OK)]
    interface = _interface(path) if isinstance(path, str) else None
    return names + interface.files if interface else names


def exists(path):
    return _exists(path) or _file(path) is not None


def stat(path, *args, **kwargs):
    if _file(path):  # the daemon only looks at the group, to know whether it may use the file
        return types.SimpleNamespace(st_gid=os.getgid(), st_uid=os.getuid(), st_mode=0o100660)
    return _stat(path, *args, **kwargs)


def _brightness_file(zone: str) -> str:
    return "matrix_brightness" if zone == "backlight" else f"{zone.removesuffix('_wheel')}_led_brightness"


def keep_settings(device_class) -> None:
    """The first time the daemon sees a device it would set 1800 DPI, 500 Hz and 75 % brightness. Start from what the
    device has instead; from then on the daemon restores its own notes, as always."""
    restore_dpi, restore_brightness = device_class.restore_dpi_poll_rate, device_class.restore_brightness

    def number(device, name):
        found = _file(os.path.join(device._device_path, name))
        last = None
        for _ in range(5 if found else 0):  # this is kept as the device's setting, so read it until it repeats
            try:
                value = int(found[0].read(name).decode().strip())
            except (OSError, ValueError):
                value = None
            if value is not None and value == last:
                return value
            last = value
        return None

    def dpi_poll_rate(self):
        if self.persistence.has_section(self.storage_name):
            return restore_dpi(self)
        if "get_dpi_xy" in self.METHODS:
            try:
                x, y = self.getDPI()
                if x and (x, y) == tuple(self.getDPI()):
                    self.dpi = [int(x), int(y)]
            except (OSError, ValueError):
                pass
        self.poll_rate = number(self, "poll_rate") or self.poll_rate

    def brightness(self):  # also called when the screen is unlocked: that one does have to write
        if self.persistence.has_section(self.storage_name) or getattr(self, "_razerhub_read", False):
            return restore_brightness(self)
        self._razerhub_read = True
        for name, zone in self.zone.items():
            if zone["present"]:
                value = number(self, _brightness_file(name))
                zone["brightness"] = 100.0 if not value else round(value / 255 * 100, 1)

    device_class.restore_dpi_poll_rate, device_class.restore_brightness = dpi_poll_rate, brightness


def main() -> int:
    if native.library() is None:
        print("the driver library is missing", file=sys.stderr)
        return 1
    sys.path.insert(0, str(VENDOR))
    # Its command line says which version it is (see ensure()), so it keeps it.
    sys.modules["setproctitle"] = types.SimpleNamespace(setproctitle=lambda _title: None)
    builtins.open, os.listdir, os.path.exists, os.stat = open_, listdir, exists, stat
    from openrazer_daemon import daemon
    from openrazer_daemon.hardware.device_base import RazerDevice

    keep_settings(RazerDevice)

    class Daemon(daemon.RazerDaemon):
        def _check_plugdev_group(self):
            return True  # the udev rule for hidraw decides who may use the devices

    PERSISTENCE.parent.mkdir(parents=True, exist_ok=True)
    PERSISTENCE.touch(exist_ok=True)
    config = CONFIG if CONFIG.exists() else VENDOR / "razer.conf"
    service = Daemon(console_log=True, config_file=str(config), persistence_file=str(PERSISTENCE))
    service.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
