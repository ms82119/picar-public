"""TB6612 motor driver — tank drive with twist (linear + angular) control."""

from __future__ import annotations

from contextlib import ExitStack

from gpiozero import DigitalOutputDevice, PWMOutputDevice

from gpio_config import AIN1, AIN2, BIN1, BIN2, PWMA, PWMB, STBY
from hardware.drive_config import load as load_drive_config

DEFAULT_MAX_SPEED = 0.5
DEADZONE = 0.05


class Motor:
    """One TB6612 channel (PWM + two direction pins)."""

    def __init__(self, pwm: int, in1: int, in2: int, *, invert: bool = False) -> None:
        with ExitStack() as cleanup:
            self.pwm = PWMOutputDevice(pwm, frequency=1000, initial_value=0)
            cleanup.callback(self.pwm.close)
            self.in1 = DigitalOutputDevice(in1, initial_value=False)
            cleanup.callback(self.in1.close)
            self.in2 = DigitalOutputDevice(in2, initial_value=False)
            cleanup.callback(self.in2.close)
            cleanup.pop_all()
        self.invert = invert

    def set_speed(self, speed: float) -> None:
        """Set signed speed in [-1, 1]. Positive = forward."""
        speed = max(-1.0, min(1.0, speed))
        if abs(speed) < DEADZONE:
            self.stop()
            return
        magnitude = abs(speed)
        if speed > 0:
            if self.invert:
                self.in1.off()
                self.in2.on()
            else:
                self.in1.on()
                self.in2.off()
        else:
            if self.invert:
                self.in1.on()
                self.in2.off()
            else:
                self.in1.off()
                self.in2.on()
        self.pwm.value = magnitude

    def stop(self) -> None:
        with ExitStack() as actions:
            actions.callback(self.in2.off)
            actions.callback(self.in1.off)
            self.pwm.value = 0

    def close(self) -> None:
        with ExitStack() as cleanup:
            cleanup.callback(self.in2.close)
            cleanup.callback(self.in1.close)
            cleanup.callback(self.pwm.close)
            self.stop()


class Drive:
    def __init__(self, *, max_speed: float = DEFAULT_MAX_SPEED) -> None:
        cfg = load_drive_config()
        self.invert_linear = cfg["invert_linear"]
        self.invert_angular = cfg["invert_angular"]
        self.max_speed = max_speed
        with ExitStack() as cleanup:
            # Keep both channels disabled until all outputs are ready and zeroed.
            self.stby = DigitalOutputDevice(STBY, initial_value=False)
            cleanup.callback(self.stby.close)
            self.left = Motor(PWMA, AIN1, AIN2, invert=cfg["invert_left"])
            cleanup.callback(self.left.close)
            self.right = Motor(PWMB, BIN1, BIN2, invert=cfg["invert_right"])
            cleanup.callback(self.right.close)
            self.stop()
            cleanup.callback(self.stby.off)
            self.stby.on()
            cleanup.pop_all()

    def get_config(self) -> dict[str, bool]:
        return {
            "invert_linear": self.invert_linear,
            "invert_angular": self.invert_angular,
            "invert_left": self.left.invert,
            "invert_right": self.right.invert,
        }

    def apply_config(self, cfg: dict[str, bool]) -> None:
        self.invert_linear = bool(cfg["invert_linear"])
        self.invert_angular = bool(cfg["invert_angular"])
        self.left.invert = bool(cfg["invert_left"])
        self.right.invert = bool(cfg["invert_right"])
        self.stop()

    def set_twist(self, linear: float, angular: float) -> None:
        """Arcade drive: linear forward/back, angular turn left/right (-1..1)."""
        if self.invert_linear:
            linear = -linear
        if self.invert_angular:
            angular = -angular
        linear = max(-1.0, min(1.0, linear)) * self.max_speed
        angular = max(-1.0, min(1.0, angular)) * self.max_speed
        left = max(-1.0, min(1.0, linear - angular))
        right = max(-1.0, min(1.0, linear + angular))
        peak = max(abs(left), abs(right), 1.0)
        self.left.set_speed(left / peak)
        self.right.set_speed(right / peak)

    def forward(self) -> None:
        self.set_twist(1.0, 0.0)

    def reverse(self) -> None:
        self.set_twist(-1.0, 0.0)

    def turn_left(self) -> None:
        self.set_twist(0.0, -1.0)

    def turn_right(self) -> None:
        self.set_twist(0.0, 1.0)

    def stop(self) -> None:
        with ExitStack() as actions:
            actions.callback(self.right.stop)
            self.left.stop()

    def close(self) -> None:
        with ExitStack() as cleanup:
            cleanup.callback(self.stby.close)
            cleanup.callback(self.right.close)
            cleanup.callback(self.left.close)
            self.stby.off()
