"""Persistent servo mount mapping (invert tilt/pan)."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "servo_mount_config.json"

DEFAULTS: dict[str, bool] = {
    "invert_tilt": False,
    "invert_pan": False,
}


def load() -> dict[str, bool]:
    cfg = deepcopy(DEFAULTS)
    if not CONFIG_PATH.is_file():
        return cfg
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return cfg
    if not isinstance(raw, dict):
        return cfg
    for key in DEFAULTS:
        if key in raw:
            cfg[key] = bool(raw[key])
    return cfg


def save(cfg: dict[str, Any]) -> None:
    out = deepcopy(DEFAULTS)
    for key in DEFAULTS:
        if key in cfg:
            out[key] = bool(cfg[key])
    CONFIG_PATH.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


def update(patch: dict[str, Any]) -> dict[str, bool]:
    cfg = load()
    for key in DEFAULTS:
        if key in patch:
            cfg[key] = bool(patch[key])
    save(cfg)
    return cfg
