"""Read/write UVC camera controls via v4l2-ctl."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any


FOCUS_AUTO_ALIASES = (
    "focus_automatic_continuous",
    "focus_auto",
    "auto_focus",
)

# Controls we expose in the UI, in display order.
CONTROL_SPECS: list[dict[str, Any]] = [
    {
        "id": "focus_automatic_continuous",
        "aliases": FOCUS_AUTO_ALIASES,
        "label": "Continuous autofocus",
        "group": "Focus",
        "hint": "Turn off for fixed-distance car use, then set Focus absolute.",
    },
    {
        "id": "focus_absolute",
        "label": "Focus absolute",
        "group": "Focus",
        "hint": "0 = near, 1023 = far (approx). Active when autofocus is off.",
    },
    {
        "id": "auto_exposure",
        "label": "Auto exposure",
        "group": "Exposure",
        "hint": "Manual Mode unlocks exposure time.",
        "menu_labels": {1: "Manual Mode", 3: "Aperture Priority (auto)"},
    },
    {
        "id": "exposure_time_absolute",
        "label": "Exposure time",
        "group": "Exposure",
        "hint": "Active in manual exposure mode.",
    },
    {
        "id": "exposure_dynamic_framerate",
        "label": "Dynamic framerate",
        "group": "Exposure",
        "hint": "Allows FPS to drop in low light.",
    },
    {
        "id": "gain",
        "label": "Gain",
        "group": "Exposure",
    },
    {
        "id": "white_balance_automatic",
        "label": "Auto white balance",
        "group": "Color",
    },
    {
        "id": "white_balance_temperature",
        "label": "WB temperature (K)",
        "group": "Color",
        "hint": "Active when auto WB is off.",
    },
    {
        "id": "brightness",
        "label": "Brightness",
        "group": "Image",
    },
    {
        "id": "contrast",
        "label": "Contrast",
        "group": "Image",
    },
    {
        "id": "saturation",
        "label": "Saturation",
        "group": "Image",
    },
    {
        "id": "hue",
        "label": "Hue",
        "group": "Image",
    },
    {
        "id": "gamma",
        "label": "Gamma",
        "group": "Image",
    },
    {
        "id": "sharpness",
        "label": "Sharpness",
        "group": "Image",
    },
    {
        "id": "backlight_compensation",
        "label": "Backlight compensation",
        "group": "Image",
    },
    {
        "id": "power_line_frequency",
        "label": "Power line frequency",
        "group": "Image",
        "hint": "Match your mains to reduce flicker.",
        "menu_labels": {0: "Disabled", 1: "50 Hz", 2: "60 Hz"},
    },
]


_CTRL_LINE = re.compile(
    r"^\s*(\w+)\s+0x[0-9a-fA-F]+\s+\((\w+)\)\s*:\s*(.*)$"
)
_GET_CTRL_LINE = re.compile(r"^[\w.]+:\s*(-?\d+)\s*$")

_SPEC_BY_ID = {spec["id"]: spec for spec in CONTROL_SPECS}
_ALLOWED_IDS = {spec["id"] for spec in CONTROL_SPECS} | {
    "autofocus",
    "auto_exposure_enabled",
    *FOCUS_AUTO_ALIASES,
}


def _parse_ctrl_props(rest: str) -> dict[str, Any]:
    props: dict[str, Any] = {"inactive": "flags=inactive" in rest}
    for key in ("min", "max", "step", "default", "value"):
        m = re.search(rf"{key}=(-?\d+)", rest)
        if m:
            props[key] = int(m.group(1))
    m = re.search(r"value=(-?\d+)(?:\s+\(([^)]+)\))?", rest)
    if m:
        props["value"] = int(m.group(1))
        if m.group(2):
            props["value_label"] = m.group(2)
    return props


def list_raw_controls(device: str = "/dev/video0") -> dict[str, dict[str, Any]]:
    if not Path(device).exists():
        return {}
    result = subprocess.run(
        ["v4l2-ctl", "-d", device, "--list-ctrls"],
        capture_output=True,
        text=True,
        check=False,
    )
    out = (result.stdout or "") + (result.stderr or "")
    found: dict[str, dict[str, Any]] = {}
    for line in out.splitlines():
        m = _CTRL_LINE.match(line)
        if not m:
            continue
        name, ctype, rest = m.groups()
        props = _parse_ctrl_props(rest)
        props["type"] = ctype
        props["id"] = name
        found[name] = props
    return found


def _find_raw(
    raw: dict[str, dict[str, Any]], names: tuple[str, ...] | list[str]
) -> tuple[str | None, dict[str, Any] | None]:
    for name in names:
        if name in raw:
            return name, raw[name]
    return None, None


def _get_ctrl_value(name: str, device: str) -> int | None:
    result = subprocess.run(
        ["v4l2-ctl", "-d", device, f"--get-ctrl={name}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    for line in (result.stdout or "").splitlines():
        m = _GET_CTRL_LINE.match(line.strip())
        if m:
            return int(m.group(1))
    return None


def _autofocus_on(raw: dict[str, dict[str, Any]], device: str) -> bool | None:
    """True when the camera is driving focus itself.

    Prefer the hardware lock on focus_absolute (flags=inactive). Many UVC
    cameras keep hunting even when list-ctrls reports the AF bool as 0.
    """
    af_name, af = _find_raw(raw, FOCUS_AUTO_ALIASES)
    focus = raw.get("focus_absolute")
    if focus and focus.get("inactive"):
        return True
    live = _get_ctrl_value(af_name, device) if af_name else None
    if live is not None:
        return live != 0
    if af and af.get("value") is not None:
        return int(af["value"]) != 0
    return None


def _auto_exposure_on(raw: dict[str, dict[str, Any]], device: str) -> bool | None:
    """True for any non-manual UVC auto-exposure mode (0/2/3), not only 3."""
    exp = raw.get("exposure_time_absolute")
    if exp and exp.get("inactive"):
        return True
    live = _get_ctrl_value("auto_exposure", device) if "auto_exposure" in raw else None
    if live is not None:
        return live != 1
    ae = raw.get("auto_exposure")
    if ae and ae.get("value") is not None:
        return int(ae["value"]) != 1
    return None


def _controls_from_raw(raw: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for spec in CONTROL_SPECS:
        names = tuple(spec.get("aliases") or (spec["id"],))
        actual, info = _find_raw(raw, names)
        if info is None:
            continue
        item = {
            **{k: v for k, v in spec.items() if k != "aliases"},
            "type": info["type"],
            "value": info.get("value"),
            "min": info.get("min"),
            "max": info.get("max"),
            "step": info.get("step", 1),
            "default": info.get("default"),
            "inactive": bool(info.get("inactive")),
            "value_label": info.get("value_label"),
            "device_id": actual,
        }
        if "menu_labels" in spec and item["value"] in spec["menu_labels"]:
            item["value_label"] = spec["menu_labels"][item["value"]]
        items.append(item)
    return items


def get_controls(device: str = "/dev/video0") -> list[dict[str, Any]]:
    return _controls_from_raw(list_raw_controls(device))


def camera_snapshot(device: str = "/dev/video0") -> dict[str, Any]:
    raw = list_raw_controls(device)
    return {
        "controls": _controls_from_raw(raw),
        "autofocus": _autofocus_on(raw, device),
        "auto_exposure": _auto_exposure_on(raw, device),
    }


def _resolve_write_name(name: str, raw: dict[str, dict[str, Any]]) -> str:
    if name in ("autofocus", "auto_exposure_enabled"):
        raise ValueError(name)
    spec = _SPEC_BY_ID.get(name)
    aliases = tuple(spec.get("aliases") or (name,)) if spec else (name,)
    actual, _ = _find_raw(raw, aliases)
    return actual or name


def _write_ctrl(name: str, value: int, device: str) -> None:
    result = subprocess.run(
        ["v4l2-ctl", "-d", device, f"--set-ctrl={name}={int(value)}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "v4l2-ctl failed").strip()
        raise RuntimeError(err)


def _set_autofocus(enabled: bool, device: str, raw: dict[str, dict[str, Any]]) -> None:
    actual, _ = _find_raw(raw, FOCUS_AUTO_ALIASES)
    if not actual:
        raise RuntimeError("Camera has no autofocus control")
    _write_ctrl(actual, 1 if enabled else 0, device)


def _set_auto_exposure(enabled: bool, device: str) -> None:
    if not enabled:
        _write_ctrl("auto_exposure", 1, device)
        return
    errors: list[str] = []
    for value in (3, 0):
        try:
            _write_ctrl("auto_exposure", value, device)
            return
        except Exception as exc:
            errors.append(str(exc))
    raise RuntimeError("; ".join(errors) or "Could not enable auto exposure")


def set_control(name: str, value: int, device: str = "/dev/video0") -> dict[str, Any]:
    if name not in _ALLOWED_IDS:
        raise ValueError(f"Unsupported control: {name}")
    raw = list_raw_controls(device)
    if name in ("autofocus", *FOCUS_AUTO_ALIASES):
        _set_autofocus(bool(int(value)), device, raw)
    elif name == "auto_exposure_enabled":
        _set_auto_exposure(bool(int(value)), device)
    else:
        _write_ctrl(_resolve_write_name(name, raw), int(value), device)
    return {"ok": True, **camera_snapshot(device)}


def apply_preset(preset: str, device: str = "/dev/video0") -> dict[str, Any]:
    """Handy presets for robotics / indoor use."""
    steps: list[tuple[str, int]] = []
    if preset == "car_fixed":
        steps = [
            ("focus_automatic_continuous", 0),
            ("focus_absolute", 500),
            ("exposure_dynamic_framerate", 0),
            ("power_line_frequency", 2),
        ]
    elif preset == "autofocus":
        steps = [("focus_automatic_continuous", 1)]
    elif preset == "manual_locked":
        steps = [
            ("focus_automatic_continuous", 0),
            ("auto_exposure", 1),
            ("white_balance_automatic", 0),
            ("exposure_dynamic_framerate", 0),
        ]
    else:
        raise ValueError(f"Unknown preset: {preset}")

    errors: list[str] = []
    raw = list_raw_controls(device)
    for name, value in steps:
        try:
            if name in FOCUS_AUTO_ALIASES:
                _set_autofocus(bool(value), device, raw)
            else:
                _write_ctrl(_resolve_write_name(name, raw), value, device)
            raw = list_raw_controls(device)
        except Exception as e:
            errors.append(f"{name}: {e}")
    return {"ok": not errors, **camera_snapshot(device), "errors": errors}
