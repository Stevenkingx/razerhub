"""Razer webcams: standard UVC controls via V4L2 plus per-model vendor XUs."""
from __future__ import annotations

from ..backends import v4l2
from .base import RAZER_VID, Device, Feature

# Spanish labels and grouping for the standard UVC controls Synapse shows.
STANDARD = {
    v4l2.CID_EXPOSURE_AUTO: ("exposure_auto", "Exposure mode", "Exposure"),
    v4l2.CID_EXPOSURE_ABSOLUTE: ("exposure", "Exposure", "Exposure"),
    v4l2.CID_EXPOSURE_AUTO_PRIORITY: ("exposure_priority", "Dynamic framerate", "Exposure"),
    v4l2.CID_GAIN: ("gain", "Gain (ISO)", "Exposure"),
    v4l2.CID_BACKLIGHT_COMPENSATION: ("backlight", "Backlight compensation", "Exposure"),
    v4l2.CID_BRIGHTNESS: ("brightness", "Brightness", "Image"),
    v4l2.CID_CONTRAST: ("contrast", "Contrast", "Image"),
    v4l2.CID_SATURATION: ("saturation", "Saturation", "Image"),
    v4l2.CID_SHARPNESS: ("sharpness", "Sharpness", "Image"),
    v4l2.CID_WHITE_BALANCE_AUTO: ("wb_auto", "Auto white balance", "White balance"),
    v4l2.CID_WHITE_BALANCE_TEMPERATURE: ("wb_temperature", "Temperature", "White balance"),
    v4l2.CID_FOCUS_AUTO: ("focus_auto", "Autofocus", "Focus"),
    v4l2.CID_FOCUS_ABSOLUTE: ("focus", "Manual focus", "Focus"),
    v4l2.CID_ZOOM_ABSOLUTE: ("zoom", "Zoom", "Framing"),
    v4l2.CID_PAN_ABSOLUTE: ("pan", "Pan", "Framing"),
    v4l2.CID_TILT_ABSOLUTE: ("tilt", "Tilt", "Framing"),
    v4l2.CID_POWER_LINE_FREQUENCY: ("anti_flicker", "Anti-flicker", "Image"),
}
UNITS = {"wb_temperature": "K"}
GROUP_ORDER = ["Razer image", "Image", "Razer exposure", "Exposure", "White balance", "Focus",
               "Framing", "View presets", "Microphone", "Advanced"]
DEPENDS = {"exposure": ("exposure_auto", 1), "wb_temperature": ("wb_auto", False), "focus": ("focus_auto", False)}


class UvcWebcam(Device):
    kind = "webcam"
    backend = "V4L2 / UVC"

    def __init__(self, node: v4l2.VideoNode):
        super().__init__(node.name, node.vendor_id, node.product_id)
        self.video_path = node.path
        self.usb_path = node.usb_path
        self.dev = v4l2.V4L2Device(node.path)

    def close(self):
        self.dev.close()

    def info(self):
        d = super().info()
        d["Node"] = self.video_path
        if self.usb_speed:
            d["USB"] = f"{self.usb_speed} Mbps"
        return d

    @property
    def usb_speed(self) -> int:
        try:
            return int(open(f"/sys/bus/usb/devices/{self.usb_path}/speed").read())
        except (OSError, ValueError):
            return 0

    def standard_features(self) -> list[Feature]:
        feats = []
        for c in self.dev.controls():
            fid, label, group = STANDARD.get(c.id, (f"ctrl_{c.id:x}", c.name, "Advanced"))
            kind = {v4l2.TYPE_BOOLEAN: "toggle", v4l2.TYPE_MENU: "choice",
                    v4l2.TYPE_INTEGER_MENU: "choice"}.get(c.type, "range")
            if fid == "exposure_auto":
                c.menu = {k: {1: "Manual", 3: "Auto"}.get(k, v) for k, v in c.menu.items()}
            elif fid == "anti_flicker":
                c.menu = {k: {0: "Off"}.get(k, v) for k, v in c.menu.items()}
            if kind == "range" and (c.minimum, c.maximum) == (0, 1):
                kind = "toggle"
            get = lambda cid=c.id, k=kind: bool(self.dev.get(cid)) if k == "toggle" else self.dev.get(cid)
            setter = None if c.read_only else (lambda v, cid=c.id: self.dev.set(cid, int(v)))
            feats.append(Feature(
                fid, label, kind, group, get=get, set=setter, minimum=c.minimum, maximum=c.maximum,
                step=max(c.step, 1), unit=UNITS.get(fid, ""), options=c.menu, default=c.default,
                depends_on=DEPENDS.get(fid),
            ))
        order = {fid: i for i, (fid, _, _) in enumerate(STANDARD.values())}
        feats.sort(key=lambda f: (GROUP_ORDER.index(f.group) if f.group in GROUP_ORDER else 99,
                                  order.get(f.id, 99)))
        return feats

    def vendor_features(self) -> list[Feature]:
        return []

    def build_features(self) -> list[Feature]:
        feats = self.vendor_features() + self.standard_features()
        feats.sort(key=lambda f: GROUP_ORDER.index(f.group) if f.group in GROUP_ORDER else 99)
        feats.append(Feature("reset", "Restore factory defaults", "action", "Advanced", refresh_all=True,
                             set=lambda _: self.reset_defaults(), persist=False))
        return feats

    def reset_defaults(self):
        # Auto modes first so the manual values they gate are writable afterwards.
        feats = sorted(self.features(), key=lambda f: f.depends_on is not None)
        for f in feats:
            if f.default is not None and f.writable and f.kind != "action":
                try:
                    f.set(f.default)
                except OSError:
                    pass


def discover() -> list[Device]:
    from . import kiyo

    out = []
    for node in v4l2.enumerate_video(RAZER_VID):
        if node.index != 0:  # metadata node
            continue
        cls = kiyo.MODELS.get(node.product_id, UvcWebcam)
        try:
            out.append(cls(node))
        except OSError:
            continue
    return out
