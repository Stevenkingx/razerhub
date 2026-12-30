"""Razer-style OSD (on-screen display), like Synapse's volume/profile popups.

Besides volume, it shows the DPI when the mouse's DPI button is pressed (razerhub.dpi) and notices
sent over a local socket (razerhub.notify): profile applied, lighting color/effect changed, etc.

Runs as its own process (`razerhub osd`): it follows `pactl subscribe` and pops
up a floating, click-through panel whenever the default output volume/mute or
the default microphone mute changes, whether it came from the headset's volume
wheel, the keyboard's media keys or the desktop. On Wayland it uses XWayland
(QT_QPA_PLATFORM=xcb) because Wayland does not let clients position windows.
"""
from __future__ import annotations

import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time

from PySide6.QtCore import (
    QEasingCurve, QObject, QPointF, QPropertyAnimation, QRectF, Qt, QTimer, QVariantAnimation, Signal,
)
from PySide6.QtGui import (
    QColor, QFont, QGuiApplication, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap,
)
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import QApplication, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from .. import profiles
from ..dpi import DpiWatcher, stages_for
from ..i18n import tr
from ..notify import socket_path
from .art import DRAWINGS, Lamps, Light, draw_filling, draw_icon
from .theme import WARN, display_font, load_fonts
from .tray import ASSETS

ACCENT = QColor("#44d62c")
SEGMENTS = 20
W, H = 380, 92
CARD = 460, 164  # a device that was just connected
QUESTION = 520, 190  # something to answer, and where its text starts
QUESTION_TEXT = 196
QUESTION_MS = 45_000
HOLD_MS = 1600
CARD_MS = 4200


def _pactl(*args: str) -> str:
    try:
        return subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def razer_audio_present() -> bool:
    """Any Razer output or microphone known to PipeWire (USB dongle or RazerHub's own virtual nodes)."""
    out = _pactl("list", "short", "sinks") + _pactl("list", "short", "sources")
    return "Razer" in out or "razerhub_" in out


def read_state() -> dict:
    vol = re.findall(r"(\d+)%", _pactl("get-sink-volume", "@DEFAULT_SINK@"))
    muted = "yes" in _pactl("get-sink-mute", "@DEFAULT_SINK@")
    mic_muted = "yes" in _pactl("get-source-mute", "@DEFAULT_SOURCE@")
    sink = _pactl("get-default-sink").strip()
    name = ""
    for block in _pactl("list", "sinks").split("Sink #"):
        if f"Name: {sink}" in block:
            m = re.search(r"Description: (.+)", block)
            name = m.group(1).strip() if m else ""
    return {"volume": int(vol[0]) if vol else 0, "muted": muted, "mic_muted": mic_muted, "name": name}


class Watcher(QObject):
    changed = Signal(dict, str)  # state, what changed: "volume" | "mic"

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        last = read_state()
        proc = subprocess.Popen(["pactl", "subscribe"], stdout=subprocess.PIPE, text=True)
        for line in proc.stdout:
            if "'change'" not in line or not (" sink " in line or " source " in line or "server" in line):
                continue
            st = read_state()
            if (st["volume"], st["muted"]) != (last["volume"], last["muted"]):
                self.changed.emit(st, "volume")
            elif st["mic_muted"] != last["mic_muted"]:
                self.changed.emit(st, "mic")
            last = st


class DpiNotices(QObject):
    """Turns the mouse's DPI announcements into {name, dpi, stages} for the panel."""

    changed = Signal(dict)

    def __init__(self):
        super().__init__()
        self.mice: dict[int, tuple[str, list[int]]] = {}  # product id -> name, DPI stages
        self.watcher = DpiWatcher(self._announced)

    def start(self):
        threading.Thread(target=self._load, daemon=True).start()
        self.watcher.start()

    def _load(self):
        try:
            from .. import direct

            for d in direct.manager().devices:
                if d.type == "mouse" and d.has("dpi_stages"):
                    self.mice[d._pid] = (re.sub(r" \((Wired|Wireless)\)$", "", d.name), [x for x, _ in d.dpi_stages[1]])
        except Exception:
            pass  # without OpenRazer the panel still shows the figure

    def _announced(self, product_id: int, x: int, y: int):
        if not profiles.setting("dpi_osd", True):
            return
        name, stages = self.mice.get(product_id, ("Razer mouse", []))
        stages = stages_for(name) or stages
        self.changed.emit({"name": name, "dpi": x, "stages": stages})
        if x not in stages:  # stages were edited since they were read
            self._load()
            name, fresh = self.mice.get(product_id, (name, []))
            if x in fresh:
                self.changed.emit({"name": name, "dpi": x, "stages": fresh})


def draw_panel(p: QPainter, panel: QRectF, glow: QColor) -> None:
    for i in range(8, 0, -1):  # soft outer glow
        c = QColor(glow)
        c.setAlpha(int(5 + (8 - i) * 2.2))
        p.setPen(QPen(c, i * 1.3))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(panel, 16, 16)
    bg = QLinearGradient(panel.topLeft(), panel.bottomLeft())
    bg.setColorAt(0, QColor(24, 24, 24, 245))
    bg.setColorAt(1, QColor(8, 8, 8, 245))
    p.setBrush(bg)
    edge = QColor(glow)
    edge.setAlpha(170)
    p.setPen(QPen(edge, 1.2))
    p.drawRoundedRect(panel, 16, 16)


def place(widget: QWidget, lift: int = 0) -> None:
    """Centered near the bottom of the main screen."""
    g = QGuiApplication.primaryScreen().availableGeometry()
    widget.move(g.center().x() - widget.width() // 2, g.bottom() - widget.height() - 110 - lift)


class Progress(QWidget):
    """Stays on screen, above the other popups, while a device must not be unplugged."""

    COLORS = {"running": ACCENT, "done": ACCENT, "failed": QColor("#d63c2c")}
    STAYS = {"running": 60_000, "done": 6000, "failed": 15_000}  # running: only if RazerHub stopped telling

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowDoesNotAcceptFocus | Qt.X11BypassWindowManagerHint | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFixedSize(*QUESTION)
        self.msg: dict = {}
        self.timer = QTimer(self, singleShot=True, timeout=self.hide)

    def tell(self, msg: dict) -> None:
        self.msg = {**msg, "percent": max(0, min(100, int(msg.get("percent", 0))))}
        if not self.isVisible():
            place(self, 190)
            self.show()
        self.update()
        self.timer.start(self.STAYS.get(msg.get("state"), 6000))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        panel = QRectF(10, 10, self.width() - 20, self.height() - 20)
        state, percent = self.msg.get("state"), self.msg.get("percent", 0)
        color = self.COLORS.get(state, ACCENT)
        draw_panel(p, panel, color)
        p.save()
        p.translate(panel.left() + 8, panel.top() + 24)
        p.scale(0.42, 0.42)
        draw_filling(p, self.msg.get("device", ""), percent / 100, color.getRgb()[:3])
        p.restore()
        x0, width = float(QUESTION_TEXT), self.width() - QUESTION_TEXT - 28
        small = QFont(self.font())
        small.setPointSizeF(9)
        p.setFont(small)
        p.setPen(QColor("#9a9a9a"))
        p.drawText(QRectF(x0, 26, width - 96, 18), Qt.AlignLeft | Qt.AlignVCenter, self.msg.get("about", ""))
        if state == "running":
            p.setFont(display_font(24, QFont.Bold))
            p.setPen(QColor("#f2f2f2"))
            p.drawText(QRectF(x0 + width - 96, 26, 96, 42), Qt.AlignRight | Qt.AlignVCenter, f"{percent}%")
        p.setFont(display_font(15))
        p.setPen(QColor("#f2f2f2"))
        room = int(width - (100 if state == "running" else 0))
        p.drawText(QRectF(x0, 44, room, 26), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(self.msg.get("title", ""), Qt.ElideRight, room))
        bar = QRectF(x0, 82, width, 10)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 26))
        p.drawRoundedRect(bar, 5, 5)
        if percent:
            p.setBrush(color)
            p.drawRoundedRect(QRectF(bar.left(), bar.top(), max(10.0, width * percent / 100), bar.height()), 5, 5)
        p.setFont(display_font(12.5))
        p.setPen({"running": QColor(WARN), "failed": QColor("#e08a7e")}.get(state, QColor("#d0d4cf")))
        p.drawText(QRectF(x0, 104, width, 56), Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, self.msg.get("text", ""))


class Question(QWidget):
    """The one popup that can be clicked: it says something about a device and offers what to do.

    Unanswered, it goes away by itself. It never takes the keyboard, so typing elsewhere cannot answer it.
    """

    answered = Signal(str)  # what the chosen button stands for
    STYLE = f"""
        QPushButton {{ background: #232623; color: #eceeeb; border: 1px solid #343834; border-radius: 4px;
                       padding: 6px 16px; font-size: 10pt; }}
        QPushButton:hover {{ border-color: #969c95; }}
        QPushButton#primary {{ background: {ACCENT.name()}; color: #000000; border-color: {ACCENT.name()}; font-weight: 600; }}
        QPushButton#primary:hover {{ background: #5fe747; }}"""

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowDoesNotAcceptFocus | Qt.X11BypassWindowManagerHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFixedSize(*QUESTION)
        self.setStyleSheet(self.STYLE)
        self.queue: list[dict] = []
        self.msg: dict = {}
        self.line = QHBoxLayout()
        self.line.setSpacing(8)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(QUESTION_TEXT, 0, 28, 26)
        lay.addStretch(1)
        lay.addLayout(self.line)
        self.timer = QTimer(self, singleShot=True, interval=QUESTION_MS, timeout=self._next)

    def ask(self, msg: dict) -> None:
        if msg not in (self.msg, *self.queue):
            self.queue.append(msg)
        if not self.isVisible():
            self._next()

    def _next(self) -> None:
        while self.line.count():
            if w := self.line.takeAt(0).widget():
                w.hide()
                w.deleteLater()
        self.msg = self.queue.pop(0) if self.queue else {}
        if not self.msg:
            return self.hide()
        for i, (text, answer) in enumerate(self.msg.get("buttons", [])):
            b = QPushButton(text)
            b.setObjectName("" if i else "primary")
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(lambda _=False, a=answer: self._answer(a))
            self.line.addWidget(b)
        self.line.addStretch(1)
        place(self)
        self.show()
        self.update()
        self.timer.start()

    def _answer(self, answer: str) -> None:
        if answer:
            self.answered.emit(answer)
        self._next()

    def enterEvent(self, _):
        self.timer.stop()  # somebody is reading it

    def leaveEvent(self, _):
        self.timer.start()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        panel = QRectF(10, 10, self.width() - 20, self.height() - 20)
        draw_panel(p, panel, ACCENT)
        p.save()
        p.translate(panel.left() + 8, panel.top() + 24)
        p.scale(0.42, 0.42)
        DRAWINGS.get(self.msg.get("device"), DRAWINGS["accessory"])(p, Lamps({"main": Light("static", (68, 214, 44))}, 0.0))
        p.restore()
        x0, width = float(QUESTION_TEXT), self.width() - QUESTION_TEXT - 28
        small = QFont(self.font())
        small.setPointSizeF(9)
        p.setFont(small)
        p.setPen(QColor("#9a9a9a"))
        p.drawText(QRectF(x0, 26, width, 18), Qt.AlignLeft | Qt.AlignVCenter, self.msg.get("about", ""))
        p.setFont(display_font(15))
        p.setPen(QColor("#f2f2f2"))
        p.drawText(QRectF(x0, 44, width, 26), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(self.msg.get("title", ""), Qt.ElideRight, int(width)))
        p.setFont(small)
        p.setPen(QColor("#d0d4cf"))
        p.drawText(QRectF(x0, 74, width, 52), Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, self.msg.get("text", ""))


class Osd(QWidget):
    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowDoesNotAcceptFocus | Qt.X11BypassWindowManagerHint
                         | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFixedSize(W, H)
        self.shown_value = 0.0  # animated level 0..100
        self.target = 0
        self.muted = False
        self.mode = "volume"
        self.title = ""
        self.phase = 0.0  # shimmer position
        self.text = ""
        self.dpi, self.stages = 0, []
        self.color = QColor(ACCENT)
        self.logo = QPixmap(str(ASSETS / "icons" / "razerhub-64.png"))

        self.level_anim = QVariantAnimation(self, duration=260, easingCurve=QEasingCurve.OutCubic)
        self.level_anim.valueChanged.connect(self._set_level)
        self.fade = QPropertyAnimation(self, b"windowOpacity", self)
        self.hide_timer = QTimer(self, singleShot=True, timeout=self._fade_out)
        self.shimmer = QTimer(self, interval=16, timeout=self._tick)

    def _set_level(self, v):
        self.shown_value = float(v)
        self.update()

    def _tick(self):
        self.phase = (self.phase + 0.018) % 1.6
        self.update()

    def _place(self):
        self.setFixedSize(*(CARD if self.mode == "device" else (W, H)))
        place(self)

    def show_notice(self, msg: dict):
        self.mode = "notice"
        self.muted = False
        self.title = msg.get("title") or "RazerHub"
        self.text = msg.get("text") or ""
        c = msg.get("color")
        self.color = QColor(*c[:3]) if c else QColor(ACCENT)
        self.phase = 0.0
        self._appear()

    def show_dpi(self, msg: dict):
        self.mode = "dpi"
        self.muted = False
        self.title, self.dpi, self.stages = msg["name"], msg["dpi"], msg["stages"]
        self._appear()

    def show_device(self, msg: dict):
        self.mode = "device"
        self.muted = False
        self.device = msg
        self.title = msg.get("title") or "Razer device"
        self.lights = {zone: Light(e, tuple(c), tuple(c2) if c2 else None, b)
                       for zone, (e, c, c2, b) in (msg.get("lights") or {}).items()}
        self._appear()

    def _appear(self):
        if self.width() != (CARD if self.mode == "device" else (W, H))[0]:
            self._place()
        if not self.isVisible() or self.fade.endValue() == 0.0:
            self._place()
            self.fade.stop()
            self.fade.setDuration(140)
            self.fade.setStartValue(self.windowOpacity() if self.isVisible() else 0.0)
            self.fade.setEndValue(1.0)
            self.show()
            self.fade.start()
        self.shimmer.start()
        self.hide_timer.start(CARD_MS if self.mode == "device" else HOLD_MS + (600 if self.mode == "notice" else 0))

    def show_state(self, st: dict, what: str):
        self.mode = what
        self.title = st["name"] or tr("Audio output")
        if what == "mic":
            self.muted = st["mic_muted"]
            target = 0 if self.muted else 100
        else:
            self.muted = st["muted"]
            target = st["volume"]
        self.level_anim.stop()
        self.level_anim.setStartValue(self.shown_value if self.isVisible() else max(0, target - 15))
        self.level_anim.setEndValue(float(target))
        self.level_anim.start()
        self.target = target
        self._appear()

    def _fade_out(self):
        self.fade.stop()
        self.fade.setDuration(380)
        self.fade.setStartValue(self.windowOpacity())
        self.fade.setEndValue(0.0)
        self.fade.finished.connect(self._hidden)
        self.fade.start()

    def _hidden(self):
        self.fade.finished.disconnect(self._hidden)
        if self.fade.endValue() == 0.0:
            self.hide()
            self.shimmer.stop()

    # --- painting ---

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        panel = QRectF(10, 10, self.width() - 20, self.height() - 20)
        glow = self.color if self.mode == "notice" else ACCENT if not self.muted else QColor("#d63c2c")
        draw_panel(p, panel, glow)

        if self.mode == "notice":
            self._paint_notice(p, panel, glow)
            return
        if self.mode == "dpi":
            self._paint_dpi(p, panel)
            return
        if self.mode == "device":
            self._paint_device(p, panel)
            return
        self._draw_icon(p, QRectF(panel.left() + 16, panel.top() + 14, 44, 44), glow)

        # title + percentage
        p.setPen(QColor("#9a9a9a"))
        f = QFont(self.font())
        f.setPointSizeF(8.5)
        p.setFont(f)
        x0 = panel.left() + 74
        label = (tr("Microphone muted") if self.muted else tr("Microphone on")) if self.mode == "mic" else self.title
        p.drawText(QRectF(x0, panel.top() + 10, 210, 16), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(label, Qt.ElideRight, 210))
        p.setFont(display_font(16, QFont.Bold))
        p.setPen(QColor("#f2f2f2") if not self.muted else QColor("#d67a6e"))
        text = tr("MUTE") if self.muted else f"{round(self.shown_value)}%"
        if self.mode == "mic":
            text = tr("OFF") if self.muted else tr("ON")
        p.drawText(QRectF(panel.right() - 82, panel.top() + 6, 68, 30), Qt.AlignRight | Qt.AlignVCenter, text)

        self._draw_segments(p, QRectF(x0, panel.top() + 38, panel.right() - 16 - x0, 14), glow)

    def _paint_notice(self, p: QPainter, panel: QRectF, color: QColor):
        p.drawPixmap(QRectF(panel.left() + 14, panel.top() + 12, 48, 48).toRect(), self.logo)
        x0 = panel.left() + 74
        width = panel.right() - 16 - x0
        f = QFont(self.font())
        f.setPointSizeF(8.5)
        p.setFont(f)
        p.setPen(QColor("#9a9a9a"))
        p.drawText(QRectF(x0, panel.top() + 9, width, 16), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(self.title, Qt.ElideRight, int(width)))
        p.setFont(display_font(13.5))
        p.setPen(QColor("#f2f2f2"))
        p.drawText(QRectF(x0, panel.top() + 24, width, 22), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(self.text, Qt.ElideRight, int(width)))
        # light strip in the new color with a travelling highlight
        bar = QRectF(x0, panel.top() + 50, width, 6)
        p.setPen(Qt.NoPen)
        for k in (4, 3, 2, 1):
            g = QColor(color)
            g.setAlpha(18 * (5 - k))
            p.setBrush(g)
            p.drawRoundedRect(bar.adjusted(-k, -k, k, k), 4 + k, 4 + k)
        grad = QLinearGradient(bar.topLeft(), bar.topRight())
        head = max(0.0, min(1.0, self.phase - 0.3))
        base = QColor(color).darker(115)
        grad.setColorAt(0.0, base)
        grad.setColorAt(max(0.0, head - 0.12), base)
        grad.setColorAt(head, QColor(color).lighter(165))
        grad.setColorAt(min(1.0, head + 0.12), base)
        grad.setColorAt(1.0, base)
        p.setBrush(grad)
        p.drawRoundedRect(bar, 3, 3)

    def _paint_device(self, p: QPainter, panel: QRectF):
        need = self.device.get("need")
        p.save()
        p.translate(panel.left() + 8, panel.top() + 9)
        p.scale(0.42, 0.42)
        DRAWINGS.get(self.device.get("device"), DRAWINGS["accessory"])(p, Lamps(self.lights, time.monotonic()))
        p.restore()
        x0 = panel.left() + 188
        width = panel.right() - 18 - x0
        f = QFont(self.font())
        f.setPointSizeF(9)
        p.setFont(f)
        p.setPen(QColor("#9a9a9a"))
        p.drawText(QRectF(x0, panel.top() + 22, width, 18), Qt.AlignLeft | Qt.AlignVCenter,
                   tr("Detected") if need else tr("Connected"))
        p.setFont(display_font(15))
        p.setPen(QColor("#f2f2f2"))
        if p.fontMetrics().horizontalAdvance(self.title) > width:
            p.setFont(display_font(12))
        p.drawText(QRectF(x0, panel.top() + 42, width, 58), Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, self.title)
        p.setFont(display_font(11.5))
        battery = self.device.get("battery")
        line = QRectF(x0, panel.bottom() - 40, width, 20)
        if need:
            p.setPen(QColor(WARN))
            p.drawText(line, Qt.AlignLeft | Qt.AlignVCenter, need)
        elif battery is not None:
            p.setPen(QColor("#d67a6e") if battery <= 15 and not self.device.get("charging") else QColor(ACCENT))
            p.drawText(line, Qt.AlignLeft | Qt.AlignVCenter,
                       tr("Battery {battery}%, charging", battery=battery) if self.device.get("charging")
                       else tr("Battery {battery}%", battery=battery))

    def _paint_dpi(self, p: QPainter, panel: QRectF):
        draw_icon(p, "mouse", QRectF(panel.left() + 16, panel.top() + 14, 44, 44), ACCENT, 1.8)
        x0 = panel.left() + 74
        width = panel.right() - 16 - x0
        f = QFont(self.font())
        f.setPointSizeF(8.5)
        p.setFont(f)
        p.setPen(QColor("#9a9a9a"))
        p.drawText(QRectF(x0, panel.top() + 10, width - 100, 16), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(self.title, Qt.ElideRight, int(width - 100)))
        p.setFont(display_font(16, QFont.Bold))
        p.setPen(QColor("#f2f2f2"))
        p.drawText(QRectF(panel.right() - 126, panel.top() + 4, 112, 30), Qt.AlignRight | Qt.AlignVCenter,
                   f"{self.dpi} DPI")
        # the stages the button steps through, with the one now in use lit
        stages = self.stages or [self.dpi]
        if len(stages) > 5:  # the ones around it; all of them would not fit
            i = stages.index(self.dpi) if self.dpi in stages else 0
            first = max(0, min(i - 2, len(stages) - 5))
            stages = stages[first : first + 5]
        gap = 4.0
        w = (width - gap * (len(stages) - 1)) / len(stages)
        p.setFont(display_font(9.5))
        active = stages.index(self.dpi) if self.dpi in stages else -1
        for i, dpi in enumerate(stages):
            box = QRectF(x0 + i * (w + gap), panel.top() + 37, w, 19)
            p.setPen(Qt.NoPen)
            if i == active:
                for k in (3, 2, 1):
                    halo = QColor(ACCENT)
                    halo.setAlpha(30)
                    p.setBrush(halo)
                    p.drawRoundedRect(box.adjusted(-k, -k, k, k), 3 + k, 3 + k)
            p.setBrush(ACCENT if i == active else QColor(255, 255, 255, 24))
            p.drawRoundedRect(box, 3, 3)
            p.setPen(QColor("#000000") if i == active else QColor("#b4b9b3"))
            if self.stages:
                p.drawText(box, Qt.AlignCenter, str(dpi))

    def _draw_segments(self, p: QPainter, r: QRectF, color: QColor):
        gap = 3.0
        seg_w = (r.width() - gap * (SEGMENTS - 1)) / SEGMENTS
        level = 0 if self.muted else self.shown_value / 100 * SEGMENTS
        for i in range(SEGMENTS):
            x = r.left() + i * (seg_w + gap)
            seg = QRectF(x, r.top(), seg_w, r.height())
            fill = max(0.0, min(1.0, level - i))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 22))
            p.drawRoundedRect(seg, 2.5, 2.5)
            if fill <= 0:
                continue
            t = i / (SEGMENTS - 1)
            c = QColor.fromHsvF(max(0.0, (0.33 - 0.06 * t)), 0.80 - 0.25 * t, 0.70 + 0.30 * t) if not self.muted else color
            # shimmer: a bright band travelling across the lit segments
            boost = math.exp(-((t - (self.phase - 0.3)) ** 2) / 0.006)
            lit = QColor(c).lighter(100 + int(70 * boost))
            for k in (3, 2, 1):  # per-segment glow
                g = QColor(lit)
                g.setAlpha(int(28 * fill / k))
                p.setBrush(g)
                p.drawRoundedRect(seg.adjusted(-k * 1.5, -k * 1.5, k * 1.5, k * 1.5), 4, 4)
            lit.setAlphaF(0.35 + 0.65 * fill)
            p.setBrush(lit)
            p.drawRoundedRect(QRectF(seg.left(), seg.top(), seg_w * (1 if fill >= 1 else max(fill, 0.25)), seg.height()), 2.5, 2.5)

    def _draw_icon(self, p: QPainter, r: QRectF, color: QColor):
        p.save()
        p.translate(r.topLeft())
        s = r.width() / 24.0
        p.scale(s, s)
        pen = QPen(color, 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        if self.mode == "mic":
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(9, 3, 6, 11), 3, 3)
            path = QPainterPath(QPointF(6, 11))
            path.cubicTo(6, 18, 18, 18, 18, 11)
            p.drawPath(path)
            p.drawLine(QPointF(12, 17), QPointF(12, 21))
            if self.muted:
                p.drawLine(QPointF(4, 4), QPointF(20, 20))
            p.restore()
            return
        body = QPainterPath()
        body.moveTo(3, 9)
        body.lineTo(7, 9)
        body.lineTo(12, 5)
        body.lineTo(12, 19)
        body.lineTo(7, 15)
        body.lineTo(3, 15)
        body.closeSubpath()
        p.setPen(pen)
        fillc = QColor(color)
        fillc.setAlpha(60)
        p.setBrush(fillc)
        p.drawPath(body)
        p.setBrush(Qt.NoBrush)
        if self.muted:
            p.drawLine(QPointF(15.5, 9.5), QPointF(20.5, 14.5))
            p.drawLine(QPointF(20.5, 9.5), QPointF(15.5, 14.5))
        else:
            waves = 0 if self.shown_value < 1 else 1 if self.shown_value < 34 else 2 if self.shown_value < 67 else 3
            for k in range(waves):
                rad = 3.5 + k * 3.2
                p.drawArc(QRectF(12 - rad + 1.5, 12 - rad, 2 * rad, 2 * rad), -50 * 16, 100 * 16)
        p.restore()


DEMO_DEVICES = [
    {"device": "headset", "title": "Razer Barracuda X Chroma", "battery": 82, "lights": {"main": ("wave", (0, 255, 0), None, 1.0)}},
    {"device": "keyboard", "title": "Razer Huntsman V2", "lights": {"main": ("spectrum", (0, 255, 0), None, 1.0)}},
    {"device": "mouse", "title": "Razer DeathAdder V2", "need": tr("Needs OpenRazer")},
]


DEMO_QUESTION = {
    "device": "mouse", "about": tr("New firmware from Razer"), "title": "Razer Basilisk V3 Pro",
    "text": tr("Version 3.00.01 is out and this one has 2.50.03. Do you want to update it? You will see the risks "
               "first."),
    "buttons": [[tr("Update..."), "demo"], [tr("Not now"), ""]]}


DEMO_PROGRESS = {
    "device": "mouse", "about": tr("Updating the mouse"), "title": "Razer Basilisk V3 Pro", "percent": 0, "state": "running",
    "text": tr("Do not unplug it and do not turn off the computer.")}


def main(argv=None) -> None:
    if os.environ.get("XDG_SESSION_TYPE") == "wayland" and "QT_QPA_PLATFORM" not in os.environ:
        os.environ["QT_QPA_PLATFORM"] = "xcb"  # XWayland: lets us position an overlay window
    app = QApplication(sys.argv[:1])
    app.setApplicationName("RazerHub OSD")
    app.setQuitOnLastWindowClosed(False)
    load_fonts()
    osd = Osd()
    question, progress = Question(), Progress()
    if argv and "--demo" in argv:
        steps = [10, 25, 40, 55, 70, 85, 100, 60, 30]
        for i, v in enumerate(steps):
            QTimer.singleShot(400 + i * 450, lambda v=v: osd.show_state({"volume": v, "muted": False, "mic_muted": False, "name": "Razer Barracuda X Chroma"}, "volume"))
        QTimer.singleShot(400 + len(steps) * 450, lambda: osd.show_state({"volume": 30, "muted": True, "mic_muted": False, "name": "Razer Barracuda X Chroma"}, "volume"))
        end = 400 + len(steps) * 450 + 1200
        stages = [400, 800, 1600, 3200, 6400]
        for i, dpi in enumerate(stages):
            QTimer.singleShot(end + i * 600, lambda d=dpi: osd.show_dpi({"name": "Razer Basilisk V3 Pro", "dpi": d, "stages": stages}))
        end += len(stages) * 600 + 1400
        for i, msg in enumerate(DEMO_DEVICES):
            QTimer.singleShot(end + i * 2600, lambda m=msg: osd.show_device(m))
        end += len(DEMO_DEVICES) * 2600 + 2600
        QTimer.singleShot(end, lambda: question.ask(DEMO_QUESTION))
        for i in range(101):
            QTimer.singleShot(end + 9000 + i * 60, lambda i=i: progress.tell(
                {**DEMO_PROGRESS, "percent": i, **({"state": "done", "text":
                                                    tr("It has version 3.00.01 now.")} if i == 100
                                                   else {})}))
        QTimer.singleShot(end + 19_000, app.quit)
        sys.exit(app.exec())  # leave the socket to the display that is really running
    else:
        # While a Razer audio device is connected only RazerHub's popup is shown: the desktop's own
        # volume OSD is hidden (and put back when the device goes away or this process ends).
        from .. import desktop_osd

        active = {"on": False}

        def sync_desktop_osd():
            present = razer_audio_present()
            if present != active["on"]:
                (desktop_osd.suppress if present else desktop_osd.restore)()
                active["on"] = present

        desktop_osd.restore()  # undo anything left behind by a crash
        sync_desktop_osd()
        sync = QTimer(app, interval=5000, timeout=sync_desktop_osd)
        sync.start()
        app.aboutToQuit.connect(desktop_osd.restore)
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, lambda *_: app.quit())
        heartbeat = QTimer(app, interval=500, timeout=lambda: None)  # lets Python handle signals
        heartbeat.start()

        w = Watcher()
        w.changed.connect(lambda st, what: osd.show_state(st, what) if active["on"] else None)
        w.start()
        dpi = DpiNotices()
        dpi.changed.connect(osd.show_dpi)
        dpi.start()
    path = socket_path()
    QLocalServer.removeServer(path)
    server = QLocalServer(app)
    server.listen(path)

    def on_connection():
        conn = server.nextPendingConnection()

        def read():
            while conn.canReadLine():
                try:
                    msg = json.loads(bytes(conn.readLine()).decode())
                    {"device": osd.show_device, "question": question.ask,
                     "progress": progress.tell}.get(msg.get("kind"), osd.show_notice)(msg)
                except (ValueError, TypeError, AttributeError):
                    pass

        conn.readyRead.connect(read)
        conn.disconnected.connect(conn.deleteLater)

    server.newConnection.connect(on_connection)

    def answered(answer: str):
        from .app import signal_running_instance

        signal_running_instance(answer.encode())

    question.answered.connect(answered)
    sys.exit(app.exec())


if __name__ == "__main__":
    main(sys.argv[1:])
