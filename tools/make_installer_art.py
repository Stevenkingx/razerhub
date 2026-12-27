"""Draw the installer's device pictures (unlit and lit) with the same code as the application.

    QT_QPA_PLATFORM=offscreen python3 tools/make_installer_art.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from razerhub.gui.art import DRAWINGS, Lamps, Light  # noqa: E402

app = QApplication([])
out = ROOT / "installer" / "art"
for kind, draw in DRAWINGS.items():
    for name, light in (("off", Light("off")), ("on", Light("wave" if kind in ("keyboard", "keypad") else "static"))):
        image = QImage(800, 600, QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.transparent)
        p = QPainter(image)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(2, 2)
        draw(p, Lamps({zone: light for zone in ("", "main", "logo", "scroll_wheel")}, 0.6))
        p.end()
        image.save(str(out / f"{kind}-{name}.png"))
print(*sorted(DRAWINGS))
