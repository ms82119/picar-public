"""Persistent power / LED brightness settings."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "power_config.json"

POWER_MODES = ("normal", "low")
LOW_MODE_BRIGHTNESS_CAP = 24
# Live MJPEG / JPEG encode cap while someone is watching. Hardware capture
# stays at the camera's native rate — UVC devices often stall if FPS is ioctl'd
# down to 8. Video recording still encodes at NORMAL_CAMERA_FPS.
NORMAL_CAMERA_FPS = 30
LOW_MODE_CAMERA_FPS = 8
# Status LEDs: short pulse every 2s instead of solid / animated patterns.
LOW_MODE_LED_PERIOD_S = 2.0
LOW_MODE_LED_PULSE_S = 0.15
MIN_TIMELAPSE_S = 5
MAX_TIMELAPSE_S = 3600

DEFAULTS: dict[str, int | str] = {
    # WS2812 hardware brightness 0–255.
    "led_brightness": 64,
    # normal: full-rate camera; low: idle when unwatched, 8 fps stream, LED heartbeat.
    "power_mode": "normal",
    # Default interval when timelapse is started from the UI (not auto-started).
    "timelapse_interval_s": 30,
}


def _clamp_brightness(value: Any) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return int(DEFAULTS["led_brightness"])
    return max(0, min(255, n))


def _clamp_timelapse(value: Any) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return int(DEFAULTS["timelapse_interval_s"])
    if n < MIN_TIMELAPSE_S:
        return int(DEFAULTS["timelapse_interval_s"])
    return min(MAX_TIMELAPSE_S, n)


def _clamp_mode(value: Any) -> str:
    mode = str(value or DEFAULTS["power_mode"]).strip().lower()
    return mode if mode in POWER_MODES else str(DEFAULTS["power_mode"])


def normalize(cfg: dict[str, Any]) -> dict[str, int | str]:
    return {
        "led_brightness": _clamp_brightness(cfg.get("led_brightness", DEFAULTS["led_brightness"])),
        "power_mode": _clamp_mode(cfg.get("power_mode", DEFAULTS["power_mode"])),
        "timelapse_interval_s": _clamp_timelapse(cfg.get("timelapse_interval_s", 0)),
    }


def effective_led_brightness(cfg: dict[str, Any]) -> int:
    brightness = _clamp_brightness(cfg.get("led_brightness", DEFAULTS["led_brightness"]))
    if _clamp_mode(cfg.get("power_mode")) == "low":
        return min(brightness, LOW_MODE_BRIGHTNESS_CAP)
    return brightness


def load() -> dict[str, int | str]:
    cfg = deepcopy(DEFAULTS)
    if not CONFIG_PATH.is_file():
        return normalize(cfg)
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return normalize(cfg)
    if not isinstance(raw, dict):
        return normalize(cfg)
    cfg.update(raw)
    return normalize(cfg)


def save(cfg: dict[str, Any]) -> dict[str, int | str]:
    out = normalize(cfg)
    CONFIG_PATH.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    return out


def update(patch: dict[str, Any]) -> dict[str, int | str]:
    cfg = load()
    for key in DEFAULTS:
        if key in patch:
            cfg[key] = patch[key]
    return save(cfg)
