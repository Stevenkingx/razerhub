"""Software audio effects with PipeWire filter-chains (Synapse's 7.1 / mic EQ equivalents).

Synapse does virtual 7.1 (THX Spatial Audio) and its hidden mic EQ on the PC,
not in the headset. RazerHub runs each effect as a small `pipewire -c <conf>`
client hosting a filter-chain, so nothing in the user's PipeWire config is
touched and stopping the process removes the virtual device:

  * "RazerHub Virtual 7.1" sink: HeSuVi-layout convolver with an HRIR that is
    synthesized locally from a spherical-head model (no third-party files).
  * "<headset> (RazerHub EQ)" source: 10 peaking filters on the headset mic,
    with the micboost / broadcast / conference curves from Synapse's middleware.
"""
from __future__ import annotations

import json
import subprocess
import time
import wave
from pathlib import Path

import numpy as np

from . import profiles
from .devices.base import USER_ACTION

RUNTIME = profiles.CONFIG / "audiofx"
MIC_BANDS = [125, 250, 500, 750, 1000, 2000, 3000, 4000, 5000, 6000]
MIC_PRESETS = {  # micBandPreset in the 1396 middleware (dB)
    "flat": ("Flat", [0] * 10),
    "micboost": ("Mic boost", [0, 2, 3, 4, 5, 5, 5, 4, 3, 1]),
    "broadcast": ("Broadcast", [4, 4, 4, 3, -2, -7, -4, -2, -3, -5]),
    "conference": ("Conference", [-8, -7, -5, -3, -1, 1, 3, 2, 1, 0]),
    "custom": ("Custom", None),
}
SURROUND_SINK = "razerhub_virtual_surround"
MIC_EQ_SOURCE = "razerhub_mic_eq"


def _pactl_json(kind: str) -> list[dict]:
    try:
        out = subprocess.run(["pactl", "-f", "json", "list", kind], capture_output=True, text=True, timeout=3).stdout
        return json.loads(out)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []


def find_node(kind: str, description: str) -> str | None:
    """Pulse/PipeWire node name of the device's sink/source (skipping monitors and our own nodes)."""
    for n in _pactl_json(kind):
        name = n.get("name", "")
        if description.lower() in n.get("description", "").lower() and not name.endswith(".monitor") \
                and not name.startswith(("razerhub", "effect_")):
            return name
    return None


def _default(kind: str) -> str:
    return subprocess.run(["pactl", f"get-default-{kind}"], capture_output=True, text=True).stdout.strip()


# ----------------------------------------------------------------------------- HRIR synthesis

# HeSuVi 14-channel order: speaker/ear pairs.
HESUVI = ["FL_L", "FL_R", "SL_L", "SL_R", "RL_L", "RL_R", "FC_L", "FR_R", "FR_L", "SR_R", "SR_L", "RR_R", "RR_L", "FC_R"]
AZIMUTH = {"FL": -30, "FR": 30, "FC": 0, "SL": -90, "SR": 90, "RL": -145, "RR": 145}


def _ear_response(az_deg: float, ear: str, rate: int, n: int) -> np.ndarray:
    """Spherical-head HRIR (Brown & Duda 1998): Woodworth ITD + head-shadow filter + rear pinna cue."""
    a, c = 0.0875, 343.0
    az = np.radians(az_deg)
    ear_az = np.radians(-90 if ear == "L" else 90)
    incidence = np.arccos(np.clip(np.cos(az - ear_az), -1, 1))  # angle between source and ear axis
    # Woodworth delay relative to the head centre
    delay = (a / c) * (np.cos(incidence) * -1 if incidence < np.pi / 2 else (incidence - np.pi / 2)) + a / c
    w = 2 * np.pi * np.fft.rfftfreq(n, 1 / rate)
    w0 = c / a
    alpha = 1.05 + 0.95 * np.cos(incidence * 180 / 150)  # Brown-Duda: alpha_min 0.1 at 150 degrees
    shadow = (1 + 1j * alpha * w / (2 * w0)) / (1 + 1j * w / (2 * w0))
    spec = shadow * np.exp(-1j * w * (delay + 0.001))
    if abs(az_deg) > 100:  # sources behind: duller (pinna shadow)
        spec *= 1 / (1 + (w / (2 * np.pi * 5000)) ** 2) ** 0.35
    ir = np.fft.irfft(spec, n)
    # a faint early reflection + short diffuse tail help externalisation
    rng = np.random.default_rng(int(az_deg * 10) + 2000 + (1 if ear == "R" else 0))
    tail = rng.normal(0, 1, n) * np.exp(-np.arange(n) / (0.012 * rate)) * 0.035
    tail[: int(0.0025 * rate)] = 0
    ir += tail
    refl = int(0.0042 * rate)
    ir[refl:] += 0.18 * ir[: n - refl]
    return ir


def write_hrir(path: Path, rate: int = 48000, n: int = 1024) -> Path:
    irs = []
    for ch in HESUVI:
        spk, ear = ch.split("_")
        irs.append(_ear_response(AZIMUTH[spk], ear, rate, n))
    data = np.stack(irs, axis=1)
    data *= 0.5 / np.max(np.abs(data))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(len(HESUVI))
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((data * 32767).astype("<i2").tobytes())
    return path


# ----------------------------------------------------------------------------- filter-chain configs

def surround_conf(hrir: Path, target: str) -> str:
    conv = "\n".join(
        f'{{ type = builtin label = convolver name = conv{ch} config = {{ filename = "{hrir}" channel = {i} }} }}'
        for i, ch in enumerate(HESUVI))
    conv += f'\n{{ type = builtin label = convolver name = convLFE_L config = {{ filename = "{hrir}" channel = 6 }} }}'
    conv += f'\n{{ type = builtin label = convolver name = convLFE_R config = {{ filename = "{hrir}" channel = 13 }} }}'
    copies = "\n".join(f"{{ type = builtin label = copy name = copy{s} }}" for s in
                       ("FL", "FR", "FC", "LFE", "RL", "RR", "SL", "SR"))
    links, slot = [], {"L": 0, "R": 0}
    for ch in HESUVI + ["LFE_L", "LFE_R"]:
        spk, ear = ch.split("_")
        links.append(f'{{ output = "copy{spk}:Out" input = "conv{ch}:In" }}')
        slot[ear] += 1
        links.append(f'{{ output = "conv{ch}:Out" input = "mix{ear}:In {slot[ear]}" }}')
    # the builtin mixer has 8 inputs; 8 sources per ear exactly
    return f"""
context.properties = {{ log.level = 0 }}
context.spa-libs = {{ audio.convert.* = audioconvert/libspa-audioconvert support.* = support/libspa-support }}
context.modules = [
  {{ name = libpipewire-module-rt flags = [ ifexists nofail ] }}
  {{ name = libpipewire-module-protocol-native }}
  {{ name = libpipewire-module-client-node }}
  {{ name = libpipewire-module-adapter }}
  {{ name = libpipewire-module-filter-chain
    args = {{
      node.description = "RazerHub Virtual 7.1"
      media.name = "RazerHub Virtual 7.1"
      filter.graph = {{
        nodes = [
{copies}
{conv}
{{ type = builtin label = mixer name = mixL }}
{{ type = builtin label = mixer name = mixR }}
        ]
        links = [
{chr(10).join(links)}
        ]
        inputs = [ "copyFL:In" "copyFR:In" "copyFC:In" "copyLFE:In" "copyRL:In" "copyRR:In" "copySL:In" "copySR:In" ]
        outputs = [ "mixL:Out" "mixR:Out" ]
      }}
      capture.props = {{
        node.name = "{SURROUND_SINK}"
        media.class = Audio/Sink
        audio.channels = 8
        audio.position = [ FL FR FC LFE RL RR SL SR ]
      }}
      playback.props = {{
        node.name = "{SURROUND_SINK}.output"
        node.passive = true
        audio.channels = 2
        audio.position = [ FL FR ]
        target.object = "{target}"
        node.dont-reconnect = true
      }}
    }}
  }}
]
"""


def mic_eq_conf(gains: list[int], target: str, description: str) -> str:
    nodes = "\n".join(
        f'{{ type = builtin label = bq_peaking name = eq{i} control = {{ "Freq" = {f} "Q" = 1.2 "Gain" = {g} }} }}'
        for i, (f, g) in enumerate(zip(MIC_BANDS, gains)))
    links = "\n".join(f'{{ output = "eq{i}:Out" input = "eq{i + 1}:In" }}' for i in range(len(MIC_BANDS) - 1))
    return f"""
context.properties = {{ log.level = 0 }}
context.spa-libs = {{ audio.convert.* = audioconvert/libspa-audioconvert support.* = support/libspa-support }}
context.modules = [
  {{ name = libpipewire-module-rt flags = [ ifexists nofail ] }}
  {{ name = libpipewire-module-protocol-native }}
  {{ name = libpipewire-module-client-node }}
  {{ name = libpipewire-module-adapter }}
  {{ name = libpipewire-module-filter-chain
    args = {{
      node.description = "{description} (RazerHub EQ)"
      media.name = "{description} (RazerHub EQ)"
      filter.graph = {{
        nodes = [
{nodes}
        ]
        links = [
{links}
        ]
      }}
      audio.channels = 1
      audio.position = [ MONO ]
      capture.props = {{
        node.name = "{MIC_EQ_SOURCE}.input"
        node.passive = true
        target.object = "{target}"
        node.dont-reconnect = true
      }}
      playback.props = {{
        node.name = "{MIC_EQ_SOURCE}"
        media.class = Audio/Source
      }}
    }}
  }}
]
"""


# ----------------------------------------------------------------------------- manager

class AudioFx:
    """Starts/stops the filter-chain processes and remembers the user's choices."""

    def __init__(self):
        self.procs: dict[str, subprocess.Popen] = {}
        self.previous_default: dict[str, str] = {}
        self.running_conf: dict[str, str] = {}

    def config(self) -> dict:
        cfg = {"surround": False, "mic_eq": False, "mic_eq_preset": "micboost", "mic_eq_bands": [0] * 10}
        cfg.update(profiles.setting("audiofx", {}) or {})
        return cfg

    def save(self, **changes) -> dict:
        cfg = self.config()
        cfg.update(changes)
        profiles.set_setting("audiofx", cfg)
        return cfg

    def mic_gains(self, cfg: dict | None = None) -> list[int]:
        cfg = cfg or self.config()
        curve = MIC_PRESETS.get(cfg["mic_eq_preset"], MIC_PRESETS["flat"])[1]
        return list(curve) if curve is not None else list(cfg["mic_eq_bands"])

    def running(self, name: str) -> bool:
        p = self.procs.get(name)
        return p is not None and p.poll() is None

    def _spawn(self, name: str, conf: str):
        self._kill(name)
        RUNTIME.mkdir(parents=True, exist_ok=True)
        path = RUNTIME / f"{name}.conf"
        path.write_text(conf)
        self.procs[name] = subprocess.Popen(["pipewire", "-c", str(path)], stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL)

    def _kill(self, name: str):
        p = self.procs.pop(name, None)
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(2)
            except subprocess.TimeoutExpired:
                p.kill()

    def _wait_node(self, kind: str, name: str, timeout: float = 4.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if any(n.get("name") == name for n in _pactl_json(kind)):
                return True
            time.sleep(0.2)
        return False

    # Re-applying a profile (e.g. when the headset is switched back on) must not disturb a running effect:
    # nothing is respawned if its config is unchanged, and the default device is only switched when the
    # user turns an effect on from off — otherwise the user's chosen output/microphone is kept.

    def set_surround(self, on: bool, headset: str) -> None:
        was_on = self.config()["surround"] and self.running("surround")
        self.save(surround=bool(on))
        if not on:
            prev = self.previous_default.get("sink") or find_node("sinks", headset)
            if _default("sink") == SURROUND_SINK and prev:
                subprocess.run(["pactl", "set-default-sink", prev])
            self._kill("surround")
            self.running_conf.pop("surround", None)
            return
        target = find_node("sinks", headset)
        if not target:
            raise OSError(f"no PipeWire output found for {headset}")
        hrir = RUNTIME / "razerhub-hrir.wav"
        if not hrir.exists():
            write_hrir(hrir)
        conf = surround_conf(hrir, target)
        if self.running("surround") and self.running_conf.get("surround") == conf:
            return
        self._spawn("surround", conf)
        self.running_conf["surround"] = conf
        if self._wait_node("sinks", SURROUND_SINK) and not was_on and USER_ACTION.get():
            self.previous_default["sink"] = target
            subprocess.run(["pactl", "set-default-sink", SURROUND_SINK])

    def set_mic_eq(self, on: bool, headset: str, **changes) -> None:
        was_on = self.config()["mic_eq"] and self.running("mic_eq")
        cfg = self.save(mic_eq=bool(on), **changes)
        if not on:
            prev = self.previous_default.get("source") or find_node("sources", headset)
            if _default("source") == MIC_EQ_SOURCE and prev:
                subprocess.run(["pactl", "set-default-source", prev])
            self._kill("mic_eq")
            self.running_conf.pop("mic_eq", None)
            return
        target = find_node("sources", headset)
        if not target:
            raise OSError(f"no PipeWire microphone found for {headset}")
        conf = mic_eq_conf(self.mic_gains(cfg), target, headset)
        if self.running("mic_eq") and self.running_conf.get("mic_eq") == conf:
            return
        was_default = _default("source") in (target, MIC_EQ_SOURCE)
        self._spawn("mic_eq", conf)
        self.running_conf["mic_eq"] = conf
        if self._wait_node("sources", MIC_EQ_SOURCE) and was_default and not was_on and USER_ACTION.get():
            self.previous_default["source"] = target
            subprocess.run(["pactl", "set-default-source", MIC_EQ_SOURCE])

    def restore(self, headset: str) -> None:
        """Re-create the effects the user had enabled (called by the tray at login)."""
        cfg = self.config()
        for key, fn in (("surround", self.set_surround), ("mic_eq", self.set_mic_eq)):
            if cfg[key] and not self.running(key):
                try:
                    fn(True, headset)
                except OSError:
                    pass

    def stop_all(self) -> None:
        """Remove the virtual devices but keep the user's choice for the next start."""
        for kind, node in (("sink", SURROUND_SINK), ("source", MIC_EQ_SOURCE)):
            if _default(kind) == node and self.previous_default.get(kind):
                subprocess.run([ "pactl", f"set-default-{kind}", self.previous_default[kind]])
        for name in list(self.procs):
            self._kill(name)


FX = AudioFx()
