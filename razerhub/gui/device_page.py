"""Settings page of one device: its drawing on the left, its settings in tabs on the right.

Pages are generated from the device's `Feature`s. Most become one row with a fitting control; the
DPI stages and the equalizers are several features edited together in one control.
"""
from __future__ import annotations

import re

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QComboBox, QFormLayout, QHBoxLayout, QInputDialog, QLabel, QMenu, QMessageBox, QPushButton,
    QScrollArea, QStackedWidget, QToolButton, QVBoxLayout, QWidget,
)

from .. import REPOSITORY, profiles
from ..catalog import report_url
from ..devices.base import USER_ACTION, Device, Feature
from ..i18n import tr
from ..notify import notify_feature
from .art import DeviceArt, read_lights
from .widgets import BandEditor, Battery, ColorRow, DpiStages, EffectPicker, Segmented, Slider, Switch, label

KEYS = "keys"  # stands for the key remapping editor in TABS
LIGHTING = ["Lighting", "Chroma lighting", "Logo lighting", "Scroll wheel lighting"]
TABS: dict[str, list[tuple[str, list[str]]]] = {
    "mouse": [("Performance", ["DPI stages", "Performance", "Scroll wheel"]), ("Lighting", LIGHTING),
              ("Buttons", [KEYS]), ("Power", ["Power"])],
    "keyboard": [("Lighting", LIGHTING), ("Performance", ["Performance", "Keyboard"]), ("Keys", [KEYS]),
                 ("Power", ["Power"])],
    "mousemat": [("Lighting", LIGHTING)],
    "keypad": [("Lighting", LIGHTING), ("Performance", ["Performance", "Keyboard"]), ("Keys", [KEYS])],
    "accessory": [("Lighting", LIGHTING)],
    "microphone": [("Microphone", ["Microphone", "Microphone equalizer"])],
    "speaker": [("Sound", ["Audio"]), ("Lighting", LIGHTING)],
    "headset": [("Sound", ["Audio", "Equalizer (hardware)", "Surround"]),
                ("Microphone", ["Microphone", "Microphone equalizer"]), ("Lighting", LIGHTING), ("Power", ["Power"])],
    "webcam": [("Image", ["Razer image", "Image", "White balance"]), ("Exposure", ["Exposure", "Razer exposure"]),
               ("Focus", ["Focus", "Framing", "View presets"]), ("Microphone", ["Microphone"]),
               ("Advanced", ["Advanced"])],
}
TITLES = {"Equalizer (hardware)": "Equalizer", "Audio": "Volume", "Razer image": "Look", "Image": "Adjustments",
          "Razer exposure": "Fine tuning", "Performance": "Response", "Keyboard": "Typing",
          "Logo lighting": "Logo", "Scroll wheel lighting": "Scroll wheel"}
LIGHTING_ORDER = ["effect", "color", "color2", "speed", "direction", "ambient_region", "brightness"]
BANDS = re.compile(r"^(eq|mic_eq)_(\d+)$")


def battery_state(device: Device) -> tuple[int | None, bool]:
    def read(fid):
        try:
            return str(device.feature(fid).read())
        except Exception:
            return ""

    text = read("battery")
    digits = re.match(r"\d+", text)
    return (int(digits[0]) if digits else None), "charging" in text or read("charging") == "Charging"


def shown(value) -> str:
    """What a device says about itself, such as "Connected" or "80% (charging)"."""
    text = str(value)
    if text.endswith(" (charging)"):
        level = text.removesuffix(" (charging)")
        return tr("{level} (charging)", level=level)
    return tr(text)


class Row(QWidget):
    """One setting: its name, its control and, where it helps, a line of explanation."""

    NAME_WIDTH = 150
    shown_value = None

    def __init__(self, page: "DevicePage", feature: Feature):
        super().__init__()
        self.page, self.f = page, feature
        self.control = self._build()
        wide = isinstance(self.control, (EffectPicker, BandEditor, DpiStages))
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(5)
        name = label("" if feature.kind == "action" else tr(feature.label), wrap=True)
        help_text = label(tr(feature.help), "help", wrap=True) if feature.help else None
        if wide:
            if feature.kind == "choice":
                name.setBuddy(self.control)
            self.setAccessibleName(tr(feature.label))
            outer.addWidget(self.control)
            if help_text:
                outer.addWidget(help_text)
            return
        line = QHBoxLayout()
        line.setSpacing(16)
        name.setFixedWidth(self.NAME_WIDTH)
        name.setBuddy(self.control)
        self.control.setAccessibleName(tr(feature.label))
        line.addWidget(name)
        line.addWidget(self.control, 1 if isinstance(self.control, (Slider, ColorRow, QLabel)) else 0)
        if not isinstance(self.control, (Slider, ColorRow, QLabel)):
            line.addStretch(1)
        outer.addLayout(line)
        if help_text:
            indent = QHBoxLayout()
            indent.setContentsMargins(self.NAME_WIDTH + 16, 0, 0, 0)
            indent.addWidget(help_text)
            outer.addLayout(indent)

    def _build(self) -> QWidget:
        f = self.f
        if f.kind == "range":
            w = Slider(f.minimum, f.maximum, f.step, tr(f.unit))
            w.committed.connect(self.commit)
        elif f.kind == "toggle":
            w = Switch()
            w.clicked.connect(lambda on: self.commit(bool(on)))
        elif f.kind == "choice" and f.id == "effect":
            w = EffectPicker(f.options)
            w.chosen.connect(self.commit)
        elif f.kind == "choice" and len(f.options) <= 5 and sum(len(tr(o)) + 3 for o in f.options.values()) <= 48:
            w = Segmented({value: tr(text) for value, text in f.options.items()})
            w.chosen.connect(self.commit)
        elif f.kind == "choice":
            w = QComboBox()
            w.setMinimumWidth(200)
            for value, text in f.options.items():
                w.addItem(tr(text), value)
            w.activated.connect(lambda i: self.commit(w.itemData(i)))
        elif f.kind == "color":
            w = ColorRow(tr(f.label))
            w.chosen.connect(self.commit)
        elif f.kind == "action":
            w = QPushButton(tr(f.label))
            w.clicked.connect(lambda: self.commit(None))
        else:
            w = QLabel("—")
            w.setWordWrap(True)
            w.setTextInteractionFlags(Qt.TextSelectableByMouse)
        if not f.writable and f.kind not in ("info", "action"):
            w.setEnabled(False)
        return w

    def commit(self, value):
        self.page.commit(self.f, value)

    def read(self):
        """What the device says. Not only called by the window's thread: no widgets here."""
        return self.f.read()

    def refresh(self):
        if self.f.kind == "action":
            return
        try:
            v = self.read()
        except Exception as e:
            v = None
            self.setToolTip(str(e))
        self.show_value(v)

    def show_value(self, v):
        w, self.shown_value = self.control, v
        if v is None:
            if isinstance(w, QLabel):
                w.setText("—")
            elif isinstance(w, Segmented):
                w.set_value(None)
            return
        if isinstance(w, Slider):
            w.set_value(int(v))
        elif isinstance(w, Switch):
            w.setChecked(bool(v))
        elif isinstance(w, QComboBox):
            w.setCurrentIndex(w.findData(v))
        elif isinstance(w, QLabel):
            w.setText(shown(v))
        else:
            w.set_value(v)


class DpiRow(Row):
    """All DPI stages in one control."""

    def _build(self):
        w = DpiStages(self.page.device.feature("dpi_stage_1").maximum)
        w.committed.connect(self.commit)
        return w


class BandsRow(Row):
    """The ten bands of an equalizer; `f` is the first band and stands for all of them."""

    def __init__(self, page, bands: list[Feature]):
        self.bands = bands
        super().__init__(page, bands[0])

    def _build(self):
        names = [f.label.replace("Mic ", "").replace(" Hz", "").replace("Hz", "").replace(" k", "k") for f in self.bands]
        w = BandEditor(names, self.f.minimum, self.f.maximum)
        w.changed.connect(lambda i, v: self.page.commit(self.bands[i], v))
        return w

    def read(self):
        return [f.read() for f in self.bands]

    def show_value(self, v):
        self.shown_value = v
        if v is not None:
            self.control.set_values(v)


class PendingPage(QWidget):
    """A device that is plugged in but cannot be configured: what is missing and how to get it."""

    def __init__(self, device: Device):
        super().__init__()
        self.device = device
        columns = QHBoxLayout(self)
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(0)
        left = QWidget()
        left.setObjectName("stage")
        stage = QVBoxLayout(left)
        stage.setContentsMargins(28, 22, 28, 24)
        stage.addWidget(label(device.name, "title", wrap=True))
        stage.addWidget(DeviceArt(device.kind), 1)
        columns.addWidget(left, 9)
        panel = QVBoxLayout()
        panel.setContentsMargins(30, 34, 40, 30)
        panel.setSpacing(12)
        panel.addWidget(label(device.need.title, "section"))
        panel.addWidget(label(device.need.text, "subtitle", wrap=True))
        line = QHBoxLayout()
        if device.need.action == "report":
            if REPOSITORY:
                b = QPushButton(tr("Report it on GitHub"))
                b.setObjectName("primary")
                b.setToolTip(tr("Opens the form in your browser, already filled in. You decide whether to send it."))
                b.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(report_url(device, REPOSITORY))))
                line.addWidget(b)
            self.copy = QPushButton(tr("Copy the device's details"))
            self.copy.setToolTip(tr("Model, USB ID and technical description. No serial number."))
            self.copy.clicked.connect(self._copy)
            line.addWidget(self.copy)
        line.addStretch(1)
        panel.addSpacing(6)
        panel.addLayout(line)
        panel.addStretch(1)
        columns.addLayout(panel, 11)

    def _copy(self):
        QApplication.clipboard().setText(self.device.report())
        self.copy.setText(tr("Copied"))
        QTimer.singleShot(1500, self.copy, lambda: self.copy.setText(tr("Copy the device's details")))

    def _changed(self, feature=None):
        pass  # nothing to re-read


class DevicePage(QWidget):
    def __init__(self, device: Device):
        super().__init__()
        self.device = device
        self.rows: list[Row] = []
        self._changes = 0  # a reading that started before the last one is old
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        columns = QHBoxLayout()
        columns.setSpacing(0)
        self.stage = QWidget()
        self.stage.setObjectName("stage")
        stage = QVBoxLayout(self.stage)
        stage.setContentsMargins(28, 22, 28, 24)
        name = label(device.name, "title", wrap=True)
        stage.addWidget(name)
        status = QHBoxLayout()
        status.setSpacing(12)
        self.battery = Battery()
        status.addWidget(self.battery)
        if device.experimental:
            trial = label(tr("Experimental"), "warning")
            trial.setToolTip(tr("Written from public notes about this model; we have not tried it on a real one. "
                                "Please tell us how it goes."))
            status.addWidget(trial)
        status.addStretch(1)
        stage.addLayout(status)
        self.art = DeviceArt(device.kind, device=device)
        self.fill_stage(stage)
        columns.addWidget(self.stage, 9)

        panel = QVBoxLayout()
        panel.setContentsMargins(30, 18, 0, 0)
        panel.setSpacing(0)
        panel.addLayout(self._profile_bar())
        self.tab_bar = QHBoxLayout()
        self.tab_bar.setSpacing(0)
        self.tab_bar.setContentsMargins(0, 12, 0, 0)
        panel.addLayout(self.tab_bar)
        self.tab_group = QButtonGroup(self)
        self.tabs = QStackedWidget()
        self.tabs.setMinimumWidth(560)
        panel.addWidget(self.tabs, 1)
        self._build_tabs()
        self.tab_bar.addStretch(1)
        columns.addLayout(panel, 11)
        root.addLayout(columns)

        self._changed()
        self._reload_profiles()

    # --- layout

    def fill_stage(self, stage: QVBoxLayout) -> None:
        stage.addWidget(self.art, 1)

    def keys_editor(self) -> QWidget | None:
        return None

    def _profile_bar(self) -> QHBoxLayout:
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 30, 0)
        bar.setSpacing(8)
        bar.addWidget(label(tr("Profile"), "subtitle"))
        self.profile_box = QComboBox()
        self.profile_box.setMinimumWidth(170)
        self.profile_box.activated.connect(self._load_profile)
        self.save_button = QPushButton(tr("Save"))
        self.save_button.setToolTip(tr("Store the current settings in this profile"))
        self.save_button.clicked.connect(self._save)
        more = QToolButton()
        more.setText("⋯")
        more.setAccessibleName(tr("More profile actions"))
        more.setPopupMode(QToolButton.InstantPopup)
        more.setStyleSheet("QToolButton { border: none; padding: 5px 8px; } QToolButton::menu-indicator { image: none; }")
        menu = QMenu(more)
        menu.addAction(tr("Save as new profile…"), self._save_as)
        self.delete_action = menu.addAction(tr("Delete this profile"), self._delete)
        more.setMenu(menu)
        bar.addWidget(self.profile_box)
        bar.addWidget(self.save_button)
        bar.addWidget(more)
        bar.addStretch(1)
        return bar

    def _add_tab(self, title: str, content: QWidget) -> None:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(content)
        index = self.tabs.addWidget(scroll)
        b = QToolButton()
        b.setObjectName("tab")
        b.setText(tr(title))
        b.setCheckable(True)
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(lambda: self.tabs.setCurrentIndex(index))
        self.tab_group.addButton(b)
        self.tab_bar.addWidget(b)
        if index == 0:
            b.setChecked(True)

    def _build_tabs(self) -> None:
        groups: dict[str, list[Feature]] = {}
        for f in self.device.features():
            if not f.hidden:
                groups.setdefault(f.group, []).append(f)
        status = groups.pop("Status", [])
        plan = [(title, list(names)) for title, names in TABS.get(self.device.kind, [])]
        known = {n for _, names in plan for n in names}
        if rest := [g for g in groups if g not in known]:
            plan.append((tr("More"), rest))
        for title, names in plan:
            content = QWidget()
            lay = QVBoxLayout(content)
            lay.setContentsMargins(0, 22, 30, 30)
            lay.setSpacing(14)
            filled = False
            for name in names:
                if name == KEYS:
                    editor = self.keys_editor()
                    if editor:
                        lay.addWidget(editor)
                        filled = True
                elif name in groups:
                    if filled:
                        lay.addSpacing(16)
                    if filled or name not in (title, tr("Chroma lighting")):
                        lay.addWidget(label(tr(TITLES.get(name, name)), "section"))
                    for row in self._rows(groups[name]):
                        self.rows.append(row)
                        lay.addWidget(row)
                    filled = True
            if filled:
                lay.addStretch(1)
                self._add_tab(title, content)
            else:
                content.deleteLater()
        self._add_tab(tr("About"), self._about(status))

    def _rows(self, features: list[Feature]) -> list[Row]:
        if any(f.id == "effect" for f in features):
            features = sorted(features, key=lambda f: LIGHTING_ORDER.index(f.id) if f.id in LIGHTING_ORDER else 99)
        for f in list(features):  # a switch goes above the settings it governs
            master = next((g for g in features if f.depends_on and g.id == f.depends_on[0]), None)
            if master and features.index(master) > features.index(f):
                features.remove(master)
                features.insert(features.index(f), master)
        rows, bands = [], [f for f in features if BANDS.match(f.id)]
        for f in features:
            if f.group == "DPI stages":
                if f.id == "dpi_stage_count":
                    rows.append(DpiRow(self, self.device.feature("dpi_stages")))
            elif f.id == "dpi" and any(x.id == "dpi_stages" for x in self.device.features()):
                continue  # the stage in use says the same
            elif bands and f in bands:
                if f is bands[0]:
                    rows.append(BandsRow(self, bands))
            else:
                rows.append(Row(self, f))
        return rows

    def _about(self, status: list[Feature]) -> QWidget:
        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(0, 22, 30, 30)
        lay.setSpacing(12)
        for f in status:
            row = Row(self, f)
            self.rows.append(row)
            lay.addWidget(row)
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(12)
        for k, v in self.device.info().items():
            name = label(tr("Driver" if k == "Backend" else k), wrap=True)
            name.setFixedWidth(Row.NAME_WIDTH)
            value = label(str(v), "subtitle", wrap=True)
            value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            form.addRow(name, value)
        lay.addLayout(form)
        lay.addStretch(1)
        return content

    # --- device <-> controls

    def commit(self, feature: Feature, value) -> None:
        token = USER_ACTION.set(True)
        try:
            feature.set(value)
        except Exception as e:
            name, reason = tr(feature.label), tr(str(e))
            QMessageBox.warning(self, "RazerHub", tr("Could not apply '{name}':\n{reason}", name=name, reason=reason))
        else:
            notify_feature(self.device, feature)
        finally:
            USER_ACTION.reset(token)
        self._changed(feature)

    def showEvent(self, e):
        super().showEvent(e)
        if getattr(self, "_shown_once", False):
            self._changed()  # values may have changed elsewhere (device buttons, tray, CLI)
        self._shown_once = True

    def dpi_changed(self, dpi: int) -> None:
        for r in self.rows:
            if isinstance(r, DpiRow):
                r.control.show_dpi(dpi)

    def live_job(self):
        """What to read again while the page is in view. It runs in another thread and returns how to show it."""
        rows, changes = [r for r in self.rows if r.isVisible() and r.f.kind != "action"], self._changes

        def read():
            values = []
            for r in rows:
                try:
                    values.append((r, r.read()))
                except Exception:
                    pass  # it did not answer now: keep what is shown
            battery = battery_state(self.device)
            return lambda: self._show_live(values, battery) if changes == self._changes else None
        return read

    def _show_live(self, values: list, battery: tuple) -> None:
        self.battery.set_state(*battery)
        deciding = {r.f.depends_on[0] for r in self.rows if r.f.depends_on}
        for r, v in values:
            if v == r.shown_value:
                continue
            r.show_value(v)
            if r.f.id in deciding or "lighting" in r.f.group.lower():
                self._changed(r.f)

    def _changed(self, feature: Feature | None = None):
        self._changes += 1
        # Dependent controls (e.g. manual exposure after turning auto off, a second color only for
        # 2-color effects) are shown only when they apply, like Synapse.
        # After a single change only its group and the controls depending on it are re-read: a full
        # refresh of a wireless headset page costs ~1 s of device round trips.
        values: dict[str, object] = {}
        for r in self.rows:
            if feature is not None and not feature.refresh_all and r.f.group != feature.group and \
                    not (r.f.depends_on and r.f.depends_on[0] == feature.id):
                continue
            r.refresh()
            if not r.f.depends_on:
                continue
            fid, want = r.f.depends_on
            try:
                if fid not in values:
                    values[fid] = self.device.feature(fid).read()
                v = values[fid]
                visible = v in want if isinstance(want, (set, frozenset, list, tuple)) else v == want
            except Exception:
                visible = True
            r.setVisible(visible)
        if feature is None or "lighting" in feature.group.lower():
            self._refresh_lights()
        if feature is None:
            self.battery.set_state(*battery_state(self.device))

    def _refresh_lights(self) -> None:
        lights = read_lights(self.device)
        self.art.set_lights(lights)
        main = lights.get("main")
        for r in self.rows:
            if isinstance(r.control, EffectPicker) and main:
                try:
                    second = tuple(self.device.feature("color2").read())
                except Exception:
                    second = (0, 0, 255)
                try:
                    r.control.set_colors(tuple(self.device.feature("color").read()), second)
                except Exception:
                    pass

    # --- profiles

    def _reload_profiles(self):
        self.profile_box.clear()
        names = profiles.list_profiles(self.device)
        self.profile_box.addItem(tr("No profile"), None)
        for p in names:
            self.profile_box.addItem(p, p)
        act = profiles.active(self.device)
        self.profile_box.setCurrentIndex(max(0, self.profile_box.findData(act) if act else 0))
        self.delete_action.setEnabled(bool(self.profile_box.currentData()))

    def _store(self, name: str):
        profiles.save(self.device, name)
        self._reload_profiles()
        self.save_button.setText(tr("Saved"))
        QTimer.singleShot(1500, self.save_button, lambda: self.save_button.setText(tr("Save")))

    def _save(self):
        name = self.profile_box.currentData()
        self._store(name) if name else self._save_as()

    def _save_as(self):
        names = profiles.list_profiles(self.device)
        name, ok = QInputDialog.getText(self, tr("Save as new profile"), tr("Profile name:"),
                                        text=tr("Default") if not names else tr("Profile {n}",
                                                                                n=len(names) + 1))
        name = name.strip().replace("/", "-")
        if not ok or not name:
            return
        if name in names and QMessageBox.question(self, "RazerHub", tr("Replace the profile '{name}'?",
                                                                       name=name)) != QMessageBox.Yes:
            return
        self._store(name)

    def _delete(self):
        name = self.profile_box.currentData()
        if name and QMessageBox.question(self, "RazerHub", tr("Delete the profile '{name}'?",
                                                              name=name)) == QMessageBox.Yes:
            profiles.delete(self.device, name)
            self._reload_profiles()

    def _load_profile(self, i):
        name = self.profile_box.itemData(i)
        self.delete_action.setEnabled(bool(name))
        if not name:
            return
        errors = profiles.load(self.device, name)
        self._changed()
        if errors:
            QMessageBox.warning(self, "RazerHub", tr("Some settings were not applied:\n") + "\n".join(errors))
