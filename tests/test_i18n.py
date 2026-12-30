"""The translations are complete and usable, and the language is chosen as expected."""
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import translations  # noqa: E402

from razerhub import i18n, profiles  # noqa: E402

LANGUAGES = [c for c in i18n.NAMES if c != "en"]


class Translations(unittest.TestCase):
    def tearDown(self):
        i18n.use("")

    def test_every_language_is_complete(self):
        wanted = translations.phrases()
        self.assertGreater(len(wanted), 600)
        self.assertEqual(sorted(LANGUAGES), sorted(p.stem for p in i18n.LOCALE.glob("*.json")))
        for code in LANGUAGES:
            for what, items in translations.check(code, wanted).items():
                self.assertEqual([], items, f"{code}: {what}")

    def test_texts_with_gaps_can_be_filled(self):
        for code in LANGUAGES:
            i18n.use(code)
            for text in translations.phrases():
                names = {g[1:-1].split(":")[0].split("!")[0]: 1 for g in translations.GAP.findall(text)}
                if names:
                    self.assertNotIn("{", i18n.tr(text, **names), f"{code}: {text}")

    def test_the_installer_has_the_same_languages(self):
        source = (translations.ROOT / "installer/src/lang.rs").read_text(encoding="utf-8")
        self.assertEqual(dict(re.findall(r'^    \("(\w+)", "([^"]+)", ', source, re.M)), i18n.NAMES)

    def test_mistakes_are_found(self):
        self.assertTrue(translations.problems("Version {version}", "Versión {versión}"))
        self.assertTrue(translations.problems("<b>a</b>", "<b>a"))
        self.assertTrue(translations.problems("Choose “Continue”.", "Elige «Continuar»."))
        self.assertEqual([], translations.problems("Choose “Continue”.", "Elige “Continue”."))


class Lookup(unittest.TestCase):
    def setUp(self):
        self.addCleanup(i18n.use, "")

    def test_what_is_missing_is_english(self):
        i18n.use("es")
        self.assertEqual("Guardar", i18n.tr("Save"))
        self.assertEqual("not a phrase", i18n.tr("not a phrase"))
        self.assertEqual("not 3 phrases", i18n.tr("not {n} phrases", n=3))
        i18n.use("en")
        self.assertEqual("Save", i18n.tr("Save"))

    def test_numbered_names(self):
        i18n.use("es")
        self.assertEqual("Nivel 3", i18n.tr("Stage 3"))
        self.assertEqual("1000 Hz", i18n.tr("1000 Hz"))

    def test_a_broken_translation_does_not_stop_the_program(self):
        i18n.use("es")
        with mock.patch.object(i18n, "_texts", lambda: {"{a} b": "{c} b"}):
            self.assertEqual("1 b", i18n.tr("{a} b", a=1))


class Choice(unittest.TestCase):
    def setUp(self):
        self.addCleanup(i18n.use, "")
        i18n.use("")

    def system(self, **variables):
        names = ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE", "RAZERHUB_LANGUAGE")
        env = {k: v for k, v in os.environ.items() if k not in names}
        return mock.patch.dict(os.environ, {**env, **variables}, clear=True)

    def test_the_system(self):
        for variables, expected in (({"LANG": "es_MX.UTF-8"}, "es"), ({"LANG": "pt_BR.UTF-8"}, "pt"),
                                    ({"LANG": "en_US.UTF-8", "LC_ALL": "de_AT.UTF-8"}, "de"),
                                    ({"LANG": "en_US.UTF-8", "LANGUAGE": "ca:fr"}, "fr"),
                                    ({"LANG": "C.UTF-8", "LANGUAGE": "fr"}, "en"), ({"LANG": "ja_JP.UTF-8"}, "en"),
                                    ({}, "en")):
            with self.system(**variables):
                self.assertEqual(expected, i18n.system_language(), variables)

    def test_the_setting_comes_first(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(profiles, "CONFIG", Path(tmp)), \
                self.system(LANG="fr_FR.UTF-8"):
            self.assertEqual("fr", i18n.language())
            for chosen, expected in (("es", "es"), ("en", "en"), ("", "fr"), ("xx", "fr")):
                profiles.set_setting("language", chosen)
                i18n.language.cache_clear()
                self.assertEqual(expected, i18n.language())
            self.assertEqual("xx", json.loads((Path(tmp) / "state.json").read_text())["settings"]["language"])


if __name__ == "__main__":
    unittest.main()
