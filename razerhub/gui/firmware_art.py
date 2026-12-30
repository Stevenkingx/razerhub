"""What to do, drawn: plugging the dongle in, switching the mouse off and connecting its cable, and the progress."""
from __future__ import annotations

import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from ..i18n import tr
from .art import DETAIL, DRAWINGS, Lamps, _body, _rounded, draw_filling
from .theme import ACCENT, LINE, MUTED, TEXT, display_font

CYCLE = 3.2  # seconds of each repetition
METAL = "#8b918a"


def _travel(t: float, start: float = 0.15, end: float = 0.5) -> float:
    """0..1 with a soft stop, then it stays there for the rest of the cycle."""
    x = max(0.0, min(1.0, (t - start) / (end - start)))
    return x * x * (3 - 2 * x)


def _halo(p: QPainter, path: QPainterPath) -> None:
    p.setBrush(Qt.NoBrush)
    for width, alpha in ((11, 30), (6, 60), (2, 255)):
        c = QColor(ACCENT)
        c.setAlpha(alpha)
        p.setPen(QPen(c, width))
        p.drawPath(path)


def _words(p: QPainter, y: float, text: str, number: int = 0) -> None:
    p.setFont(display_font(13))
    p.setPen(QColor(TEXT))
    width = p.fontMetrics().horizontalAdvance(text)
    x = 150 - (width - (30 if number else 0)) / 2
    p.drawText(QPointF(x, y), text)
    if number:
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(ACCENT))
        p.drawEllipse(QPointF(x - 20, y - 6), 11, 11)
        p.setPen(QColor("#000000"))
        p.setFont(display_font(11))
        p.drawText(QRectF(x - 31, y - 17, 22, 22), Qt.AlignCenter, str(number))


def _plug(p: QPainter, tip: float, y: float) -> None:
    """A USB plug pointing right, its tip at `tip`."""
    p.setPen(QPen(QColor("#5b605a"), 1.2))
    p.setBrush(QColor(METAL))
    p.drawPath(_rounded(tip - 34, y - 13, 34, 26, 2))
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#2a2d2a"))
    for dy in (-7, 3):
        p.drawRect(QRectF(tip - 22, y + dy, 8, 5))


def _computer(p: QPainter, x: float, y: float) -> None:
    """The edge of a computer with a USB port at (x, y)."""
    _body(p, _rounded(x, y - 72, 160, 144, 12))
    p.setPen(QPen(QColor(LINE), 1.5))
    p.setBrush(DETAIL)
    p.drawPath(_rounded(x - 1, y - 17, 40, 34, 3))


def _dongle(p: QPainter, t: float, connected: bool) -> None:
    """300 x 400."""
    y, x = 170.0, 178.0
    tip = x + 34 if connected else x - 46 + 80 * _travel(t)
    _computer(p, x, y)
    p.save()
    p.setClipRect(QRectF(0, 0, x + 38, 400))
    _plug(p, tip, y)
    p.restore()
    shell = _rounded(tip - 102, y - 20, 68, 40, 8)
    if connected or t > 0.5:
        _halo(p, shell)
    _body(p, shell, "#3d423c", "#1c1f1c")
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(ACCENT if connected or t > 0.5 else MUTED))
    p.drawEllipse(QPointF(tip - 50, y), 3.5, 3.5)
    _words(p, 290, tr("Dongle connected") if connected else tr("Plug the dongle in"))


def _switch_and_cable(p: QPainter, t: float, connected: bool) -> None:
    """300 x 400: the switch underneath above, the cable below."""
    # 1: the underside, with its switch going to OFF
    p.save()
    p.setClipRect(QRectF(20, 0, 260, 128))
    _body(p, _rounded(62, 8, 176, 260, 74), "#2c302c", "#1b1e1b")
    p.restore()
    p.setPen(QPen(QColor(LINE), 1.5))
    p.setBrush(DETAIL)
    slot = _rounded(108, 62, 84, 28, 14)
    p.drawPath(slot)
    moved = _travel(t, 0.1, 0.4)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(TEXT))
    p.drawEllipse(QPointF(122 + 56 * moved, 76), 11, 11)
    p.setFont(display_font(11))
    for text, x, lit in ((tr("ON"), 122, moved < 0.5), (tr("OFF"), 178, moved >= 0.5)):
        p.setPen(QColor(ACCENT if lit else MUTED))
        p.drawText(QRectF(x - 25, 38, 50, 18), Qt.AlignCenter, text)
    _words(p, 160, tr("Switch it off"), 1)
    # 2: the front of the mouse, with the cable going in
    y, x = 282.0, 168.0
    _body(p, _rounded(x, y - 58, 210, 116, 52), "#2c302c", "#1b1e1b")
    p.setPen(QPen(QColor(LINE), 1.5))
    p.setBrush(DETAIL)
    p.drawPath(_rounded(x - 1, y - 13, 32, 26, 9))
    tip = x + 26 if connected else x - 44 + 70 * _travel(t, 0.45, 0.75)
    p.setBrush(Qt.NoBrush)
    cord = QPainterPath(QPointF(tip - 70, y))
    cord.cubicTo(tip - 110, y, tip - 100, y + 46, -20, y + 40)
    lit = connected or t > 0.75
    p.setPen(QPen(QColor(ACCENT if lit else "#4b504a"), 6, Qt.SolidLine, Qt.RoundCap))
    p.drawPath(cord)
    p.save()
    p.setClipRect(QRectF(0, 0, x + 30, 400))
    p.setPen(QPen(QColor("#5b605a"), 1.2))
    p.setBrush(QColor(METAL))
    p.drawPath(_rounded(tip - 26, y - 8, 26, 16, 7))
    p.restore()
    shell = _rounded(tip - 70, y - 14, 44, 28, 7)
    if lit:
        _halo(p, shell)
    _body(p, shell, "#3d423c", "#1c1f1c")
    _words(p, 372, tr("Cable connected") if connected else tr("Connect the cable"), 2)


SCENES = {"dongle": _dongle, "switch-and-cable": _switch_and_cable}


class UpdateArt(QWidget):
    """The device, how to get it ready, or how far its update has got."""

    def __init__(self, kind: str):
        super().__init__()
        self.kind, self.scene, self.connected, self.fraction = kind, "", False, 0.0
        self.setMinimumSize(240, 300)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.timer = QTimer(self, interval=33, timeout=self.update)
        self.started = time.monotonic()

    def show_scene(self, scene: str) -> None:
        """One of SCENES, or "" for the device itself. A picture this version cannot draw is the device too."""
        self.scene, self.connected, self.fraction = scene if scene in SCENES else "", False, 0.0
        self.started = time.monotonic()
        self.timer.start() if self.scene else self.timer.stop()
        self.setAccessibleName({"dongle": tr("The dongle goes into a USB port of the computer"),
                                "switch-and-cable": tr("First the switch underneath goes to off, then the cable is "
                                                       "connected")}
                               .get(self.scene, ""))
        self.update()

    def set_connected(self, on: bool) -> None:
        self.connected = on
        self.update()

    def set_progress(self, fraction: float) -> None:
        self.fraction = fraction
        self.update()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.timer.stop()

    def showEvent(self, e):
        super().showEvent(e)
        if self.scene:
            self.timer.start()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = (300, 400) if self.scene else (400, 300)
        k = min(self.width() / w, self.height() / h)
        p.translate((self.width() - w * k) / 2, (self.height() - h * k) / 2)
        p.scale(k, k)
        if self.scene:
            p.setClipRect(QRectF(0, 0, w, h))
            SCENES[self.scene](p, (time.monotonic() - self.started) % CYCLE / CYCLE, self.connected)
        elif self.fraction:
            draw_filling(p, self.kind, self.fraction)
        else:
            DRAWINGS.get(self.kind, DRAWINGS["accessory"])(p, Lamps({}, 0.0))
