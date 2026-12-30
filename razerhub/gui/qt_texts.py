"""Qt's own words, such as Yes, No and Cancel, in the language of RazerHub."""
from __future__ import annotations

from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
from PySide6.QtWidgets import QApplication

from ..i18n import language


def install(app: QApplication) -> None:
    code = {"pt": "pt_BR"}.get(language(), language())
    QLocale.setDefault(QLocale(code))
    texts = QTranslator(app)
    if code != "en" and texts.load(f"qtbase_{code}", QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
        app.installTranslator(texts)
