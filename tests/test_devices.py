"""Detection of plugged-in hardware, the headset protocols and the long DPI lists, without hardware.

    python3 -m unittest discover -s tests
"""
from __future__ import annotations

import os
import tempfile
import unittest
from functools import reduce
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlparse

from razerhub import catalog, direct, dpi, profiles
from razerhub.devices import headset, kiyo
from razerhub.devices.openrazer_bridge import OpenRazerDevice

os.environ["RAZERHUB_LANGUAGE"] = "en"  # the tests look for the English texts


class CatalogTest(unittest.TestCase):
    def test_list_has_common_devices(self):
        known = catalog.openrazer_devices()
        self.assertGreater(len(known), 200)
        self.assertEqual(known[0x00AB][0], "mouse")

    def test_kind_from_interfaces(self):
        kind = catalog.kind_from_interfaces
        self.assertEqual(kind([("0e", "01", "00"), ("01", "01", "00")]), "webcam")
        self.assertEqual(kind([("03", "01", "02")]), "mouse")
        self.assertEqual(kind([("03", "01", "01")]), "keyboard")

    def test_plugged_in_ignores_other_brands(self):
        with tempfile.TemporaryDirectory() as tmp:
            for port, vid, pid, name in (("1-1", "1532", "0084", "Razer DeathAdder V2"), ("1-2", "046d", "c332", "Other")):
                d = Path(tmp) / port
                d.mkdir()
                (d / "idVendor").write_text(vid + "\n")
                (d / "idProduct").write_text(pid + "\n")
                (d / "product").write_text(name + "\n")
            found = catalog.plugged_in(Path(tmp))
        self.assertEqual([(u.product_id, u.kind) for u in found], [(0x84, "mouse")])

    def test_headset_on_its_cable_is_not_a_second_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            for port, pid, name in (("1-1", "0573", "Barracuda X Chroma USB"), ("1-2", "0574", "Razer Barracuda X Chroma")):
                d = Path(tmp) / port
                d.mkdir()
                (d / "idVendor").write_text("1532\n")
                (d / "idProduct").write_text(pid + "\n")
                (d / "product").write_text(name + "\n")
            self.assertEqual([u.product_id for u in catalog.plugged_in(Path(tmp))], [0x574])
            (Path(tmp) / "1-2/idVendor").write_text("046d\n")  # without the dongle
            alone = catalog.plugged_in(Path(tmp))
        self.assertEqual([(u.name, u.kind) for u in alone], [("Razer Barracuda X Chroma", "headset")])
        self.assertEqual(catalog.need(0x573).title, "Plug in its dongle")

    def test_reasons_come_in_order(self):
        unknown = next(p for p in range(0xF000, 0xFFFF) if p not in catalog.openrazer_devices())
        self.assertEqual(catalog.need(unknown).action, "report")
        with mock.patch.object(direct, "in_use", return_value=True):
            for available, reachable, title in ((False, True, "Driver missing"), (True, False, "No access to this device"),
                                                (True, True, "The device does not answer")):
                with mock.patch.object(direct, "available", return_value=available), \
                        mock.patch.object(catalog, "_reachable", return_value=reachable):
                    self.assertEqual(catalog.need(0x84).title, title)
        with mock.patch.object(direct, "in_use", return_value=False), \
                mock.patch("importlib.util.find_spec", return_value=None):
            self.assertEqual(catalog.need(0x84).title, "Needs OpenRazer")

    def test_report_link_is_filled_in_and_short_enough(self):
        device = SimpleNamespace(name="Razer Thing", vendor_id=0x1532, product_id=0xF00,
                                 report=lambda: "USB ID: 1532:0f00\n" + "\n".join("ab" * 400 for _ in range(30)))
        url = catalog.report_url(device, "https://github.com/someone/something")
        self.assertLessEqual(len(url), 7500)
        q = parse_qs(urlparse(url).query)
        self.assertEqual(q["template"], ["hardware.yml"])
        self.assertTrue(q["details"][0].startswith("USB ID: 1532:0f00"))


class FakeHid:
    """A headset that answers from a table, in either envelope."""

    def __init__(self, table: dict[int, list[int]], pa: bool = False, shift: int = 0):
        self.table, self.pa, self.shift, self.sent, self.remote = table, pa, shift, [], False

    def close(self):
        pass

    def write(self, data):
        self.sent.append(bytes(data))
        if self.pa and data[7] == 0x0E:
            self.remote = bool(data[11])
        elif self.pa:
            assert self.remote, "asked the headset while the receiver was listening for itself"
            if data[10] & headset.SET:
                self.store(data[10], data[13 : 13 + data[12]])

    def store(self, cmd, payload):
        if cmd & 0x7F == headset.CMD_EQ_BANDS:
            payload = [(b - self.shift) & 0xFF for b in payload]
        self.table[cmd & 0x7F] = list(payload)

    def transact(self, data, match, timeout=1.0, size=64):
        self.write(data)
        cmd = data[10]
        if self.pa:
            if cmd not in self.table:
                return None
            v = self.table[cmd]
            r = bytearray(64)
            r[0], r[12], r[13], r[14] = 2, cmd, 1, len(v)
            r[15 : 15 + len(v)] = bytes(v)
            return bytes(r) if match(bytes(r)) else None
        raise NotImplementedError


class HeadsetTest(unittest.TestCase):
    def test_checksum_of_the_known_headset(self):
        p = headset.MabelProtocol.packet(headset.CMD_BATTERY)
        self.assertEqual(len(p), 64)
        self.assertEqual(p[62], reduce(lambda a, b: a ^ b, p[:62]))

    def make(self, table, shift=0):
        fake = FakeHid(table, pa=True, shift=shift)
        with mock.patch.object(headset, "HidDevice", return_value=fake), \
                mock.patch.object(headset, "enumerate_hidraw", return_value=[]), \
                mock.patch.object(headset.time, "sleep"):
            device = headset.BlackSharkV2Pro("/dev/null", 0x0555, "Razer BlackShark V2 Pro (2023)")
            ids = {f.id for f in device.features()}
        return fake, device, ids

    def test_pa_frame(self):
        p = headset.PaProtocol.packet(0x99, bytes([7]))
        self.assertEqual(p[:14].hex(), "0280090000504108000499000107")

    def test_only_what_the_headset_answers_is_offered(self):
        fake, device, ids = self.make({headset.CMD_BATTERY: [80], headset.CMD_SIDETONE: [0]})
        self.assertIn("battery", ids)
        self.assertIn("sidetone", ids)
        self.assertNotIn("effect", ids)
        self.assertNotIn("eq_preset", ids)
        self.assertFalse([p for p in fake.sent if p[7] == 8 and p[10] & headset.SET], "asking must not change anything")
        self.assertFalse(fake.remote, "the receiver is left as it was")

    def test_shifted_equalizer_is_corrected(self):
        fake, device, _ = self.make({headset.CMD_BATTERY: [80], headset.CMD_EQ_BANDS: [0] * 10,
                                     headset.CMD_EQ_PRESET: [255]}, shift=5)
        with mock.patch.object(headset.time, "sleep"):
            device._write_bands([3, 0, 0, 0, 0, 0, 0, 0, 0, -2])
        self.assertEqual(fake.table[headset.CMD_EQ_BANDS], [3, 0, 0, 0, 0, 0, 0, 0, 0, 254])


class KiyoProTest(unittest.TestCase):
    def test_extension_unit_is_found_by_guid(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "1-1").mkdir()
            (Path(tmp) / "1-1" / "descriptors").write_bytes(b"\x1b\x24\x06\x07" + kiyo.KiyoPro.GUID + b"\x0f")
            self.assertEqual(kiyo.extension_unit("1-1", kiyo.KiyoPro.GUID, tmp), 7)
            self.assertIsNone(kiyo.extension_unit("1-2", kiyo.KiyoPro.GUID, tmp))


class FakeRazerMouse:
    def __init__(self, stages):
        self.dpi_stages = (1, [(s, s) for s in stages])
        self.writes = 0

    def __setattr__(self, k, v):
        if k == "dpi_stages" and hasattr(self, "writes"):
            object.__setattr__(self, "writes", self.writes + 1)
        object.__setattr__(self, k, v)


class LongDpiListTest(unittest.TestCase):
    STAGES = [400, 800, 1200, 1600, 2400, 3200, 6400, 12800]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = mock.patch.object(profiles, "CONFIG", Path(tmp.name))
        p.start()
        self.addCleanup(p.stop)

    def test_short_lists_are_stored_whole(self):
        self.assertEqual(dpi.window([400, 800, 1600], 1), (2, [400, 800, 1600]))

    def test_wired_and_wireless_share_the_list(self):
        dpi.set_stages_for("Razer Basilisk V3 Pro (Wired)", self.STAGES)
        self.assertEqual(dpi.stages_for("Razer Basilisk V3 Pro (Wireless)"), self.STAGES)

    def walk(self, step):
        """Press the button for two rounds; the mouse itself only steps through what it holds."""
        active, held = dpi.window(self.STAGES, 0)
        mouse = FakeRazerMouse(held)
        mouse.dpi_stages = (active, [(s, s) for s in held])
        device = OpenRazerDevice.__new__(OpenRazerDevice)
        device.dev, device.name = mouse, "Razer Test (Wired)"
        dpi.set_stages_for(device.name, self.STAGES)
        seen = []
        for _ in range(2 * len(self.STAGES)):
            a, held = mouse.dpi_stages
            a = (a - 1 + step) % len(held) + 1
            object.__setattr__(mouse, "dpi_stages", (a, held))
            seen.append(held[a - 1][0])
            device.dpi_pressed(seen[-1])
        return seen

    def test_button_goes_through_the_whole_list(self):
        self.assertEqual(self.walk(1), (self.STAGES[1:] + self.STAGES[:1]) * 2)

    def test_and_backwards(self):
        self.assertEqual(self.walk(-1), self.STAGES[::-1] * 2)


if __name__ == "__main__":
    unittest.main()
