"""Colors, type and the application style sheet."""
from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication

from .tray import ASSETS

BLACK = "#000000"      # rail and the stage the device stands on
SURFACE = "#151715"    # control panel
RAISED = "#232623"     # fields, buttons, unselected tiles
LINE = "#343834"
TEXT = "#eceeeb"
MUTED = "#969c95"
ACCENT = "#44d62c"
WARN = "#e8b23a"

DISPLAY = "Saira Semi Condensed"  # titles, tabs and figures; everything else uses the desktop's font

STYLE = f"""
QWidget {{ background: {SURFACE}; color: {TEXT}; font-size: 10pt; }}
QLabel, QCheckBox {{ background: transparent; }}
QToolTip {{ background: {RAISED}; color: {TEXT}; border: 1px solid {LINE}; padding: 4px; }}

QWidget#rail, QWidget#stage, QWidget#home, QScrollArea#home {{ background: {BLACK}; }}
QLabel#title {{ font-family: "{DISPLAY}"; font-size: 21pt; font-weight: 600; }}
QLabel#section, QLabel#cardTitle, QLabel#stepTitle {{ font-family: "{DISPLAY}"; font-size: 13pt; font-weight: 600; }}
QLabel#figure {{ font-family: "{DISPLAY}"; font-size: 13pt; font-weight: 600; }}
QLabel#subtitle, QLabel#help {{ color: {MUTED}; }}
QLabel#help {{ font-size: 9pt; }}
QLabel#warning {{ color: {WARN}; }}

QFrame#card {{ background: {SURFACE}; border: none; }}

QPushButton {{ background: {RAISED}; border: 1px solid {LINE}; border-radius: 4px; padding: 6px 14px; }}
QPushButton:hover {{ border-color: {MUTED}; }}
QPushButton:pressed {{ background: {LINE}; }}
QPushButton:focus {{ border-color: {ACCENT}; }}
QPushButton:disabled {{ color: #666b65; border-color: {RAISED}; }}
QPushButton#primary {{ background: {ACCENT}; color: {BLACK}; border: 1px solid {ACCENT}; font-weight: 600; }}
QPushButton#primary:hover {{ background: #5fe747; }}
QPushButton#primary:disabled {{ background: {RAISED}; color: #666b65; border-color: {RAISED}; }}

QToolButton#tab {{ background: transparent; border: none; border-bottom: 3px solid transparent; color: {MUTED};
    font-family: "{DISPLAY}"; font-size: 12pt; font-weight: 600; padding: 8px 2px 7px 2px; margin-right: 22px; }}
QToolButton#tab:hover {{ color: {TEXT}; }}
QToolButton#tab:checked {{ color: {TEXT}; border-bottom-color: {ACCENT}; }}
QToolButton#tab:focus {{ color: {ACCENT}; }}

QPushButton#segment {{ border-radius: 0; border: none; background: transparent; color: {MUTED}; padding: 6px 14px; }}
QPushButton#segment:hover {{ color: {TEXT}; }}
QPushButton#segment:checked {{ background: {ACCENT}; color: {BLACK}; font-weight: 600; border-radius: 3px; }}
QPushButton#segment:focus:!checked {{ color: {ACCENT}; }}
QFrame#segments {{ background: {RAISED}; border-radius: 4px; }}

QSlider {{ background: transparent; min-height: 22px; }}
QSlider::groove:horizontal {{ height: 4px; background: {LINE}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {TEXT}; width: 8px; height: 18px; margin: -7px 0; border-radius: 3px; }}
QSlider::handle:horizontal:hover, QSlider::handle:horizontal:focus {{ background: {ACCENT}; }}
QSlider::sub-page:horizontal:disabled {{ background: #4a4e49; }}

QComboBox, QSpinBox, QLineEdit {{ background: {RAISED}; border: 1px solid {LINE}; border-radius: 4px; padding: 5px 8px; }}
QComboBox:hover, QSpinBox:hover, QLineEdit:hover {{ border-color: {MUTED}; }}
QComboBox:focus, QSpinBox:focus, QLineEdit:focus {{ border-color: {ACCENT}; }}
QComboBox::drop-down {{ border: none; width: 26px; }}
QComboBox::down-arrow {{ image: url("{ASSETS / 'chevron.png'}"); width: 12px; height: 12px; }}
QCheckBox::indicator {{ width: 14px; height: 14px; background: {RAISED}; border: 1px solid {MUTED}; border-radius: 3px; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QComboBox QAbstractItemView {{ background: {RAISED}; border: 1px solid {LINE}; selection-background-color: {ACCENT};
    selection-color: {BLACK}; outline: none; padding: 4px; }}
QSpinBox#value {{ font-family: "{DISPLAY}"; font-size: 11pt; font-weight: 600; padding: 3px 9px; }}
QSpinBox::up-button, QSpinBox::down-button {{ width: 0; border: none; }}

QListWidget, QTableWidget {{ background: {BLACK}; border: none; border-radius: 4px; outline: none; gridline-color: {RAISED}; }}
QListWidget::item, QTableWidget::item {{ padding: 6px 10px; }}
QListWidget::item:selected, QTableWidget::item:selected {{ background: {RAISED}; color: {TEXT}; }}
QHeaderView::section {{ background: {BLACK}; color: {MUTED}; border: none; padding: 6px 10px; text-align: left; }}

QScrollArea {{ border: none; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {LINE}; border-radius: 3px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {MUTED}; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; height: 0; }}

QMenu {{ background: {RAISED}; border: 1px solid {LINE}; padding: 4px; }}
QMenu::item {{ padding: 6px 22px; border-radius: 3px; background: transparent; }}
QMenu::item:selected {{ background: {ACCENT}; color: {BLACK}; }}
QMenu::item:disabled {{ color: {MUTED}; }}
QMenu::separator {{ height: 1px; background: {LINE}; margin: 4px 8px; }}
"""


def load_fonts() -> None:
    for ttf in sorted((ASSETS / "fonts").glob("*.ttf")):
        QFontDatabase.addApplicationFont(str(ttf))


def display_font(size: float, weight: QFont.Weight = QFont.DemiBold) -> QFont:
    f = QFont(DISPLAY)
    f.setPointSizeF(size)
    f.setWeight(weight)
    return f


def apply(app: QApplication) -> None:
    load_fonts()
    app.setStyle("Fusion")
    pal = QPalette()
    for role, color in ((QPalette.Window, SURFACE), (QPalette.WindowText, TEXT), (QPalette.Base, RAISED),
                        (QPalette.Text, TEXT), (QPalette.Button, RAISED), (QPalette.ButtonText, TEXT),
                        (QPalette.Highlight, ACCENT), (QPalette.HighlightedText, BLACK),
                        (QPalette.PlaceholderText, MUTED)):
        pal.setColor(role, QColor(color))
    app.setPalette(pal)
    app.setStyleSheet(STYLE)
