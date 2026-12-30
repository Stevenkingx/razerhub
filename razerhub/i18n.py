"""The interface in other languages.

English is written in the code and is the key: tr("Look now"). locale/<language>.json has {English: translation}; what
is missing there is shown in English. Texts made of parts have named gaps: tr("Version {version} is available",
version=v). tools/translations.py lists what a language lacks and checks the gaps.

The language is chosen once, when the program starts: some texts are made then. Settings restarts RazerHub to change it.
"""
from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path

LOCALE = Path(__file__).resolve().parent / "locale"
NAMES = {"en": "English", "es": "Español", "pt": "Português (Brasil)", "fr": "Français", "de": "Deutsch",
         "it": "Italiano"}
_forced = ""


def available() -> dict[str, str]:
    return {code: name for code, name in NAMES.items() if code == "en" or (LOCALE / f"{code}.json").is_file()}


def system_language() -> str:
    """What the desktop is set to, as gettext reads it, if RazerHub speaks it; else English."""
    variables = [os.environ.get(v, "") for v in ("LC_ALL", "LC_MESSAGES", "LANG")]
    first = next((v for v in variables if v), "")
    if first.split(".")[0] in ("", "C", "POSIX"):
        return "en"
    for wanted in [*os.environ.get("LANGUAGE", "").split(":"), first]:
        code = re.split(r"[_.@-]", wanted)[0].lower()
        if code in available():
            return code
    return "en"


def use(code: str) -> None:
    """Only for this program, whatever the settings say."""
    global _forced
    _forced = code
    language.cache_clear()
    _texts.cache_clear()


@lru_cache(maxsize=1)
def language() -> str:
    from . import profiles

    chosen = _forced or os.environ.get("RAZERHUB_LANGUAGE") or str(profiles.setting("language", "") or "")
    return chosen if chosen in available() else system_language()


@lru_cache(maxsize=1)
def _texts() -> dict[str, str]:
    if language() == "en":
        return {}
    try:
        texts = json.loads((LOCALE / f"{language()}.json").read_text(encoding="utf-8"))
        return {english: text for english, text in texts.items() if text}
    except (OSError, ValueError):
        return {}


def tr(text: str, /, **values) -> str:
    translated = _texts().get(text)
    if translated is None and not values and _texts() and len(numbers := re.findall(r"\d+", text)) == 1:
        translated = _texts().get(text.replace(numbers[0], "{n}"))  # "Stage 3" is "Stage {n}"
        values = {"n": numbers[0]} if translated else {}
    if not values:
        return translated or text
    try:
        return (translated or text).format(**values)
    except (KeyError, IndexError, ValueError):  # a mistake in the translation
        return text.format(**values)
