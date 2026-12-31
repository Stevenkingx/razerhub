"""OpenRazer's daemon, unchanged, on top of the driver library: `python -m razerhub.direct.daemon`.

The daemon expects the kernel module's files next to each device in /sys. In this process, and only here, looking
for one of those files is answered by razerhub.direct.native instead.
"""
from __future__ import annotations

import builtins
import errno
import io
import os
import re
import sys
import threading
import time
import types
from pathlib import Path

from . import CONFIG, PERSISTENCE, VENDOR, native

_open, _listdir, _exists, _stat = builtins.open, os.listdir, os.path.exists, os.stat
_found: dict[str, native.Interface | None] = {}
_lock = threading.RLock()
LOOK_AGAIN = 3  # seconds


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


def _serial(path: str) -> str:
    """The number the device gives now, empty without one."""
    try:
        with open_(os.path.join(path, "device_serial")) as f:
            serial = f.read().strip()
    except (OSError, UnicodeDecodeError):
        return ""
    return serial if re.fullmatch(r"[\dA-Z]+", serial) else ""


def service():
    """The daemon, ready to run."""
    sys.path.insert(0, str(VENDOR))
    # Its command line says which version it is (see ensure()), so it keeps it.
    sys.modules["setproctitle"] = types.SimpleNamespace(setproctitle=lambda _title: None)
    builtins.open, os.listdir, os.path.exists, os.stat = open_, listdir, exists, stat
    from gi.repository import GLib
    from openrazer_daemon import daemon
    from openrazer_daemon.hardware.device_base import RazerDevice

    keep_settings(RazerDevice)
    get_serial = RazerDevice.get_serial

    def own_serial(self):
        """The device's number, unless another one is using it: see Daemon."""
        if self._serial is None and running and running[0]._holder(_serial(self._device_path) or "none"):
            vid, pid = self.get_vid_pid()
            count = self._unknown_serial_counter.get((vid, pid), 0)
            self._unknown_serial_counter[vid, pid] = count + 1
            self._serial = f"UNKNOWN_{vid:04X}{pid:04X}_{count:04d}"
        return get_serial(self)

    RazerDevice.get_serial = own_serial
    running = []

    class Daemon(daemon.RazerDaemon):
        def _check_plugdev_group(self):
            return True  # the udev rule for hidraw decides who may use the devices

        # A wireless mouse has the same serial number on its cable and through its receiver, and the daemon tells
        # devices apart by it. Its receiver has none while the mouse is off or on its cable, and the daemon would only
        # look once. So the number goes to whichever of the two answers, and the other one gets a made-up one.

        _changing = threading.RLock()  # devices come and go in the threads of udev, and here

        def look_again(self) -> bool:
            """Has a mouse arrived at, or left, a receiver? Called every few seconds."""
            if self._changing.acquire(blocking=False):
                try:
                    for d in [d for d in self._razer_devices if d.serial.startswith("UNKNOWN")
                              and "get_battery" in d.dbus.METHODS]:
                        serial = _serial(d.dbus._device_path)
                        if not serial:
                            continue
                        holder = self._holder(serial)
                        if holder and _serial(holder.dbus._device_path) == serial:
                            continue
                        self.write_persistence(self._persistence_file)
                        if holder:
                            self._drop(holder)
                        self._drop(d)
                        self._again(d, serial)
                        if holder:
                            self._again(holder)
                except Exception:
                    self.logger.exception("Looking for a mouse at its receiver")
                finally:
                    self._changing.release()
            return True

        def _holder(self, serial):
            return next((d for d in self._razer_devices if d.serial == serial), None)

        def _drop(self, d):
            d.dbus._close()  # not close(): that one asks a device that may be gone for its DPI, and notes the answer
            d.dbus._is_closed = True
            d.dbus.remove_from_connection()
            del self._razer_devices[d.device_id]
            if d.serial.startswith("UNKNOWN"):
                self._unknown_serial_counter.pop(tuple(d.dbus.get_vid_pid()), None)
            self.device_removed()

        def _again(self, d, serial=""):
            self._keep_dpi(d.dbus._device_path, serial)
            super()._add_device(types.SimpleNamespace(sys_name=d.device_id, sys_path=d.dbus._device_path))
            if d.device_id in self._razer_devices:
                self._razer_devices[d.device_id].dbus.additional_interfaces = d.dbus.additional_interfaces

        def _keep_dpi(self, path, serial):
            """The daemon sets the DPI it has noted. The mouse's own button may have changed it since."""
            if self._persistence.has_section(serial):
                try:
                    with open_(os.path.join(path, "dpi")) as f:
                        x, y = map(int, f.read().strip().split(":"))
                except (OSError, ValueError):
                    return
                if x and y:
                    self._persistence[serial].update(dpi_x=str(x), dpi_y=str(y))

        def _add_device(self, device):
            with self._changing:
                try:
                    usb = os.path.dirname(os.path.dirname(device.sys_path))
                    for d in self._razer_devices:  # another interface of a device that is already there
                        if d.device_id != device.sys_name and os.path.dirname(os.path.dirname(d.dbus._device_path)) == usb:
                            if device.sys_path not in d.dbus.additional_interfaces:
                                d.dbus.additional_interfaces.append(device.sys_path)
                            return
                    serial = _serial(device.sys_path)
                    holder = self._holder(serial) if serial and device.sys_name not in self._razer_devices else None
                    if not holder:
                        return super()._add_device(device)
                    self.write_persistence(self._persistence_file)
                    self._drop(holder)
                    self._keep_dpi(device.sys_path, serial)
                    super()._add_device(device)
                    self._again(holder)
                except Exception:  # one device must not keep the daemon from noticing the others
                    self.logger.exception("Adding %s", device.sys_name)

        def _remove_device(self, device):
            with self._changing:
                super()._remove_device(device)

        def run(self):
            GLib.timeout_add_seconds(LOOK_AGAIN, self.look_again)
            super().run()

    PERSISTENCE.parent.mkdir(parents=True, exist_ok=True)
    PERSISTENCE.touch(exist_ok=True)
    config = CONFIG if CONFIG.exists() else VENDOR / "razer.conf"
    running.append(Daemon(console_log=True, config_file=str(config), persistence_file=str(PERSISTENCE)))
    return running[0]


def main() -> int:
    if native.library() is None:
        print("the driver library is missing", file=sys.stderr)
        return 1
    service().run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
