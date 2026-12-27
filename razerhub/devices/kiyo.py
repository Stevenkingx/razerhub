"""Razer Kiyo V2 vendor features over the ISP command channel (XU unit 6).

RzNative_GenericCamera.dll
(CRzDeviceAccess::AsyncHandleSendISPCommand) writes an 8-byte command to
selector 1, sleeps 10 ms and reads the 8-byte reply from selector 2; reply
byte 0 is a status code.
"""
from __future__ import annotations

import threading
import time

from .. import profiles
from ..backends import v4l2
from .base import Feature
from .webcam import UvcWebcam

ISP_UNIT, ISP_SEL_CMD, ISP_SEL_RSP = 6, 1, 2
ISP_ERRORS = {
    0xFF: "the camera did not respond",
    0x84: "stop the preview/stream to change this setting",
    0x85: "invalid parameter",
    0x86: "camera busy, try again",
}

ISO = {1: "100", 2: "200", 3: "400", 4: "800", 5: "1600", 6: "3200", 7: "6400"}
# Synapse's 32-step shutter slider (UI DeviceInfo), in µs.
SHUTTER_US = {us: f"1/{round(1_000_000 / us)} s" for us in (
    500, 625, 781, 1000, 1250, 1563, 2000, 2500, 3125, 4000, 5000, 6250, 8333, 10000, 11111, 13333, 16666,
    20000, 25000, 30303, 33333, 40000, 41666, 50000, 58823, 62500, 66666, 76923, 83333, 90909, 100000)}
# Image presets from the Kiyo UI bundle: brightness, contrast, saturation, white balance (None = auto).
IMAGE_PRESETS = {
    "default": ("Default", 128, 128, 128, None),
    "cool": ("Cool", 85, 120, 180, 3700),
    "vibrant": ("Vibrant", 90, 150, 170, None),
    "warm": ("Warm", 110, 128, 140, 6000),
}
VIEW_SLOTS = {i: f"View {i}" for i in range(1, 6)}
METERING = {0: "Average", 1: "Center", 5: "Face"}
HDR_MODES = {0: "Dark room", 1: "Bright room"}
FOV = {0: "Wide (no crop)", 1: "Medium", 2: "Narrow"}
AF_TRACKING = {0: "Responsive", 1: "Passive"}
AF_METHOD = {0: "Standard", 1: "Face detection"}


class IspError(OSError):
    pass


class KiyoV2(UvcWebcam):
    backend = "V4L2 / UVC + XU ISP (unit 6)"

    def __init__(self, node):
        super().__init__(node)
        self.lock = threading.Lock()
        # Values with no read-back command are remembered (and saved in profiles).
        self._iso, self._shutter, self._fov, self._af_tracking, self._low_light = 4, 16666, 0, 1, False
        self._mjpeg_auto, self._view_slot = True, 1

    def isp(self, *cmd: int) -> bytes:
        data = bytes(cmd) + bytes(8 - len(cmd))
        with self.lock:
            self.dev.xu_set(ISP_UNIT, ISP_SEL_CMD, data)
            time.sleep(0.01)
            rsp = self.dev.xu_get(ISP_UNIT, ISP_SEL_RSP, 8)
        if rsp[0] != 0:
            raise IspError(ISP_ERRORS.get(rsp[0], f"error 0x{rsp[0]:02x}"))
        return rsp

    def status(self) -> dict[str, int]:
        r = self.isp(0xC0, 0x03, 0x11)
        return {"ldc": r[2], "hdr": r[3], "hdr_mode": r[4], "af_mode": r[5], "anr": r[6]}

    def info(self):
        d = super().info()
        try:
            r = self.isp(0xC0, 0x03, 0x01)
            d["Firmware"] = f"{r[2]}.{r[3]}.{r[4]}.{r[5]}"
            self.serial = "".join(chr(c) for n in (1, 2, 3) for c in self.isp(0xC0, 0x01, n)[3:8] if 32 <= c < 127)
            d["Serial"] = self.serial
        except OSError:
            pass
        return d

    # --- setters needing combined state ---

    def _set_fov(self, m: int):
        # setFieldOfView in mw/6259.js: m=0 -> LDC(0,0); m=1/2 -> LDC(0,m) then LDC(1,m)
        m = int(m)
        self.isp(0xFF, 0x01, 0, 0x03, m)
        if m:
            self.isp(0xFF, 0x01, 1, 0x03, m)
        self._fov = m

    def _set_af(self, method: int | None = None, low_light: bool | None = None):
        if method is None:
            method = self.isp(0xC0, 0x0A, 0x00)[2]
        if low_light is not None:
            self._low_light = bool(low_light)
        self.isp(0xC0, 0x0A, 0x01, int(method), 0, 0, 0, int(self._low_light))

    def _set_shutter(self, us: int):
        us = int(us)
        self.isp(0xC0, 0x09, 0x05, *us.to_bytes(4, "big"))
        self._shutter = us

    def _set_image_preset(self, key: str):
        _, b, c, sat, wb = IMAGE_PRESETS[key]
        for fid, v in (("brightness", b), ("contrast", c), ("saturation", sat)):
            self.feature(fid).set(v)
        self.feature("wb_auto").set(wb is None)
        if wb is not None:
            self.feature("wb_temperature").set(wb)

    def _get_image_preset(self) -> str | None:
        """The preset the current values belong to, or None if they were adjusted."""
        read = lambda fid: self.feature(fid).read()
        now = (read("brightness"), read("contrast"), read("saturation"),
               None if read("wb_auto") else read("wb_temperature"))
        return next((k for k, v in IMAGE_PRESETS.items() if v[1:] == now), None)

    def _views(self) -> dict:
        return profiles.setting(f"kiyo_views:{self.key}", {}) or {}

    def _save_view(self):
        views = self._views()
        views[str(self._view_slot)] = [self.feature(f).read() for f in ("zoom", "pan", "tilt")]
        profiles.set_setting(f"kiyo_views:{self.key}", views)

    def _go_view(self, slot: int):
        self._view_slot = int(slot)
        saved = self._views().get(str(slot))
        if saved:
            for fid, v in zip(("zoom", "pan", "tilt"), saved):
                self.feature(fid).set(v)

    def _set_mjpeg_auto(self, on: bool):
        if on:
            self.isp(0xC0, 0x0E, 0x09, 1, 0, 0, 5)
        else:
            self.isp(0xC0, 0x0E, 0x09, 0, 0, 0, 0)
            self.isp(0xC0, 0x0E, 0x0B, 80)
        self._mjpeg_auto = bool(on)

    def _set_audio(self, anr: bool | None = None, ccv: bool | None = None):
        cur = self.isp(0xC0, 0x0E, 0xA1)
        a = int(cur[3] if anr is None else bool(anr))
        c = int(cur[4] if ccv is None else bool(ccv))
        # Same sequence as SetAudioFunction in RzNative_GenericCamera.dll: set, save to flash, reboot.
        self.isp(0xC0, 0x0E, 0xA0, a, c)
        self.isp(0xC0, 0x03, 0xA8)
        try:
            self.isp(0xC0, 0x0E, 0x07, 0x02)
        except OSError:
            pass  # the camera is already re-enumerating

    def reset_defaults(self):
        super().reset_defaults()
        # Synapse camera defaults (ISP side).
        for cmd in ((0xFF, 0x02, 1), (0xFF, 0x07, 0), (0xC0, 0x0E, 0x02, 1), (0xC0, 0x0E, 0x01, 1),
                    (0xC0, 0x0E, 0x03, 0), (0xC0, 0x0E, 0x04, 5), (0xC0, 0x0E, 0x05, 30), (0xC0, 0x09, 0x01, 4),
                    (0xC0, 0x0A, 0x01, 1, 0, 0, 0, 0), (0xFF, 0x06, 1)):
            try:
                self.isp(*cmd)
            except OSError:
                pass
        self._iso, self._af_tracking = 4, 1

    def vendor_features(self) -> list[Feature]:
        isp = self.isp
        st = lambda k: self.status()[k]
        return [
            Feature("image_preset", "Image preset", "choice", "Razer image", refresh_all=True,
                    options={k: v[0] for k, v in IMAGE_PRESETS.items()},
                    get=self._get_image_preset, set=self._set_image_preset,
                    help="Sets brightness, contrast, saturation and white balance."),
            Feature("hdr", "HDR", "toggle", "Razer image",
                    get=lambda: bool(st("hdr")), set=lambda v: isp(0xFF, 0x02, int(bool(v))),
                    help="May require stopping the preview."),
            Feature("hdr_mode", "HDR mode", "choice", "Razer image", options=HDR_MODES,
                    get=lambda: st("hdr_mode"), set=lambda v: isp(0xFF, 0x07, int(v)), depends_on=("hdr", True)),
            Feature("fov", "Field of view", "choice", "Razer image", options=FOV,
                    get=lambda: self._fov, set=self._set_fov,
                    help="Lens distortion correction; requires stopping the preview."),
            Feature("mirror", "Mirror", "toggle", "Razer image",
                    get=lambda: bool(isp(0xC0, 0x0E, 0x03, 0x02)[3]), set=lambda v: isp(0xC0, 0x0E, 0x03, int(bool(v)))),
            Feature("dnr_3d", "3D noise reduction", "toggle", "Razer image",
                    get=lambda: bool(isp(0xC0, 0x0E, 0x01, 0x02)[3]), set=lambda v: isp(0xC0, 0x0E, 0x01, int(bool(v)))),
            Feature("dnr_2d", "2D noise reduction", "toggle", "Razer image",
                    get=lambda: bool(isp(0xC0, 0x0E, 0x02, 0x02)[3]), set=lambda v: isp(0xC0, 0x0E, 0x02, int(bool(v)))),
            Feature("metering", "Exposure metering", "choice", "Razer exposure", options=METERING,
                    get=lambda: isp(0xC0, 0x0E, 0x04, 0x10)[3], set=lambda v: isp(0xC0, 0x0E, 0x04, int(v)),
                    depends_on=("exposure_auto", 3)),
            Feature("ev", "EV compensation", "range", "Razer exposure", minimum=-30, maximum=30, unit="×0.1 EV",
                    get=lambda: isp(0xC0, 0x0E, 0x06)[3] - 30, set=lambda v: isp(0xC0, 0x0E, 0x05, int(v) + 30),
                    depends_on=("exposure_auto", 3)),
            Feature("iso", "ISO", "choice", "Razer exposure", options=ISO, depends_on=("exposure_auto", 1),
                    get=lambda: self._iso, set=lambda v: (isp(0xC0, 0x09, 0x01, int(v)), setattr(self, "_iso", int(v)))),
            Feature("shutter", "Shutter speed", "choice", "Razer exposure", options=SHUTTER_US,
                    get=lambda: int.from_bytes(isp(0xC0, 0x09, 0x06)[3:7], "big") or self._shutter,
                    set=self._set_shutter, depends_on=("exposure_auto", 1)),
            Feature("live_iso", "Current ISO", "info", "Razer exposure", persist=False,
                    get=lambda: int.from_bytes(isp(0xC0, 0x09, 0x08)[3:7], "big") or "auto"),
            Feature("af_method", "Autofocus method", "choice", "Focus", options=AF_METHOD,
                    get=lambda: isp(0xC0, 0x0A, 0x00)[2], set=lambda v: self._set_af(method=int(v)),
                    depends_on=("focus_auto", True)),
            Feature("af_low_light", "Low-light focus", "toggle", "Focus",
                    get=lambda: bool(isp(0xC0, 0x0A, 0x00)[7]), set=lambda v: self._set_af(low_light=bool(v))),
            Feature("af_tracking", "Tracking sensitivity", "choice", "Focus", options=AF_TRACKING,
                    get=lambda: self._af_tracking, depends_on=("focus_auto", True),
                    set=lambda v: (isp(0xFF, 0x06, int(v)), setattr(self, "_af_tracking", int(v)))),
            Feature("view_preset", "View preset", "choice", "View presets", options=VIEW_SLOTS, refresh_all=True,
                    get=lambda: self._view_slot, set=self._go_view, persist=False,
                    help="Recalls the zoom/pan/tilt saved in this slot."),
            Feature("save_view", "Save current zoom/pan/tilt to selected view", "action", "View presets",
                    set=lambda _: self._save_view(), persist=False),
            Feature("mic_anr", "Microphone noise reduction", "toggle", "Microphone",
                    get=lambda: bool(isp(0xC0, 0x0E, 0xA1)[3]), set=lambda v: self._set_audio(anr=v), persist=False,
                    help="The camera saves this to flash and restarts (a few seconds), like in Synapse."),
            Feature("mic_ccv", "Crystal Clear Voice", "toggle", "Microphone",
                    get=lambda: bool(isp(0xC0, 0x0E, 0xA1)[4]), set=lambda v: self._set_audio(ccv=v), persist=False,
                    help="The camera saves this to flash and restarts (a few seconds), like in Synapse."),
            Feature("mjpeg_auto", "Adaptive MJPEG quality", "toggle", "Advanced",
                    get=lambda: self._mjpeg_auto, set=self._set_mjpeg_auto,
                    help="Requires stopping the preview."),
            Feature("save_flash", "Save Razer settings to camera", "action", "Advanced", persist=False,
                    set=lambda _: isp(0xC0, 0x03, 0xA8),
                    help="Like Synapse's Save button: writes to the camera's flash memory."),
        ]


class KiyoPro(UvcWebcam):
    """Vendor settings of the Kiyo Pro, from the cameractrls project's notes. It cannot be asked for the
    current values, so the last ones set are remembered."""

    backend = "V4L2 / UVC + XU ISP"
    experimental = True
    GUID = bytes.fromhex("d09ee4237811314fae52d2fb8a8d3b48")
    FOV_COMMANDS = {0: [(0xFF, 1, 0, 3, 0)], 1: [(0xFF, 1, 0, 3, 1), (0xFF, 1, 1, 3, 1)],
                    2: [(0xFF, 1, 0, 3, 2), (0xFF, 1, 1, 3, 2)]}

    def __init__(self, node):
        super().__init__(node)
        self.unit = extension_unit(self.usb_path, self.GUID)
        self._values = {"hdr": False, "hdr_mode": 1, "fov": 0, "af_tracking": 1}

    def _send(self, *command: int) -> None:
        self.dev.xu_set(self.unit, ISP_SEL_CMD, bytes(command) + bytes(8 - len(command)))

    def _setting(self, fid: str, label: str, kind: str, group: str, send, **kw) -> Feature:
        def put(v):
            v = bool(v) if kind == "toggle" else int(v)
            for command in send(v):
                self._send(*command)
            self._values[fid] = v
        return Feature(fid, label, kind, group, get=lambda: self._values[fid], set=put, **kw)

    def vendor_features(self):
        if self.unit is None:
            return []
        return [
            self._setting("hdr", "HDR", "toggle", "Razer image", lambda v: [(0xFF, 2, int(v))]),
            self._setting("hdr_mode", "HDR mode", "choice", "Razer image", lambda v: [(0xFF, 7, v)],
                          options=HDR_MODES, depends_on=("hdr", True)),
            self._setting("fov", "Field of view", "choice", "Razer image", self.FOV_COMMANDS.__getitem__,
                          options={0: "Wide", 1: "Medium", 2: "Narrow"}),
            self._setting("af_tracking", "Tracking sensitivity", "choice", "Focus", lambda v: [(0xFF, 6, v)],
                          options=AF_TRACKING),
            Feature("save", "Save settings to the camera", "action", "Advanced", persist=False,
                    set=lambda _: self._send(0xC0, 0x03, 0xA8)),
        ]


def extension_unit(usb_path: str, guid: bytes, root: str = "/sys/bus/usb/devices") -> int | None:
    """Id of a UVC extension unit: in the USB descriptors it is the byte before the unit's GUID."""
    try:
        with open(f"{root}/{usb_path}/descriptors", "rb") as f:
            raw = f.read()
    except OSError:
        return None
    at = raw.find(guid)
    return raw[at - 1] if at > 0 else None


MODELS = {0x0E0B: KiyoV2, 0x0E05: KiyoPro}
