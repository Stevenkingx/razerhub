"""System-tray icon (StatusNotifierItem on KDE/GNOME-with-extension), like Polychromatic's.

Keeps RazerHub running in the background: re-applies the active profile when a
Razer device is plugged in (Synapse does the same on connect), offers quick
profile switching and shows battery levels in the tooltip.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import SLOT, QObject, QTimer, Slot
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from .. import profiles
from ..i18n import tr

ASSETS = Path(__file__).resolve().parent.parent / "assets"


def app_icon() -> QIcon:
    themed = QIcon.fromTheme("razerhub")
    if not themed.isNull():
        return themed
    icon = QIcon()
    for png in sorted((ASSETS / "icons").glob("razerhub-*.png")):
        icon.addFile(str(png))
    return icon


def razer_usb_ids() -> frozenset[str]:
    ids = set()
    for d in Path("/sys/bus/usb/devices").glob("*"):
        try:
            if (d / "idVendor").read_text().strip() == "1532":
                # devnum changes on every (re-)enumeration, e.g. when the Kiyo reboots itself
                ids.add(f"{d.name}:{(d / 'idProduct').read_text().strip()}:{(d / 'devnum').read_text().strip()}")
        except OSError:
            continue
    return frozenset(ids)


class _ScreenSaverWatcher(QObject):
    """org.freedesktop.ScreenSaver ActiveChanged (screen lock) -> callback(bool)."""

    def __init__(self, callback):
        super().__init__()
        self.callback = callback
        try:
            from PySide6.QtDBus import QDBusConnection

            bus = QDBusConnection.sessionBus()
            for path in ("/org/freedesktop/ScreenSaver", "/ScreenSaver"):
                bus.connect("", path, "org.freedesktop.ScreenSaver", "ActiveChanged", self, SLOT("changed(bool)"))
        except Exception:
            pass

    @Slot(bool)
    def changed(self, active):
        self.callback(bool(active))


class Tray(QSystemTrayIcon):
    def __init__(self, window):
        super().__init__(app_icon(), window)
        self.window = window
        self.menu = QMenu()
        self.setContextMenu(self.menu)
        self.activated.connect(self._activated)
        self.menu.aboutToShow.connect(self._build_menu)
        self._build_menu()
        self.setToolTip("RazerHub")

        window.on_devices_added = self._devices_added
        self.battery = QTimer(self)
        self.battery.timeout.connect(self._update_tooltip)
        self.battery.start(60_000)
        QTimer.singleShot(1500, self._update_tooltip)
        self.osd = None
        if profiles.setting("volume_osd", True):
            self.start_osd()

        # Lighting off when idle / screen locked, and mousepad reactive trigger on clicks.
        from ..idle import InputActivity, LightsOff

        self.activity = InputActivity()
        self.activity.on_click = self._mouse_click
        self.activity.start()
        self.lights = LightsOff(lambda: self.window.devices)
        self.locked = False
        self.idle_timer = QTimer(self)
        self.idle_timer.timeout.connect(self._check_idle)
        self.idle_timer.start(2000)
        self.saver = _ScreenSaverWatcher(self._screensaver)

        # Key remapping / macros configured by the user.
        from ..remap import ENGINE as REMAP

        REMAP.start()

        # Software audio effects (virtual 7.1, mic EQ) the user had enabled.
        QTimer.singleShot(3000, self._restore_audiofx)

        # Secure Boot assistant: carry on after the restart it asked for, and watch for new kernels.
        from .secureboot import UpdateWatcher, resume_if_pending

        QTimer.singleShot(2500, resume_if_pending)
        self.secureboot_updates = UpdateWatcher(self)

    def _restore_audiofx(self):
        from ..audiofx import FX

        for d in self.window.devices:
            if d.kind == "headset":
                FX.restore(d.name)
                break

    def _mouse_click(self):
        self._pending_click = True

    def _check_idle(self):
        if getattr(self, "_pending_click", False):
            self._pending_click = False
            for d in self.window.devices:
                if d.kind == "mousemat" and getattr(d, "effect", "") == "reactive":
                    try:
                        d.dev.trigger_reactive()
                    except Exception:
                        pass
        minutes = int(profiles.setting("lights_off_idle", 0) or 0)
        idle = minutes and self.activity.idle_seconds > minutes * 60
        if (idle or self.locked) and not self.lights.active:
            self.lights.off()
        elif not idle and not self.locked and self.lights.active:
            self.lights.on()

    def _screensaver(self, active: bool):
        self.locked = bool(active) and bool(profiles.setting("lights_off_lock", True))
        self._check_idle()

    def start_osd(self):
        if self.osd is None or self.osd.poll() is not None:
            self.osd = subprocess.Popen([sys.executable, "-m", "razerhub", "osd"])

    def stop_osd(self):
        if self.osd is not None and self.osd.poll() is None:
            self.osd.terminate()
        self.osd = None

    def toggle_osd(self, on: bool):
        profiles.set_setting("volume_osd", on)
        self.start_osd() if on else self.stop_osd()

    def _activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            if self.window.isVisible() and self.window.isActiveWindow():
                self.window.hide()
            else:
                self.show_window()

    def show_window(self):
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()

    def _build_menu(self):
        m = self.menu
        m.clear()
        m.addAction(QAction(app_icon(), tr("Open RazerHub"), m, triggered=self.show_window))
        m.addSeparator()
        for d in self.window.devices:
            names = profiles.list_profiles(d)
            sub = m.addMenu(d.name)
            if not names:
                sub.addAction(tr("No saved profiles")).setEnabled(False)
            act = profiles.active(d)
            for n in names:
                a = sub.addAction(n)
                a.setCheckable(True)
                a.setChecked(n == act)
                a.triggered.connect(lambda _=False, dev=d, name=n: self._apply(dev, name))
        m.addSeparator()
        m.addAction(tr("Re-apply active profiles"), self.apply_all)
        m.addAction(tr("Scan for devices"), lambda: self.window.rescan())
        osd = m.addAction(tr("On-screen display"))
        osd.setCheckable(True)
        osd.setChecked(bool(profiles.setting("volume_osd", True)))
        osd.toggled.connect(self.toggle_osd)
        lights = m.addMenu(tr("Switch off lighting"))
        cur = int(profiles.setting("lights_off_idle", 0) or 0)
        for minutes, label in ((0, tr("Never when idle")), (1, tr("After 1 minute idle")), (5, tr("After 5 minutes "
                                                                                                  "idle")),
                               (10, tr("After 10 minutes idle")), (15, tr("After 15 minutes idle"))):
            a = lights.addAction(label)
            a.setCheckable(True)
            a.setChecked(minutes == cur)
            a.triggered.connect(lambda _=False, v=minutes: profiles.set_setting("lights_off_idle", v))
        lights.addSeparator()
        lock = lights.addAction(tr("When the screen locks"))
        lock.setCheckable(True)
        lock.setChecked(bool(profiles.setting("lights_off_lock", True)))
        lock.toggled.connect(lambda v: profiles.set_setting("lights_off_lock", v))
        m.addAction(tr("Secure Boot && anti-cheat…"), self.window.open_secureboot)
        m.addSeparator()
        m.addAction(tr("Quit"), self.window.quit_app)

    def _apply(self, device, name):
        profiles.load(device, name)  # the OSD shows the confirmation
        self.window.refresh_pages()

    def apply_all(self):
        applied = []
        for d in self.window.devices:
            name = profiles.active(d)
            if name and name in profiles.list_profiles(d):
                profiles.load(d, name)
                applied.append(f"{d.name}: {name}")
        self.window.refresh_pages()

    def _devices_added(self, devices):
        for d in devices:
            name = profiles.active(d)
            if name and name in profiles.list_profiles(d):
                profiles.load(d, name)
        self.window.refresh_pages()

    def _update_tooltip(self):
        lines = ["RazerHub"]
        for d in self.window.devices:
            try:
                f = d.feature("battery")
            except KeyError:
                continue
            try:
                lines.append(f"{d.name}: {f.read()}")
            except Exception:
                pass
        self.setToolTip("\n".join(lines))
