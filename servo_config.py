"""PCA9685 servo channels and pulse limits (shared by motor_test and servo_test)."""

from __future__ import annotations

# PCA9685 I2C address (default 0x40; 0x70 is the chip's all-call address, ignore it).
PCA9685_ADDRESS = 0x40
PCA9685_BUS = 1
SERVO_FREQ_HZ = 50

# Set these after running: python3 tools/servo_test.py --find
TILT_CHANNEL = 14
PAN_CHANNEL = 15

# Tilt mount: 0° = level, 90° = max up
TILT_MIN = 0
TILT_MAX = 90
TILT_START = 0
TILT_STEP = 2
TILT_PULSE_AT_0 = 900
TILT_PULSE_AT_90 = 2000
TILT_SCALE = 1.0

# Pan — defaults until you tune; 90° = center
PAN_MIN = 0
PAN_MAX = 180
PAN_START = 90
PAN_STEP = 5
# Wider pulse span for ~180° travel (was 1000–2000, same span as 90° tilt).
PAN_PULSE_AT_0 = 500
PAN_PULSE_AT_180 = 2500
PAN_SCALE = 1.0


def pulse_us_for_angle(
    deg: float,
    *,
    angle_min: float,
    angle_max: float,
    pulse_at_min: int,
    pulse_at_max: int,
    scale: float = 1.0,
) -> int:
    span = angle_max - angle_min
    if span <= 0:
        return pulse_at_min
    deg = max(angle_min, min(angle_max, deg))
    t = (deg - angle_min) / span
    raw = pulse_at_min + t * (pulse_at_max - pulse_at_min)
    center = (pulse_at_min + pulse_at_max) / 2.0
    pulse = center + (raw - center) * scale
    return int(round(max(500, min(2500, pulse))))


def tilt_pulse_us(deg: float) -> int:
    return pulse_us_for_angle(
        deg,
        angle_min=TILT_MIN,
        angle_max=TILT_MAX,
        pulse_at_min=TILT_PULSE_AT_0,
        pulse_at_max=TILT_PULSE_AT_90,
        scale=TILT_SCALE,
    )


def pan_pulse_us(deg: float) -> int:
    return pulse_us_for_angle(
        deg,
        angle_min=PAN_MIN,
        angle_max=PAN_MAX,
        pulse_at_min=PAN_PULSE_AT_0,
        pulse_at_max=PAN_PULSE_AT_180,
        scale=PAN_SCALE,
    )
