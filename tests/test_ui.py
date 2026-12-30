"""The window's pages and the DPI announcements, with a made-up device instead of hardware.

    python3 -m unittest discover -s tests
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["RAZERHUB_LANGUAGE"] = "en"  # the tests look for the English texts

from PySide6.QtCore import QPointF, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from razerhub import dpi, lighting, profiles  # noqa: E402
from razerhub.devices.base import Device, Feature  # noqa: E402
from razerhub.gui import theme  # noqa: E402
from razerhub.gui.art import Lamps, Light, light_name, read_lights, shade  # noqa: E402
from razerhub.gui.device_page import DevicePage, DpiRow, battery_state  # noqa: E402
from razerhub.gui.widgets import BandEditor, EffectPicker, Segmented  # noqa: E402

APP = QApplication.instance() or QApplication([])
theme.apply(APP)


class FakeMouse(Device):
    kind = "mouse"

    def __init__(self):
        super().__init__("Test Mouse", 0x1532, 0xAA)
        self.v = {"effect": "spectrum", "color": (255, 0, 0), "color2": (0, 0, 255), "brightness": 50,
                  "poll_rate": 1000, "eq": [0] * 10, "stages": (3, [400, 800, 1600]), "battery": "80% (charging)"}
        self.writes = []

    def build_features(self):
        def f(fid, label, kind, group, **kw):
            def put(v):
                self.writes.append((fid, v))
                self.v[fid] = v
            return Feature(fid, label, kind, group, get=lambda: self.v[fid], set=put, **kw)

        def band(i):
            def put(v):
                self.writes.append((f"eq_{i}", v))
                self.v["eq"][i] = v
            return Feature(f"eq_{i}", f"{i} Hz", "range", "Equalizer (hardware)", minimum=-6, maximum=6,
                           get=lambda: self.v["eq"][i], set=put)

        def stages(v):
            self.writes.append(("stages", v))
            self.v["stages"] = v

        return [
            f("brightness", "Brightness", "range", "Lighting"),
            f("effect", "Effect", "choice", "Lighting",
              options={"spectrum": "Spectrum cycling", "static": "Static", "dual": "Breathing (2 colors)"}),
            f("color", "Color", "color", "Lighting", depends_on=("effect", {"static", "dual"})),
            f("color2", "Second color", "color", "Lighting", depends_on=("effect", {"dual"})),
            Feature("dpi_stages", "DPI stages", "info", "DPI stages", hidden=True, persist=False,
                    get=lambda: self.v["stages"], set=stages),
            Feature("dpi_stage_count", "Count", "range", "DPI stages", get=lambda: 3, set=lambda v: None),
            Feature("dpi_stage_1", "Stage 1", "range", "DPI stages", minimum=100, maximum=30000,
                    get=lambda: 400, set=lambda v: None),
            f("poll_rate", "Polling rate", "choice", "Performance", options={500: "500 Hz", 1000: "1000 Hz"}),
            Feature("battery", "Battery", "info", "Power", get=lambda: self.v["battery"]),
            *(band(i) for i in range(10)),
        ]


class PageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(setattr, profiles, "CONFIG", profiles.CONFIG)
        profiles.CONFIG = Path(tmp.name)
        self.device = FakeMouse()
        self.page = DevicePage(self.device)
        self.page.resize(1200, 800)
        self.page.show()
        self.addCleanup(self.page.deleteLater)

    def row(self, fid):
        return next(r for r in self.page.rows if r.f.id == fid)

    def test_every_setting_has_a_place(self):
        titles = [b.text() for b in self.page.tab_group.buttons()]
        self.assertEqual(titles, ["Performance", "Lighting", "Power", "More", "About"])

    def test_color_rows_follow_the_effect(self):
        self.assertTrue(self.row("color").isHidden() and self.row("color2").isHidden())
        self.row("effect").control.tiles["static"].click()
        self.assertEqual(self.device.v["effect"], "static")
        self.assertFalse(self.row("color").isHidden())
        self.assertTrue(self.row("color2").isHidden())

    def test_dpi_stage_click_add_and_remove(self):
        ctl = next(r for r in self.page.rows if isinstance(r, DpiRow)).control
        ctl.row.itemAt(1).widget().click()
        self.assertEqual(self.device.v["stages"], (2, [400, 800, 1600]))
        ctl.add.click()
        self.assertEqual(self.device.v["stages"], (4, [400, 800, 1600, 3200]))
        ctl.remove.click()
        self.assertEqual(self.device.v["stages"], (3, [400, 800, 1600]))

    def test_dpi_announcement_moves_the_highlight_without_writing(self):
        ctl = next(r for r in self.page.rows if isinstance(r, DpiRow)).control
        self.page.dpi_changed(400)
        self.assertEqual(ctl.active, 1)
        self.page.dpi_changed(555)  # not one of the stages
        self.assertEqual(ctl.active, 1)
        self.assertEqual(self.device.writes, [])

    def test_equalizer_writes_only_moved_bands_once(self):
        eq = next(r for r in self.page.rows if isinstance(r.control, BandEditor)).control
        eq.resize(500, 210)
        at = lambda band, value: QPointF(eq._x(band), eq._y(value)).toPoint()
        QTest.mousePress(eq, Qt.LeftButton, pos=at(2, 1))
        QTest.mouseMove(eq, at(2, 3))
        QTest.mouseMove(eq, at(2, 4))
        QTest.mouseRelease(eq, Qt.LeftButton, pos=at(2, 4))
        self.assertEqual(self.device.writes, [("eq_2", 4)])

    def test_slider_steps_become_one_write(self):
        s = self.row("brightness").control
        for v in range(51, 60):
            s.spin.setValue(v)
        QTest.qWait(300)
        self.assertEqual(self.device.writes, [("brightness", 59)])

    def test_the_page_in_view_follows_the_device(self):
        self.page.tab_group.buttons()[1].click()  # Lighting
        self.device.v.update(battery="81% (charging)", brightness=70)
        self.page.live_job()()()
        self.assertEqual((self.page.battery.level, self.row("brightness").control.value()), (81, 70))
        self.device.v["effect"] = "static"  # also what depends on it
        self.page.live_job()()()
        self.assertFalse(self.row("color").isHidden())
        self.assertEqual(self.device.writes, [])

    def test_a_reading_from_before_a_change_is_not_shown(self):
        self.page.tab_group.buttons()[1].click()
        show = self.page.live_job()()  # read 50...
        self.page.commit(self.device.feature("brightness"), 20)  # ...and meanwhile the user chose 20
        if show:
            show()
        self.assertEqual(self.row("brightness").control.value(), 20)

    def test_controls_fit_the_choice(self):
        self.assertIsInstance(self.row("effect").control, EffectPicker)
        self.assertIsInstance(self.row("poll_rate").control, Segmented)
        self.assertEqual(battery_state(self.device), (80, True))


class LightTest(unittest.TestCase):
    def test_names(self):
        for label, name in (("Spectrum cycling", "spectrum"), ("Off", "off"), ("Starlight (random)", "starlight random"),
                            ("Breathing (2 colors)", "breathing"), ("Wave (speed)", "wave"), ("Something new", "static")):
            self.assertEqual(light_name(label), name)

    def test_colors_stay_in_range(self):
        for effect in ("off", "static", "spectrum", "wave", "wheel", "breathing", "breathing random", "starlight",
                       "starlight random", "fire", "audio", "ambient", "reactive", "ripple"):
            light = Light(effect, (255, 128, 0), (0, 0, 255), 0.8)
            for t in range(40):
                for i in range(12):
                    self.assertTrue(all(0 <= c <= 255 for c in shade(light, i / 12, i, t * 0.37)), effect)
        self.assertEqual(shade(Light("static", (200, 100, 0), None, 0.5), 0, 0, 0), (100, 50, 0))

    def test_drawing_wears_the_device_settings(self):
        d = FakeMouse()
        d.v.update(effect="dual", brightness=40)
        self.assertEqual(read_lights(d), {"main": Light("breathing", (255, 0, 0), (0, 0, 255), 0.4)})


class FakeTarget(lighting.Target):
    n_leds, fps = 4, 100

    def __init__(self):
        self.sent, self.released = [], False

    def push(self, colors):
        if self.released:
            raise AssertionError("frame sent after the release")
        self.sent.append(colors)

    def release(self):
        self.released = True


class LiveTest(unittest.TestCase):
    """The window shows the colors that were sent to the device."""

    def setUp(self):
        self.engine, self.target = lighting.Engine(), FakeTarget()
        self.addCleanup(self.engine.stop, "x")

    def start(self, *parts):
        self.engine.start("x", lambda: self.target, lighting.Zones, parts=list(parts))
        QTest.qWait(80)

    def test_frame_is_what_was_sent(self):
        self.start(([0, 1, 2, 3], lighting.Wave, {}))
        self.assertIn(self.engine.frame("x"), self.target.sent[-2:])
        self.engine.stop("x")
        self.assertTrue(self.target.released)
        self.assertIsNone(self.engine.frame("x"))

    def test_zones_keep_their_own_effect(self):
        self.start(([1], lighting.Static, {"color": (9, 8, 7)}), ([0, 2, 3], lighting.Spectrum, {}))
        a, b, c, d = self.engine.frame("x")
        self.assertEqual(b, (9, 8, 7))
        self.assertTrue(a == c == d != b)

    def test_wave_runs_across_the_keyboard_not_row_by_row(self):
        self.target.positions = [0, 0.5, 0, 0.5]  # two rows of two keys
        self.start(([0, 1, 2, 3], lighting.Wave, {}))
        a, b, c, d = self.engine.frame("x")
        self.assertTrue(a == c and b == d and a != b)

    def test_changing_the_effect_keeps_the_device(self):
        self.start(([0, 1, 2, 3], lighting.Spectrum, {}))
        self.start(([0, 1, 2, 3], lighting.Static, {"color": (1, 2, 3)}))
        self.assertEqual(self.engine.frame("x"), [(1, 2, 3)] * 4)
        self.assertFalse(self.target.released)

    def test_a_failing_device_does_not_claim_colors(self):
        self.target.push = lambda colors: (_ for _ in ()).throw(OSError())
        self.start(([0, 1, 2, 3], lighting.Spectrum, {}))
        self.assertIsNone(self.engine.frame("x"))

    def test_every_live_effect_draws(self):
        for name, cls in lighting.LIVE_EFFECTS.items():
            effect = cls(5, color=(255, 0, 0), color2=(0, 0, 255), direction=2)
            for t in (0.0, 1.3, 1e5):
                colors = effect.frame(t)
                self.assertEqual(len(colors), 5, name)
                self.assertTrue(all(0 <= v <= 255 for c in colors for v in c), name)

    def test_drawing_uses_the_frame_and_the_brightness(self):
        class Dev:
            def led_at(self, zone, u, row):
                return {"logo": 1}.get(zone, 0)

        lamps = Lamps({"main": Light("spectrum", brightness=0.5)}, 0, [(200, 100, 0), (0, 0, 80)], Dev())
        self.assertEqual(lamps.at("main", 0.3), (100, 50, 0))
        self.assertEqual(lamps.at("logo", 0.5), (0, 0, 40))


class OnlyHereTest(unittest.TestCase):
    """OpenRazer's copying of effects between devices is off during a change and as before afterwards."""

    def test_copying_is_paused_and_restored(self):
        from razerhub.devices import openrazer_bridge as bridge

        class Manager:
            sync_effects = True

        self.addCleanup(setattr, bridge, "_manager", bridge._manager)
        for before in (True, False):
            bridge._manager = Manager()
            bridge._manager.sync_effects = before
            during = []
            bridge.only_here(lambda: during.append(bridge._manager.sync_effects))()
            with self.assertRaises(OSError):
                bridge.only_here(lambda: (_ for _ in ()).throw(OSError()).__next__())()
            self.assertEqual((during, bridge._manager.sync_effects), ([False], before))


class DpiTest(unittest.TestCase):
    def test_announcement(self):
        self.assertEqual(dpi.parse(bytes.fromhex("05020640064000000000000000000000")), (1600, 1600))

    def test_other_reports_are_ignored(self):
        for report in ("05010640", "050100", "04020640064000", "05020000000000", ""):
            self.assertIsNone(dpi.parse(bytes.fromhex(report)))


if __name__ == "__main__":
    unittest.main()
