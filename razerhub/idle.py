"""Lighting off when idle / when the screen locks (Synapse's "Switch off lighting").

KDE on Wayland does not implement org.freedesktop.ScreenSaver.GetSessionIdleTime,
so idle time is measured from input events: every keyboard/mouse evdev node is
read (never grabbed) and the last event time is kept. Screen lock comes from the
org.freedesktop.ScreenSaver ActiveChanged signal. The same input stream is used
to fire OpenRazer's reactive trigger on mousepads (the Goliathus lights up on
clicks, as with Synapse).
"""
from __future__ import annotations

import select
import threading
import time

try:
    import evdev
    from evdev import ecodes
except ImportError:  # optional
    evdev = None


class InputActivity:
    """Tracks the time of the last key/button/motion event on any input device."""

    def __init__(self):
        self.last = time.monotonic()
        self.on_click = None  # callable fired on mouse button presses
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self):
        if evdev is None or (self._thread and self._thread.is_alive()):
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    @property
    def idle_seconds(self) -> float:
        return time.monotonic() - self.last

    def _open_all(self) -> dict:
        devs = {}
        for path in evdev.list_devices():
            try:
                d = evdev.InputDevice(path)
                caps = d.capabilities()
                if ecodes.EV_KEY in caps or ecodes.EV_REL in caps:
                    devs[d.fd] = d
                else:
                    d.close()
            except OSError:
                continue
        return devs

    def _run(self):
        devs = self._open_all()
        rescan = time.monotonic() + 15
        while not self._stop.is_set():
            if time.monotonic() > rescan:  # pick up hot-plugged and RazerHub's own uinput devices
                for d in devs.values():
                    d.close()
                devs = self._open_all()
                rescan = time.monotonic() + 15
            if not devs:
                time.sleep(2)
                continue
            try:
                ready, _, _ = select.select(list(devs), [], [], 1.0)
            except (OSError, ValueError):
                devs = {}
                continue
            for fd in ready:
                d = devs.get(fd)
                try:
                    for ev in d.read():
                        if ev.type in (ecodes.EV_KEY, ecodes.EV_REL, ecodes.EV_ABS):
                            self.last = time.monotonic()
                        if (ev.type == ecodes.EV_KEY and ev.value == 1 and ecodes.BTN_MOUSE <= ev.code <= ecodes.BTN_TASK
                                and self.on_click):
                            self.on_click()
                except (OSError, AttributeError):
                    devs.pop(fd, None)
        for d in devs.values():
            d.close()


class LightsOff:
    """Turns every device's brightness to 0 and restores it, keeping the previous values."""

    def __init__(self, devices_fn):
        self.devices_fn = devices_fn
        self.saved: dict[str, dict[str, int]] = {}

    @property
    def active(self) -> bool:
        return bool(self.saved)

    def off(self):
        from .lighting import ENGINE

        if self.saved:
            return
        ENGINE.paused = True
        for d in self.devices_fn():
            vals = {}
            for f in d.features():
                # lighting brightness only (not e.g. the webcam's image brightness)
                if (f.writable and f.kind == "range" and f.id.endswith("brightness")
                        and "lighting" in f.group.lower()):
                    try:
                        vals[f.id] = f.read()
                        f.set(0)
                    except Exception:
                        pass
            if vals:
                self.saved[d.key] = vals
        self.saved.setdefault("_", {})

    def on(self):
        from .lighting import ENGINE

        if not self.saved:
            return
        for d in self.devices_fn():
            for fid, v in self.saved.get(d.key, {}).items():
                try:
                    d.feature(fid).set(v)
                except Exception:
                    pass
        self.saved.clear()
        ENGINE.paused = False
