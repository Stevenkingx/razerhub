"""Keyboards, mice and mousepads via the OpenRazer daemon (D-Bus).

OpenRazer already implements Synapse's "Protocol25" 90-byte feature report
for these classes (status at byte 0, command class at byte 6, command id at
byte 7 — the same layout checked in Synapse's electron/Protocol/protocol25.js),
so RazerHub reuses it rather than talking to the hardware twice. Effects the
firmware lacks (e.g. Starlight on the Basilisk) are rendered by RazerHub's
lighting engine over OpenRazer's custom matrix, as Synapse does.
"""
from __future__ import annotations

import functools
import threading

from .. import direct, dpi, lighting
from ..backends import alsa
from . import audio
from .base import RAZER_VID, Device, Feature

# effect id -> (label, OpenRazer capability)
HW_EFFECTS = {
    "static": ("Static", "lighting_static"),
    "breath_single": ("Breathing", "lighting_breath_single"),
    "breath_dual": ("Breathing (2 colors)", "lighting_breath_dual"),
    "breath_random": ("Breathing (random)", "lighting_breath_random"),
    "spectrum": ("Spectrum cycling", "lighting_spectrum"),
    "wave": ("Wave", "lighting_wave"),
    "wheel": ("Wheel", "lighting_wheel"),
    "reactive": ("Reactive", "lighting_reactive"),
    "ripple": ("Ripple", "lighting_ripple"),
    "ripple_random": ("Ripple (random)", "lighting_ripple_random"),
    "starlight_single": ("Starlight", "lighting_starlight_single"),
    "starlight_dual": ("Starlight (2 colors)", "lighting_starlight_dual"),
    "starlight_random": ("Starlight (random)", "lighting_starlight_random"),
    "none": ("Off", "lighting_none"),
}
# Daemon's getEffect() names -> our ids
DAEMON_NAMES = {
    "static": "static", "breathSingle": "breath_single", "breathDual": "breath_dual",
    "breathRandom": "breath_random", "spectrum": "spectrum", "wave": "wave", "wheel": "wheel",
    "reactive": "reactive", "ripple": "ripple", "rippleRandomColour": "ripple_random",
    "starlightSingle": "starlight_single", "starlightDual": "starlight_dual",
    "starlightRandom": "starlight_random", "none": "none",
}
SW_EFFECTS = {"sw_ambient": "Ambient", "sw_starlight": "Starlight (RazerHub)", "sw_breathing": "Breathing (RazerHub)",
              "sw_fire": "Fire", "sw_audio": "Audio meter", "sw_wave": "Wave (speed)"}
DIRECTIONS = {1: "Left to right", 2: "Right to left"}
ZONE_EFFECTS = {"static": "Static", "spectrum": "Spectrum cycling", "wave": "Wave", "breath_single": "Breathing",
                "breath_random": "Breathing (random)", "reactive": "Reactive", "none": "Off"}
SCROLL_MODES = {0: "Tactile", 1: "Free spin"}
USES_COLOR = {"static", "breath_single", "breath_dual", "reactive", "ripple", "starlight_single", "starlight_dual",
              "sw_starlight", "sw_breathing", "sw_audio"}
USES_COLOR2 = {"breath_dual", "starlight_dual", "sw_starlight", "sw_breathing", "sw_audio"}
USES_SPEED = {"reactive", "starlight_single", "starlight_dual", "starlight_random", "sw_starlight", "sw_breathing",
              "sw_wave", "sw_ambient"}
USES_DIRECTION = {"wave", "wheel"}
# Where each zone's LEDs are in the custom frame (order from OpenRGB's device table)
_V3 = {"logo": [0], "scroll_wheel": [1], "main": list(range(2, 11))}
_V3_PRO = {"scroll_wheel": [0], "logo": [1], "main": list(range(2, 13))}
ZONE_LEDS = {0x0099: _V3, 0x00CB: _V3, 0x00AA: _V3_PRO, 0x00AB: _V3_PRO, 0x00CC: _V3_PRO, 0x00CD: _V3_PRO}
# OpenRazer speed/time arguments for our Fast/Normal/Slow choice
REACTIVE_TIME = {1: 1, 2: 2, 3: 4}
STARLIGHT_TIME = {1: 1, 2: 2, 3: 3}


_manager = None  # the OpenRazer client behind the last discovery
_sync_lock = threading.Lock()


def only_here(method):
    """By default the OpenRazer daemon copies every effect, even one for a mouse's logo, to all other
    devices. Here each device has its own settings, so that is off while RazerHub changes one."""
    @functools.wraps(method)
    def wrapper(*args):
        with _sync_lock:
            copying = _manager is not None and OpenRazerDevice._safe(lambda: _manager.sync_effects, False)
            if copying:
                _manager.sync_effects = False
            try:
                return method(*args)
            finally:
                if copying:
                    _manager.sync_effects = True
    return wrapper


class OpenRazerDevice(Device):
    backend = "OpenRazer daemon"

    def __init__(self, dev):
        self.dev = dev
        super().__init__(dev.name, 0x1532, int(getattr(dev, "_pid", 0) or 0), dev.serial)
        self.kind = dev.type if dev.type in ("keyboard", "keypad", "mouse", "mousemat", "headset") else "accessory"
        self.state = {"color": (0, 255, 0), "color2": (0, 0, 255), "speed": 2, "direction": 1}
        self.zone_state: dict[str, dict] = {}
        self.own_zones: set[str] = set()  # zones lit differently from the rest since the last overall effect
        self.effect = "spectrum"
        self.live = False
        self._lock = threading.RLock()  # the window switches `live` from a worker thread
        self._applied = None  # what the daemon reported after our last change
        self.matrix = self._safe(lambda: (dev.fx.advanced.rows, dev.fx.advanced.cols), (0, 0))
        if not self.is_idle_dongle:
            self._read_current()

    @property
    def key(self) -> str:
        return f"openrazer:{self.serial}"

    def present(self) -> bool:
        # A HyperSpeed dongle whose mouse is off or on its cable reports firmware v0.0 (live query).
        fw = self._safe(lambda: str(self.dev._dbus_interfaces["device"].getFirmware()), None)
        return fw is not None and fw != "v0.0"

    @property
    def evdev_name(self) -> str | None:
        """Name of this device's evdev nodes (used by key remapping), matched by USB product id."""
        try:
            import evdev

            for path in evdev.list_devices():
                d = evdev.InputDevice(path)
                try:
                    if d.info.vendor == 0x1532 and d.info.product == self.product_id:
                        return d.name
                finally:
                    d.close()
        except Exception:
            pass
        return None

    @property
    def is_idle_dongle(self) -> bool:
        """The HyperSpeed dongle reports zeros while the mouse is on its cable."""
        return self.serial.startswith("UNKNOWN") or self._safe(lambda: self.dev.firmware_version) == "v0.0"

    def info(self):
        d = super().info()
        d.pop("USB ID", None)
        d["Serial"] = self.serial
        d["Firmware"] = self._safe(lambda: self.dev.firmware_version, "?")
        return d

    @staticmethod
    def _safe(fn, fallback=None):
        try:
            return fn()
        except Exception:
            return fallback

    def has(self, cap: str) -> bool:
        return self._safe(lambda: self.dev.has(cap), False)

    def _read_current(self):
        fx = self.dev.fx
        self.effect = DAEMON_NAMES.get(self._safe(lambda: fx.effect, "spectrum"), "spectrum")
        cols = self._safe(lambda: bytes(fx.colors), b"")
        if len(cols) >= 6:
            self.state["color"], self.state["color2"] = tuple(cols[0:3]), tuple(cols[3:6])
        self.state["direction"] = self._safe(lambda: int(fx.wave_dir), 1) or 1
        self._applied = self._reported()

    def _reported(self):
        return self._safe(lambda: (self.dev.fx.effect, bytes(self.dev.fx.colors)), None)

    # --- main lighting ---

    def _apply(self):
        with self._lock:
            self._apply_effect()
            self._applied = self._reported()
            self._sync_live()

    def _apply_effect(self):
        # An overall effect covers the logo and the wheel too (the driver writes it to LED zone 0).
        self.own_zones.clear()
        if self.effect in ZONE_EFFECTS:
            for zone in self.zone_state.values():
                zone.update(effect=self.effect, color=self.state["color"])
        sw = lighting.ENGINE.current(self.key)
        if self.effect in SW_EFFECTS:
            params = {"color": self.state["color"], "color2": self.state["color2"], "speed": self.state["speed"]}
            if sw == self.effect:
                lighting.ENGINE.update(self.key, **params)
            else:
                lighting.ENGINE.start(self.key, self._target, lighting.SOFTWARE_EFFECTS[self.effect],
                                      on_release=self._release, **params)
            return
        if sw:
            lighting.ENGINE.stop(self.key)  # its release applies the new effect
        else:
            self._firmware_effect()

    @only_here
    def _firmware_effect(self):
        fx, st = self.dev.fx, self.state
        (r, g, b), (r2, g2, b2) = st["color"], st["color2"]
        sp = st["speed"]
        {
            "static": lambda: fx.static(r, g, b),
            "breath_single": lambda: fx.breath_single(r, g, b),
            "breath_dual": lambda: fx.breath_dual(r, g, b, r2, g2, b2),
            "breath_random": fx.breath_random,
            "spectrum": fx.spectrum,
            "wave": lambda: fx.wave(st["direction"]),
            "wheel": lambda: fx.wheel(st["direction"]),
            "reactive": lambda: fx.reactive(r, g, b, REACTIVE_TIME[sp]),
            "ripple": lambda: fx.ripple(r, g, b),
            "ripple_random": fx.ripple_random,
            "starlight_single": lambda: fx.starlight_single(r, g, b, STARLIGHT_TIME[sp]),
            "starlight_dual": lambda: fx.starlight_dual(r, g, b, r2, g2, b2, STARLIGHT_TIME[sp]),
            "starlight_random": lambda: fx.starlight_random(STARLIGHT_TIME[sp]),
            "none": fx.none,
        }[self.effect]()

    def _fresh_dev(self):
        """The daemon re-creates its device object when a device reconnects; look it up again by serial."""
        try:
            for d in direct.manager().devices:
                if d.serial == self.serial:
                    self.dev = d
                    break
        except Exception:
            pass
        return self.dev

    def _release(self):
        """RazerHub stops drawing: hand the LEDs back to the firmware."""
        if self.effect in SW_EFFECTS:
            self._safe(self._firmware_spectrum)
            return
        self._safe(self._firmware_effect)
        for zone in self.own_zones:
            self._safe(lambda: self._apply_zone(zone))

    @only_here
    def _firmware_spectrum(self):
        self.dev.fx.spectrum()

    # --- live: RazerHub draws the firmware's animated effects while the window shows them

    def _target(self):
        return lighting.OpenRazerTarget(self._fresh_dev(), self._release, self._positions())

    def _positions(self) -> list[float] | None:
        zones = ZONE_LEDS.get(self.product_id)
        if not zones or sum(map(len, zones.values())) != self.matrix[0] * self.matrix[1]:
            return None
        at = {zones["scroll_wheel"][0]: 0.1, zones["logo"][0]: 0.5}
        at.update({led: i / len(zones["main"]) for i, led in enumerate(zones["main"])})
        return [at[i] for i in sorted(at)]

    def _live_parts(self):
        """The LEDs and effects to draw, or None when the firmware can or must do it alone."""
        rows, cols = self.matrix
        if not self.live or self.effect in SW_EFFECTS or not rows * cols or not self.has("lighting_led_matrix"):
            return None
        leds = ZONE_LEDS.get(self.product_id) if self._positions() else None
        if self.own_zones and leds is None:
            return None
        rest, parts, names = set(range(rows * cols)), [], [self.effect]
        for zone in sorted(self.own_zones):
            st = self.zone_state[zone]
            names.append(st["effect"])
            parts.append((leds[zone], st["effect"], {"color": st["color"]}))
            rest -= set(leds[zone])
        params = {"color": self.state["color"], "direction": self.state["direction"]}
        if self.effect in USES_COLOR2:
            params["color2"] = self.state["color2"]
        if self.effect in USES_SPEED:
            params["speed"] = self.state["speed"]
        parts.append((sorted(rest), self.effect, params))
        if any(n not in lighting.LIVE_EFFECTS for n in names) or set(names) <= {"static", "none"}:
            return None
        return [(where, lighting.LIVE_EFFECTS[name], p) for where, name, p in parts]

    def _sync_live(self):
        if self.effect in SW_EFFECTS:
            return
        parts = self._live_parts()
        if parts:
            # The effect itself is already set: if drawing it fails, the firmware still shows it.
            self._safe(lambda: lighting.ENGINE.start(self.key, self._target, lighting.Zones, on_release=self._release,
                                                     parts=parts))
        elif lighting.ENGINE.running(self.key):
            lighting.ENGINE.stop(self.key)

    def set_live(self, on):
        if self.is_idle_dongle:
            return
        self.features()  # reads the zones
        with self._lock:
            self.adopt_changes()
            self.live = on
            self._sync_live()

    def adopt_changes(self):
        with self._lock:
            now = self._reported()
            if self._applied is None:
                self._applied = now
            if self.effect in SW_EFFECTS or now is None or now == self._applied:
                return False
            self._read_current()
            self.own_zones.clear()
            for zone in self.zone_state.values():
                zone.update(effect=self.effect, color=self.state["color"])
            self._sync_live()
            return True

    def led_at(self, zone, u, row):
        rows, cols = self.matrix
        leds = ZONE_LEDS.get(self.product_id, {}).get(zone) if self._positions() else None
        if leds:
            return leds[min(len(leds) - 1, int(u * len(leds)))]
        return min(row, rows - 1) * cols + min(cols - 1, int(u * cols)) if rows * cols else None

    def _set_effect(self, v):
        self.effect = v
        self._apply()

    def _set_param(self, name):
        def setter(v):
            self.state[name] = tuple(v) if name.startswith("color") else int(v)
            self._apply()
        return setter

    def _get_effect(self):
        return lighting.ENGINE.current(self.key) or self.effect

    # --- zones (logo / scroll wheel) ---

    @only_here
    def _apply_zone(self, zone: str) -> None:
        obj, st = getattr(self.dev.fx.misc, zone), self.zone_state[zone]
        r, g, b = st["color"]
        {"static": lambda: obj.static(r, g, b), "spectrum": obj.spectrum, "wave": lambda: obj.wave(1),
         "breath_single": lambda: obj.breath_single(r, g, b), "breath_random": obj.breath_random,
         "reactive": lambda: obj.reactive(r, g, b, 2), "none": obj.none}[st["effect"]]()

    def _zone_features(self, zone: str, label: str) -> list[Feature]:
        prefix = "logo" if zone == "logo" else "scroll"
        obj = getattr(self.dev.fx.misc, zone, None)
        if obj is None or not self.has(f"lighting_{prefix}"):
            return []
        effects = {k: v for k, v in ZONE_EFFECTS.items() if self.has(f"lighting_{prefix}_{k}")}
        st = self.zone_state.setdefault(zone, {"effect": DAEMON_NAMES.get(self._safe(lambda: obj.effect), "spectrum"),
                                               "color": (0, 255, 0)})
        cols = self._safe(lambda: bytes(obj.colors), b"")
        if len(cols) >= 3:
            st["color"] = tuple(cols[:3])
        if st["effect"] != self.effect:  # the daemon restores zones after the overall effect
            self.own_zones.add(zone)

        def set_key(k):
            def setter(v):
                with self._lock:
                    st[k] = tuple(v) if k == "color" else v
                    self._apply_zone(zone)
                    self.own_zones.add(zone)
                    self._sync_live()
            return setter

        group = f"{label} lighting"
        feats = []
        if effects:
            feats.append(Feature(f"{zone}_effect", "Effect", "choice", group, options=effects,
                                 get=lambda: st["effect"], set=set_key("effect")))
            feats.append(Feature(f"{zone}_color", "Color", "color", group, get=lambda: st["color"],
                                 set=set_key("color"),
                                 depends_on=(f"{zone}_effect", {"static", "breath_single", "reactive"})))
        if self.has(f"lighting_{prefix}_brightness"):
            feats.append(Feature(f"{zone}_brightness", "Brightness", "range", group, unit="%",
                                 get=lambda: int(obj.brightness), set=lambda v: setattr(obj, "brightness", int(v))))
        return feats

    # --- features ---

    def build_features(self) -> list[Feature]:
        d, feats = self.dev, []
        if self.is_idle_dongle:
            return [Feature("dongle", "Status", "info", "Status", persist=False,
                            get=lambda: "The mouse is off, or connected by cable. On its cable it has an entry of its own.")]

        if self.has("brightness"):
            feats.append(Feature("brightness", "Brightness", "range", "Lighting", unit="%",
                                 get=lambda: int(d.brightness), set=lambda v: setattr(d, "brightness", int(v))))
        hw = {k: v[0] for k, v in HW_EFFECTS.items() if self.has(v[1])}
        if hw or self.has("lighting_led_matrix"):
            options = dict(hw)
            if self.has("lighting_led_matrix"):
                options.update({k: v for k, v in SW_EFFECTS.items()
                                if not (k == "sw_starlight" and "starlight_single" in hw)
                                and not (k == "sw_breathing" and "breath_dual" in hw)})
            feats += [
                Feature("effect", "Effect", "choice", "Lighting", options=options, get=self._get_effect,
                        set=self._set_effect,
                        help="Effects with a dot are drawn by RazerHub: they run while it is open or in the tray."),
                Feature("color", "Color", "color", "Lighting", get=lambda: self.state["color"],
                        set=self._set_param("color"), depends_on=("effect", USES_COLOR)),
                Feature("color2", "Second color", "color", "Lighting", get=lambda: self.state["color2"],
                        set=self._set_param("color2"), depends_on=("effect", USES_COLOR2)),
                Feature("speed", "Speed", "choice", "Lighting", options=lighting.SPEEDS,
                        get=lambda: self.state["speed"], set=self._set_param("speed"),
                        depends_on=("effect", USES_SPEED)),
            ]
            if self.has("lighting_led_matrix"):
                feats.append(Feature("ambient_region", "Screen region", "choice", "Lighting",
                                     options=lighting.AMBIENT_REGIONS, get=lambda: lighting.ambient_region(self.key),
                                     set=lambda v: lighting.set_ambient_region(self.key, v),
                                     depends_on=("effect", {"sw_ambient"}), help=lighting.AMBIENT_HELP))
            if "wave" in hw or "wheel" in hw:
                feats.append(Feature("direction", "Direction", "choice", "Lighting", options=DIRECTIONS,
                                     get=lambda: self.state["direction"], set=self._set_param("direction"),
                                     depends_on=("effect", USES_DIRECTION)))
        feats += self._zone_features("logo", "Logo") + self._zone_features("scroll_wheel", "Scroll wheel")

        if self.has("dpi"):
            max_dpi = self._safe(lambda: int(d.max_dpi), 30000)
            feats.append(Feature("dpi", "DPI", "range", "Performance", get=lambda: int(d.dpi[0]),
                                 set=lambda v: setattr(d, "dpi", (int(v), int(v))),
                                 minimum=100, maximum=max_dpi, step=50))
        if self.has("poll_rate"):
            rates = self._safe(lambda: list(d.supported_poll_rates), None) or (
                [125, 250, 500, 1000, 2000, 4000, 8000] if self.kind == "keyboard" else [125, 500, 1000])
            feats.append(Feature("poll_rate", "Polling rate", "choice", "Performance",
                                 get=lambda: int(d.poll_rate), set=lambda v: setattr(d, "poll_rate", int(v)),
                                 options={r: f"{r} Hz" for r in rates}))
        if self.has("dpi_stages"):
            feats += self._dpi_stage_features(self._safe(lambda: int(d.max_dpi), 30000))
        if self.has("scroll_mode"):
            feats.append(Feature("scroll_mode", "Scroll mode", "choice", "Scroll wheel", options=SCROLL_MODES,
                                 get=lambda: int(d.scroll_mode), set=lambda v: setattr(d, "scroll_mode", int(v))))
        if self.has("scroll_smart_reel"):
            feats.append(Feature("smart_reel", "Smart-reel", "toggle", "Scroll wheel",
                                 get=lambda: bool(d.scroll_smart_reel),
                                 set=lambda v: setattr(d, "scroll_smart_reel", bool(v)),
                                 depends_on=("scroll_mode", 0),
                                 help="Switches to free spin automatically when you flick the wheel."))
        if self.has("scroll_acceleration"):
            feats.append(Feature("scroll_accel", "Scroll acceleration", "toggle", "Scroll wheel",
                                 get=lambda: bool(d.scroll_acceleration),
                                 set=lambda v: setattr(d, "scroll_acceleration", bool(v))))
        if self.has("keyswitch_optimization"):
            feats.append(Feature("keyswitch", "Keyswitch optimization (gaming)", "toggle", "Keyboard",
                                 get=lambda: bool(d.keyswitch_optimization),
                                 set=lambda v: setattr(d, "keyswitch_optimization", bool(v))))
        if self.has("game_mode_led") and not direct.in_use():  # the kernel module is what blocks the keys
            feats.append(Feature("game_mode", "Game mode", "toggle", "Keyboard",
                                 get=lambda: bool(d.game_mode_led), set=lambda v: setattr(d, "game_mode_led", bool(v))))
        if self.has("battery"):
            feats.append(Feature("battery", "Battery", "info", "Power", persist=False,
                                 get=lambda: f"{d.battery_level}%" + (" (charging)" if d.is_charging else "")))
        if self.has("set_low_battery_threshold"):
            feats.append(Feature("low_battery", "Low battery warning", "range", "Power", minimum=5, maximum=100,
                                 step=5, unit="%", get=lambda: int(d.get_low_battery_threshold()),
                                 set=lambda v: d.set_low_battery_threshold(int(v))))
        if self.has("set_idle_time"):
            feats.append(Feature("idle_time", "Sleep after inactivity", "range", "Power",
                                 get=lambda: int(d.get_idle_time()), set=lambda v: d.set_idle_time(int(v)),
                                 minimum=60, maximum=900, step=60, unit="s"))
        if self.kind == "headset":  # OpenRazer only does the lights of the Kraken family
            feats += (audio.volume_features(alsa.find_card(RAZER_VID, self.product_id))
                      + audio.surround_features(self.name) + audio.mic_eq_features(self.name))
        return feats

    def _dpi_stage_features(self, max_dpi: int) -> list[Feature]:
        d = self.dev
        defaults = [400, 800, 1600, 3200, 6400]  # Synapse defaults

        def stages():
            active, lst = d.dpi_stages
            return int(active), [int(x) for x, _ in lst] or list(defaults)

        def write(active, vals):
            d.dpi_stages = (max(1, min(int(active), len(vals))), [(v, v) for v in vals])

        def all_stages():
            active, held = stages()
            longer = dpi.stages_for(self.name)
            in_use = held[active - 1] if 0 < active <= len(held) else None
            return (longer.index(in_use) + 1, longer) if in_use in longer else (active, held)

        def set_all(value):
            active, vals = value
            vals = [int(v) for v in vals][: dpi.MAX_STAGES]
            active = max(1, min(int(active), len(vals)))
            dpi.set_stages_for(self.name, vals if len(vals) > dpi.HELD else [])
            write(*dpi.window(vals, active - 1))

        def set_count(n):
            dpi.set_stages_for(self.name, [])
            active, vals = stages()
            write(active, (vals + defaults[len(vals):])[: int(n)])

        def set_stage(i, v):
            active, vals = stages()
            if i < len(vals):
                vals[i] = int(v)
                write(active, vals)

        feats = [
            # The window edits all stages at once; the single values below are what profiles and the CLI use.
            Feature("dpi_stages", "DPI stages", "info", "DPI stages", hidden=True, persist=False,
                    get=all_stages, set=set_all),
            Feature("dpi_stage_count", "Number of DPI stages", "range", "DPI stages", minimum=1, maximum=5,
                    get=lambda: len(stages()[1]), set=set_count),
            Feature("dpi_active_stage", "Active stage", "choice", "DPI stages",
                    options={i: f"Stage {i}" for i in range(1, 6)}, get=lambda: stages()[0],
                    set=lambda a: write(a, stages()[1])),
        ]
        for i in range(5):
            feats.append(Feature(f"dpi_stage_{i + 1}", f"Stage {i + 1}", "range", "DPI stages", minimum=100,
                                 maximum=max_dpi, step=50,
                                 get=lambda i=i: (stages()[1] + [None] * 5)[i],
                                 set=lambda v, i=i: set_stage(i, v)))
        # Last, so that a profile with more stages than the mouse holds wins over the single values.
        feats.append(Feature("dpi_list", "All DPI stages", "info", "DPI stages", hidden=True,
                             get=lambda: dpi.stages_for(self.name) or None,
                             set=lambda v: set_all((v.index(x) + 1 if (x := int(d.dpi[0])) in v else 1, v))))
        return feats

    def dpi_pressed(self, now: int) -> None:
        """The DPI button chose `now`. With a longer list, give the mouse the next stages in time."""
        stages = dpi.stages_for(self.name)
        if now not in stages:
            return
        held = [x for x, _ in self.dev.dpi_stages[1]]
        if now not in held[1:-1]:  # nothing further on this side
            at, vals = dpi.window(stages, stages.index(now))
            self.dev.dpi_stages = (at, [(v, v) for v in vals])


def discover() -> list[Device]:
    try:
        global _manager
        _manager = direct.manager()
        return [OpenRazerDevice(dev) for dev in _manager.devices]
    except Exception:
        return []
