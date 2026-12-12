"""Collect Pi telemetry for robot-agent."""

from __future__ import annotations

import subprocess
from dataclasses import asdict, dataclass


@dataclass
class Telemetry:
    temp_c: float | None = None
    throttled: int = 0
    throttled_flags: str = "0x0"

    def to_dict(self) -> dict:
        return asdict(self)


def read_telemetry() -> Telemetry:
    temp_c = _vcgencmd_float("measure_temp")
    flags = _vcgencmd_throttled()
    under_voltage = _under_voltage_active(flags)
    return Telemetry(
        temp_c=temp_c,
        throttled=1 if under_voltage else 0,
        throttled_flags=flags,
    )


def _vcgencmd(query: str) -> str | None:
    try:
        out = subprocess.check_output(["vcgencmd", query], text=True, timeout=2).strip()
        return out
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
        return None


def _vcgencmd_float(query: str) -> float | None:
    raw = _vcgencmd(query)
    if not raw:
        return None
    # temp=52.1'C
    if "=" in raw:
        raw = raw.split("=", 1)[1]
    raw = raw.replace("'C", "").replace("C", "").strip()
    try:
        return float(raw)
    except ValueError:
        return None


def _vcgencmd_throttled() -> str:
    raw = _vcgencmd("get_throttled") or "throttled=0x0"
    if "=" in raw:
        return raw.split("=", 1)[1]
    return raw


def _under_voltage_active(flags: str) -> bool:
    """True only when Pi reports active under-voltage (bit 0), not CPU throttle flicker."""
    try:
        value = int(flags, 16)
    except ValueError:
        return False
    # Bit 0: under-voltage right now. Ignore bits 1–3 (freq cap, throttled, soft temp)
    # which can flicker under normal camera/motor load.
    return bool(value & 0x1)
