"""What every Razer audio device can do through standard USB audio: volumes, surround and microphone EQ.

`UsbAudio` covers headsets, microphones and speakers without a driver of their own; the headset
driver and the Kraken models OpenRazer lights up use the same features.
"""
from __future__ import annotations

from .. import audiofx
from ..backends import alsa
from .base import RAZER_VID, Device, Feature


def volume_features(card: int | None) -> list[Feature]:
    if card is None:
        return []
    playback, capture = alsa.main_controls(card)
    feats = []
    for name, fid, label, group in ((playback, "volume", "Headphone volume", "Audio"),
                                    (capture, "mic_volume", "Microphone volume", "Microphone")):
        ctl = alsa.get_control(card, name) if name else None
        if ctl is None:
            continue
        feats.append(Feature(fid, label, "range", group, minimum=0, maximum=100, unit="%",
                             get=lambda n=name, c=ctl: round(100 * alsa.get_control(card, n).value / max(c.maximum, 1)),
                             set=lambda v, n=name, c=ctl: alsa.set_level(card, n, round(int(v) * c.maximum / 100))))
        if ctl.switch is not None:
            feats.append(Feature(f"{fid}_on", label.replace(" volume", " enabled"), "toggle", group,
                                 get=lambda n=name: bool(alsa.get_control(card, n).switch),
                                 set=lambda v, n=name: alsa.set_switch(card, n, bool(v))))
    return feats


def surround_features(name: str) -> list[Feature]:
    return [Feature("surround", "Virtual 7.1 surround", "toggle", "Surround",
                    get=lambda: audiofx.FX.running("surround"), set=lambda v: audiofx.FX.set_surround(bool(v), name),
                    help="Adds a 'RazerHub Virtual 7.1' output (HRTF) and makes it the default; "
                         "games and movies with 5.1/7.1 audio get positional sound on the headset.")]


def mic_eq_features(name: str) -> list[Feature]:
    def set_preset(key: str):
        audiofx.FX.set_mic_eq(audiofx.FX.running("mic_eq"), name, mic_eq_preset=key)

    def set_band(i: int, v: int):
        bands = audiofx.FX.mic_gains()
        bands[i] = int(v)
        audiofx.FX.set_mic_eq(True, name, mic_eq_preset="custom", mic_eq_bands=bands)

    feats = [
        Feature("mic_eq", "Equalizer", "toggle", "Microphone equalizer", get=lambda: audiofx.FX.running("mic_eq"),
                set=lambda v: audiofx.FX.set_mic_eq(bool(v), name),
                help="Adds a '(RazerHub EQ)' microphone with Synapse's mic EQ curves and makes it the default."),
        Feature("mic_eq_preset", "Preset", "choice", "Microphone equalizer",
                options={k: v[0] for k, v in audiofx.MIC_PRESETS.items()},
                get=lambda: audiofx.FX.config()["mic_eq_preset"], set=set_preset, depends_on=("mic_eq", True)),
    ]
    for i, f in enumerate(audiofx.MIC_BANDS):
        feats.append(Feature(f"mic_eq_{i}", f"Mic {f if f < 1000 else f // 1000}{'' if f < 1000 else 'k'}Hz",
                             "range", "Microphone equalizer", minimum=-12, maximum=12, unit="dB",
                             persist=False, get=lambda i=i: audiofx.FX.mic_gains()[i],
                             set=lambda v, i=i: set_band(i, v), depends_on=("mic_eq", True)))
    return feats


class UsbAudio(Device):
    """A Razer headset, microphone or speaker without a specific driver."""

    backend = "USB audio (ALSA + PipeWire)"

    def __init__(self, name: str, product_id: int, card: int):
        super().__init__(name, RAZER_VID, product_id)
        self.card = card
        self.playback, self.capture = alsa.main_controls(card)
        self.kind = "headset" if self.playback and self.capture else "microphone" if self.capture else "speaker"

    def build_features(self):
        feats = volume_features(self.card)
        for f in feats:
            if self.kind == "speaker":
                f.label = f.label.replace("Headphone", "Speaker")
        if self.kind == "headset":
            feats += surround_features(self.name)
        if self.capture:
            feats += mic_eq_features(self.name)
        return feats


def discover(claimed: set[int] = frozenset()) -> list[Device]:
    from ..catalog import plugged_in

    out = []
    for usb in plugged_in():
        if usb.product_id in claimed or usb.kind == "webcam":
            continue
        card = alsa.find_card(RAZER_VID, usb.product_id)
        if card is not None:
            device = UsbAudio(usb.name, usb.product_id, card)
            if device.playback or device.capture:
                out.append(device)
            claimed = {*claimed, usb.product_id}
    return out
