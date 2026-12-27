"""USB Audio Class mixer access via amixer (alsa-utils).

The headset's speaker/mic volume and mute are standard UAC1 feature-unit
controls; Windows exposes them as the endpoint volume, Linux as ALSA mixer
elements. Using amixer keeps this dependency-free.
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path


def find_card(vendor_id: int, product_id: int) -> int | None:
    want = f"{vendor_id:04x}:{product_id:04x}"
    for usbid in Path("/proc/asound").glob("card*/usbid"):
        try:
            if usbid.read_text().strip() == want:
                return int(usbid.parent.name[4:])
        except (OSError, ValueError):
            continue
    return None


@dataclass
class MixerControl:
    name: str
    minimum: int
    maximum: int
    value: int
    switch: bool | None
    capture: bool


def _amixer(card: int, *args: str) -> str:
    return subprocess.run(
        ["amixer", "-c", str(card), *args], capture_output=True, text=True, check=True
    ).stdout


def get_control(card: int, name: str) -> MixerControl | None:
    try:
        out = _amixer(card, "sget", name)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    capture = "cvolume" in out or "cswitch" in out
    limits = re.search(r"Limits:.*?(\d+) - (\d+)", out)
    level = re.search(r"^\s*(?:Mono|Front Left):\s*(?:Playback|Capture)\s+(\d+)", out, re.M)
    switch = re.search(r"\[(on|off)\]", out)
    return MixerControl(
        name=name,
        minimum=int(limits.group(1)) if limits else 0,
        maximum=int(limits.group(2)) if limits else 0,
        value=int(level.group(1)) if level else 0,
        switch=(switch.group(1) == "on") if switch else None,
        capture=capture,
    )


def set_level(card: int, name: str, value: int) -> None:
    _amixer(card, "-q", "sset", name, str(int(value)))


def set_switch(card: int, name: str, on: bool) -> None:
    ctl = get_control(card, name)
    word = ("cap" if on else "nocap") if ctl and ctl.capture else ("on" if on else "off")
    _amixer(card, "-q", "sset", name, word)


def main_controls(card: int) -> tuple[str | None, str | None]:
    """Names of the card's playback and capture volume controls (PCM, Headset, Speaker... vary by model)."""
    try:
        out = _amixer(card, "scontents")
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None, None
    playback = capture = None
    for block in out.split("Simple mixer control ")[1:]:
        name = block[1 : block.index("'", 1)]
        caps = re.search(r"Capabilities: (.*)", block)
        words = caps.group(1).split() if caps else []
        if "pvolume" in words and "cvolume" not in words and playback is None and "Mic" not in name:
            playback = name  # a playback volume called Mic is the sidetone
        if "cvolume" in words and capture is None:
            capture = name
    return playback, capture
