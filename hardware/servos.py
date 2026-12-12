"""Camera tilt/pan servos via PCA9685."""

from __future__ import annotations

from hardware.pca9685 import Pca9685
from hardware.servo_mount_config import load as load_mount_config
from servo_config import (
    PAN_CHANNEL,
    PAN_MAX,
    PAN_MIN,
    PAN_START,
    PAN_STEP,
    TILT_CHANNEL,
    TILT_MAX,
    TILT_MIN,
    TILT_START,
    TILT_STEP,
    pan_pulse_us,
    tilt_pulse_us,
)

__all__ = [
    "CameraServos",
    "PAN_MAX",
    "PAN_MIN",
    "PAN_STEP",
    "TILT_MAX",
    "TILT_MIN",
    "TILT_STEP",
]


def _ui_to_physical(ui_deg: float, min_deg: float, max_deg: float, invert: bool) -> float:
    ui_deg = max(min_deg, min(max_deg, ui_deg))
    if invert:
        return min_deg + max_deg - ui_deg
    return ui_deg


def _physical_to_ui(physical_deg: float, min_deg: float, max_deg: float, invert: bool) -> float:
    if invert:
        return min_deg + max_deg - physical_deg
    return physical_deg


class CameraServos:
    def __init__(self, driver: Pca9685) -> None:
        self._driver = driver
        mount = load_mount_config()
        self.invert_tilt = mount["invert_tilt"]
        self.invert_pan = mount["invert_pan"]
        self.tilt_deg = 0.0
        self.pan_deg = 0.0
        self.set_tilt(TILT_START)
        self.set_pan(PAN_START)

    def apply_mount_config(self, cfg: dict[str, bool]) -> None:
        self.invert_tilt = bool(cfg["invert_tilt"])
        self.invert_pan = bool(cfg["invert_pan"])

    @property
    def tilt_ui(self) -> float:
        return _physical_to_ui(self.tilt_deg, TILT_MIN, TILT_MAX, self.invert_tilt)

    @property
    def pan_ui(self) -> float:
        return _physical_to_ui(self.pan_deg, PAN_MIN, PAN_MAX, self.invert_pan)

    def get_mount_config(self) -> dict[str, bool]:
        return {"invert_tilt": self.invert_tilt, "invert_pan": self.invert_pan}

    @property
    def tilt_pulse(self) -> float:
        return float(tilt_pulse_us(self.tilt_deg))

    @property
    def pan_pulse(self) -> float:
        return float(pan_pulse_us(self.pan_deg))

    def set_tilt(self, ui_deg: float) -> None:
        self.tilt_deg = _ui_to_physical(ui_deg, TILT_MIN, TILT_MAX, self.invert_tilt)
        self._driver.set_pulse_us(TILT_CHANNEL, tilt_pulse_us(self.tilt_deg))

    def set_pan(self, ui_deg: float) -> None:
        self.pan_deg = _ui_to_physical(ui_deg, PAN_MIN, PAN_MAX, self.invert_pan)
        self._driver.set_pulse_us(PAN_CHANNEL, pan_pulse_us(self.pan_deg))

    def nudge_tilt(self, delta: float) -> bool:
        return self._nudge_ui(
            delta,
            TILT_MIN,
            TILT_MAX,
            self.invert_tilt,
            self.tilt_ui,
            self.set_tilt,
        )

    def nudge_pan(self, delta: float) -> bool:
        return self._nudge_ui(
            delta,
            PAN_MIN,
            PAN_MAX,
            self.invert_pan,
            self.pan_ui,
            self.set_pan,
        )

    def _nudge_ui(
        self,
        delta: float,
        min_deg: float,
        max_deg: float,
        invert: bool,
        current_ui: float,
        setter,
    ) -> bool:
        ui_delta = -delta if invert else delta
        new_ui = max(min_deg, min(max_deg, current_ui + ui_delta))
        if new_ui == current_ui:
            return False
        setter(new_ui)
        return True

    def close(self) -> None:
        pass
