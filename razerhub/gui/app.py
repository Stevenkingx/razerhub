"""RazerHub's window: a rail with the connected devices, the home screen and one page per device."""
from __future__ import annotations

import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, wait

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QButtonGroup, QComboBox, QGridLayout, QHBoxLayout, QLabel, QMainWindow,
    QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QSystemTrayIcon, QVBoxLayout, QWidget,
)

from .. import catalog, i18n, profiles
from ..devices.base import Device
from ..dpi import DpiWatcher
from ..i18n import tr
from ..notify import notify_device
from ..registry import discover_all
from . import qt_texts, theme
from .art import DeviceArt, icon, read_lights
from .device_page import DevicePage, PendingPage, battery_state
from .firmware import FirmwareWindow, Updates, installed_text
from .widgets import Battery, KeyFocus, RailButton, Segmented, Switch, label

KIND_ORDER = ["mouse", "keyboard", "keypad", "headset", "microphone", "speaker", "webcam", "mousemat", "accessory"]


class DeviceTile(KeyFocus, QAbstractButton):
    """A connected device on the home screen, wearing its current lights."""

    def __init__(self, device: Device):
        super().__init__()
        self.device = device
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(device.name)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(286)
        self.setMinimumWidth(250)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(4)
        self.art = DeviceArt(device.kind, 150, device)
        lay.addWidget(self.art, 1)
        self.name = label(device.name, "figure")
        lay.addWidget(self.name)
        line = QHBoxLayout()
        self.profile = label("", "subtitle")
        self.battery = Battery()
        self.profile.setMinimumHeight(self.battery.height())  # same height on tiles without a battery
        line.addWidget(self.profile, 1)
        line.addWidget(self.battery)
        lay.addLayout(line)
        for w in (self.name, self.profile, self.battery):
            w.setAttribute(Qt.WA_TransparentForMouseEvents)

    def refresh(self):
        if self.device.pending:
            self.profile.setText(self.device.need.title)
            self.profile.setStyleSheet(f"color: {theme.WARN};")
            return
        self.art.set_lights(read_lights(self.device))
        self.show_state(battery_state(self.device))

    def show_state(self, battery: tuple) -> None:
        active = profiles.active(self.device)
        self.profile.setText(tr("Profile {active}", active=active) if active in profiles.list_profiles(self.device) else
                             tr("No profile"))
        self.battery.set_state(*battery)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        hot = self.underMouse() or self.key_focus
        p.setPen(QPen(QColor(theme.ACCENT if self.key_focus else theme.MUTED if hot else theme.RAISED), 1.2))
        p.setBrush(QColor("#0c0d0c" if hot else theme.BLACK))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 6, 6)

    def enterEvent(self, e):
        super().enterEvent(e)
        self.update()

    def leaveEvent(self, e):
        super().leaveEvent(e)
        self.update()


class HomePage(QScrollArea):
    open_device = Signal(str)
    scan = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("home")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("home")
        lay = QVBoxLayout(body)
        lay.setContentsMargins(34, 26, 34, 34)
        lay.setSpacing(22)
        top = QHBoxLayout()
        self.heading = label("", "title")
        top.addWidget(self.heading, 1)
        scan = QPushButton(tr("Scan again"))
        scan.setIcon(icon("refresh", theme.TEXT, 18))
        scan.clicked.connect(self.scan)
        top.addWidget(scan)
        lay.addLayout(top)
        self.empty = label(tr("Plug in a Razer device or switch it on; it appears here by itself."), "subtitle", wrap=True)
        lay.addWidget(self.empty)
        self.grid = QGridLayout()
        self.grid.setSpacing(16)
        lay.addLayout(self.grid)
        lay.addStretch(1)
        self.setWidget(body)
        self.tiles: list[DeviceTile] = []
        self._columns = 0

    def set_devices(self, devices: list[Device]):
        for t in self.tiles:
            t.hide()
            t.deleteLater()
        self.tiles = [DeviceTile(d) for d in devices]
        for t in self.tiles:
            t.clicked.connect(lambda _=False, k=t.device.key: self.open_device.emit(k))
        self.heading.setText(tr("Your devices") if devices else tr("No Razer devices found"))
        self.empty.setVisible(not devices)
        self._columns = 0
        self._arrange()
        if self.isVisible():
            self.refresh()

    def _arrange(self):
        columns = max(1, min(3, (self.viewport().width() - 52) // 276))
        if columns == self._columns:
            return
        self._columns = columns
        for i, t in enumerate(self.tiles):
            self.grid.addWidget(t, i // columns, i % columns)
        for c in range(3):
            self.grid.setColumnStretch(c, 1 if c < columns else 0)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._arrange()

    def refresh(self):
        for t in self.tiles:
            t.refresh()

    def live_job(self):
        """See DevicePage.live_job."""
        tiles = [t for t in self.tiles if not t.device.pending]

        def read():
            batteries = [(t, battery_state(t.device)) for t in tiles]
            return lambda: [t.show_state(b) for t, b in batteries]
        return read

    def showEvent(self, e):
        super().showEvent(e)
        self.refresh()


class SettingsPage(QScrollArea):
    """What applies to every device. The tray menu offers the same switches."""

    IDLE_CHOICES = {0: tr("Never"), 1: tr("1 min"), 5: tr("5 min"), 10: tr("10 min"), 15: tr("15 min")}

    def __init__(self, window: "MainWindow"):
        super().__init__()
        self.window_ = window
        self.setWidgetResizable(True)
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(34, 26, 34, 34)
        lay.setSpacing(16)
        lay.addWidget(label(tr("Settings"), "title"))
        lay.addSpacing(4)
        lay.addWidget(label(tr("Language"), "section"))
        line = QHBoxLayout()
        line.addWidget(label(tr("RazerHub starts again to change it."), "help", wrap=True), 1)
        self.language = QComboBox()
        system = i18n.NAMES[i18n.system_language()]
        self.language.addItem(tr("Same as the system ({language})", language=system), "")
        for code, name in i18n.available().items():
            self.language.addItem(name, code)
        self.language.setAccessibleName(tr("Language"))
        self.language.activated.connect(self._set_language)
        line.addWidget(self.language, 0, Qt.AlignTop)
        lay.addLayout(line)
        lay.addSpacing(12)
        lay.addWidget(label(tr("On-screen display"), "section"))
        self.osd = self._switch(lay, tr("Show changes on screen"),
                                tr("A popup for volume, microphone mute, profiles and lighting. While it is on, the "
                                   "desktop's own volume popup stays hidden."), self._set_osd)
        self.dpi = self._switch(lay, tr("Show the DPI when I press the mouse's DPI button"), "",
                                lambda on: profiles.set_setting("dpi_osd", on))
        self.connected = self._switch(lay, tr("Show a device when I connect it"), "",
                                      lambda on: profiles.set_setting("device_osd", on))
        lay.addSpacing(12)
        lay.addWidget(label(tr("Lighting"), "section"))
        self.live = self._switch(lay, tr("Show the exact colors of my devices"),
                                 tr("While this window is open, RazerHub draws animated effects itself, so the "
                                    "pictures and the devices match. Close it and each device animates on its own "
                                    "again."),
                                 self._set_live)
        idle = QHBoxLayout()
        idle.addWidget(label(tr("Switch off when I'm away")), 1)
        self.idle = Segmented(self.IDLE_CHOICES)
        self.idle.chosen.connect(lambda v: profiles.set_setting("lights_off_idle", v))
        idle.addWidget(self.idle)
        lay.addLayout(idle)
        self.lock = self._switch(lay, tr("Switch off when the screen locks"), "",
                                 lambda on: profiles.set_setting("lights_off_lock", on))
        lay.addSpacing(12)
        lay.addWidget(label(tr("Firmware updates"), "section"))
        self.firmware = self._switch(lay, tr("Look for new firmware once a week"),
                                     tr("Downloads a list of versions from RazerHub's page on GitHub; nothing about "
                                        "you or your devices is sent. RazerHub asks before it updates anything."),
                                     lambda on: profiles.set_setting("firmware_check", on))
        line = QHBoxLayout()
        self.firmware_text = label("", "help", wrap=True)
        line.addWidget(self.firmware_text, 1)
        self.firmware_look = QPushButton(tr("Look now"))
        self.firmware_look.clicked.connect(self._look_for_firmware)
        line.addWidget(self.firmware_look, 0, Qt.AlignTop)
        lay.addLayout(line)
        self.firmware_offers = QVBoxLayout()
        lay.addLayout(self.firmware_offers)
        window.updates.checked.connect(self._firmware_checked)
        lay.addSpacing(12)
        lay.addWidget(label(tr("Secure Boot and anti-cheat"), "section"))
        secure = QHBoxLayout()
        secure.addWidget(label(tr("Signed OpenRazer and NVIDIA drivers, for Secure Boot and games with Easy "
                                  "Anti-Cheat."),
                               "help", wrap=True), 1)
        open_secure = QPushButton(tr("Open the assistant"))
        open_secure.clicked.connect(window.open_secureboot)
        secure.addWidget(open_secure)
        lay.addLayout(secure)
        lay.addStretch(1)
        body.setMaximumWidth(760)
        self.setWidget(body)

    def _switch(self, lay: QVBoxLayout, text: str, help_text: str, slot) -> Switch:
        line = QHBoxLayout()
        words = QVBoxLayout()
        words.setSpacing(3)
        words.addWidget(label(text))
        if help_text:
            words.addWidget(label(help_text, "help", wrap=True))
        s = Switch()
        s.setAccessibleName(text)
        s.clicked.connect(lambda on: slot(bool(on)))
        line.addLayout(words, 1)
        line.addWidget(s, 0, Qt.AlignTop)
        lay.addLayout(line)
        return s

    def _look_for_firmware(self):
        if self.window_.updates.check(asked=True):
            self.firmware_look.setEnabled(False)
            self.firmware_text.setText(tr("Looking..."))

    def _firmware_checked(self, offers: list, online: bool):
        from .secureboot import clear

        self.firmware_look.setEnabled(True)
        clear(self.firmware_offers)
        self.firmware_text.setText(
            tr("The list could not be downloaded, so this may be out of date.") if not online
            else "" if offers else tr("No newer firmware is known for the devices that are connected."))
        for o in [*offers, *self.window_.updates.current]:
            line, now = QHBoxLayout(), installed_text(o.installed)
            behind = o in offers
            line.addWidget(label(tr("{name}: {now} installed, {version} available", name=o.entry.name, now=now,
                                    version=o.entry.version) if behind
                                 else tr("{name}: {now}, up to date", name=o.entry.name, now=now)), 1)
            b = QPushButton(tr("Install again...") if not behind else tr("Update...") if o.entry.installable
                            else tr("Details"))
            b.clicked.connect(lambda _=False, i=o.entry.id: self.window_.updates.open(i))
            line.addWidget(b)
            self.firmware_offers.addLayout(line)

    def _set_language(self, _index: int):
        from .secureboot import busy as assistant_busy

        before = i18n.language()
        if self.window_.updates.busy or assistant_busy():  # not in the middle of something that must not stop
            self._show_language()
            return self.window_.updates.show_busy() if self.window_.updates.busy else self.window_.open_secureboot()
        profiles.set_setting("language", self.language.currentData())
        i18n.language.cache_clear()
        if i18n.language() != before:
            self.window_.restart()

    def _show_language(self):
        self.language.setCurrentIndex(max(0, self.language.findData(profiles.setting("language", "") or "")))

    def _set_live(self, on: bool):
        profiles.set_setting("live_colors", on)
        self.window_.sync_live()

    def _set_osd(self, on: bool):
        tray = getattr(self.window_, "tray", None)
        tray.toggle_osd(on) if tray else profiles.set_setting("volume_osd", on)
        self.dpi.setEnabled(on)
        self.connected.setEnabled(on)

    def showEvent(self, e):
        super().showEvent(e)
        self._show_language()
        self.live.setChecked(bool(profiles.setting("live_colors", True)))
        self.osd.setChecked(bool(profiles.setting("volume_osd", True)))
        self.dpi.setChecked(bool(profiles.setting("dpi_osd", True)))
        self.dpi.setEnabled(self.osd.isChecked())
        self.connected.setChecked(bool(profiles.setting("device_osd", True)))
        self.connected.setEnabled(self.osd.isChecked())
        self.idle.set_value(int(profiles.setting("lights_off_idle", 0) or 0))
        self.lock.setChecked(bool(profiles.setting("lights_off_lock", True)))
        self.firmware.setChecked(bool(profiles.setting("firmware_check", True)))


class MainWindow(QMainWindow):
    REAPPLY_AFTER = 600  # seconds a device must be absent before its profile is re-applied on return
    ANNOUNCE_AFTER = 8  # the same for its popup: a radio hiccup is not a new connection
    SETTLE = 4.5  # seconds a device just plugged in may take to get its driver
    HOME, SETTINGS = "home", "settings"

    view_read = Signal(int, object)  # which view it was for, how to show it; emitted from the reader's thread
    dpi_announced = Signal(int, int)  # product id, DPI; emitted from the watcher's thread

    def __init__(self):
        super().__init__()
        self.setWindowTitle("RazerHub")
        self.setMinimumSize(1040, 600)
        self.resize(1220, 780)
        self.devices: list[Device] = []
        self._watching = False
        self.starts_again = False
        self._live: dict[str, Device] = {}  # devices whose effects are drawn here now
        self._live_worker = ThreadPoolExecutor(max_workers=1)  # handing the LEDs back takes a moment
        self._reader, self._reading, self._view = ThreadPoolExecutor(max_workers=1), None, 0
        self.view_read.connect(self._show_view)
        self.pages: dict[str, DevicePage] = {}  # built when first opened
        self.current = self.HOME
        root = QWidget()
        lay = QHBoxLayout(root)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self._build_rail())
        self.stack = QStackedWidget()
        self.home = HomePage()
        self.home.open_device.connect(self.open)
        self.home.scan.connect(lambda: self.rescan())
        self.updates = Updates(self)
        self.settings = SettingsPage(self)
        self.stack.addWidget(self.home)
        self.stack.addWidget(self.settings)
        lay.addWidget(self.stack, 1)
        self.setCentralWidget(root)
        self.on_devices_added = None  # set by the tray: re-apply profiles to new devices
        self._gone_at: dict[str, float] = {}
        self._dpi_now: dict[str, int] = {}  # the last DPI each mouse announced
        self._settled_at = 0.0
        self.rescan()
        from .tray import razer_usb_ids

        self._usb = razer_usb_ids()
        self._wireless_state = tuple(self._present(d) for d in self._wireless())
        self.watcher = QTimer(self)
        self.watcher.timeout.connect(self._watch)
        self.watcher.start(1000)
        self._watching, self._ticks = True, 0
        self.dpi_announced.connect(self._dpi_announced)
        self.dpi_watcher = DpiWatcher(lambda pid, x, y: self.dpi_announced.emit(pid, x))
        self.dpi_watcher.start()

    def _build_rail(self) -> QWidget:
        from .tray import app_icon

        rail = QWidget()
        rail.setObjectName("rail")
        rail.setFixedWidth(68)
        lay = QVBoxLayout(rail)
        lay.setContentsMargins(0, 14, 0, 12)
        lay.setSpacing(2)
        mark = QLabel()
        mark.setAlignment(Qt.AlignCenter)
        mark.setPixmap(app_icon().pixmap(QSize(38, 38), self.devicePixelRatioF()))
        lay.addWidget(mark)
        lay.addSpacing(12)
        self.rail_group = QButtonGroup(self)
        self.rail_buttons: dict[str, RailButton] = {}
        self._rail_button(lay, self.HOME, "home", tr("Your devices"))
        self.rail_devices = QVBoxLayout()
        self.rail_devices.setSpacing(2)
        lay.addLayout(self.rail_devices)
        lay.addStretch(1)
        secure = RailButton("shield", tr("Secure Boot and anti-cheat"))
        secure.setCheckable(False)
        secure.clicked.connect(self.open_secureboot)
        lay.addWidget(secure)
        self._rail_button(lay, self.SETTINGS, "settings", tr("Settings"))
        return rail

    def _rail_button(self, lay, key: str, icon_name: str, text: str) -> None:
        b = RailButton(icon_name, text)
        b.clicked.connect(lambda: self.open(key))
        self.rail_group.addButton(b)
        self.rail_buttons[key] = b
        lay.addWidget(b)

    def open(self, key: str) -> None:
        """Show the home screen, the settings or a device's page."""
        if key == self.HOME:
            page = self.home
        elif key == self.SETTINGS:
            page = self.settings
        else:
            page = self.pages.get(key)
            if page is None:
                from .pages import page_for

                device = next((d for d in self.devices if d.key == key), None)
                if device is None:
                    return self.open(self.HOME)
                page = PendingPage(device) if device.pending else page_for(device)
                self.pages[key] = page
                self.stack.addWidget(page)
        self.current = key
        self.stack.setCurrentWidget(page)
        self.rail_buttons[key].setChecked(True)

    def rescan(self, force: bool = True):
        """Rebuild the device list. Absent devices (unplugged, or wireless and switched off) are hidden."""
        found = discover_all()
        present = [d for d in found if self._present(d)]
        if time.monotonic() >= self._settled_at:  # before that, a driver may still be on its way
            present += catalog.pending({d.product_id for d in found})
        present.sort(key=lambda d: (KIND_ORDER.index(d.kind) if d.kind in KIND_ORDER else 99, d.name))
        if not force and [d.key for d in present] == [d.key for d in self.devices]:
            for d in found:
                d.close()
            return
        old_keys = {d.key for d in self.devices}
        from .pages import CAMERAS

        CAMERAS.stop()
        self._forget_view()
        self.stack.setCurrentWidget(self.home)
        for page in self.pages.values():
            self.stack.removeWidget(page)
            page.deleteLater()
        self.pages.clear()
        for d in self.devices:
            d.close()
        for d in found:
            if d not in present:
                d.close()
        self.devices = present
        self.sync_live()
        self.home.set_devices(present)
        for key in [k for k in self.rail_buttons if k not in (self.HOME, self.SETTINGS)]:
            b = self.rail_buttons.pop(key)
            self.rail_group.removeButton(b)
            b.hide()
            b.deleteLater()
        for d in present:
            self._rail_button(self.rail_devices, d.key, d.kind, d.name)
        self.open(self.current if self.current in self.rail_buttons else self.HOME)
        # A wireless headset that drops its 2.4 GHz link for a moment keeps all its settings, so only
        # devices that were away for a while (or are new) get their profile re-applied.
        now = time.monotonic()
        for key in old_keys - {d.key for d in self.devices}:
            self._gone_at[key] = now
        if old_keys or self._watching:
            for d in self.devices:
                if d.key not in old_keys and now - self._gone_at.get(d.key, -1e9) > self.ANNOUNCE_AFTER:
                    self._announce(d)
        added = [d for d in self.devices if d.key not in old_keys and not d.pending
                 and now - self._gone_at.get(d.key, -1e9) > self.REAPPLY_AFTER]
        if old_keys and added and self.on_devices_added:
            self.on_devices_added(added)

    @staticmethod
    def _announce(device: Device) -> None:
        """Synapse-style card on screen for a device that was just connected."""
        if not profiles.setting("device_osd", True) or FirmwareWindow.working:  # it comes and goes while updating
            return
        lights = {zone: (x.effect, x.color, x.color2, x.brightness) for zone, x in read_lights(device).items()}
        notify_device(device, *((None, False) if device.pending else battery_state(device)), lights)

    # --- exact colors: see lighting.py

    def sync_live(self) -> None:
        """Draw the animated effects from here while the window can be seen, and only then."""
        on = self.isVisible() and not self.isMinimized() and bool(profiles.setting("live_colors", True))
        want = {d.key: d for d in self.devices} if on else {}
        for key, d in self._live.items():
            if key not in want:
                self._live_worker.submit(self._switch_live, d, False)
        for key, d in want.items():
            if self._live.get(key) is not d:
                self._live_worker.submit(self._switch_live, d, True)
        self._live = want

    @staticmethod
    def _switch_live(device: Device, on: bool) -> None:
        try:
            device.set_live(on)
        except Exception:
            pass  # asleep or unplugged; its own effect goes on

    def _stop_live(self) -> None:
        self._live_worker.shutdown(cancel_futures=True)
        self._forget_view()
        self._reader.shutdown(cancel_futures=True, wait=False)
        for d in self._live.values():
            self._switch_live(d, False)
        self._live = {}

    def showEvent(self, e):
        super().showEvent(e)
        self.sync_live()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.sync_live()

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.WindowStateChange:
            self.sync_live()

    def _dpi_announced(self, product_id: int, dpi: int) -> None:
        for d in self.devices:
            if d.product_id == product_id:
                self._dpi_now[d.key] = dpi
                self._live_worker.submit(self._dpi_pressed, d, dpi)
                if d.key in self.pages:
                    self.pages[d.key].dpi_changed(dpi)

    def _dpi_pressed(self, device: Device, dpi: int) -> None:
        if self._dpi_now.get(device.key) != dpi:
            return  # pressed again meanwhile: writing the stages around this one would take the mouse back to it
        try:
            device.dpi_pressed(dpi)
        except Exception:
            pass  # unplugged meanwhile

    @staticmethod
    def _present(d) -> bool:
        try:
            return d.present()
        except Exception:
            return True

    def _watch(self):
        """Poll USB and wireless presence; rescan when anything changed."""
        from .tray import razer_usb_ids

        usb = razer_usb_ids()
        if usb != self._usb:
            self._usb = usb
            # Let the firmware enumerate and OpenRazer register the device, then look again later.
            self._settled_at = time.monotonic() + self.SETTLE
            for ms in (700, 2000, int(self.SETTLE * 1000) + 300):
                QTimer.singleShot(ms, lambda: self.rescan(force=False))
            QTimer.singleShot(int(self.SETTLE * 1000), self.updates.look_for_unfinished)
            return
        self._ticks += 1
        if self._ticks % 3:  # the rest talks to the devices: every third second is enough
            return
        if self._live:
            for d in self.devices:
                if d.adopt_changes():
                    if d.key in self.pages:
                        self.pages[d.key]._changed()
                    if self.home.isVisible():
                        self.home.refresh()
        wireless = tuple(self._present(d) for d in self._wireless())
        if wireless != self._wireless_state:
            self._wireless_state = wireless
            return self.rescan(force=False)
        self._read_view()

    def _read_view(self):
        """Keep what is on screen true: battery, volume, or anything changed with the device's own buttons."""
        page = self.stack.currentWidget()
        if self._reading and not self._reading.done() or not self.isVisible() or self.isMinimized() \
                or self.updates.busy or not hasattr(page, "live_job"):
            return
        self._reading = self._reader.submit(lambda job, view: self.view_read.emit(view, job()), page.live_job(),
                                            self._view)

    def _show_view(self, view: int, show) -> None:
        if view == self._view:
            show()

    def _forget_view(self) -> None:
        """Before devices are closed: wait for the reading under way and do not show it."""
        self._view += 1
        if self._reading:
            wait([self._reading], timeout=3)

    def _wireless(self):
        """Every device that can be absent while its USB receiver stays plugged in (including hidden ones)."""
        if not hasattr(self, "_wireless_cache") or self._wireless_cache_usb != self._usb:
            from ..devices import headset, openrazer_bridge

            for d in getattr(self, "_wireless_cache", []):
                d.close()
            self._wireless_cache = [d for mod in (headset, openrazer_bridge) for d in mod.discover()]
            self._wireless_cache_usb = self._usb
        return self._wireless_cache

    @staticmethod
    def open_secureboot():
        from .secureboot import show_assistant

        show_assistant()

    def refresh_pages(self):
        for page in self.pages.values():
            page._changed()
        if self.home.isVisible():
            self.home.refresh()

    def quit_app(self):
        if self.updates.busy:  # a device would be left without firmware
            return self.updates.show_busy()
        from ..lighting import ENGINE

        self.dpi_watcher.stop()
        self._stop_live()
        ENGINE.stop_all()
        from ..audiofx import FX
        from ..remap import ENGINE as REMAP

        FX.stop_all()
        REMAP.stop()
        from .secureboot import shutdown as stop_secureboot

        stop_secureboot()
        if getattr(self, "tray", None) is not None:
            self.tray.stop_osd()
            self.tray.activity.stop()
            self.tray.lights.on()
        self.tray = None
        for d in self.devices:
            d.close()
        QApplication.quit()

    def restart(self):
        """Start again, with the settings in view: the texts are made when the program starts."""
        self.starts_again = True
        self.quit_app()

    def closeEvent(self, e):
        if getattr(self, "tray", None) is not None and self.tray.isVisible():
            e.ignore()  # keep running in the system tray
            self.hide()
            return
        if self.updates.busy:
            e.ignore()
            return self.updates.show_busy()
        from ..lighting import ENGINE

        self._stop_live()
        ENGINE.stop_all()
        for d in self.devices:
            d.close()
        super().closeEvent(e)


SOCKET_NAME = "razerhub-instance"


def signal_running_instance(message: bytes = b"show") -> bool:
    """If RazerHub already runs (e.g. in the tray), ask it to show its window (or the assistant named)."""
    sock = QLocalSocket()
    sock.connectToServer(SOCKET_NAME)
    if not sock.waitForConnected(300):
        return False
    sock.write(message)
    sock.waitForBytesWritten(300)
    sock.disconnectFromServer()
    return True


def main(tray: bool = False):
    app = QApplication(sys.argv)
    if signal_running_instance():
        return
    from .tray import Tray, app_icon

    app.setApplicationName("RazerHub")
    app.setDesktopFileName("razerhub")
    app.setWindowIcon(app_icon())
    app.setQuitOnLastWindowClosed(False)
    theme.apply(app)
    qt_texts.install(app)
    w = MainWindow()
    w.tray = None
    if QSystemTrayIcon.isSystemTrayAvailable():
        w.tray = Tray(w)
        w.tray.show()
    if not tray or w.tray is None:
        w.show()
    if os.environ.pop("RAZERHUB_PAGE", "") == MainWindow.SETTINGS:
        w.open(MainWindow.SETTINGS)

    QLocalServer.removeServer(SOCKET_NAME)
    server = QLocalServer(app)

    def second_instance():
        conn = server.nextPendingConnection()

        def handle():
            message = bytes(conn.readAll()).strip().decode(errors="replace")
            if message == "secureboot":
                w.open_secureboot()
            elif message.startswith("firmware:"):
                w.updates.open(message.removeprefix("firmware:"))
            elif w.tray:
                w.tray.show_window()
            else:
                w.show()

        conn.readyRead.connect(handle)
        if conn.bytesAvailable():
            handle()

    server.newConnection.connect(second_instance)
    server.listen(SOCKET_NAME)
    if w.tray is None:
        app.setQuitOnLastWindowClosed(True)
    code = app.exec()
    if w.starts_again:
        os.environ["RAZERHUB_PAGE"] = MainWindow.SETTINGS
        os.execv(sys.executable, [sys.executable, "-m", "razerhub"])
    sys.exit(code)


if __name__ == "__main__":
    main()
