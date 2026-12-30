"""Razer headsets on the MediaTek "AudioBillieT2"-style protocol.

Synapse loads
AudioMabelT3CDongle.js for the Barracuda X Chroma dongle (1532:0574); packets
are 64-byte HID output reports, id 2, with a 3-byte command header at offset
10 and an XOR checksum at offset 62. Volume/mute are plain UAC controls (ALSA).

Other Razer headsets understand the same commands, some in a different envelope. What
each one supports is found out by asking (reads only), and only that is shown. Models
other than the Barracuda X Chroma come from other projects' notes, see docs/headsets.md.
"""
from __future__ import annotations

import threading
import time

from .. import lighting
from ..backends import alsa
from ..backends.hidraw import HidDevice, HidInterface, enumerate_hidraw
from . import audio
from .base import RAZER_VID, Device, Feature

REPORT_ID, REPORT_LEN, TRANSACTION_ID = 0x02, 64, 0x60
TARGET_HEADSET, TARGET_DONGLE = 0x80, 0x00
STATUS = {0: "new", 1: "busy", 2: "ok", 3: "failure", 4: "timeout", 5: "not supported"}

# Command ids (6555.js); setters are getter | 0x80.
CMD_SERIAL, CMD_FIRMWARE, CMD_PRODUCT = 0x00, 0x02, 0x03
CMD_EQ_PRESET, CMD_EQ_BANDS = 0x13, 0x15
CMD_SIDETONE, CMD_SIDETONE_LEVEL = 0x18, 0x19
CMD_LINK, CMD_BATTERY, CMD_CHARGING, CMD_AUTO_OFF = 0x20, 0x21, 0x2A, 0x2C
CMD_EFFECT, CMD_BRIGHTNESS, CMD_FORCE_CHROMA = 0x40, 0x41, 0x43
CMD_MIC_MUTE = 0x55
CMD_DND, CMD_EQ_PREPARE, CMD_EQ_FAMILY = 0x27, 0x1E, 0x1D
SET = 0x80

EQ_PRESETS = {0: "Default", 7: "Game", 8: "Music", 9: "Movie", 255: "Custom"}
EQ_CURVES = {  # Synapse mw defaults, dB per band
    0: [0] * 10,
    7: [-4, -3, -2, -1, 0, 1, 2, 2, 2, 1],
    8: [2, 2, 1, 0, -1, 1, 2, 3, 2, 2],
    9: [5, 4, 3, 1, -2, 1, 2, 3, 3, 2],
}
EQ_BANDS = ["31 Hz", "63 Hz", "125 Hz", "250 Hz", "500 Hz", "1 kHz", "2 kHz", "4 kHz", "8 kHz", "16 kHz"]
EFFECTS = {0: "Off", 1: "Static", 2: "Breathing", 3: "Spectrum", 4: "Wave", 12: "Wheel"}
# Synapse renders these on the PC; RazerHub streams them over HID LampArray.
SW_EFFECTS = {k: lighting.software_label(k)
              for k in ("sw_ambient", "sw_starlight", "sw_fire", "sw_audio", "sw_breathing", "sw_wave")}
# Animated firmware effects as RazerHub draws them while the window shows them
LIVE_EFFECTS = {2: "breath_single", 3: "spectrum", 4: "wave", 12: "wheel"}
HOST_CONTROLLED = 0x74  # reported as the effect while the LEDs follow LampArray frames
SW_EFFECTS["sw_breathing"] = "Breathing (2 colors)"
SW_EFFECTS["sw_wave"] = "Wave (speed)"
AUTO_OFF = {0: "Off", 5: "5 min", 15: "15 min", 30: "30 min", 45: "45 min", 60: "60 min"}
CHARGING = {0: "Not charging", 1: "Charging", 2: "Charging error"}


class HeadsetError(OSError):
    pass


class MabelProtocol:
    """Request/reply framing from AudioBillieT2.js (_createDataSendGeneral)."""

    wired = False  # on its cable a headset answers for itself instead of through a receiver

    def __init__(self, path: str):
        self.hid = HidDevice(path)
        self.lock = threading.Lock()
        self.offline_until = 0.0  # headset off / out of range: fail fast instead of timing out per call
        self._cache: dict[tuple[int, int], tuple[float, bytes]] = {}

    def close(self):
        self.hid.close()

    @staticmethod
    def packet(cmd: int, payload: bytes = b"", target: int = TARGET_HEADSET) -> bytes:
        p = bytearray(REPORT_LEN)
        p[0], p[2] = REPORT_ID, TRANSACTION_ID
        p[6] = 3 + len(payload) + 1
        p[9] = target
        p[10], p[11], p[12] = cmd, 0x00, len(payload)
        p[13 : 13 + len(payload)] = payload
        x = 0
        for b in p[:62]:
            x ^= b
        p[62] = x
        return bytes(p)

    def command(self, cmd: int, payload: bytes = b"", target: int = TARGET_HEADSET, retries: int = 3) -> bytes:
        def match(r: bytes) -> bool:
            return len(r) >= 13 and r[0] == REPORT_ID and r[2] == TRANSACTION_ID and r[10] == cmd and r[11] == 1

        if self.wired:
            target = TARGET_DONGLE
        to_headset = target == TARGET_HEADSET
        if to_headset and time.monotonic() < self.offline_until:
            raise HeadsetError("headset is off or out of range")
        with self.lock:
            for _ in range(retries):
                r = self.hid.transact(self.packet(cmd, payload, target), match, timeout=0.6)
                if r is None:
                    continue
                if r[1] in (1, 3):  # busy / failure -> Synapse resends
                    continue
                if r[1] != 2:
                    raise HeadsetError(f"cmd 0x{cmd:02x}: {STATUS.get(r[1], hex(r[1]))}")
                return bytes(r[13 : 13 + r[12]])
        if to_headset and not self.link_up():
            self.offline_until = time.monotonic() + 8
            raise HeadsetError("headset is off or out of range")
        raise HeadsetError(f"cmd 0x{cmd:02x}: no response")

    def link_up(self) -> bool:
        """Ask the dongle itself whether the headset is connected."""
        if self.wired:
            return True
        try:
            return bool(self.command(CMD_LINK, target=TARGET_DONGLE, retries=1)[0])
        except HeadsetError:
            return False

    # Each wireless round trip costs ~35 ms and a page refresh asks for the same values many times
    # (all 10 EQ bands read the preset and the band table), so GETs are cached briefly; any SET clears it.
    CACHE_SECONDS = 1.0

    def get(self, cmd: int, target: int = TARGET_HEADSET) -> bytes:
        key = (cmd, target)
        hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < self.CACHE_SECONDS:
            return hit[1]
        data = self.command(cmd, target=target)
        self._cache[key] = (time.monotonic(), data)
        return data

    def forget(self) -> None:
        self._cache.clear()

    def set(self, cmd: int, *values: int) -> None:
        self._cache.clear()
        self.command(cmd | SET, bytes(v & 0xFF for v in values))


class PaProtocol(MabelProtocol):
    """The same commands in the envelope of the BlackShark V2 Pro (2023): "PA" frames, no checksum.

    The receiver has to be switched to "remote" for the headset to hear a request, and back afterwards.
    """

    @staticmethod
    def packet(cmd: int, payload: bytes = b"", target: int = TARGET_HEADSET) -> bytes:
        p = bytearray(REPORT_LEN)
        p[0:3] = REPORT_ID, 0x80, 8 + len(payload)
        p[5:8] = b"PA\x08"
        p[9], p[10], p[12] = 3 + len(payload), cmd, len(payload)
        p[13 : 13 + len(payload)] = payload
        return bytes(p)

    def _remote(self, on: bool) -> None:
        p = bytearray(REPORT_LEN)
        p[0:3] = REPORT_ID, 0x80, 0x07
        p[5:8] = b"PA\x0e"
        p[9:12] = 0x02, 0xE1, int(on)
        self.hid.write(bytes(p))
        time.sleep(0.035)

    def command(self, cmd: int, payload: bytes = b"", target: int = TARGET_HEADSET, retries: int = 3) -> bytes:
        def match(r: bytes) -> bool:
            return len(r) > 15 and r[0] == REPORT_ID and r[12] == cmd and r[13] == 1

        if time.monotonic() < self.offline_until:
            raise HeadsetError("headset is off or out of range")
        with self.lock:
            try:
                self._remote(True)
                if cmd & SET:  # writes are not acknowledged
                    self._remote(True)
                    self.hid.write(self.packet(cmd, payload))
                    return b""
                for _ in range(retries):
                    self._remote(True)
                    r = self.hid.transact(self.packet(cmd, payload), match, timeout=0.2)
                    if r is not None:
                        return bytes(r[15 : 15 + r[14]])
            finally:
                self._remote(False)
        if cmd == CMD_BATTERY:  # the one thing every headset answers: it is off
            self.offline_until = time.monotonic() + 8
        raise HeadsetError(f"cmd 0x{cmd:02x}: no response")

    def link_up(self) -> bool:
        try:
            return bool(self.command(CMD_BATTERY, retries=2))
        except HeadsetError:
            return False


class BarracudaXChroma(Device):
    kind = "headset"
    backend = "hidraw (MabelT3C protocol) + ALSA"
    _drawn: dict[str, int] = {}  # device key -> firmware effect RazerHub is drawing; outlives a rescan

    protocol = MabelProtocol

    def __init__(self, hid_path: str, product_id: int, name: str = "Razer Barracuda X Chroma"):
        super().__init__(name, RAZER_VID, product_id)
        self.proto = self.protocol(hid_path)
        self.hid_path = hid_path
        self.card = alsa.find_card(RAZER_VID, product_id)
        self._bands = list(EQ_CURVES[0])
        self._color = (0, 255, 0)
        self._color2 = (0, 0, 255)
        self._speed = 2
        self._sw_effect: str | None = None
        self.live = False
        self._light_lock = threading.RLock()  # the window switches `live` from a worker thread
        try:
            self.serial = self._ascii(self.proto.get(CMD_SERIAL))
        except OSError:
            pass

    def close(self):
        self.proto.close()

    def present(self) -> bool:
        return self.proto.link_up()

    @staticmethod
    def _ascii(b: bytes) -> str:
        return "".join(chr(c) for c in b if 32 <= c < 127)

    def _byte(self, cmd: int, target: int = TARGET_HEADSET) -> int:
        return self.proto.get(cmd, target)[0]

    def info(self):
        d = super().info()
        d["Serial"] = self.serial or "?"
        try:
            fw = self.proto.get(CMD_FIRMWARE)
            d["Firmware"] = ".".join(str(b) for b in fw[:4])
        except OSError:
            d["Firmware"] = "?"
        d["HID"] = self.hid_path
        if self.card is not None:
            d["ALSA"] = f"card {self.card}"
        return d

    # --- feature helpers ---

    # Verified on fw 1.4.0.0: the band command only writes the Custom slot (preset 255) and the band
    # GET always returns that slot; Game/Music/Movie use curves built into the firmware (the bands
    # Synapse sends after picking them are ignored).
    def _eq_preset(self, v: int):
        self.proto.set(CMD_EQ_PRESET, int(v))

    def _eq_band(self, i: int, v: int):
        bands = self._read_bands()  # start from what is currently audible
        bands[i] = int(v)
        if self._byte(CMD_EQ_PRESET) != 255:
            self._eq_preset(255)
        self._write_bands(bands)
        self._bands = bands

    def _write_bands(self, bands: list[int]) -> None:
        self.proto.set(CMD_EQ_BANDS, *bands)

    def _custom_slot(self) -> list[int]:
        return [b - 256 if b > 127 else b for b in self.proto.get(CMD_EQ_BANDS)[:10]]

    def _write_custom_slot(self, bands):
        bands = [int(b) for b in bands]
        if bands == self._custom_slot():
            return
        preset = self._byte(CMD_EQ_PRESET)
        self._eq_preset(255)
        self._write_bands(bands)
        if preset != 255:
            self._eq_preset(preset)

    def _read_bands(self):
        preset = self._byte(CMD_EQ_PRESET)
        if preset in EQ_CURVES:
            return list(EQ_CURVES[preset])
        raw = self.proto.get(CMD_EQ_BANDS)
        return [b - 256 if b > 127 else b for b in raw[:10]]

    def _current_hid_path(self) -> str:
        """hidraw node of the dongle now (it changes if the dongle re-enumerates)."""
        h = control_interface(self.product_id)
        return h.path if h else self.hid_path

    def _lamp_count(self) -> int:
        try:
            with HidDevice(self.hid_path) as h:
                return h.get_feature_report(0x31, 23)[1] or 6
        except OSError:
            return 6

    def _sw_params(self) -> dict:
        return {"color": self._color, "color2": self._color2, "speed": self._speed}

    def _effect(self, eid):
        with self._light_lock:
            self._set_effect(eid)
            self._sync_live(eid)

    def _sync_live(self, eid=None):
        """Draw the firmware's animated effect `eid` from here while the window shows it."""
        if self._sw_effect or lighting.ENGINE.current(self.key):
            return
        if eid is None:
            eid = self._get_effect()
        if self.live and eid in LIVE_EFFECTS:
            n = self._lamp_count()
            try:
                lighting.ENGINE.start(self.key, lambda: lighting.LampArrayTarget(self._current_hid_path(), n),
                                      lighting.Zones, parts=[(list(range(n)), lighting.LIVE_EFFECTS[LIVE_EFFECTS[eid]],
                                                              {"color": self._color})])
            except OSError:
                return  # the firmware keeps showing the effect
            self._drawn[self.key] = int(eid)
        elif self.key in self._drawn:
            lighting.ENGINE.stop(self.key)
            del self._drawn[self.key]

    def _reclaim(self):
        """A RazerHub that was killed while drawing leaves the LEDs waiting for frames: end that."""
        if not lighting.ENGINE.running(self.key) and self._byte(CMD_EFFECT) == HOST_CONTROLLED:
            lighting.LampArrayTarget(self._current_hid_path(), 1).release()
            time.sleep(0.4)
            self.proto.forget()

    def set_live(self, on):
        with self._light_lock:
            self._reclaim()
            self.live = on
            self._sync_live()

    def led_at(self, zone, u, row):
        return min(5, int(u * 6))  # the lamps go down along the ear cup, the same on both sides

    def _set_effect(self, eid):
        if isinstance(eid, str) and eid in SW_EFFECTS:
            n = self._lamp_count()
            lighting.ENGINE.start(self.key, lambda: lighting.LampArrayTarget(self._current_hid_path(), n),
                                  lighting.SOFTWARE_EFFECTS[eid], **self._sw_params())
            self._sw_effect = eid
            self._drawn.pop(self.key, None)
            return
        self._reclaim()
        was_software = lighting.ENGINE.running(self.key)
        lighting.ENGINE.stop(self.key)
        self._sw_effect = None
        self._drawn.pop(self.key, None)
        eid = int(eid)
        payload = [eid, *self._color] if eid in (1, 2) else [eid]
        # Right after LampArray hands control back the firmware briefly answers "not supported".
        for attempt in range(4 if was_software else 1):
            try:
                self.proto.set(CMD_EFFECT, *payload)
                return
            except HeadsetError:
                if attempt == 3 or not was_software:
                    raise
                time.sleep(0.3)

    def _get_effect(self):
        known = lighting.ENGINE.current(self.key) or self._drawn.get(self.key)
        if known is not None:
            return known
        now, *colors = self.proto.get(CMD_EFFECT)
        if now in (1, 2) and len(colors) >= 3:
            self._color = tuple(colors[:3])
        return None if now == HOST_CONTROLLED else now

    def _set_color(self, rgb, which: str = "_color"):
        setattr(self, which, tuple(rgb))
        if lighting.ENGINE.current(self.key):
            lighting.ENGINE.update(self.key, **self._sw_params())
        elif which == "_color" and self._get_effect() in (1, 2):
            self._effect(self._get_effect())

    def _set_speed(self, v):
        self._speed = int(v)
        lighting.ENGINE.update(self.key, speed=self._speed)

    def _sidetone_level(self, pct: int):
        self.proto.set(CMD_SIDETONE_LEVEL, int(int(pct) / 100 * 15))

    def build_features(self) -> list[Feature]:
        p, b = self.proto, self._byte
        feats = [
            Feature("battery", "Battery", "info", "Status", persist=False, get=lambda: f"{b(CMD_BATTERY)} %"),
            Feature("charging", "Charging", "info", "Status", persist=False,
                    get=lambda: CHARGING.get(b(CMD_CHARGING), "?")),
            Feature("link", "Wireless link", "info", "Status", persist=False,
                    get=lambda: "Connected" if b(CMD_LINK, TARGET_DONGLE) else "Disconnected"),
            Feature("mic_muted", "Microphone (button)", "info", "Status", persist=False,
                    get=lambda: "Muted" if b(CMD_MIC_MUTE) else "Active"),
        ]
        feats += audio.volume_features(self.card)
        feats += [
            Feature("sidetone", "Sidetone (hear yourself)", "toggle", "Microphone",
                    get=lambda: bool(b(CMD_SIDETONE)), set=lambda v: p.set(CMD_SIDETONE, 1 if v else 0)),
            Feature("sidetone_level", "Sidetone level", "range", "Microphone", unit="%",
                    get=lambda: -(-b(CMD_SIDETONE_LEVEL) * 100 // 15), set=self._sidetone_level,
                    depends_on=("sidetone", True)),
            Feature("eq_custom", "Custom EQ slot", "info", "Equalizer (hardware)", hidden=True,
                    get=self._custom_slot, set=self._write_custom_slot),
            Feature("eq_preset", "Preset", "choice", "Equalizer (hardware)", options=EQ_PRESETS,
                    get=lambda: b(CMD_EQ_PRESET), set=self._eq_preset,
                    help="Game/Music/Movie are built into the headset; moving a band switches to Custom."),
        ]
        for i, label in enumerate(EQ_BANDS):
            feats.append(Feature(f"eq_{i}", label, "range", "Equalizer (hardware)", minimum=-6, maximum=6,
                                 unit="dB", persist=False, get=lambda i=i: self._read_bands()[i],
                                 set=lambda v, i=i: self._eq_band(i, v)))
        feats += [
            Feature("brightness", "Brightness", "range", "Chroma lighting", unit="%",
                    get=lambda: round(100 * b(CMD_BRIGHTNESS) / 255),
                    set=lambda v: p.set(CMD_BRIGHTNESS, round(min(int(v), 100) * 255 / 100))),
            Feature("effect", "Effect", "choice", "Chroma lighting", options={**EFFECTS, **SW_EFFECTS},
                    get=self._get_effect, set=self._effect,
                    help="Effects with a dot are drawn by RazerHub: they run while it is open or in the tray."),
            Feature("color", "Color", "color", "Chroma lighting", get=lambda: self._color, set=self._set_color,
                    depends_on=("effect", {1, 2, "sw_starlight", "sw_breathing", "sw_audio"})),
            Feature("color2", "Second color", "color", "Chroma lighting", get=lambda: self._color2,
                    set=lambda v: self._set_color(v, "_color2"),
                    depends_on=("effect", {"sw_starlight", "sw_breathing", "sw_audio"})),
            Feature("speed", "Speed", "choice", "Chroma lighting", options=lighting.SPEEDS,
                    get=lambda: self._speed, set=self._set_speed,
                    depends_on=("effect", {"sw_starlight", "sw_breathing", "sw_wave", "sw_ambient"})),
            Feature("ambient_region", "Screen region", "choice", "Chroma lighting", options=lighting.AMBIENT_REGIONS,
                    get=lambda: lighting.ambient_region(self.key), set=lambda v: lighting.set_ambient_region(self.key, v),
                    depends_on=("effect", {"sw_ambient"}), help=lighting.AMBIENT_HELP),
        ]
        feats += audio.surround_features(self.name) + audio.mic_eq_features(self.name)
        feats += [
            Feature("auto_off", "Auto power-off", "choice", "Power", options=AUTO_OFF,
                    get=lambda: b(CMD_AUTO_OFF), set=lambda v: p.set(CMD_AUTO_OFF, int(v))),
        ]
        return feats


class RazerHeadset(BarracudaXChroma):
    """Another model: the same settings, minus the ones this headset does not answer for."""

    backend = "hidraw (Razer headset protocol) + ALSA"
    experimental = True
    # feature ids -> the command that must be answered for them to be offered
    NEEDS = {"battery": CMD_BATTERY, "charging": CMD_CHARGING, "mic_muted": CMD_MIC_MUTE, "sidetone": CMD_SIDETONE,
             "sidetone_level": CMD_SIDETONE_LEVEL, "auto_off": CMD_AUTO_OFF, "dnd": CMD_DND, "eq_preset": CMD_EQ_PRESET,
             "eq_custom": CMD_EQ_BANDS, **{f"eq_{i}": CMD_EQ_BANDS for i in range(10)}, "brightness": CMD_BRIGHTNESS,
             **dict.fromkeys(("effect", "color", "color2", "speed", "ambient_region"), CMD_EFFECT)}
    _eq_offset: int | None = None  # the BlackShark V2 HyperSpeed stores each band 5 dB lower than it is told

    def _answers(self, cmd: int) -> bool:
        try:
            return bool(self.proto.get(cmd))
        except HeadsetError:
            return False

    def build_features(self) -> list[Feature]:
        feats = super().build_features()
        feats.append(Feature("dnd", "Block Bluetooth calls while playing", "toggle", "Audio",
                             get=lambda: bool(self._byte(CMD_DND)), set=lambda v: self.proto.set(CMD_DND, int(bool(v)))))
        answers = {cmd: self._answers(cmd) for cmd in set(self.NEEDS.values())}
        feats = [f for f in feats if answers.get(self.NEEDS.get(f.id), True)]
        lamps = any(0x59 in h.usage_pages for h in enumerate_hidraw(RAZER_VID, self.product_id))
        for f in feats:
            if f.id == "effect" and not lamps:  # RazerHub cannot draw on it: firmware effects only
                f.options, f.help = dict(EFFECTS), ""
            elif f.id == "auto_off" and (now := self._byte(CMD_AUTO_OFF)) not in f.options:
                f.options = dict(sorted({**f.options, now: f"{now} min"}.items()))
        self._lamps = lamps
        return feats

    def set_live(self, on):
        if getattr(self, "_lamps", False):
            super().set_live(on)

    def _reclaim(self):
        if getattr(self, "_lamps", False):
            super()._reclaim()

    def _write_bands(self, bands: list[int]) -> None:
        """Write the Custom curve; a headset that stores it shifted is told the difference once."""
        self.proto.set(CMD_EQ_BANDS, *(b + (self._eq_offset or 0) for b in bands))
        if self._eq_offset is None:
            time.sleep(0.1)
            stored = self._custom_slot()
            shifts = {want - got for want, got in zip(bands, stored)}
            self._eq_offset = shifts.pop() if len(shifts) == 1 else 0
            if self._eq_offset:
                self.proto.set(CMD_EQ_BANDS, *(b + self._eq_offset for b in bands))
        time.sleep(0.04)
        self.proto.set(CMD_EQ_PRESET, 255)  # puts the stored curve into the sound


class BlackSharkV2Pro(RazerHeadset):
    protocol = PaProtocol
    ESPORTS = {0xFA: "Esports 1", 0xFE: "Esports 2", 0xFB: "Esports 3", 0xFD: "Esports 4", 0xFC: "Esports 5"}

    def build_features(self):
        feats = super().build_features()
        for f in feats:
            if f.id == "eq_preset":
                f.options = {**f.options, **self.ESPORTS}
        return feats

    def _eq_preset(self, v: int):
        for _ in range(4):  # changing between the two families of presets takes it a second try
            try:
                self.proto.get(CMD_EQ_PREPARE)
            except HeadsetError:
                pass
            self.proto.set(CMD_EQ_PRESET, int(v))
            self.proto.set(CMD_EQ_FAMILY, 2 if int(v) in self.ESPORTS else 1)
            time.sleep(0.15)
            if self._byte(CMD_EQ_PRESET) == int(v):
                return
        raise HeadsetError("the headset did not take that preset, try again")


# product id -> driver, name (None: as the USB descriptor says), on its cable
SUPPORTED = {
    0x0574: (BarracudaXChroma, "Razer Barracuda X Chroma", False),
    0x0565: (RazerHeadset, "Razer BlackShark V2 HyperSpeed", False),
    0x0566: (RazerHeadset, "Razer BlackShark V2 HyperSpeed", False),
    0x056E: (RazerHeadset, "Razer BlackShark V2 HyperSpeed", True),
    0x0555: (BlackSharkV2Pro, "Razer BlackShark V2 Pro (2023)", False),
}


def control_interface(product_id: int) -> HidInterface | None:
    """The interface that carries the commands: report id 2 on a vendor page."""
    for page in (0xFF14, 0xFF00):
        for h in enumerate_hidraw(RAZER_VID, product_id):
            if page in h.usage_pages and REPORT_ID in h.report_ids():
                return h
    return None


def discover() -> list[Device]:
    out = []
    for pid, (cls, name, wired) in SUPPORTED.items():
        h = control_interface(pid)
        if h is None:
            continue
        try:
            device = cls(h.path, pid, name)
        except OSError:
            continue
        device.proto.wired = wired
        out.append(device)
    # Models that are not on the list but have the same control interface are worth asking.
    from .. import catalog

    for usb in catalog.plugged_in():
        if usb.kind != "headset" or usb.product_id in SUPPORTED or usb.product_id in catalog.ON_CABLE \
                or usb.product_id in catalog.openrazer_devices():
            continue
        h = next((h for h in enumerate_hidraw(RAZER_VID, usb.product_id) if 0xFF14 in h.usage_pages), None)
        if h is None:
            continue
        try:
            device = RazerHeadset(h.path, usb.product_id, usb.name)
        except OSError:
            continue
        if device._answers(CMD_BATTERY) or device._answers(CMD_SERIAL):
            out.append(device)
        else:
            device.close()
    return out
