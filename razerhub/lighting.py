"""Software lighting engine — RazerHub's equivalent of Synapse's lighting engine.

Synapse renders most Chroma quick effects (Starlight, Fire, Audio Meter, ...)
on the PC and streams frames to the device at ~25 fps. RazerHub does the same:
effects produce one RGB colour per LED and a Target pushes the frame:

  * LampArrayTarget — HID LampArray feature reports (headsets: Barracuda X Chroma)
  * OpenRazerTarget — OpenRazer custom matrix (keyboards, mice, mousepads)

Each device has its own thread inside the GUI/tray process; when the user picks a
hardware effect again the target is released and the firmware takes over.

A device cannot be asked what color an LED has right now. So while the window is
open, RazerHub also draws the animated firmware effects itself (Device.set_live)
and the window paints `ENGINE.frame()`: the very colors that were sent.
"""
from __future__ import annotations

import colorsys
import glob
import math
import os
import random
import struct
import subprocess
import threading
import time

Color = tuple[int, int, int]
FPS = 25

SPEEDS = {1: "Fast", 2: "Normal", 3: "Slow"}
_SPEED_FACTOR = {1: 1.8, 2: 1.0, 3: 0.55}


# ----------------------------------------------------------------------------- targets

class Target:
    n_leds = 1
    fps = FPS
    positions: list[float] | None = None  # where each LED sits along the device, 0..1

    def acquire(self) -> None: ...
    def refresh(self) -> None: ...  # the firmware was just given an effect: take the LEDs again
    def push(self, colors: list[Color]) -> None: ...
    def release(self) -> None: ...


class LampArrayTarget(Target):
    """HID LampArray (report ids 0x34 multi-update, 0x36 control) on a hidraw node."""

    fps = 15  # sending without pause makes the Barracuda's receiver reset, which also cuts the sound

    def __init__(self, path: str, n_leds: int):
        from .backends.hidraw import HidDevice

        self.hid = HidDevice(path)
        self.n_leds = n_leds

    def acquire(self):
        self.hid.send_feature_report(bytes([0x36, 0x00]))  # AutonomousMode = 0: host controls the lamps
        self._acquired_at = time.monotonic()

    def push(self, colors):
        now = time.monotonic()
        if now - getattr(self, "_acquired_at", 0) > 5:
            self.acquire()  # the headset falls back to its firmware effect after sleeping or rebooting
        for start in range(0, len(colors), 8):
            chunk = colors[start : start + 8]
            ids = [start + i for i in range(len(chunk))] + [0] * (8 - len(chunk))
            rgbi = b"".join(bytes((*c, 255)) for c in chunk) + bytes(4 * (8 - len(chunk)))
            last = start + 8 >= len(colors)
            self.hid.send_feature_report(bytes([0x34, len(chunk), 1 if last else 0]) + struct.pack("<8H", *ids) + rgbi)

    def release(self):
        try:
            self.hid.send_feature_report(bytes([0x36, 0x01]))  # back to the firmware effect
        finally:
            self.hid.close()


class OpenRazerTarget(Target):
    """Frames go straight to OpenRazer's kernel driver (its files are writable for the plugdev group):
    through the daemon a frame takes about 200 ms, this way 5-50 ms. The daemon remains the fallback."""

    MODE_EVERY = 2.0  # seconds between reminders to show the custom frame (a device forgets it when it sleeps)

    def __init__(self, dev, on_release=None, positions: list[float] | None = None):
        self.dev = dev
        self.adv = dev.fx.advanced
        self.rows, self.cols = self.adv.rows, self.adv.cols
        self.n_leds = self.rows * self.cols
        self.positions = positions or [c / self.cols for _ in range(self.rows) for c in range(self.cols)]
        self.on_release = on_release
        self.driver = self._driver_dir()
        self.direct = self._direct_interface() if self.driver is None else None
        self._mode_at = 0.0

    def _driver_dir(self) -> str | None:
        from . import direct

        if direct.in_use():
            return None
        for path in sorted(glob.glob(f"/sys/bus/hid/drivers/razer*/*:1532:{int(getattr(self.dev, '_pid', 0)):04X}.*")):
            files = [os.path.join(path, name) for name in ("matrix_custom_frame", "matrix_effect_custom")]
            try:
                with open(os.path.join(path, "device_serial")) as f:
                    same = f.read().strip() == self.dev.serial
            except (OSError, UnicodeDecodeError):
                continue
            if same and all(os.access(f, os.W_OK) for f in files):
                return path
        return None

    def _direct_interface(self):
        """The same files without the kernel module (razerhub.direct)."""
        from . import direct

        if not direct.in_use() or not direct.available():
            return None
        from .direct import native

        for interface in native.interfaces(int(getattr(self.dev, "_pid", 0))):
            try:
                if (interface.read("device_serial").decode().strip() == self.dev.serial
                        and {"matrix_custom_frame", "matrix_effect_custom"} <= set(interface.files)):
                    return interface
            except (OSError, UnicodeDecodeError):
                pass
            interface.close()
        return None

    def push(self, colors):
        if self.driver is None and self.direct is None:
            return self._push_daemon(colors)
        frame = bytearray()
        for r in range(self.rows):
            frame += bytes((r, 0, self.cols - 1))
            for c in colors[r * self.cols : (r + 1) * self.cols]:
                frame += bytes(c)
        self._write("matrix_custom_frame", bytes(frame))
        if time.monotonic() - self._mode_at > self.MODE_EVERY:
            self._write("matrix_effect_custom", b"1")
            self._mode_at = time.monotonic()

    def refresh(self):
        self._mode_at = 0.0

    def _write(self, name: str, data: bytes) -> None:
        if self.direct:
            return self.direct.write(name, data)
        with open(os.path.join(self.driver, name), "wb", buffering=0) as f:
            f.write(data)

    def _push_daemon(self, colors):
        m = self.adv.matrix
        for i, c in enumerate(colors):
            m[i // self.cols, i % self.cols] = c
        self.adv.draw()

    def release(self):
        if self.direct:
            self.direct.close()
        if self.on_release:
            self.on_release()


# ----------------------------------------------------------------------------- effects

class Effect:
    label = ""
    uses_color2 = False
    uses_speed = False

    def __init__(self, n: int, color: Color = (0, 255, 0), color2: Color | None = None, speed: int = 2,
                 direction: int = 1):
        self.n, self.color, self.color2, self.speed, self.direction = n, color, color2, speed, direction
        self.positions: list[float] | None = None

    @property
    def k(self) -> float:
        return _SPEED_FACTOR.get(self.speed, 1.0)

    def at(self, i: int) -> float:
        """Where LED `i` sits along the device, 0..1; negative for effects running right to left."""
        u = self.positions[i] if self.positions and i < len(self.positions) else i / max(self.n, 1)
        return -u if self.direction == 2 else u

    def frame(self, t: float) -> list[Color]:
        raise NotImplementedError


def _scale(c: Color, f: float) -> Color:
    return tuple(max(0, min(255, int(v * f))) for v in c)


def _hue(h: float) -> Color:
    return tuple(int(v * 255) for v in colorsys.hsv_to_rgb(h % 1, 1, 1))


def _mix(a: Color, b: Color, f: float) -> Color:
    return tuple(int(x + (y - x) * f) for x, y in zip(a, b))


class Starlight(Effect):
    label = "Starlight"
    uses_color2 = uses_speed = True
    random_colors = False

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.stars: dict[int, tuple[float, Color]] = {}

    def frame(self, t):
        life = {1: 0.5, 2: 1.7, 3: 2.0}.get(self.speed, 1.7)  # Synapse durations (s)
        density = max(1, self.n * 35 // 100)
        while len(self.stars) < density:
            i = random.randrange(self.n)
            if i in self.stars:
                if len(self.stars) >= self.n:
                    break
                continue
            col = self.color if not self.color2 or random.random() < 0.5 else self.color2
            if self.random_colors:
                col = _hue(random.random())
            self.stars[i] = (t + random.uniform(0, life * 0.5), col)
        out = [(0, 0, 0)] * self.n
        for i, (born, col) in list(self.stars.items()):
            age = (t - born) / life
            if age >= 1:
                del self.stars[i]
            elif age >= 0:
                out[i] = _scale(col, math.sin(age * math.pi))
        return out


class Fire(Effect):
    label = "Fire"

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.heat = [random.randint(80, 255) for _ in range(self.n)]

    def frame(self, t):
        out = []
        for i in range(self.n):
            h = max(0, self.heat[i] - random.randint(0, 40))
            if random.random() < 0.35:
                h = min(255, h + random.randint(120, 255))
            self.heat[i] = h
            out.append((min(255, 3 * h), max(0, min(255, 3 * h - 300)), 0))
        return out


class Breathing(Effect):
    label = "Breathing"
    uses_color2 = uses_speed = True

    random_colors = False

    def frame(self, t):
        period = 4.0 / self.k
        cycle, phase = divmod(t / period, 1.0)
        col = self.color2 if self.color2 and int(cycle) % 2 else self.color
        if self.random_colors:
            col = _hue(int(cycle) * 0.381966)  # golden-angle steps: neighbours always differ
        return [_scale(col, (1 - math.cos(phase * 2 * math.pi)) / 2)] * self.n


class Wave(Effect):
    label = "Wave"
    uses_speed = True

    def frame(self, t):
        return [_hue(t * 0.25 * self.k - self.at(i)) for i in range(self.n)]


class Wheel(Effect):
    label = "Wheel"
    uses_speed = True

    def frame(self, t):
        return [_hue(t * 0.3 * self.k + self.at(i)) for i in range(self.n)]


class Spectrum(Effect):
    label = "Spectrum"

    def frame(self, t):
        return [_hue(t * 0.09)] * self.n


class Static(Effect):
    label = "Static"

    def frame(self, t):
        return [tuple(self.color)] * self.n


class Dark(Effect):
    label = "Off"

    def frame(self, t):
        return [(0, 0, 0)] * self.n


class RandomBreathing(Breathing):
    random_colors = True


class RandomStarlight(Starlight):
    random_colors = True


class Zones(Effect):
    """Different effects on different LEDs, e.g. a mouse whose logo does its own thing."""

    def __init__(self, n: int, parts: list[tuple[list[int], type[Effect], dict]]):
        self.parts = [(leds, cls(len(leds), **params)) for leds, cls, params in parts]
        super().__init__(n)

    @property
    def positions(self) -> list[float] | None:
        return self._positions

    @positions.setter
    def positions(self, at: list[float] | None) -> None:
        self._positions = at
        for leds, effect in self.parts:
            effect.positions = [at[i] for i in leds] if at else None

    def frame(self, t):
        out = [(0, 0, 0)] * self.n
        for leds, effect in self.parts:
            for i, c in zip(leds, effect.frame(t)):
                if i < self.n:
                    out[i] = c
        return out


class AudioMeter(Effect):
    """VU meter from the default output's monitor (PipeWire/PulseAudio), like Synapse's Audio Meter."""

    label = "Audio meter"
    uses_color2 = True

    def frame(self, t):
        level = AUDIO.level()
        lit = level * self.n
        lo, hi = self.color, self.color2 or (255, 0, 0)
        out = []
        for i in range(self.n):
            f = max(0.0, min(1.0, lit - i))
            out.append(_scale(_mix(lo, hi, i / max(self.n - 1, 1)), f))
        return out


SOFTWARE_EFFECTS: dict[str, type[Effect]] = {
    "sw_starlight": Starlight,
    "sw_fire": Fire,
    "sw_breathing": Breathing,
    "sw_wave": Wave,
    "sw_wheel": Wheel,
    "sw_audio": AudioMeter,
}

# Firmware effects RazerHub can draw itself, by the names used in the drivers. Reactive and Ripple are
# missing on purpose: they answer key presses, which only the keyboard sees.
LIVE_EFFECTS: dict[str, type[Effect]] = {
    "none": Dark,
    "static": Static,
    "spectrum": Spectrum,
    "wave": Wave,
    "wheel": Wheel,
    "breath_single": Breathing,
    "breath_dual": Breathing,
    "breath_random": RandomBreathing,
    "starlight_single": Starlight,
    "starlight_dual": Starlight,
    "starlight_random": RandomStarlight,
}


AMBIENT_HELP = ("Follows the colors of your screen, so your desktop asks you to share it. The picture stays on this "
                "computer and is not saved.")
AMBIENT_REGIONS = {"full": "Full screen", "left": "Left", "top": "Top", "right": "Right", "bottom": "Bottom"}
_regions: dict[str, str] = {}


def ambient_region(key: str) -> str:
    return _regions.get(key, "full")


def set_ambient_region(key: str, region: str) -> None:
    _regions[key] = region
    ENGINE.update(key, region=region)


def software_label(key: str) -> str:
    return SOFTWARE_EFFECTS[key].label


# ----------------------------------------------------------------------------- audio level

class AudioLevel:
    """Peak level 0..1 of what is playing, with Synapse-like 1 s decay."""

    def __init__(self):
        self._level = 0.0
        self._proc = None
        self._lock = threading.Lock()
        self.boost = 1.5

    def _run(self):
        try:
            self._proc = subprocess.Popen(
                ["parec", "--device=@DEFAULT_MONITOR@", "--format=s16le", "--channels=1", "--rate=8000",
                 "--latency-msec=40"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            return
        while self._proc and self._proc.poll() is None:
            chunk = self._proc.stdout.read(640)
            if not chunk:
                break
            samples = struct.unpack(f"<{len(chunk) // 2}h", chunk[: len(chunk) // 2 * 2])
            peak = min(1.0, max(map(abs, samples), default=0) / 32768 * self.boost)
            with self._lock:
                self._level = max(peak, self._level - 0.04)

    def level(self) -> float:
        if self._proc is None:
            threading.Thread(target=self._run, daemon=True).start()
            self._proc = False  # starting
        with self._lock:
            return self._level

    def stop(self):
        if self._proc:
            self._proc.terminate()
        self._proc = None


AUDIO = AudioLevel()


# ----------------------------------------------------------------------------- engine

class _Job:
    def __init__(self, factory, target: Target | None, effect: Effect):
        self.factory, self.target, self.effect = factory, target, effect
        self.frame: list[Color] | None = None  # last colors the device accepted
        self.retry_at = 0.0
        self.failures = 0
        self.stopping = threading.Event()
        self.thread: threading.Thread | None = None


class Engine:
    """Streams effect frames to targets, one thread per device so a slow one does not hold up the rest.
    A failing target (device asleep, unplugged, rebooted) is not dropped: it is recreated from its
    factory with back-off, so effects resume on their own."""

    def __init__(self):
        self.jobs: dict[str, _Job] = {}
        self.lock = threading.Lock()
        self.paused = False  # lights-off (idle / screen locked): stream black frames

    def start(self, key: str, target_factory, effect_cls, on_release=None, **params) -> None:
        """Run `effect_cls(n_leds, **params)` on a device, taking over from the effect running there."""
        with self.lock:
            job = self.jobs.get(key)
        target = job.target if job else None
        if target is None:
            target = target_factory()
            target.acquire()
        if on_release is not None:
            target.on_release = on_release
        effect = effect_cls(target.n_leds, **params)
        effect.positions = target.positions
        if hasattr(effect, "region"):
            effect.region = _regions.get(key, "full")
        with self.lock:
            if job is not None and self.jobs.get(key) is job:
                job.factory, job.target, job.effect = target_factory, target, effect
                target.refresh()
                return
            job = self.jobs[key] = _Job(target_factory, target, effect)
        job.thread = threading.Thread(target=self._run, args=(job,), daemon=True)
        job.thread.start()

    def update(self, key: str, **params) -> None:
        with self.lock:
            job = self.jobs.get(key)
        if job:
            for k, v in params.items():
                setattr(job.effect, k, v)

    def running(self, key: str) -> bool:
        return key in self.jobs

    def frame(self, key: str) -> list[Color] | None:
        """The colors a device is showing now, if RazerHub is drawing them."""
        job = self.jobs.get(key)
        return job.frame if job else None

    def current(self, key: str) -> str | None:
        """Name (SOFTWARE_EFFECTS key) of the effect running on `key`, if any."""
        job = self.jobs.get(key)
        if not job:
            return None
        return next((k for k, cls in SOFTWARE_EFFECTS.items() if type(job.effect) is cls), None)

    def stop(self, key: str) -> None:
        with self.lock:
            job = self.jobs.pop(key, None)
        if job is None:
            return
        job.stopping.set()
        if job.thread and job.thread is not threading.current_thread():
            job.thread.join(2)  # a frame still on its way would undo the release
        if job.target:
            try:
                job.target.release()
            except Exception:
                pass

    def stop_all(self) -> None:
        for key in list(self.jobs):
            self.stop(key)
        AUDIO.stop()
        try:
            from .ambient import SAMPLER

            SAMPLER.stop()
        except Exception:
            pass

    def _revive(self, job: _Job, now: float) -> None:
        if now < job.retry_at:
            return
        try:
            target = job.factory()
            target.acquire()
            if target.n_leds != job.effect.n:
                job.effect.n = target.n_leds
            job.target, job.failures = target, 0
        except Exception:
            job.failures += 1
            job.retry_at = now + min(30.0, 2.0 * job.failures)

    def _run(self, job: _Job) -> None:
        while not job.stopping.is_set():
            start = time.monotonic()
            target = job.target
            if target is None:
                self._revive(job, start)
                job.stopping.wait(0.2)
                continue
            try:
                # Every device draws from the same clock, so they all move together.
                colors = [(0, 0, 0)] * target.n_leds if self.paused else job.effect.frame(start)
                target.push(colors)
                job.frame = colors
            except Exception:
                job.frame = None
                job.failures += 1
                job.retry_at = start + min(30.0, 2.0 * job.failures)
                try:
                    target.release()
                except Exception:
                    pass
                job.target = None
            job.stopping.wait(max(0.01, 1 / target.fps - (time.monotonic() - start)))


ENGINE = Engine()


from . import ambient as _ambient  # noqa: E402,F401  registers sw_ambient (Gst loads only when sampling starts)
