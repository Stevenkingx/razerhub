"""Secure Boot assistant: the parts that can be checked without root, a network or real keys.

    python3 -m unittest discover -s tests
"""
from __future__ import annotations

import hashlib
import lzma
import os
import struct
import tempfile
import unittest
from pathlib import Path

from razerhub.secureboot import UBLUE_CERT_SHA1, flow, modsig, registry, system, ublue_cert
from razerhub.secureboot.system import Check, MokKey, Module, ModuleSet, Probe

os.environ["RAZERHUB_LANGUAGE"] = "en"  # the tests look for the English texts

LOCAL_SHA1 = "32:70:55:6d:f6:95:d1:8c:60:eb:44:4e:78:d2:87:34:23:d9:11:5e"
MOK_LIST = f"""[key 1]
SHA1 Fingerprint: {system.FEDORA_CA_SHA1}
Certificate:
    Data:
        Issuer: C=US, ST=Massachusetts, L=Cambridge, O=Red Hat, Inc., OU=Fedora Secure Boot CA 20200709, CN=fedoraca
        Subject: C=US, ST=Massachusetts, L=Cambridge, O=Red Hat, Inc., OU=Fedora Secure Boot CA 20200709, CN=fedoraca

[key 2]
SHA1 Fingerprint: {LOCAL_SHA1}
Certificate:
    Data:
        Issuer: O=fedora, OU=fedora/emailAddress=akmods@fedora, L=None, ST=None, C=US, CN=fedora_1764508265_a4a46e78
        Subject: O=fedora, OU=fedora/emailAddress=akmods@fedora, L=None, ST=None, C=US, CN=fedora_1764508265_a4a46e78

[key 3]
SHA1 Fingerprint: {UBLUE_CERT_SHA1}
Certificate:
    Data:
        Subject: O=Universal Blue, OU=kernel signing, CN=ublue kernel/emailAddress=security@universal-blue.org
"""
KERNEL = "7.3.6-300.fc45.x86_64"


class Keys(unittest.TestCase):
    def test_bundled_certificate_is_the_pinned_one(self):
        cert = ublue_cert()
        digest = hashlib.sha1(cert).hexdigest()
        self.assertEqual(":".join(digest[i:i + 2] for i in range(0, 40, 2)), UBLUE_CERT_SHA1)

    def test_enrolled_keys_are_classified(self):
        fedora, local, ublue = system.parse_mok_list(MOK_LIST)
        self.assertEqual((fedora.cn, fedora.trust), ("fedoraca", "trusted"))
        self.assertEqual((ublue.cn, ublue.trust), ("ublue kernel", "trusted"))
        self.assertEqual((local.cn, local.trust), ("fedora_1764508265_a4a46e78", "foreign"))
        self.assertIn("akmods", local.origin)
        self.assertTrue(local.removable and not fedora.removable and not ublue.removable)

    def test_a_key_that_only_claims_a_trusted_name_is_not_trusted(self):
        fake = system.classify_key(MokKey("aa:bb", "CN=ublue kernel", "ublue kernel"))
        self.assertEqual(fake.trust, "foreign")

    def test_other_origins(self):
        self.assertIn("Ventoy", system.classify_key(MokKey("aa", "CN=Ventoy Secure Boot Key", "x")).origin)
        self.assertEqual(system.classify_key(MokKey("aa", "CN=Debian Secure Boot CA", "x")).trust, "named")


class Dnf(unittest.TestCase):
    PACKAGES = ["kernel", "kmod-nvidia*"]

    def test_block_goes_into_main(self):
        new = system.merge_holds("# comment\n[main]\ngpgcheck=1\n\n[other]\nx=1\n", self.PACKAGES)
        self.assertLess(new.index("[main]"), new.index(system.HOLD_BEGIN))
        self.assertLess(new.index(system.HOLD_END), new.index("[other]"))
        self.assertEqual(system.parse_holds(new), self.PACKAGES)

    def test_round_trip_restores_the_file(self):
        for original in ("[main]\n", "# c\n\n[main]\nexcludepkgs=foo, bar\ngpgcheck=1\n", "[main]\nexclude=foo\n"):
            merged = system.merge_holds(original, self.PACKAGES)
            self.assertEqual(system.remove_holds(merged), original)

    def test_users_own_excludes_are_kept_not_overridden(self):
        # dnf only honours the last excludepkgs line of a section.
        new = system.merge_holds("[main]\nexcludepkgs=foo, bar\n", self.PACKAGES)
        self.assertEqual(sum(line.startswith("exclude") for line in new.splitlines()), 1)
        self.assertEqual(system.parse_holds(new), ["foo", "bar", *self.PACKAGES])

    def test_idempotent(self):
        once = system.merge_holds("[main]\nexcludepkgs=foo\n", self.PACKAGES)
        self.assertEqual(system.merge_holds(once, self.PACKAGES), once)

    def test_missing_main_section(self):
        self.assertTrue(system.merge_holds("", self.PACKAGES).startswith("[main]\n"))

    def test_refuses_what_it_cannot_merge(self):
        with self.assertRaises(ValueError):
            system.merge_holds("[main]\nexcludepkgs=foo\n  bar\n", self.PACKAGES)

    def test_nvidia_holds_the_kernel_openrazer_alone_does_not(self):
        self.assertNotIn("kernel", system.hold_packages(["openrazer"]))
        self.assertIn("kernel", system.hold_packages(["openrazer", "nvidia"]))


class Parsers(unittest.TestCase):
    def test_dkms_status(self):
        text = (f"openrazer-driver/3.12.5, 7.3.4-300.fc45.x86_64, x86_64: installed\n"
                f"openrazer-driver/3.12.5, {KERNEL}, x86_64: installed\nnvidia/620.73.04: added\n")
        self.assertEqual(system.parse_dkms_status(text), {"openrazer-driver": ["3.12.5"], "nvidia": ["620.73.04"]})

    def test_kernel_order(self):
        order = sorted(["7.3.10-300.fc45.x86_64", "7.3.6-300.fc45.x86_64", "7.4.0-0.rc1.fc45.x86_64",
                        "7.3.6-301.fc45.x86_64"], key=system.kernel_key)
        self.assertEqual(order, ["7.3.6-300.fc45.x86_64", "7.3.6-301.fc45.x86_64", "7.3.10-300.fc45.x86_64",
                                 "7.4.0-0.rc1.fc45.x86_64"])

    def test_unsupported_systems(self):
        self.assertIn("Fedora", system.unsupported_reason({"ID": "ubuntu", "NAME": "Ubuntu"}, "6.8.0-45-generic"))
        for kernel in ("6.17.7-cachyos1.fc43.x86_64", "6.17.7-200.nobara.fc43.x86_64", "6.17.7-arch1-1"):
            self.assertIn("stock Fedora kernel", system.unsupported_reason({"ID": "fedora"}, kernel), kernel)
        for kernel in (KERNEL, "7.4.0-0.rc1.20261201gitabc.12.fc46.x86_64", "7.3.6-300.fc45.aarch64"):
            self.assertTrue(system.STOCK_KERNEL.match(kernel), kernel)

    def test_nvidia_card(self):
        with tempfile.TemporaryDirectory() as tmp:
            def device(name, vendor, kind):
                (Path(tmp) / name).mkdir()
                (Path(tmp) / name / "vendor").write_text(vendor + "\n")
                (Path(tmp) / name / "class").write_text(kind + "\n")
            device("0000:03:00.0", "0x1002", "0x030000")
            device("0000:04:00.1", "0x10de", "0x040300")    # the sound part alone is not a graphics card
            self.assertFalse(system.nvidia_card(Path(tmp)))
            device("0000:04:00.0", "0x10de", "0x030200")
            self.assertTrue(system.nvidia_card(Path(tmp)))

    def test_iommu_passthrough_is_read_from_the_kernel_options(self):
        for line, off in (("ro quiet iommu.passthrough=0", True), ("ro quiet", False), ("iommu.passthrough=1", False),
                          ("iommu=pt", False), ("iommu.passthrough=0 iommu=pt", False),
                          ("iommu.passthrough=1 iommu.passthrough=0", True), ("amd_iommu=on iommu.passthrough=off", True)):
            self.assertEqual(system.passthrough_off(line), off, line)

    def test_kernel_options_for_failing_checks(self):
        ok = [Check("lockdown", "", True, fix="kernel"), Check("kexec", "", True, fix="kernel")]
        self.assertEqual(system.missing_kernel_args(ok), [])
        failing = [Check("lockdown", "", False, fix="kernel"), Check("kexec", "", False, fix="kernel"),
                   Check("secure_boot", "", False, fix="firmware")]
        self.assertEqual(system.missing_kernel_args(failing), ["lockdown=integrity", "sysctl.kernel.kexec_load_disabled=1"])


def cpio_entry(name: str, data: bytes, mode: int = 0o100644) -> bytes:
    raw = name.encode() + b"\0"
    header = b"070701" + b"".join(b"%08x" % v for v in (1, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(raw), 0))
    out = header + raw
    out += b"\0" * (-len(out) % 4)
    return out + data + b"\0" * (-len(data) % 4)


class Archive(unittest.TestCase):
    def test_only_module_files_are_taken_by_base_name(self):
        cpio = (cpio_entry(f"./lib/modules/{KERNEL}/extra/openrazer/razerkbd.ko.xz", b"KBD")
                + cpio_entry(f"./lib/modules/{KERNEL}/extra/openrazer", b"", 0o040755)
                + cpio_entry("./etc/evil.ko.xz", b"NO")
                + cpio_entry("./usr/share/doc/README", b"hello")
                + cpio_entry(f"./lib/modules/{KERNEL}/extra/../../../../tmp/razermouse.ko.xz", b"MOUSE")
                + cpio_entry("TRAILER!!!", b""))
        self.assertEqual(registry.cpio_modules(cpio), {"razerkbd.ko.xz": b"KBD", "razermouse.ko.xz": b"MOUSE"})

    def test_other_formats_are_refused(self):
        with self.assertRaises(registry.RegistryError):
            registry.cpio_modules(b"07070X" + b"0" * 200)

    def test_tags(self):
        self.assertEqual(registry.kernel_tag("45", KERNEL), f"main-45-{KERNEL}")
        self.assertEqual(registry._nvidia_version(
            {"io.github.ublue-os.akmods.fingerprint-inputs": '{"nvidia_akmod_evr": "3:620.73.04-1.fc45"}'}), "620.73.04")
        self.assertEqual(registry._nvidia_version({}), "")


class Signatures(unittest.TestCase):
    def signed(self, content: bytes, signature: bytes) -> bytes:
        return content + signature + struct.pack(">BBBBB3xI", 0, 0, 2, 0, 0, len(signature)) + modsig.MAGIC

    def test_split(self):
        self.assertEqual(modsig.split(self.signed(b"ELF-content", b"PKCS7")), (b"ELF-content", b"PKCS7"))

    def test_unsigned_and_malformed(self):
        for blob in (b"ELF-content", self.signed(b"x", b"y")[:-5], modsig.MAGIC,
                     b"x" + struct.pack(">BBBBB3xI", 0, 0, 2, 0, 0, 9999) + modsig.MAGIC):
            with self.assertRaises(modsig.SignatureError):
                modsig.split(blob)

    def test_a_forged_or_damaged_module_is_not_accepted(self):
        cert = ublue_cert()
        with tempfile.TemporaryDirectory() as tmp:
            forged = Path(tmp, "razerkbd.ko.xz")
            forged.write_bytes(lzma.compress(self.signed(b"ELF", b"not a real signature")))
            self.assertFalse(modsig.is_signed_by(forged, cert))
            damaged = Path(tmp, "razermouse.ko.xz")
            damaged.write_bytes(b"\xfd7zXZ\x00 broken")
            self.assertFalse(modsig.is_signed_by(damaged, cert))
            with self.assertRaises(modsig.SignatureError):
                modsig.verify(damaged, cert)


def probe(*, ublue="enrolled", local_key=False, signed=True, dkms=False, holds=True, nvidia=True, root_state=None) -> Probe:
    p = Probe(supported=True, fedora="45", kernel=KERNEL, boot_id="boot-2", ublue_key=ublue)
    p.keys = system.parse_mok_list(MOK_LIST)
    if not local_key:
        p.keys = [k for k in p.keys if k.sha1 != LOCAL_SHA1]
    p.sets = {"openrazer": ModuleSet("openrazer", "OpenRazer", wanted=True, builder="dkms" if dkms else "",
                                     modules=[Module("razerkbd", "/x/razerkbd.ko.xz", "s", signed, True)]),
              "nvidia": ModuleSet("nvidia", "NVIDIA", wanted=nvidia, builder="akmods",
                                  modules=[Module("nvidia", "/x/nvidia.ko.xz", "s", signed, True)] if nvidia else [])}
    p.checks = [Check("secure_boot", "Secure Boot", True, fix="firmware"), Check("lockdown", "", True, fix="kernel")]
    p.holds = system.hold_packages(p.wanted_sets) if holds else []
    p.root_state = root_state or {}
    return p


class Flow(unittest.TestCase):
    def step(self, p, **state):
        return flow.current(p, flow.UserState(**state))

    def test_fresh_machine_starts_by_enrolling(self):
        s = self.step(probe(ublue="absent", local_key=True, signed=False, dkms=True, holds=False))
        self.assertEqual((s.id, s.state), ("enroll", "todo"))

    def test_enrollment_waits_for_the_restart(self):
        p = probe(ublue="absent")
        self.assertEqual(self.step(p, awaiting="enroll", boot_id="boot-2").state, "requested")
        self.assertEqual(self.step(probe(ublue="pending")).state, "requested")

    def test_a_skipped_blue_screen_is_noticed_after_the_restart(self):
        s = self.step(probe(ublue="absent"), awaiting="enroll", boot_id="boot-1")
        self.assertEqual((s.id, s.state), ("enroll", "missed"))

    def test_install_lists_what_is_missing(self):
        s = self.step(probe(local_key=True, signed=False, dkms=True, holds=False))
        self.assertEqual(s.id, "install")
        self.assertEqual(s.needs.sets, ["openrazer", "nvidia"])
        self.assertIn("kernel", s.needs.holds)

    def test_a_dkms_registration_alone_still_needs_the_install_step(self):
        s = self.step(probe(dkms=True))     # signed files, but DKMS would rebuild next to them
        self.assertEqual((s.id, s.needs.sets), ("install", ["openrazer"]))

    def test_only_settings_left(self):
        s = self.step(probe(holds=False))
        self.assertEqual((s.id, s.needs.sets), ("install", []))
        self.assertTrue(s.needs.holds)

    def test_restart_after_installing_in_this_boot(self):
        state = {"restart_needed": True, "boot_id": "boot-2", "kernel": KERNEL}
        self.assertEqual(self.step(probe(local_key=True, root_state=state)).id, "restart")
        state["boot_id"] = "boot-1"     # that restart has happened
        self.assertEqual(self.step(probe(local_key=True, root_state=state)).id, "keys")

    def test_kernel_options_already_written_do_not_ask_again(self):
        p = probe()
        p.checks = [Check("lockdown", "", False, fix="kernel")]
        self.assertEqual(flow.needs(p).kernel_args, ["lockdown=integrity"])
        p.root_state = {"kernel_args": ["lockdown=integrity"]}
        self.assertEqual(flow.needs(p).kernel_args, [])

    def test_keys_step_and_its_blue_screen(self):
        p = probe(local_key=True)
        s = self.step(p)
        self.assertEqual((s.id, s.state, [k.sha1 for k in s.keys]), ("keys", "todo", [LOCAL_SHA1]))
        self.assertEqual(self.step(p, awaiting="delete", boot_id="boot-2").state, "requested")
        self.assertEqual(self.step(p, awaiting="delete", boot_id="boot-1").state, "missed")

    def test_kept_keys_are_not_asked_about_again(self):
        self.assertEqual(self.step(probe(local_key=True), keep_keys=[LOCAL_SHA1]).id, "done")

    def test_done(self):
        self.assertEqual(self.step(probe()).id, "done")

    def test_a_driver_razerhub_cannot_handle_is_left_alone(self):
        p = probe(signed=False, holds=False)
        p.sets["nvidia"].blocker = "built with DKMS"
        self.assertEqual(flow.handled_sets(p), ["openrazer"])
        self.assertEqual(flow.needs(p).sets, ["openrazer"])
        self.assertNotIn("kernel", flow.needs(p).holds)

    def test_without_nvidia_only_openrazer_is_touched(self):
        s = self.step(probe(signed=False, holds=False, nvidia=False))
        self.assertEqual(s.needs.sets, ["openrazer"])
        self.assertEqual(s.needs.holds, ["openrazer-kernel-modules-dkms"])

    def test_unsupported(self):
        self.assertEqual(self.step(Probe(supported=False)).id, "unsupported")

    def test_progress_position(self):
        self.assertEqual([flow.position(flow.Step(i)) for i in ("enroll", "install", "restart", "keys", "done")],
                         [0, 1, 1, 2, 3])


if __name__ == "__main__":
    unittest.main()
