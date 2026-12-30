"""Key remapping card: per-key bindings, Hypershift layer and macros (Synapse's Customize tab)."""
from __future__ import annotations

import threading

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QFrame, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .. import remap
from ..i18n import tr
from ..remap import ENGINE
from .widgets import Switch

HYPERSHIFT_KEYS = ["KEY_RIGHTALT", "KEY_RIGHTCTRL", "KEY_CAPSLOCK", "KEY_COMPOSE", "KEY_RIGHTMETA",
                   "KEY_SCROLLLOCK", "KEY_PAUSE"]
ACTION_TYPES = {"key": tr("Key / combo"), "macro": tr("Macro"), "text": tr("Text"), "command": tr("Command"),
                "disable": tr("Disable")}
LAYER_LABELS = {"base": tr("Standard"), "hypershift": "Hypershift"}


class _KeyBlocker(QObject):
    """Swallows keyboard events app-wide while a key is being captured (so Esc/Enter don't close dialogs)."""

    def eventFilter(self, obj, e):
        return e.type() in (QEvent.KeyPress, QEvent.KeyRelease, QEvent.ShortcutOverride)


class Capture(QObject):
    """Runs a blocking remap.capture_*/record_* call in a thread and reports back on the GUI thread."""

    done = Signal(object)

    def __init__(self, parent: QObject, func, *args, **kwargs):
        super().__init__(parent)
        self.cancel = threading.Event()
        self._blocker = _KeyBlocker(self)
        QApplication.instance().installEventFilter(self._blocker)
        self.done.connect(self._finish)
        threading.Thread(target=self._run, args=(func, args, kwargs), daemon=True).start()

    def _run(self, func, args, kwargs):
        try:
            result = func(*args, cancel=self.cancel, **kwargs)
        except Exception as e:
            result = e
        self.done.emit(result)

    def _finish(self, _):
        QApplication.instance().removeEventFilter(self._blocker)


class CaptureButton(QPushButton):
    """'Press a key…' button that fills a line edit from the next key on the device."""

    def __init__(self, target: QLineEdit, device: str | None, combo: bool = False, label: str = tr("Press a key…")):
        super().__init__(label)
        self.target, self.device, self.combo, self.label = target, device, combo, label
        self.capture: Capture | None = None
        self.clicked.connect(self._start)

    def _start(self):
        if self.capture:
            self.capture.cancel.set()
            return
        func = remap.capture_combo if self.combo else remap.capture_key
        self.setText(tr("Waiting… (click to cancel)"))
        self.capture = Capture(self, func, self.device, timeout=10)
        self.capture.done.connect(self._done)

    def _done(self, result):
        self.capture = None
        self.setText(self.label)
        if isinstance(result, Exception):
            QMessageBox.warning(self, "RazerHub", tr("Could not read the device:\n{reason}", reason=result))
        elif result:
            self.target.setText(" + ".join(result) if isinstance(result, list) else result)


def _parse_keys(text: str) -> list[str]:
    keys = [k.strip().upper() for k in text.replace(",", "+").split("+") if k.strip()]
    return [k if k.startswith(("KEY_", "BTN_")) else f"KEY_{k}" for k in keys]


class MappingDialog(QDialog):
    def __init__(self, parent, device: str, cfg: dict, source: str = "", action: dict | None = None):
        super().__init__(parent)
        self.setWindowTitle(tr("Edit mapping") if source else tr("Add mapping"))
        self.setMinimumWidth(460)
        self.cfg = cfg
        action = action or {"type": "key", "keys": []}
        form = QFormLayout(self)

        self.source = QLineEdit(source)
        self.source.setPlaceholderText("KEY_CAPSLOCK, BTN_SIDE…")
        row = QHBoxLayout()
        row.addWidget(self.source, 1)
        row.addWidget(CaptureButton(self.source, device))
        form.addRow(tr("Key"), row)

        self.type = QComboBox()
        for t, label in ACTION_TYPES.items():
            self.type.addItem(label, t)
        form.addRow(tr("Action"), self.type)

        self.pages = QStackedWidget()
        # key / combo
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        self.keys = QLineEdit(" + ".join(action.get("keys", [])))
        self.keys.setPlaceholderText("KEY_LEFTCTRL + KEY_C")
        lay.addWidget(self.keys, 1)
        lay.addWidget(CaptureButton(self.keys, None, combo=True, label=tr("Record combo…")))  # any keyboard
        self.pages.addWidget(w)
        # macro
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        self.macro = QComboBox()
        self.macro.addItems(sorted(remap.macros(cfg)))
        self.macro.setCurrentText(action.get("macro", ""))
        self.mode = QComboBox()
        for m, label in remap.MACRO_MODES.items():
            self.mode.addItem(label, m)
        self.mode.setCurrentIndex(max(0, self.mode.findData(action.get("mode", "once"))))
        lay.addWidget(self.macro, 1)
        lay.addWidget(self.mode)
        self.pages.addWidget(w)
        # text, command, disable
        self.text = QLineEdit(action.get("text", ""))
        self.text.setPlaceholderText(tr("Text to type (US layout, ASCII)"))
        self.pages.addWidget(self.text)
        self.command = QLineEdit(action.get("command", ""))
        self.command.setPlaceholderText("razerhub set webcam view_preset 2")
        self.pages.addWidget(self.command)
        self.pages.addWidget(QLabel(tr("The key does nothing.")))
        form.addRow("", self.pages)

        self.type.currentIndexChanged.connect(self.pages.setCurrentIndex)
        self.type.setCurrentIndex(max(0, self.type.findData(action.get("type"))))
        self.pages.setCurrentIndex(self.type.currentIndex())

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _accept(self):
        try:
            self.result_source, self.result_action = self._build()
        except ValueError as e:
            QMessageBox.warning(self, "RazerHub", str(e))
            return
        self.accept()

    def _build(self) -> tuple[str, dict]:
        src = _parse_keys(self.source.text())
        if len(src) != 1 or remap.code(src[0]) is None:
            raise ValueError(tr("Choose a single source key."))
        t = self.type.currentData()
        if t == "key":
            keys = _parse_keys(self.keys.text())
            bad = [k for k in keys if remap.code(k) is None]
            if not keys or bad:
                raise ValueError(tr("Unknown key names: {names}", names=", ".join(bad)) if bad else
                                 tr("Enter at least one key."))
            return src[0], {"type": "key", "keys": keys}
        if t == "macro":
            if not self.macro.currentText():
                raise ValueError(tr("Record a macro first."))
            return src[0], {"type": "macro", "macro": self.macro.currentText(), "mode": self.mode.currentData()}
        if t == "text":
            if not self.text.text():
                raise ValueError(tr("Enter the text to type."))
            return src[0], {"type": "text", "text": self.text.text()}
        if t == "command":
            if not self.command.text().strip():
                raise ValueError(tr("Enter a command."))
            return src[0], {"type": "command", "command": self.command.text().strip()}
        return src[0], {"type": "disable"}


def _rebind_macro(cfg: dict, old: str, new: str | None) -> None:
    """Point every device's bindings to a renamed macro, or drop them if it was deleted."""
    for k, d in cfg.items():
        if k == "macros" or not isinstance(d, dict):
            continue
        for layer in d.get("layers", {}).values():
            for src, a in list(layer.items()):
                if a.get("type") == "macro" and a.get("macro") == old:
                    if new is None:
                        del layer[src]
                    else:
                        a["macro"] = new


class RecordDialog(QDialog):
    """Modal 'recording…' box; Esc on the device stops it (Qt never sees the keys)."""

    def __init__(self, parent, device: str | None):
        super().__init__(parent)
        self.setWindowTitle(tr("Record macro"))
        self.steps: list | None = None
        lay = QVBoxLayout(self)
        self.label = QLabel(tr("Recording… type your macro, then press Esc to stop."))
        lay.addWidget(self.label)
        cancel = QPushButton(tr("Cancel"))
        cancel.clicked.connect(self.reject)
        lay.addWidget(cancel, 0, Qt.AlignRight)
        self.capture = Capture(self, remap.record_macro, device, timeout=120)
        self.capture.done.connect(self._done)

    def _done(self, result):
        if isinstance(result, Exception):
            QMessageBox.warning(self, "RazerHub", tr("Could not read the device:\n{reason}", reason=result))
            self.reject()
        elif self.isVisible():
            self.steps = result
            self.accept()

    def reject(self):
        self.capture.cancel.set()
        super().reject()


class RemapEditor(QFrame):
    """Remapping for one evdev device name (e.g. "Razer Razer Huntsman V2")."""

    def __init__(self, device_name: str):
        super().__init__()
        self.setObjectName("card")
        self.device = device_name
        self.cfg = remap.load_config()
        self.dcfg = remap.device_config(self.cfg, device_name)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)
        title = QLabel(tr("Remapping"))
        title.setObjectName("cardTitle")
        outer.addWidget(title)

        top = QHBoxLayout()
        self.enabled = Switch(tr("Enabled"))
        self.enabled.setChecked(bool(self.dcfg["enabled"]))
        self.enabled.toggled.connect(self._set_enabled)
        top.addWidget(self.enabled)
        top.addSpacing(4)
        top.addWidget(QLabel(tr("Hypershift key")))
        self.hs = QComboBox()
        self.hs.addItem(tr("None"), None)
        hs_keys = HYPERSHIFT_KEYS + [k for k in [self.dcfg["hypershift_key"]] if k and k not in HYPERSHIFT_KEYS]
        for k in hs_keys:
            self.hs.addItem(remap.pretty(k), k)
        self.hs.setCurrentIndex(max(0, self.hs.findData(self.dcfg["hypershift_key"])))
        self.hs.activated.connect(self._set_hypershift)
        top.addWidget(self.hs)
        top.addSpacing(4)
        top.addWidget(QLabel(tr("Layer")))
        self.layer = QComboBox()
        for k, label in LAYER_LABELS.items():
            self.layer.addItem(label, k)
        self.layer.currentIndexChanged.connect(lambda _: self._refresh_table())
        top.addWidget(self.layer)
        top.addStretch(1)
        outer.addLayout(top)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels([tr("Key"), tr("Action")])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setMinimumHeight(160)
        self.table.doubleClicked.connect(lambda _: self._edit())
        outer.addWidget(self.table)
        outer.addLayout(self._buttons((tr("Add"), self._add), (tr("Edit"), self._edit), (tr("Remove"), self._remove)))

        mt = QLabel(tr("Macros"))
        mt.setObjectName("cardTitle")
        outer.addWidget(mt)
        self.macro_list = QListWidget()
        self.macro_list.setMaximumHeight(120)
        outer.addWidget(self.macro_list)
        outer.addLayout(self._buttons((tr("Record"), self._record), (tr("Rename"), self._rename),
                                      (tr("Delete"), self._delete_macro)))

        self.status = QLabel()
        self.status.setObjectName("subtitle")
        self.status.setWordWrap(True)
        outer.addWidget(self.status)

        self._refresh_table()
        self._refresh_macros()
        QTimer.singleShot(0, self._update_status)

    @staticmethod
    def _buttons(*specs) -> QHBoxLayout:
        row = QHBoxLayout()
        for label, slot in specs:
            b = QPushButton(label)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.addStretch(1)
        return row

    # -- data

    def _mapping(self) -> dict:
        return self.dcfg["layers"][self.layer.currentData()]

    def _save(self, rebind: tuple[str, str | None] | None = None):
        # Re-read so edits from other editors (e.g. another device's card) aren't lost.
        cfg = remap.load_config()
        cfg[self.device] = self.dcfg
        cfg["macros"] = remap.macros(self.cfg)
        if rebind:
            _rebind_macro(cfg, *rebind)
        self.cfg = cfg
        remap.save_config(cfg)
        ENGINE.reload()
        self._update_status()
        QTimer.singleShot(1500, self._update_status)

    def _update_status(self):
        mapped = any(self.dcfg["layers"].values())
        if ENGINE.error:
            self.status.setText(tr("Remap engine stopped: {error}", error=ENGINE.error))
        elif not self.dcfg["enabled"]:
            self.status.setText(tr("Remapping is off for this device."))
        elif not mapped:
            self.status.setText(tr("Add a mapping to start remapping."))
        elif ENGINE.is_active(self.device):
            self.status.setText(tr("Active. Unmapped keys work as usual."))
        elif ENGINE.running:
            self.status.setText(tr("Waiting for the device (release all keys, or it is not connected)."))
        else:
            self.status.setText(tr("Saved. The remap engine is not running."))

    def _refresh_table(self):
        m = self._mapping()
        self.table.setRowCount(0)
        for src in sorted(m):
            r = self.table.rowCount()
            self.table.insertRow(r)
            item = QTableWidgetItem(remap.pretty(src))
            item.setData(Qt.UserRole, src)
            item.setToolTip(src)
            self.table.setItem(r, 0, item)
            self.table.setItem(r, 1, QTableWidgetItem(remap.describe(m[src])))

    def _refresh_macros(self):
        self.macro_list.clear()
        for name, steps in sorted(remap.macros(self.cfg).items()):
            n = sum(1 for s in steps if s.get("t") == "down")
            item = QListWidgetItem(tr("{name}, {n} keys", name=name, n=n))
            item.setData(Qt.UserRole, name)
            self.macro_list.addItem(item)

    # -- slots

    def _set_enabled(self, on: bool):
        self.dcfg["enabled"] = on
        self._save()

    def _set_hypershift(self, _):
        self.dcfg["hypershift_key"] = self.hs.currentData()
        self._save()

    def _selected(self) -> str | None:
        row = self.table.currentRow()
        return self.table.item(row, 0).data(Qt.UserRole) if row >= 0 else None

    def _add(self):
        self._open_dialog()

    def _edit(self):
        src = self._selected()
        if src:
            self._open_dialog(src)

    def _open_dialog(self, src: str = ""):
        m = self._mapping()
        dlg = MappingDialog(self, self.device, self.cfg, src, m.get(src))
        if dlg.exec() != QDialog.Accepted:
            return
        new_src, action = dlg.result_source, dlg.result_action
        if new_src == self.dcfg["hypershift_key"]:
            QMessageBox.warning(self, "RazerHub", tr("That key is the Hypershift key."))
            return
        if src and src != new_src:
            m.pop(src, None)
        m[new_src] = action
        self._save()
        self._refresh_table()

    def _remove(self):
        src = self._selected()
        if src:
            self._mapping().pop(src, None)
            self._save()
            self._refresh_table()

    def _record(self):
        dlg = RecordDialog(self, None)  # any keyboard, so macros can be recorded from a mouse page too
        if dlg.exec() != QDialog.Accepted or not dlg.steps:
            return
        name, ok = QInputDialog.getText(self, tr("Save macro"), tr("Macro name:"), text=
                                        tr("Macro {n}", n=len(remap.macros(self.cfg)) + 1))
        if ok and name.strip():
            remap.macros(self.cfg)[name.strip()] = dlg.steps
            self._save()
            self._refresh_macros()

    def _selected_macro(self) -> str | None:
        item = self.macro_list.currentItem()
        return item.data(Qt.UserRole) if item else None

    def _rename(self):
        old = self._selected_macro()
        if not old:
            return
        new, ok = QInputDialog.getText(self, tr("Rename macro"), tr("New name:"), text=old)
        new = new.strip()
        all_macros = remap.macros(self.cfg)
        if not ok or not new or new == old:
            return
        if new in all_macros:
            QMessageBox.warning(self, "RazerHub", tr("A macro named '{new}' already exists.", new=new))
            return
        all_macros[new] = all_macros.pop(old)
        self._save(rebind=(old, new))
        self._refresh_macros()
        self._refresh_table()

    def _delete_macro(self):
        name = self._selected_macro()
        if not name:
            return
        if QMessageBox.question(self, "RazerHub", tr("Delete macro '{name}'? Keys bound to it will be unbound.",
                                                     name=name)) \
                != QMessageBox.Yes:
            return
        remap.macros(self.cfg).pop(name, None)
        self._save(rebind=(name, None))
        self._refresh_macros()
        self._refresh_table()
