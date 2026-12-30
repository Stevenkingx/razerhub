"""Controls the settings pages are built from."""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, QSize, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractButton, QButtonGroup, QCheckBox, QColorDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
    QSizePolicy, QSlider, QSpinBox, QVBoxLayout, QWidget,
)

from .. import profiles
from ..dpi import HELD, MAX_STAGES
from ..i18n import tr
from .art import Light, draw_icon, effect_strip, light_name
from .theme import ACCENT, BLACK, LINE, MUTED, RAISED, TEXT, display_font

# Synapse's color picker: 40 preset swatches (5 rows x 8), default #00ff00.
RAZER_PALETTE = """
ffffff ffc0c0 ffe0c0 ffffc0 c0ffc0 c0ffff c0c0ff ffc0ff
e0e0e0 ff8080 ffc182 ffff80 80ff80 80ffff 8080ff ff80ff
c0c0c0 ff0000 ff8000 ffff00 00ff00 00ffff 0000ff ff00ff
808080 c00000 c06000 c0c000 00c000 00c0c0 0000c0 c000c0
404040 800000 804000 808000 008000 008080 000080 800080
""".split()
QUICK_COLORS = ("ff0000", "ff8000", "ffff00", "00ff00", "00ffff", "0000ff", "ff00ff", "ffffff")


def pick_color(parent: QWidget, title: str, current) -> tuple[int, int, int] | None:
    # QColorDialog's standard grid is 8 columns x 6 rows, indexed column by column.
    for i, hexcol in enumerate(RAZER_PALETTE):
        row, col = divmod(i, 8)
        QColorDialog.setStandardColor(col * 6 + row, QColor("#" + hexcol))
    for i, hexcol in enumerate(profiles.setting("custom_colors", [])[:16]):
        QColorDialog.setCustomColor(i, QColor(hexcol))
    c = QColorDialog.getColor(QColor(*current), parent, title)
    profiles.set_setting("custom_colors", [QColorDialog.customColor(i).name() for i in range(16)])
    return (c.red(), c.green(), c.blue()) if c.isValid() else None


class KeyFocus:
    """Mixin: `key_focus` is true only when the keyboard put the focus here, so clicks leave no ring."""

    key_focus = False

    def focusInEvent(self, e):
        self.key_focus = e.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason)
        super().focusInEvent(e)
        self.update()

    def focusOutEvent(self, e):
        self.key_focus = False
        super().focusOutEvent(e)
        self.update()


class Switch(KeyFocus, QCheckBox):
    """An on/off switch; a QCheckBox underneath, so keyboard and screen readers work as usual."""

    TRACK = QSize(38, 20)

    def __init__(self, text: str = ""):
        super().__init__(text)
        self.setCursor(Qt.PointingHandCursor)
        self._pos = 0.0
        self._anim = QVariantAnimation(self, duration=130, easingCurve=QEasingCurve.OutCubic)
        self._anim.valueChanged.connect(self._move)
        self.toggled.connect(self._slide)

    def _move(self, v):
        self._pos = float(v)
        self.update()

    def _slide(self, on: bool):
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if on else 0.0)
        self._anim.start()

    def setChecked(self, on: bool):  # set from code: no animation, and right even with signals blocked
        super().setChecked(on)
        self._anim.stop()
        self._move(1.0 if on else 0.0)

    def sizeHint(self):
        w = self.fontMetrics().horizontalAdvance(self.text()) + 10 if self.text() else 0
        return QSize(self.TRACK.width() + 4 + w, max(self.TRACK.height() + 4, self.fontMetrics().height()))

    minimumSizeHint = sizeHint

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setOpacity(1.0 if self.isEnabled() else 0.4)
        track = QRectF(2, (self.height() - self.TRACK.height()) / 2, self.TRACK.width(), self.TRACK.height())
        off, on = QColor(LINE), QColor(ACCENT)
        t = self._pos
        p.setBrush(QColor(*(int(a + (b - a) * t) for a, b in zip(off.getRgb()[:3], on.getRgb()[:3]))))
        p.setPen(QPen(QColor(TEXT), 1.5) if self.key_focus else Qt.NoPen)
        p.drawRoundedRect(track, 10, 10)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(BLACK) if t > 0.5 else QColor(TEXT))
        p.drawEllipse(QPointF(track.left() + 10 + t * 18, track.center().y()), 6.5, 6.5)
        if self.text():
            p.setPen(self.palette().windowText().color())
            p.drawText(self.rect().adjusted(self.TRACK.width() + 12, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft, self.text())


class Slider(QWidget):
    """Slider with an editable figure. Emits `committed` once per gesture, not on every step."""

    committed = Signal(int)

    def __init__(self, minimum: int, maximum: int, step: int = 1, unit: str = ""):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        self.slider = _NoWheelSlider(Qt.Horizontal)
        self.slider.setRange(minimum, maximum)
        self.slider.setSingleStep(step)
        self.slider.setPageStep(max(step, (maximum - minimum) // 10))
        self.spin = QSpinBox()
        self.spin.setObjectName("value")
        self.spin.setRange(minimum, maximum)
        self.spin.setSingleStep(step)
        self.spin.setSuffix(unit if unit in ("", "%") else f" {unit}")
        self.spin.setAlignment(Qt.AlignCenter)
        self.spin.setFixedWidth(78 if len(unit) < 4 and maximum < 10000 else 104)
        self._pending = QTimer(self, singleShot=True, interval=180, timeout=self._commit)
        self.slider.valueChanged.connect(self._mirror)
        self.spin.valueChanged.connect(self._from_spin)
        self.slider.sliderReleased.connect(self._commit)
        self.slider.actionTriggered.connect(lambda _: None if self.slider.isSliderDown() else self._pending.start())
        self.spin.editingFinished.connect(self._commit)
        self._last = None
        lay.addWidget(self.slider, 1)
        lay.addWidget(self.spin)

    def _mirror(self, v):
        self.spin.blockSignals(True)
        self.spin.setValue(v)
        self.spin.blockSignals(False)

    def _from_spin(self, v):
        self.slider.blockSignals(True)
        self.slider.setValue(v)
        self.slider.blockSignals(False)
        self._pending.start()

    def _commit(self):
        self._pending.stop()
        if self.slider.value() != self._last:
            self._last = self.slider.value()
            self.committed.emit(self._last)

    def value(self) -> int:
        return self.slider.value()

    def set_value(self, v: int):
        if self.slider.isSliderDown() or self._pending.isActive():
            return
        self._last = int(v)
        for w in (self.slider, self.spin):
            w.blockSignals(True)
            w.setValue(int(v))
            w.blockSignals(False)


class _NoWheelSlider(QSlider):
    """Lets the page scroll when the pointer happens to be over a slider."""

    def wheelEvent(self, e):
        e.ignore()


class Segmented(QFrame):
    """A few mutually exclusive options, all visible."""

    chosen = Signal(object)

    def __init__(self, options: dict):
        super().__init__()
        self.setObjectName("segments")
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        self.buttons = {}
        for value, label in options.items():
            b = QPushButton(label.replace(" cycling", ""))
            b.setObjectName("segment")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, v=value: self.chosen.emit(v))
            self.group.addButton(b)
            self.buttons[value] = b
            lay.addWidget(b)

    def showEvent(self, e):
        super().showEvent(e)
        for b in self.buttons.values():  # the chosen one is bold, and may be any of them
            b.ensurePolished()
            bold = QFont(b.font())
            bold.setWeight(QFont.DemiBold)
            b.setMinimumWidth(QFontMetrics(bold).horizontalAdvance(b.text()) + 24)

    def set_value(self, v):
        if v in self.buttons:
            self.buttons[v].setChecked(True)
        else:
            self.group.setExclusive(False)
            for b in self.buttons.values():
                b.setChecked(False)
            self.group.setExclusive(True)


class EffectTile(KeyFocus, QAbstractButton):
    """An effect with a strip of lamps showing it; the lamps run while hovered or selected."""

    def __init__(self, label: str, software: bool):
        super().__init__()
        self.setText(tr(label.replace(" (RazerHub)", "").replace(" cycling", "")))
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(58)
        self.setMinimumWidth(112)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.effect = light_name(label)
        self.two = "2 colors" in label or self.effect == "audio"
        self.colors = ((68, 214, 44), (0, 120, 255))
        self.software = software
        self.timer = QTimer(self, interval=50, timeout=self.update)
        self.toggled.connect(lambda _: self._sync())

    def set_colors(self, color, color2):
        self.colors = (color, color2)
        self.update()

    def _sync(self):
        run = self.isVisible() and (self.isChecked() or self.underMouse()) and self.effect not in ("off", "static")
        self.timer.start() if run else self.timer.stop()

    def enterEvent(self, e):
        super().enterEvent(e)
        self._sync()

    def leaveEvent(self, e):
        super().leaveEvent(e)
        QTimer.singleShot(0, self._sync)

    def showEvent(self, e):
        super().showEvent(e)
        self._sync()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.timer.stop()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        edge = ACCENT if self.isChecked() else TEXT if self.key_focus else MUTED if self.underMouse() else RAISED
        p.setPen(QPen(QColor(edge), 1.6 if self.isChecked() else 1))
        p.setBrush(QColor(RAISED))
        p.drawRoundedRect(r, 4, 4)
        if self.software:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(MUTED))
            p.drawEllipse(QPointF(r.right() - 11, r.top() + 16), 2.5, 2.5)
        p.setPen(QColor(TEXT))
        f = p.font()
        f.setPointSizeF(9)
        p.setFont(f)
        text, room = self.text(), int(r.width() - (34 if self.software else 20))
        if p.fontMetrics().horizontalAdvance(text) > room and text.endswith(")"):  # "Breathing" over "2 colors"
            text, _, variant = text.removesuffix(")").rpartition(" (")
            f.setPointSizeF(7.5)
            p.setFont(f)
            p.setPen(QColor(MUTED))
            p.drawText(r.adjusted(10, 23, -10, 0), Qt.AlignLeft | Qt.AlignTop,
                       p.fontMetrics().elidedText(variant, Qt.ElideRight, int(r.width() - 20)))
            f.setPointSizeF(9)
            p.setFont(f)
            p.setPen(QColor(TEXT))
        p.drawText(r.adjusted(10, 7, -10, 0), Qt.AlignLeft | Qt.AlignTop,
                   p.fontMetrics().elidedText(text, Qt.ElideRight, room))
        light = Light(self.effect, self.colors[0], self.colors[1] if self.two else None)
        t = time.monotonic() if self.timer.isActive() else 9.0
        effect_strip(p, QRectF(r.left() + 10, r.bottom() - 17, r.width() - 20, 8), light, t)


class EffectPicker(QWidget):
    chosen = Signal(object)

    def __init__(self, options: dict):
        super().__init__()
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(8)
        self.group = QButtonGroup(self)
        self.tiles = {}
        off = [v for v, label in options.items() if light_name(label) == "off"]
        for value in [*off, *(v for v in options if v not in off)]:
            tile = EffectTile(options[value], str(value).startswith("sw_"))
            tile.clicked.connect(lambda _=False, v=value: self.chosen.emit(v))
            self.group.addButton(tile)
            self.tiles[value] = tile
        self._columns = 0
        policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self._arrange(4)

    def _arrange(self, columns: int):
        if columns == self._columns:
            return
        self._columns = columns
        for i, tile in enumerate(self.tiles.values()):
            self.grid.addWidget(tile, i // columns, i % columns)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._arrange(max(2, min(5, self.width() // 128)))

    def set_value(self, v):
        if v in self.tiles:
            self.tiles[v].setChecked(True)

    def set_colors(self, color, color2):
        for tile in self.tiles.values():
            tile.set_colors(color, color2)


class Swatch(KeyFocus, QAbstractButton):
    def __init__(self, color, size: int = 26):
        super().__init__()
        self.color = tuple(color)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(size, size)
        self.setAccessibleName("#%02x%02x%02x" % self.color)
        self.setToolTip(self.accessibleName())

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self.isChecked() or self.key_focus:
            p.setPen(QPen(QColor(TEXT), 1.6))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r, 5, 5)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(*self.color))
        p.drawRoundedRect(r.adjusted(3.5, 3.5, -3.5, -3.5), 3, 3)


class ColorRow(QWidget):
    """Common colors one click away, and the full picker behind the last button."""

    chosen = Signal(object)

    def __init__(self, title: str):
        super().__init__()
        self.title = title
        self.current = (0, 255, 0)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)
        self.swatches = [Swatch(QColor("#" + h).getRgb()[:3]) for h in QUICK_COLORS]
        for s in self.swatches:
            s.clicked.connect(lambda _=False, c=s.color: self._choose(c))
            lay.addWidget(s)
        self.own = Swatch(self.current)
        self.own.clicked.connect(lambda: self._choose(self.own.color))
        lay.addWidget(self.own)
        more = QPushButton(tr("More…"))
        more.setToolTip(tr("More colors…"))
        more.setAccessibleName(tr("More colors…"))
        more.clicked.connect(self._more)
        lay.addSpacing(6)
        lay.addWidget(more)
        lay.addStretch(1)

    def _choose(self, c):
        self.set_value(c)
        self.chosen.emit(c)

    def _more(self):
        c = pick_color(self, self.title, self.current)
        if c:
            self._choose(c)

    def set_value(self, c):
        self.current = tuple(c)
        known = False
        for s in self.swatches:
            s.setChecked(s.color == self.current)
            known |= s.color == self.current
        self.own.setVisible(not known)
        self.own.color = self.current
        self.own.setChecked(True)
        self.own.update()


class BandEditor(QWidget):
    """Equalizer: drag the points, or draw across several bands in one stroke. Arrow keys work too."""

    changed = Signal(int, int)  # band, value

    TOP, BOTTOM = 26, 26

    def __init__(self, labels: list[str], minimum: int, maximum: int):
        super().__init__()
        self.labels, self.lo, self.hi = labels, minimum, maximum
        self.values = [0] * len(labels)
        self._before: list[int] | None = None
        self._focus = 0
        self.setMinimumHeight(210)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        self._keys = QTimer(self, singleShot=True, interval=250, timeout=self._flush)

    def set_values(self, values):
        if self._before is None:
            self.values = [int(v or 0) for v in values]
            self.update()

    def _x(self, i: int) -> float:
        w = self.width() / len(self.values)
        return w * (i + 0.5)

    def _y(self, v: float) -> float:
        h = self.height() - self.TOP - self.BOTTOM
        return self.TOP + h * (self.hi - v) / (self.hi - self.lo)

    def _drag(self, pos):
        i = max(0, min(len(self.values) - 1, int(pos.x() / (self.width() / len(self.values)))))
        h = self.height() - self.TOP - self.BOTTOM
        v = round(self.hi - (pos.y() - self.TOP) / h * (self.hi - self.lo))
        self._focus = i
        self.values[i] = max(self.lo, min(self.hi, v))
        self.update()

    def _flush(self):
        before, self._before = self._before, None
        for i, (a, b) in enumerate(zip(before or [], self.values)):
            if a != b:
                self.changed.emit(i, b)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._keys.stop()
            self._before = self._before or list(self.values)
            self._drag(e.position())

    def mouseMoveEvent(self, e):
        if self._before is not None and e.buttons() & Qt.LeftButton:
            self._drag(e.position())

    def mouseReleaseEvent(self, e):
        if self._before is not None:
            self._flush()

    def keyPressEvent(self, e):
        step = {Qt.Key_Up: 1, Qt.Key_Down: -1}.get(e.key())
        if step:
            self._before = self._before or list(self.values)
            i = self._focus
            self.values[i] = max(self.lo, min(self.hi, self.values[i] + step))
            self._keys.start()
        elif e.key() in (Qt.Key_Left, Qt.Key_Right):
            self._focus = (self._focus + (1 if e.key() == Qt.Key_Right else -1)) % len(self.values)
        else:
            return super().keyPressEvent(e)
        self.update()

    def focusInEvent(self, e):
        super().focusInEvent(e)
        self.update()

    focusOutEvent = focusInEvent

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        zero = self._y(0)
        p.setPen(QPen(QColor(LINE), 1))
        p.drawLine(QPointF(0, zero), QPointF(self.width(), zero))
        pts = [QPointF(self._x(i), self._y(v)) for i, v in enumerate(self.values)]
        curve = QPainterPath(pts[0])
        for a, b in zip(pts, pts[1:]):
            mid = (a.x() + b.x()) / 2
            curve.cubicTo(QPointF(mid, a.y()), QPointF(mid, b.y()), b)
        fill = QPainterPath(curve)
        fill.lineTo(pts[-1].x(), zero)
        fill.lineTo(pts[0].x(), zero)
        fill.closeSubpath()
        tint = QColor(ACCENT)
        tint.setAlpha(38)
        p.fillPath(fill, tint)
        for i, pt in enumerate(pts):
            p.setPen(QPen(QColor(RAISED), 4, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(pt.x(), self._y(self.hi)), QPointF(pt.x(), self._y(self.lo)))
        p.setPen(QPen(QColor(ACCENT), 2))
        p.drawPath(curve)
        w = self.width() / len(pts)
        for i, pt in enumerate(pts):
            focused = self.hasFocus() and i == self._focus
            p.setPen(QPen(QColor(BLACK), 2))
            p.setBrush(QColor(TEXT if focused else ACCENT))
            p.drawEllipse(pt, 7, 7)
            p.setFont(display_font(10.5))
            p.setPen(QColor(TEXT if self.values[i] else MUTED))
            p.drawText(QRectF(pt.x() - w / 2, 0, w, 18), Qt.AlignCenter, f"{self.values[i]:+d}" if self.values[i] else "0")
            p.setFont(display_font(9))
            p.setPen(QColor(MUTED))
            p.drawText(QRectF(pt.x() - w / 2, self.height() - 18, w, 18), Qt.AlignCenter, self.labels[i])


class DpiStage(KeyFocus, QAbstractButton):
    """One DPI stage: click to use it."""

    def __init__(self, dpi: int):
        super().__init__()
        self.dpi = dpi
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(64)
        self.setMinimumWidth(74)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAccessibleName(f"{dpi} DPI")

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        on = self.isChecked()
        p.setPen(QPen(QColor(TEXT if self.key_focus else MUTED if self.underMouse() and not on else ACCENT if on else RAISED), 1.4))
        p.setBrush(QColor(ACCENT if on else RAISED))
        p.drawRoundedRect(r, 4, 4)
        p.setPen(QColor(BLACK if on else TEXT))
        p.setFont(display_font(17))
        p.drawText(r.adjusted(0, 6, 0, -20), Qt.AlignCenter, str(self.dpi))
        f = p.font()
        f.setPointSizeF(9)
        p.setFont(f)
        p.setPen(QColor(BLACK if on else MUTED))
        p.drawText(r.adjusted(0, 36, 0, -6), Qt.AlignCenter, tr("in use") if on else "DPI")


class DpiStages(QWidget):
    """The stages the mouse's DPI button steps through. `committed` carries (active stage from 1, values)."""

    committed = Signal(object)

    def __init__(self, maximum: int):
        super().__init__()
        self.active, self.values = 1, [800]
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        self.row = QGridLayout()
        self.row.setSpacing(8)
        lay.addLayout(self.row)
        line = QHBoxLayout()
        line.setSpacing(14)
        self.slider = _DpiSlider(maximum)
        self.slider.committed.connect(self._set_current)
        line.addWidget(self.slider, 1)
        self.add = QPushButton(tr("Add stage"))
        self.add.clicked.connect(self._add)
        self.remove = QPushButton(tr("Remove this stage"))
        self.remove.clicked.connect(self._remove)
        lay.addLayout(line)
        buttons = QHBoxLayout()
        buttons.addWidget(self.add)
        buttons.addWidget(self.remove)
        buttons.addStretch(1)
        lay.addLayout(buttons)
        self.note = label(tr("The mouse holds {number} stages. RazerHub hands it the others as you press the button, "
                             "so keep it running; in the tray is enough.", number=HELD), "help", wrap=True)
        lay.addWidget(self.note)

    def set_value(self, value):
        active, values = value
        self.active, self.values = max(1, min(int(active or 1), len(values))), list(values)
        self._rebuild()

    def show_dpi(self, dpi: int) -> None:
        """The mouse announced a new DPI (its button was pressed)."""
        if dpi in self.values:
            self.active = self.values.index(dpi) + 1
            self._rebuild()

    def _rebuild(self):
        while self.row.count():
            w = self.row.takeAt(0).widget()
            if w:
                w.hide()
                w.deleteLater()
        for i, dpi in enumerate(self.values, 1):
            b = DpiStage(dpi)
            b.setChecked(i == self.active)
            b.clicked.connect(lambda _=False, n=i: self._activate(n))
            self.row.addWidget(b, (i - 1) // HELD, (i - 1) % HELD)
        self.note.setVisible(len(self.values) > HELD)
        self.slider.set_value(self.values[self.active - 1])
        self.add.setVisible(len(self.values) < MAX_STAGES)
        self.remove.setEnabled(len(self.values) > 2)

    def _emit(self):
        self._rebuild()
        self.committed.emit((self.active, list(self.values)))

    def _activate(self, n: int):
        self.active = n
        self._emit()

    def _set_current(self, dpi: int):
        if dpi in self.values:
            self._rebuild()  # two equal stages would be one press that does nothing
            return
        self.values[self.active - 1] = dpi
        self._emit()

    def _add(self):
        new = min(self.slider.maximum, max(self.values) * 2)
        while new in self.values:  # the mouse tells its stages apart by their DPI
            new -= 50
        self.values.append(new)
        self.active = len(self.values)
        self._emit()

    def _remove(self):
        self.values.pop(self.active - 1)
        self.active = min(self.active, len(self.values))
        self._emit()


class _DpiSlider(QWidget):
    """100 to 30 000 DPI. Logarithmic, because the range people use sits in the first few percent."""

    committed = Signal(int)
    STEPS = 1000

    def __init__(self, maximum: int, minimum: int = 100):
        super().__init__()
        self.minimum, self.maximum = minimum, maximum
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        self.slider = _NoWheelSlider(Qt.Horizontal)
        self.slider.setRange(0, self.STEPS)
        self.slider.setSingleStep(12)
        self.slider.setPageStep(50)
        self.spin = QSpinBox()
        self.spin.setObjectName("value")
        self.spin.setRange(minimum, maximum)
        self.spin.setSingleStep(50)
        self.spin.setSuffix(" DPI")
        self.spin.setAlignment(Qt.AlignCenter)
        self.spin.setFixedWidth(104)
        lay.addWidget(self.slider, 1)
        lay.addWidget(self.spin)
        self._pending = QTimer(self, singleShot=True, interval=250, timeout=self._commit)
        self.slider.valueChanged.connect(self._from_slider)
        self.slider.sliderReleased.connect(self._commit)
        self.slider.actionTriggered.connect(lambda _: None if self.slider.isSliderDown() else self._pending.start())
        self.spin.editingFinished.connect(self._commit)
        self._last = None

    def _from_slider(self, v):
        dpi = self.minimum * (self.maximum / self.minimum) ** (v / self.STEPS)
        self.spin.setValue(round(dpi / 50) * 50)

    def _commit(self):
        self._pending.stop()
        v = round(self.spin.value() / 50) * 50
        if v != self._last:
            self._last = v
            self.committed.emit(v)

    def set_value(self, dpi: int):
        self._last = dpi
        self.slider.blockSignals(True)
        self.slider.setValue(round(self.STEPS * math.log(max(dpi, self.minimum) / self.minimum)
                                   / math.log(self.maximum / self.minimum)))
        self.slider.blockSignals(False)
        self.spin.setValue(dpi)


class Battery(QWidget):
    """Battery level with its figure; hidden until a level is known."""

    def __init__(self):
        super().__init__()
        self.level: int | None = None
        self.charging = False
        self.setFixedSize(84, 22)
        self.hide()

    def set_state(self, level: int | None, charging: bool):
        self.level, self.charging = level, charging
        self.setVisible(level is not None)
        if level is not None:
            self.setFixedWidth(38 + QFontMetrics(display_font(11)).horizontalAdvance(f"{level}%"))
            self.setToolTip(tr("Battery {level}%, charging", level=level) if charging else
                            tr("Battery {level}%", level=level))
        self.update()

    def paintEvent(self, _):
        if self.level is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        color = QColor("#e0523f" if self.level <= 15 and not self.charging else ACCENT)
        p.setPen(QPen(QColor(MUTED), 1.3))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(1, 5, 25, 12), 3, 3)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(MUTED))
        p.drawRoundedRect(QRectF(27, 8.5, 2.5, 5), 1, 1)
        p.setBrush(color)
        p.drawRoundedRect(QRectF(3, 7, 21 * max(4, self.level) / 100, 8), 1.5, 1.5)
        if self.charging:
            bolt = QPainterPath(QPointF(15, 4))
            for x, y in ((9.5, 12), (13, 12), (11.5, 18), (17.500, 10), (14, 10)):
                bolt.lineTo(x, y)
            bolt.closeSubpath()
            p.setPen(QPen(QColor(BLACK), 1.4))
            p.setBrush(QColor(TEXT))
            p.drawPath(bolt)
        p.setPen(QColor(TEXT))
        p.setFont(display_font(11))
        p.drawText(QRectF(35, 0, self.width() - 35, 22), Qt.AlignLeft | Qt.AlignVCenter, f"{self.level}%")


class RailButton(KeyFocus, QAbstractButton):
    """Icon in the left rail; the bar on its edge marks the page you are on."""

    def __init__(self, name: str, label: str):
        super().__init__()
        self.icon_name = name
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(68, 52)
        self.setToolTip(label)
        self.setAccessibleName(label)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on = self.isChecked()
        if on or self.underMouse() or self.key_focus:
            p.setPen(QPen(QColor(MUTED), 1) if self.key_focus else Qt.NoPen)
            p.setBrush(QColor(RAISED if on else "#161816"))
            p.drawRoundedRect(QRectF(10, 4, 48, 44), 6, 6)
        if on:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(ACCENT))
            p.drawRoundedRect(QRectF(0, 12, 3, 28), 1.5, 1.5)
        draw_icon(p, self.icon_name, QRectF(21, 13, 26, 26), ACCENT if on else TEXT if self.underMouse() else MUTED)

    def enterEvent(self, e):
        super().enterEvent(e)
        self.update()

    def leaveEvent(self, e):
        super().leaveEvent(e)
        self.update()


def label(text: str, name: str = "", wrap: bool = False) -> QLabel:
    w = QLabel(text)
    if name:
        w.setObjectName(name)
    w.setWordWrap(wrap)
    return w
