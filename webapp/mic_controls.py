"""ALSA mic controls for the USB camera audio device."""

from __future__ import annotations

import re
import subprocess
from typing import Any


def find_camera_alsa_card() -> str:
    """Return ALSA card id string (e.g. 'Camera') for the USB webcam mic."""
    try:
        out = subprocess.check_output(["arecord", "-l"], text=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return "Camera"
    for line in out.splitlines():
        m = re.match(r"card (\d+): (\S+) \[([^\]]+)\]", line)
        if not m:
            continue
        _num, card_id, card_name = m.groups()
        blob = f"{card_id} {card_name}".lower()
        if "camera" in blob or "usb" in blob:
            return card_id
    return "Camera"


def _amixer(*args: str) -> str:
    result = subprocess.run(
        ["amixer", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "amixer failed").strip())
    return result.stdout


def get_mic_controls() -> list[dict[str, Any]]:
    card = find_camera_alsa_card()
    try:
        out = _amixer("-c", card, "sget", "Mic")
    except RuntimeError:
        return []

    # Mono: Capture 256 [100%] [0.00dB] [on]
    m = re.search(
        r"Capture\s+(\d+)\s+\[(\d+)%\](?:\s+\[[^\]]+\])?\s+\[(on|off)\]",
        out,
        re.IGNORECASE,
    )
    limits = re.search(r"Limits:\s*Capture\s+(\d+)\s*-\s*(\d+)", out)
    if not m:
        return []

    volume = int(m.group(1))
    percent = int(m.group(2))
    unmuted = m.group(3).lower() == "on"
    vmin = int(limits.group(1)) if limits else 0
    vmax = int(limits.group(2)) if limits else 256

    return [
        {
            "id": "mic_unmute",
            "label": "Microphone",
            "group": "Microphone",
            "hint": "Mute/unmute the USB camera mic.",
            "type": "bool",
            "value": 1 if unmuted else 0,
            "min": None,
            "max": None,
            "step": 1,
            "default": 1,
            "inactive": False,
            "source": "alsa",
        },
        {
            "id": "mic_volume",
            "label": "Mic volume",
            "group": "Microphone",
            "hint": f"Hardware capture gain ({vmin}–{vmax}). 100% can clip easily.",
            "type": "int",
            "value": volume,
            "min": vmin,
            "max": vmax,
            "step": 1,
            "default": vmax,
            "inactive": not unmuted,
            "value_label": f"{percent}%",
            "source": "alsa",
        },
    ]


def set_mic_control(name: str, value: int) -> list[dict[str, Any]]:
    card = find_camera_alsa_card()
    if name == "mic_unmute":
        _amixer("-c", card, "set", "Mic", "unmute" if int(value) else "mute")
    elif name == "mic_volume":
        controls = get_mic_controls()
        vmax = next((c["max"] for c in controls if c["id"] == "mic_volume"), 256)
        vmin = next((c["min"] for c in controls if c["id"] == "mic_volume"), 0)
        v = max(int(vmin), min(int(vmax), int(value)))
        _amixer("-c", card, "set", "Mic", str(v))
        # Setting volume often unmutes; leave as-is unless muted intentionally
    else:
        raise ValueError(f"Unsupported mic control: {name}")
    return get_mic_controls()
