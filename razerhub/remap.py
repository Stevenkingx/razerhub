"""Key remapping, macros and Hypershift — RazerHub's take on Synapse's key binding engine.

Synapse rewrites keys in its kernel filter driver. On Linux RazerHub grabs the
device's evdev nodes (EVIOCGRAB), forwards every event to a uinput clone and
replaces mapped keys with their action on the way through.

Config (`~/.config/razerhub/remap.json`), keyed by evdev device name:

    {"Razer Razer Huntsman V2": {"enabled": true, "hypershift_key": "KEY_RIGHTALT",
        "layers": {"base": {"KEY_CAPSLOCK": {"type": "key", "keys": ["KEY_ESC"]}},
                   "hypershift": {"KEY_1": {"type": "macro", "macro": "hello", "mode": "once"}}}},
     "macros": {"hello": [{"t": "down", "key": "KEY_H"}, {"t": "delay", "ms": 30},
                          {"t": "up", "key": "KEY_H"}]}}

Actions: key (combo), macro (once | repeat | toggle), text, command, disable.
Only nodes that emit a mapped key are grabbed, so OpenRazer keeps the rest.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import select
import subprocess
import threading
import time
from typing import Any

import evdev
from evdev import ecodes

from . import profiles
from .i18n import tr

log = logging.getLogger(__name__)

CONFIG_PATH = profiles.CONFIG / "remap.json"
VIRTUAL_PREFIX = "RazerHub Virtual: "
LAYERS = ("base", "hypershift")
MACRO_MODES = {"once": "Play once", "repeat": "Repeat while held", "toggle": "Toggle"}
_KEYBOARD_RANGE = range(1, 249)  # KEY_ESC .. KEY_MICMUTE
_MOUSE_BUTTONS = range(ecodes.BTN_LEFT, ecodes.BTN_TASK + 1)

Step = dict[str, Any]
Action = dict[str, Any]


# ----------------------------------------------------------------------------- config

def load_config() -> dict:
    try:
        cfg = json.loads(CONFIG_PATH.read_text())
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(cfg: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2))
    tmp.replace(CONFIG_PATH)


def device_config(cfg: dict, name: str) -> dict:
    """The (mutable) config entry for a device, filled with defaults."""
    d = cfg.setdefault(name, {})
    d.setdefault("enabled", False)
    d.setdefault("hypershift_key", None)
    layers = d.setdefault("layers", {})
    for layer in LAYERS:
        layers.setdefault(layer, {})
    return d


def macros(cfg: dict) -> dict[str, list[Step]]:
    return cfg.setdefault("macros", {})


# ----------------------------------------------------------------------------- key names

def code(name: str) -> int | None:
    """evdev code for a KEY_*/BTN_* name, or None."""
    c = ecodes.ecodes.get(name)
    return c if isinstance(c, int) and (name.startswith("KEY_") or name.startswith("BTN_")) else None


def key_name(c: int) -> str:
    n = ecodes.bytype[ecodes.EV_KEY].get(c, f"KEY_{c}")
    if isinstance(n, (list, tuple)):
        n = next((x for x in n if "MIN_" not in x and "MAX" not in x), n[0])
    return n


def key_names() -> list[str]:
    """All keyboard keys and mouse buttons, for pickers."""
    return [key_name(c) for c in [*_KEYBOARD_RANGE, *_MOUSE_BUTTONS] if c in ecodes.bytype[ecodes.EV_KEY]]


def pretty(name: str) -> str:
    return name.removeprefix("KEY_").removeprefix("BTN_").replace("_", " ").title()


def describe(action: Action, cfg: dict | None = None) -> str:
    t = action.get("type")
    if t == "key":
        keys = " + ".join(pretty(k) for k in action.get("keys", []))
        return tr("Key: {keys}", keys=keys)
    if t == "macro":
        name, mode = action.get("macro"), MACRO_MODES.get(action.get("mode", "once"), "?")
        return tr("Macro: {name} ({mode})", name=name, mode=tr(mode))
    if t == "text":
        typed = action.get("text", "")
        return tr("Text: {typed!r}", typed=typed)
    if t == "command":
        command = action.get("command", "")
        return tr("Command: {command}", command=command)
    if t == "disable":
        return tr("Disabled")
    return tr("Unknown ({t})", t=t)


_PUNCT = {"`": "GRAVE", "-": "MINUS", "=": "EQUAL", "[": "LEFTBRACE", "]": "RIGHTBRACE",
          "\\": "BACKSLASH", ";": "SEMICOLON", "'": "APOSTROPHE", ",": "COMMA", ".": "DOT",
          "/": "SLASH", " ": "SPACE", "\n": "ENTER", "\t": "TAB"}
_SHIFTED = dict(zip('~!@#$%^&*()_+{}|:"<>?', "`1234567890-=[]\\;',./"))


def char_keys(ch: str) -> tuple[int, bool] | None:
    """(code, needs shift) for a character on a US layout."""
    shift = False
    if ch in _SHIFTED:
        ch, shift = _SHIFTED[ch], True
    elif ch.isascii() and ch.isalpha() and ch.isupper():
        ch, shift = ch.lower(), True
    name = _PUNCT.get(ch) or (ch.upper() if ch.isascii() and ch.isalnum() else None)
    c = code(f"KEY_{name}") if name else None
    return (c, shift) if c else None


# ----------------------------------------------------------------------------- device discovery

def _nodes(names: set[str] | None = None, keyboards_only: bool = False) -> list[evdev.InputDevice]:
    """Open evdev nodes that emit EV_KEY, filtered by device name (None = any physical keyboard)."""
    out = []
    for path in evdev.list_devices():
        try:
            dev = evdev.InputDevice(path)
        except OSError:
            continue
        keys = dev.capabilities().get(ecodes.EV_KEY, [])
        ok = (dev.name in names if names is not None else not dev.name.startswith(VIRTUAL_PREFIX))
        if ok and keys and (not keyboards_only or ecodes.KEY_A in keys):
            out.append(dev)
        else:
            dev.close()
    return out


def input_names() -> list[str]:
    """evdev names of attached Razer devices that have keys or buttons."""
    names = set()
    for dev in _nodes(None):
        if "razer" in dev.name.lower():
            names.add(dev.name)
        dev.close()
    return sorted(names)


# ----------------------------------------------------------------------------- engine

class _Device:
    """Parsed config + runtime state shared by all nodes of one physical device."""

    def __init__(self, name: str, cfg: dict, all_macros: dict):
        self.name = name
        self.hypershift = code(cfg.get("hypershift_key") or "")
        self.layers: dict[str, dict[int, Action]] = {}
        for layer in LAYERS:
            self.layers[layer] = {c: a for k, a in cfg.get("layers", {}).get(layer, {}).items()
                                  if (c := code(k)) is not None and isinstance(a, dict)}
        self.macros = all_macros
        self.hs_held = False
        self.held: dict[int, tuple[Action, Any]] = {}  # source code -> (action, release state)
        self.toggles: dict[str, threading.Event] = {}

    def sources(self) -> set[int]:
        s = set(self.layers["base"]) | set(self.layers["hypershift"])
        if self.hypershift is not None and self.layers["hypershift"]:
            s.add(self.hypershift)
        return s

    def output_codes(self) -> tuple[set[int], bool]:
        """Codes the actions emit and whether any is a mouse button."""
        codes: set[int] = set()
        for layer in self.layers.values():
            for a in layer.values():
                names = a.get("keys", []) if a.get("type") == "key" else []
                if a.get("type") == "macro":
                    names = [s.get("key", "") for s in self.macros.get(a.get("macro"), []) if s.get("t") != "delay"]
                codes.update(c for n in names if (c := code(n)) is not None)
        return codes, any(c in _MOUSE_BUTTONS for c in codes)


class _Source:
    def __init__(self, dev: evdev.InputDevice, out: evdev.UInput, owner: _Device):
        self.dev, self.out, self.owner = dev, out, owner
        self.path = dev.path
        self.lock = threading.Lock()
        self.closed = False

    def emit(self, events: list[tuple[int, int]]) -> None:
        """Write key (code, value) events, each followed by a SYN_REPORT."""
        with self.lock:
            if self.closed:
                return
            try:
                for c, v in events:
                    self.out.write(ecodes.EV_KEY, c, v)
                    self.out.syn()
            except OSError:
                pass


class RemapEngine:
    def __init__(self):
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._wake_r, self._wake_w = os.pipe()
        self._lock = threading.Lock()
        self._sources: dict[int, _Source] = {}  # fd -> source
        self._devices: dict[str, _Device] = {}
        self._skip: dict[str, int] = {}  # path -> inode of nodes we don't handle
        self._players: set[threading.Event] = set()
        self._listeners: list[tuple[set[str] | None, queue.Queue]] = []
        self.error: str | None = None

    # -- lifecycle

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        cfg = load_config()
        all_macros = macros(cfg)
        self._devices = {}
        for name, d in cfg.items():
            if name != "macros" and isinstance(d, dict) and d.get("enabled"):
                dev = _Device(name, d, all_macros)
                if dev.sources():
                    self._devices[name] = dev
        if not self._devices:
            return
        self._stop.clear()
        self.error = None
        self._thread = threading.Thread(target=self._run, name="razerhub-remap", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            os.write(self._wake_w, b"x")
            self._thread.join(3)
        self._thread = None

    def reload(self) -> None:
        """Re-read remap.json; starts the engine if any device is enabled."""
        self.stop()
        self.start()

    def grabbed(self) -> list[str]:
        with self._lock:
            return sorted(s.path for s in self._sources.values())

    def is_active(self, device_name: str) -> bool:
        """True while at least one node of the device is grabbed."""
        with self._lock:
            return any(s.owner.name == device_name for s in self._sources.values())

    # -- main loop

    def _run(self) -> None:
        try:
            self._scan()
            last_scan = time.monotonic()
            while not self._stop.is_set():
                with self._lock:
                    fds = dict(self._sources)
                r, _, _ = select.select([self._wake_r, *fds], [], [], 1.0)
                for fd in r:
                    if fd == self._wake_r:
                        os.read(self._wake_r, 64)
                        continue
                    src = fds[fd]
                    try:
                        events = list(src.dev.read())
                    except OSError:  # unplugged
                        log.info("remap: %s disappeared", src.path)
                        self._drop(src)
                        continue
                    for ev in events:
                        self._handle(src, ev)
                if time.monotonic() - last_scan > 1.0:
                    self._scan()
                    last_scan = time.monotonic()
        except Exception as e:
            log.exception("remap engine crashed")
            self.error = str(e)
        finally:
            self._teardown()

    def _scan(self) -> None:
        """Open new nodes of configured devices (start-up and re-plug)."""
        paths = set(evdev.list_devices())
        open_paths = {s.path for s in self._sources.values()}
        for p in list(self._skip):
            if p not in paths:
                del self._skip[p]
        for path in paths - open_paths:
            try:
                ino = os.stat(path).st_ino
            except OSError:
                continue
            if self._skip.get(path) == ino:
                continue
            if not self._open(path):
                self._skip[path] = ino

    def _open(self, path: str) -> bool:
        """Grab and clone a node. False = not ours (don't retry); True = opened or retry later."""
        try:
            dev = evdev.InputDevice(path)
        except OSError:  # udev may not have set permissions yet
            return True
        owner = self._devices.get(dev.name)
        keys = set(dev.capabilities().get(ecodes.EV_KEY, []))
        if owner is None or not keys & owner.sources():
            dev.close()
            return False
        if dev.active_keys():  # grabbing now would leave these keys stuck down; retry next scan
            dev.close()
            return True
        out = None
        try:
            out = self._clone(dev, owner)
            dev.grab()
        except OSError as e:
            log.warning("remap: cannot grab %s (%s): %s", path, dev.name, e)
            if out is not None:
                out.close()
            dev.close()
            return False
        with self._lock:
            self._sources[dev.fd] = _Source(dev, out, owner)
        log.info("remap: grabbed %s (%s)", path, dev.name)
        return True

    @staticmethod
    def _clone(dev: evdev.InputDevice, owner: _Device) -> evdev.UInput:
        """Like UInput.from_device, merged with the keys the actions need."""
        caps: dict[int, list] = {t: list(c) for t, c in dev.capabilities(absinfo=True).items()
                                 if t not in (ecodes.EV_SYN, ecodes.EV_FF)}
        extra, mouse = owner.output_codes()
        keys = set(caps.get(ecodes.EV_KEY, [])) | set(_KEYBOARD_RANGE) | extra
        if mouse:
            keys |= set(_MOUSE_BUTTONS)
            rel = set(caps.get(ecodes.EV_REL, []))
            caps[ecodes.EV_REL] = sorted(rel | {ecodes.REL_X, ecodes.REL_Y})
        caps[ecodes.EV_KEY] = sorted(keys)
        info = dev.info
        return evdev.UInput(caps, name=(VIRTUAL_PREFIX + dev.name)[:79], vendor=info.vendor,
                            product=info.product, version=info.version, bustype=info.bustype,
                            input_props=dev.input_props())

    def _drop(self, src: _Source) -> None:
        with self._lock:
            self._sources.pop(src.dev.fd, None)
        with src.lock:
            src.closed = True
        for f in (src.dev.ungrab, src.dev.close, src.out.close):
            try:
                f()
            except OSError:
                pass

    def _teardown(self) -> None:
        for ev in list(self._players):
            ev.set()
        for d in self._devices.values():
            for ev in d.toggles.values():
                ev.set()
        with self._lock:
            sources = list(self._sources.values())
        for src in sources:
            self._drop(src)
        self._skip.clear()

    # -- event handling

    def _handle(self, src: _Source, ev: evdev.InputEvent) -> None:
        if ev.type != ecodes.EV_KEY:
            src.out.write_event(ev)
            return
        if self._listeners:
            for names, q in list(self._listeners):
                if names is None or src.dev.name in names:
                    q.put((ev.code, ev.value, ev.timestamp()))
        d = src.owner
        if d.hypershift is not None and ev.code == d.hypershift and d.layers["hypershift"]:
            if ev.value != 2:
                d.hs_held = ev.value == 1
            return
        if ev.value == 1:
            action = None
            if d.hs_held:
                action = d.layers["hypershift"].get(ev.code)
            if action is None:
                action = d.layers["base"].get(ev.code)
            if action is None:
                src.out.write_event(ev)
                return
            try:
                d.held[ev.code] = (action, self._press(src, action))
            except Exception:
                log.exception("remap: action failed: %s", action)
        elif ev.code in d.held:
            action, state = d.held[ev.code]
            if ev.value == 0:
                del d.held[ev.code]
            try:
                if ev.value == 0:
                    self._release(src, action, state)
                elif action.get("type") == "key" and state:
                    src.emit([(state[-1], 2)])  # autorepeat the last key of the combo
            except Exception:
                log.exception("remap: action failed: %s", action)
        else:
            src.out.write_event(ev)

    def _press(self, src: _Source, action: Action) -> Any:
        t = action.get("type")
        if t == "key":
            codes = [c for k in action.get("keys", []) if (c := code(k)) is not None]
            src.emit([(c, 1) for c in codes])
            return codes
        if t == "macro":
            steps = src.owner.macros.get(action.get("macro"), [])
            mode = action.get("mode", "once")
            if mode == "toggle":
                running = src.owner.toggles.get(action.get("macro"))
                if running and not running.is_set():
                    running.set()
                    return None
                stop = self._play(src, steps, loop=True)
                src.owner.toggles[action.get("macro")] = stop
                return None
            return self._play(src, steps, loop=mode == "repeat")
        if t == "text":
            self._play(src, _text_steps(action.get("text", "")), loop=False)
        elif t == "command" and action.get("command"):
            subprocess.Popen(action["command"], shell=True, start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return None

    def _release(self, src: _Source, action: Action, state: Any) -> None:
        t = action.get("type")
        if t == "key" and state:
            src.emit([(c, 0) for c in reversed(state)])
        elif t == "macro" and action.get("mode") == "repeat" and state is not None:
            state.set()

    def _play(self, src: _Source, steps: list[Step], loop: bool) -> threading.Event:
        """Play macro steps in a worker thread; set the returned event to stop."""
        stop = threading.Event()
        self._players.add(stop)

        def run():
            down: set[int] = set()
            try:
                while not stop.is_set():
                    timed = False
                    for s in steps:
                        if stop.is_set():
                            return
                        if s.get("t") == "delay":
                            stop.wait(max(0, s.get("ms", 0)) / 1000)
                            timed = True
                            continue
                        c = code(s.get("key", ""))
                        if c is None:
                            continue
                        v = 1 if s.get("t") == "down" else 0
                        src.emit([(c, v)])
                        (down.add if v else down.discard)(c)
                    if not loop:
                        return
                    if not timed:
                        stop.wait(0.01)  # don't spin on a macro without delays
            finally:
                if down:
                    src.emit([(c, 0) for c in down])
                self._players.discard(stop)

        threading.Thread(target=run, name="razerhub-macro", daemon=True).start()
        return stop

    # -- recording support

    def _listen(self, names: set[str] | None) -> tuple[queue.Queue, set[str]]:
        """Tap raw key events of grabbed nodes; returns the queue and the tapped paths."""
        q: queue.Queue = queue.Queue()
        entry = (names, q)
        self._listeners.append(entry)
        with self._lock:
            paths = {s.path for s in self._sources.values() if names is None or s.dev.name in names}
        return q, paths

    def _unlisten(self, q: queue.Queue) -> None:
        self._listeners[:] = [e for e in self._listeners if e[1] is not q]


def _text_steps(text: str) -> list[Step]:
    steps: list[Step] = []
    for ch in text:
        k = char_keys(ch)
        if k is None:
            continue
        name = key_name(k[0])
        if k[1]:
            steps.append({"t": "down", "key": "KEY_LEFTSHIFT"})
        steps += [{"t": "down", "key": name}, {"t": "up", "key": name}]
        if k[1]:
            steps.append({"t": "up", "key": "KEY_LEFTSHIFT"})
    return steps


ENGINE = RemapEngine()


# ----------------------------------------------------------------------------- recording

def _key_events(device_name: str | None, timeout: float, cancel: threading.Event | None,
                keyboards_only: bool = False):
    """Yield (code, value, timestamp) key events without grabbing.

    Nodes already grabbed by the engine are read through its tap instead.
    device_name None = every physical keyboard."""
    names = {device_name} if device_name else None
    q, tapped = ENGINE._listen(names)
    devs = [d for d in _nodes(names, keyboards_only) if d.path not in tapped]
    end = time.monotonic() + timeout
    try:
        while time.monotonic() < end and not (cancel and cancel.is_set()):
            while not q.empty():
                yield q.get_nowait()
            r, _, _ = select.select(devs, [], [], 0.05)
            for d in r:
                try:
                    events = list(d.read())
                except OSError:
                    devs.remove(d)
                    continue
                for ev in events:
                    if ev.type == ecodes.EV_KEY:
                        yield ev.code, ev.value, ev.timestamp()
    finally:
        ENGINE._unlisten(q)
        for d in devs:
            d.close()


def record_macro(device_name: str | None, stop_key: str = "KEY_ESC", timeout: float = 60.0,
                 cancel: threading.Event | None = None) -> list[Step]:
    """Record key down/up events with delays until stop_key is pressed or timeout."""
    stop = code(stop_key)
    steps: list[Step] = []
    down: set[int] = set()
    last: float | None = None
    for c, v, ts in _key_events(device_name, timeout, cancel, keyboards_only=device_name is None):
        if c == stop:
            if v == 1:
                break
            continue
        if v == 2 or (v == 0 and c not in down):  # skip autorepeat and releases of earlier presses
            continue
        if last is not None and (ms := round((ts - last) * 1000)) > 0:
            steps.append({"t": "delay", "ms": ms})
        last = ts
        steps.append({"t": "down" if v else "up", "key": key_name(c)})
        (down.add if v else down.discard)(c)
    steps += [{"t": "up", "key": key_name(c)} for c in down]
    return steps


def capture_key(device_name: str | None, timeout: float = 10.0,
                cancel: threading.Event | None = None) -> str | None:
    """Name of the first key/button pressed on the device."""
    for c, v, _ in _key_events(device_name, timeout, cancel):
        if v == 1:
            return key_name(c)
    return None


def capture_combo(device_name: str | None, timeout: float = 10.0,
                  cancel: threading.Event | None = None) -> list[str]:
    """Keys held together, in press order; ends at the first release."""
    keys: list[str] = []
    for c, v, _ in _key_events(device_name, timeout, cancel, keyboards_only=device_name is None):
        if v == 1 and key_name(c) not in keys:
            keys.append(key_name(c))
        elif v == 0 and keys:
            break
    return keys
