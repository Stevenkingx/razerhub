"""Vector drawings: each kind of device wearing its current lighting, and the interface's line icons.

The drawings are generic (no Razer artwork or logos). Their lights follow the effect, colors and
brightness the device is set to, so the picture answers "what does it look like now?". When RazerHub
draws the effect itself (see lighting.py) they wear the very colors last sent to the device.
"""
from __future__ import annotations

import colorsys
import math
import time
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import QSizePolicy, QWidget

from ..devices.base import Device
from ..lighting import ENGINE
from .theme import ACCENT, TEXT

Color = tuple[int, int, int]
STILL = {"off", "static"}


# ----------------------------------------------------------------------------- lighting

@dataclass(frozen=True)
class Light:
    effect: str = "off"  # one of the names in light_name()
    color: Color = (68, 214, 44)
    color2: Color | None = None
    brightness: float = 1.0

    @property
    def animated(self) -> bool:
        return self.effect not in STILL and self.brightness > 0


def light_name(label: str) -> str:
    """Effect as listed by a device ("Spectrum cycling", "Starlight (2 colors)") -> how to draw it."""
    low = label.lower()
    if "random" in low:
        return "breathing random" if "breath" in low else "starlight random" if "star" in low else "ripple"
    for name in ("off", "static", "breathing", "spectrum", "wave", "wheel", "starlight", "fire", "audio",
                 "ambient", "reactive", "ripple"):
        if name in low:
            return name
    return "static"


def _hsv(h: float, v: float = 1.0) -> Color:
    return tuple(int(c * 255) for c in colorsys.hsv_to_rgb(h % 1, 1, v))


def _noise(*seed: int) -> float:
    n = 0
    for s in seed:
        n = (n * 1103515245 + s * 12345 + 0x5BD1E995) & 0x7FFFFFFF
    n ^= n >> 13
    return ((n * 60493) & 0xFFFF) / 0xFFFF


def shade(light: Light, u: float, i: int, t: float) -> Color:
    """Color of LED `i`, placed at `u` (0..1) along the device, `t` seconds in."""
    e, c, c2 = light.effect, light.color, light.color2 or light.color
    k = 1.0
    if e == "off":
        return (0, 0, 0)
    if e == "spectrum":
        c = _hsv(t * 0.09)
    elif e == "wave":
        c = _hsv(t * 0.25 - u)
    elif e == "wheel":
        c = _hsv(t * 0.3 + u)
    elif e.startswith("breathing"):
        cycle, phase = divmod(t / 4.0, 1.0)
        c = _hsv(_noise(int(cycle), 7)) if "random" in e else (c2 if int(cycle) % 2 else c)
        k = (1 - math.cos(phase * 2 * math.pi)) / 2
    elif e.startswith("starlight"):
        life = 1.8
        cycle, phase = divmod(t / life + _noise(i, 3), 1.0)
        lit = _noise(i, int(cycle), 11) < 0.4
        c = _hsv(_noise(i, int(cycle))) if "random" in e else (c2 if _noise(i, int(cycle), 5) < 0.5 else c)
        k = math.sin(phase * math.pi) if lit else 0.0
    elif e == "fire":
        step, f = divmod(t * 7 + _noise(i, 2), 1.0)
        heat = _noise(i, int(step)) * (1 - f) + _noise(i, int(step) + 1) * f
        c, k = (255, int(40 + 130 * heat), 0), 0.25 + 0.75 * heat
    elif e == "audio":
        level = 0.55 + 0.25 * math.sin(t * 5.1) + 0.2 * math.sin(t * 8.3)
        c = tuple(int(a + (b - a) * u) for a, b in zip(c, c2))
        k = max(0.06, min(1.0, (level - u) * 6))
    elif e == "ambient":
        c = _hsv(0.55 + 0.12 * math.sin(t * 0.5 + u * 3), 0.9)
    elif e in ("reactive", "ripple"):
        k = 0.12 + 0.88 * math.exp(-((u - (t * 0.45) % 1.4 + 0.2) ** 2) / 0.012)
    k *= light.brightness
    return tuple(int(v * k) for v in c)


class Lamps:
    """Color of each light of a drawing: as sent to the device when known, otherwise worked out."""

    def __init__(self, lights: dict[str, Light], t: float, frame: list[Color] | None = None,
                 device: Device | None = None):
        self.lights, self.t, self.frame, self.device = lights, t, frame, device

    def at(self, zone: str, u: float, i: int = 0, row: int = 0) -> Color:
        light = self.lights.get(zone) or self.lights.get("main") or Light()
        if self.frame:
            led = self.device.led_at(zone, u, row)
            if led is not None and led < len(self.frame):
                return tuple(int(v * light.brightness) for v in self.frame[led])
        return shade(light, u, i, self.t)


def _value(device: Device, fid: str, default=None):
    try:
        v = device.feature(fid).read()
        return default if v is None else v
    except Exception:
        return default


def read_lights(device: Device) -> dict[str, Light]:
    """Current lighting per zone: "main", plus "logo" / "scroll_wheel" when those were set separately."""
    if device.kind == "webcam":
        return {}
    lights = {}
    for zone, prefix in (("main", ""), ("logo", "logo_"), ("scroll_wheel", "scroll_wheel_")):
        if zone != "main" and zone not in getattr(device, "own_zones", ()):
            continue
        effect = _value(device, f"{prefix}effect")
        if effect is None:
            continue
        label = device.feature(f"{prefix}effect").options.get(effect, "static")
        lights[zone] = Light(light_name(label), tuple(_value(device, f"{prefix}color", (68, 214, 44))),
                             tuple(_value(device, "color2", (0, 0, 255))) if zone == "main" and _shows(device, "color2", effect)
                             else None, int(_value(device, f"{prefix}brightness", 100)) / 100)
    return lights


def _shows(device: Device, fid: str, effect) -> bool:
    try:
        dep = device.feature(fid).depends_on
        return dep is None or effect in dep[1]
    except (KeyError, TypeError):
        return False


# ----------------------------------------------------------------------------- device drawings (400 x 300)

OUTLINE = QColor("#4a4f49")
DETAIL = QColor("#0b0c0b")


def _body(p: QPainter, path: QPainterPath, top: str = "#343934", bottom: str = "#161816") -> None:
    r = path.boundingRect()
    g = QLinearGradient(r.topLeft(), r.bottomLeft())
    g.setColorAt(0, QColor(top))
    g.setColorAt(1, QColor(bottom))
    p.setPen(QPen(OUTLINE, 1.4))
    p.setBrush(g)
    p.drawPath(path)


def _glow_line(p: QPainter, path: QPainterPath, color_at, width: float, samples: int = 72, reach: float = 20) -> None:
    """Strokes `path` with a color that varies along it, plus light spilling around it."""
    pts = [path.pointAtPercent(min(1.0, k / samples)) for k in range(samples + 1)]
    cols = [QColor(*color_at((k + 0.5) / samples)) for k in range(samples)]
    p.setPen(Qt.NoPen)
    spacing = path.length() / samples
    for k in range(samples):
        if not (cols[k].red() or cols[k].green() or cols[k].blue()):
            continue
        halo = QRadialGradient(pts[k], reach)
        for stop, alpha in ((0, 60), (0.45, 22), (1, 0)):
            c = QColor(cols[k])
            c.setAlpha(int(alpha * min(1.0, spacing / 8)))
            halo.setColorAt(stop, c)
        p.setBrush(halo)
        p.drawEllipse(pts[k], reach, reach)
    p.setBrush(Qt.NoBrush)
    for k in range(samples):
        dark = not (cols[k].red() or cols[k].green() or cols[k].blue())
        p.setPen(QPen(QColor("#242724") if dark else cols[k], width, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(pts[k], pts[k + 1])


def _glow_shape(p: QPainter, path: QPainterPath, color: Color) -> None:
    c = QColor(*color)
    if not any(color):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#242724"))
        p.drawPath(path)
        return
    for w, alpha in ((12, 28), (6, 60)):
        g = QColor(c)
        g.setAlpha(alpha)
        p.setPen(QPen(g, w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
    p.setPen(Qt.NoPen)
    p.setBrush(c)
    p.drawPath(path)


def _rounded(x, y, w, h, r) -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(QRectF(x, y, w, h), r, r)
    return path


def _mouse(p: QPainter, lamps: Lamps) -> None:
    shell = QPainterPath(QPointF(200, 20))
    shell.cubicTo(240, 20, 262, 40, 266, 92)
    shell.cubicTo(269, 130, 262, 158, 262, 190)
    shell.cubicTo(262, 246, 240, 280, 200, 280)
    shell.cubicTo(158, 280, 136, 250, 134, 214)
    shell.cubicTo(133, 196, 112, 190, 113, 172)
    shell.cubicTo(114, 154, 133, 142, 134, 112)
    shell.cubicTo(135, 48, 158, 20, 200, 20)
    _glow_line(p, shell, lambda u: lamps.at("main", u, int(u * 11)), 7)
    _body(p, shell)
    p.setPen(QPen(DETAIL, 2.4))
    p.setBrush(Qt.NoBrush)
    p.drawLine(QPointF(200, 21), QPointF(200, 46))
    seam = QPainterPath(QPointF(136, 128))
    seam.cubicTo(166, 146, 176, 150, 188, 150)
    seam.moveTo(212, 150)
    seam.cubicTo(226, 150, 240, 146, 266, 126)
    p.drawPath(seam)
    p.setPen(QPen(OUTLINE, 1.2))
    p.setBrush(DETAIL)
    p.drawPath(_rounded(186, 44, 28, 116, 13))
    _glow_shape(p, _rounded(191, 54, 18, 46, 7), lamps.at("scroll_wheel", 0.1, 1))
    p.setPen(QPen(QColor(0, 0, 0, 90), 1.5))
    for y in range(60, 98, 6):
        p.drawLine(QPointF(192, y), QPointF(208, y))
    p.setPen(QPen(OUTLINE, 1.1))
    p.setBrush(QColor("#2b2f2b"))
    p.drawPath(_rounded(193, 110, 14, 16, 4))
    p.drawPath(_rounded(193, 132, 14, 16, 4))
    side = QPainterPath()
    for y, h in ((108, 30), (142, 28)):
        side.addPath(_rounded(133, y, 8, h, 3))
    p.drawPath(side)
    p.save()
    p.translate(200, 226)
    _glow_shape(p, _hub_mark(26), lamps.at("logo", 0.5, 5))
    p.restore()


def _hub_mark(s: float) -> QPainterPath:
    """RazerHub's H, centred on the origin, `s` units tall."""
    k = s / 160
    path = QPainterPath()
    for x in (-78, 38):
        path.addRect(QRectF(x * k, -80 * k, 40 * k, 160 * k))
    path.addRect(QRectF(-40 * k, -20 * k, 80 * k, 40 * k))
    return path


# Key widths per row in key units; negative numbers are gaps. 22.5 units wide.
KEY_ROWS = [
    [1, -1, 1, 1, 1, 1, -.5, 1, 1, 1, 1, -.5, 1, 1, 1, 1, -.25, 1, 1, 1, -.25, 1, 1, 1, 1],
    [1] * 13 + [2, -.25, 1, 1, 1, -.25, 1, 1, 1, 1],
    [1.5] + [1] * 12 + [1.5, -.25, 1, 1, 1, -.25, 1, 1, 1, 1],
    [1.75] + [1] * 11 + [2.25, -3.5, 1, 1, 1, 1],
    [2.25] + [1] * 10 + [2.75, -1.25, 1, -1.25, 1, 1, 1, 1],
    [1.25, 1.25, 1.25, 6.25, 1.25, 1.25, 1.25, 1.25, -.25, 1, 1, 1, -.25, 2, 1, 1],
]


def _keyboard(p: QPainter, lamps: Lamps) -> None:
    _body(p, _rounded(14, 84, 372, 132, 9), "#2a2e2a", "#131513")
    unit, x0 = 360 / 22.5, 20.0
    index = 0
    for r, row in enumerate(KEY_ROWS):
        x, y = x0, 92 + r * 19.6 + (3 if r else 0)
        for w in row:
            if w > 0:
                key = QRectF(x + 1, y, w * unit - 2, 16)
                u = (key.center().x() - x0) / 360
                c = QColor(*lamps.at("main", u, index, r))
                lit = max(c.red(), c.green(), c.blue())
                if lit:
                    glow = QColor(c)
                    glow.setAlpha(80)
                    p.setPen(QPen(glow, 3.4))
                    p.setBrush(Qt.NoBrush)
                    p.drawRoundedRect(key, 3, 3)
                p.setPen(QPen(c if lit else OUTLINE, 1.1))
                p.setBrush(QColor("#0f110f"))
                p.drawRoundedRect(key, 2.6, 2.6)
                p.setPen(Qt.NoPen)
                p.setBrush(c if lit else QColor("#2b2f2b"))
                p.drawRoundedRect(QRectF(key.center().x() - 1.8, y + 5.4, 3.6, 3.6), 1, 1)
                index += 1
            x += abs(w) * unit


def _headset(p: QPainter, lamps: Lamps) -> None:
    band = QPainterPath(QPointF(104, 168))
    band.cubicTo(96, 6, 304, 6, 296, 168)
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(OUTLINE, 21, Qt.SolidLine, Qt.FlatCap))
    p.drawPath(band)
    p.setPen(QPen(QColor("#262a26"), 18.4, Qt.SolidLine, Qt.FlatCap))
    p.drawPath(band)
    pad = QPainterPath(QPointF(138, 80))
    pad.cubicTo(166, 42, 234, 42, 262, 80)
    p.setPen(QPen(QColor("#0f110f"), 13, Qt.SolidLine, Qt.RoundCap))
    p.drawPath(pad)
    for side in (-1, 1):
        p.save()
        p.translate(200, 0)
        p.scale(side, 1)
        _body(p, _rounded(62, 146, 24, 96, 11), "#1c1f1c", "#0f110f")  # ear cushion
        cup = QPainterPath(QPointF(84, 138))
        cup.cubicTo(112, 138, 128, 158, 128, 194)
        cup.cubicTo(128, 230, 112, 250, 84, 250)
        cup.closeSubpath()
        _body(p, cup)
        strip = QPainterPath(QPointF(110, 162))
        strip.cubicTo(119, 180, 119, 208, 110, 226)
        _glow_line(p, strip, lambda u: lamps.at("main", u, int(u * 6)), 5, 24)
        p.restore()
    boom = QPainterPath(QPointF(92, 240))
    boom.cubicTo(100, 274, 132, 280, 160, 276)
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(OUTLINE, 5, Qt.SolidLine, Qt.RoundCap))
    p.drawPath(boom)
    _body(p, _rounded(156, 268, 26, 14, 7))


def _webcam(p: QPainter, lamps: Lamps) -> None:
    stand = QPainterPath(QPointF(172, 214))
    stand.lineTo(228, 214)
    stand.lineTo(240, 262)
    stand.lineTo(160, 262)
    stand.closeSubpath()
    _body(p, stand, "#222622", "#121412")
    _body(p, _rounded(134, 258, 132, 16, 7))
    disc = QPainterPath()
    disc.addEllipse(QPointF(200, 128), 96, 96)
    _body(p, disc)
    for r, col in ((74, "#0f110f"), (56, "#1d201d"), (44, "#060706")):
        p.setPen(QPen(OUTLINE, 1.1))
        p.setBrush(QColor(col))
        p.drawEllipse(QPointF(200, 128), r, r)
    glass = QRadialGradient(QPointF(188, 112), 46)
    glass.setColorAt(0, QColor("#4d6b74"))
    glass.setColorAt(0.45, QColor("#18262b"))
    glass.setColorAt(1, QColor("#050707"))
    p.setPen(Qt.NoPen)
    p.setBrush(glass)
    p.drawEllipse(QPointF(200, 128), 34, 34)
    p.setBrush(QColor(255, 255, 255, 150))
    p.drawEllipse(QPointF(187, 113), 6, 4.5)
    p.setBrush(QColor("#5b615a"))
    p.drawEllipse(QPointF(200, 62), 3, 3)


def _mousemat(p: QPainter, lamps: Lamps) -> None:
    mat = _rounded(48, 44, 304, 212, 16)
    _glow_line(p, mat, lambda u: lamps.at("main", 0.0), 5, 160)
    _body(p, _rounded(51, 47, 298, 206, 14), "#1f221f", "#141614")
    p.save()
    p.translate(312, 222)
    p.setOpacity(0.35)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(TEXT))
    p.drawPath(_hub_mark(22))
    p.restore()


def _microphone(p: QPainter, lamps: Lamps) -> None:
    p.setPen(QPen(OUTLINE, 9))
    p.drawLine(QPointF(200, 190), QPointF(200, 262))
    _body(p, _rounded(146, 256, 108, 16, 8))
    _body(p, _rounded(152, 28, 96, 176, 48))
    p.setPen(QPen(DETAIL, 2.2))
    for y in range(58, 126, 9):
        p.drawLine(QPointF(168, y), QPointF(232, y))
    ring = QPainterPath(QPointF(153, 142))
    ring.lineTo(247, 142)
    _glow_line(p, ring, lambda u: lamps.at("main", u, int(u * 6)), 4, 24)


def _speaker(p: QPainter, lamps: Lamps) -> None:
    for x in (92, 222):
        base = QPainterPath(QPointF(x + 4, 262))
        base.lineTo(x + 82, 262)
        _glow_line(p, base, lambda u: lamps.at("main", u, int(u * 6)), 5, 24)
        _body(p, _rounded(x, 44, 86, 212, 16))
        for y, r in ((104, 24), (186, 34)):
            p.setPen(QPen(OUTLINE, 1.2))
            p.setBrush(DETAIL)
            p.drawEllipse(QPointF(x + 43, y), r, r)
            p.setBrush(QColor("#262a26"))
            p.drawEllipse(QPointF(x + 43, y), r * 0.42, r * 0.42)


def _keypad(p: QPainter, lamps: Lamps) -> None:
    _body(p, _rounded(108, 36, 176, 236, 26), "#2a2e2a", "#131513")
    for i in range(20):
        r, c = divmod(i, 5)
        key = QRectF(122 + c * 30, 54 + r * 30, 25, 25)
        color = lamps.at("main", (c + 0.5) / 5, i, r)
        p.setPen(QPen(QColor(*color) if any(color) else OUTLINE, 1.4))
        p.setBrush(QColor("#0f110f"))
        p.drawRoundedRect(key, 4, 4)
    p.setPen(QPen(OUTLINE, 1.2))
    p.setBrush(DETAIL)
    p.drawPath(_rounded(124, 186, 120, 70, 14))
    p.drawEllipse(QPointF(268, 214), 15, 15)


def _accessory(p: QPainter, lamps: Lamps) -> None:
    edge = QPainterPath(QPointF(104, 208))
    edge.lineTo(296, 208)
    _glow_line(p, edge, lambda u: lamps.at("main", u, int(u * 11)), 6, 40)
    _body(p, _rounded(96, 92, 208, 112, 18))
    p.save()
    p.translate(200, 148)
    p.setOpacity(0.45)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(TEXT))
    p.drawPath(_hub_mark(34))
    p.restore()


DRAWINGS = {"mouse": _mouse, "keyboard": _keyboard, "headset": _headset, "webcam": _webcam, "mousemat": _mousemat,
            "microphone": _microphone, "speaker": _speaker, "keypad": _keypad, "accessory": _accessory}


def draw_filling(p: QPainter, kind: str, fraction: float, color: Color = (68, 214, 44)) -> None:
    """A device whose lights come on from the bottom up, as far as its update has got."""
    draw = DRAWINGS.get(kind, _accessory)
    draw(p, Lamps({}, 0.0))
    p.save()
    p.setClipRect(QRectF(0, 290 - 280 * max(0.0, min(1.0, fraction)), 400, 300))
    draw(p, Lamps({zone: Light("static", color) for zone in ("main", "logo", "scroll_wheel")}, 0.0))
    p.restore()


class DeviceArt(QWidget):
    """A device drawing whose lights run as long as it is on screen."""

    def __init__(self, kind: str, minimum: int = 120, device: Device | None = None):
        super().__init__()
        self.kind = kind
        self.device = device
        self.lights: dict[str, Light] = {}
        self.setMinimumSize(minimum * 4 // 3, minimum)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.timer = QTimer(self, interval=40, timeout=self.update)

    def set_lights(self, lights: dict[str, Light]) -> None:
        self.lights = lights
        self._sync()
        self.update()

    def _sync(self) -> None:
        if self.isVisible() and any(light.animated for light in self.lights.values()):
            self.timer.start()
        else:
            self.timer.stop()

    def showEvent(self, e):
        super().showEvent(e)
        self._sync()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.timer.stop()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        frame = ENGINE.frame(self.device.key) if self.device else None
        k = min(self.width() / 400, self.height() / 300)
        p.translate((self.width() - 400 * k) / 2, (self.height() - 300 * k) / 2)
        p.scale(k, k)
        DRAWINGS.get(self.kind, _accessory)(p, Lamps(self.lights, time.monotonic(), frame, self.device))


# ----------------------------------------------------------------------------- line icons (24 x 24)

def _icon_path(name: str) -> QPainterPath:
    q = QPainterPath()
    if name == "home":
        q.moveTo(4, 11.5)
        q.lineTo(12, 4.5)
        q.lineTo(20, 11.5)
        q.moveTo(6.2, 10)
        q.lineTo(6.2, 19.5)
        q.lineTo(17.8, 19.5)
        q.lineTo(17.8, 10)
    elif name == "mouse":
        q.addRoundedRect(QRectF(6.5, 3, 11, 18), 5.5, 5.5)
        q.moveTo(12, 7)
        q.lineTo(12, 10.5)
    elif name == "keyboard":
        q.addRoundedRect(QRectF(2.5, 6.5, 19, 11.5), 2, 2)
        for x in (6, 9, 12, 15, 18):
            q.moveTo(x - .1, 10)
            q.lineTo(x + .1, 10)
        q.moveTo(8, 14.5)
        q.lineTo(16, 14.5)
    elif name == "headset":
        q.moveTo(4.5, 15)
        q.cubicTo(3.5, 1.500, 20.5, 1.500, 19.5, 15)
        q.addRoundedRect(QRectF(3, 13.5, 4, 6.5), 1.6, 1.6)
        q.addRoundedRect(QRectF(17, 13.5, 4, 6.5), 1.6, 1.6)
    elif name == "webcam":
        q.addEllipse(QPointF(12, 10), 7, 7)
        q.addEllipse(QPointF(12, 10), 2.6, 2.6)
        q.moveTo(7.5, 20.5)
        q.lineTo(16.5, 20.5)
        q.moveTo(12, 17)
        q.lineTo(12, 20.5)
    elif name == "microphone":
        q.addRoundedRect(QRectF(8.5, 3, 7, 11.5), 3.5, 3.5)
        q.moveTo(5.5, 11.5)
        q.cubicTo(5.5, 19.8, 18.5, 19.8, 18.5, 11.5)
        q.moveTo(12, 17.8)
        q.lineTo(12, 21)
    elif name == "speaker":
        q.addRoundedRect(QRectF(6, 3, 12, 18), 2, 2)
        q.addEllipse(QPointF(12, 14.5), 3.4, 3.4)
        q.addEllipse(QPointF(12, 7.5), 1.2, 1.2)
    elif name == "keypad":
        q.addRoundedRect(QRectF(5, 3, 14, 18), 2.5, 2.5)
        for y in (7.5, 11.5):
            for x in (9, 12, 15):
                q.moveTo(x - .1, y)
                q.lineTo(x + .1, y)
        q.moveTo(9, 16.5)
        q.lineTo(15, 16.5)
    elif name == "accessory":
        q.addRoundedRect(QRectF(3.5, 7, 17, 10), 2.5, 2.5)
        q.moveTo(7.5, 12)
        q.lineTo(16.5, 12)
    elif name == "mousemat":
        q.addRoundedRect(QRectF(3, 5, 18, 14), 2.5, 2.5)
        q.moveTo(15, 15.500)
        q.lineTo(17.5, 15.500)
    elif name == "shield":
        q.moveTo(12, 3)
        q.lineTo(19, 5.8)
        q.cubicTo(19, 13, 17, 18, 12, 21)
        q.cubicTo(7, 18, 5, 13, 5, 5.8)
        q.closeSubpath()
        q.moveTo(8.8, 11.8)
        q.lineTo(11.2, 14.2)
        q.lineTo(15.400, 9.400)
    elif name == "settings":
        for y, x in ((7, 15), (12, 8.500), (17, 14)):
            q.moveTo(4, y)
            q.lineTo(x - 2, y)
            q.addEllipse(QPointF(x, y), 2, 2)
            q.moveTo(x + 2, y)
            q.lineTo(20, y)
    elif name == "refresh":
        q.arcMoveTo(QRectF(5, 5, 14, 14), 50)
        q.arcTo(QRectF(5, 5, 14, 14), 50, 285)
        q.moveTo(17.200, 3.600)
        q.lineTo(17, 7.400)
        q.lineTo(13.200, 7.200)
    elif name == "back":
        q.moveTo(14.5, 5.5)
        q.lineTo(8, 12)
        q.lineTo(14.5, 18.5)
    return q


def draw_icon(p: QPainter, name: str, rect: QRectF, color: QColor | str, width: float = 1.7) -> None:
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.translate(rect.topLeft())
    p.scale(rect.width() / 24, rect.height() / 24)
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.drawPath(_icon_path(name))
    p.restore()


def icon(name: str, color: str = TEXT, size: int = 24) -> QIcon:
    result = QIcon()
    for ratio in (1, 2):
        pm = QPixmap(QSize(size, size) * ratio)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        draw_icon(p, name, QRectF(0, 0, size * ratio, size * ratio), color)
        p.end()
        pm.setDevicePixelRatio(ratio)
        result.addPixmap(pm)
    return result


def effect_strip(p: QPainter, rect: QRectF, light: Light, t: float, cells: int = 12) -> None:
    """A row of small lamps showing an effect; used by the effect tiles."""
    gap = 2.0
    w = (rect.width() - gap * (cells - 1)) / cells
    p.setPen(Qt.NoPen)
    for i in range(cells):
        c = shade(light, (i + 0.5) / cells, i, t)
        p.setBrush(QColor(*c) if any(c) else QColor("#2f332e"))
        p.drawRoundedRect(QRectF(rect.left() + i * (w + gap), rect.top(), w, rect.height()), 1.5, 1.5)


ACCENT_RGB: Color = QColor(ACCENT).getRgb()[:3]
