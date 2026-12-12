"""Minimal PCA9685 driver for hobby servos (50 Hz) over I2C."""

from __future__ import annotations

from contextlib import ExitStack
import time

from smbus2 import SMBus

from servo_config import PCA9685_ADDRESS, PCA9685_BUS, SERVO_FREQ_HZ

_MODE1 = 0x00
_MODE2 = 0x01
_PRESCALE = 0xFE
_LED0_ON_L = 0x06

_MODE1_SLEEP = 0x10
_MODE1_RESTART = 0x80
_MODE2_OUTDRV = 0x04


class Pca9685:
    def __init__(
        self,
        address: int = PCA9685_ADDRESS,
        bus: int = PCA9685_BUS,
        freq_hz: int = SERVO_FREQ_HZ,
    ) -> None:
        self._address = address
        self._bus_num = bus
        self._freq_hz = freq_hz
        with ExitStack() as cleanup:
            self._bus = SMBus()
            cleanup.callback(self._bus.close)
            self._bus.open(bus)
            self._set_frequency(freq_hz)
            cleanup.pop_all()

    def _write_byte(self, reg: int, value: int) -> None:
        self._bus.write_byte_data(self._address, reg, value & 0xFF)

    def _read_byte(self, reg: int) -> int:
        return self._bus.read_byte_data(self._address, reg)

    def _wake(self) -> None:
        mode = self._read_byte(_MODE1)
        if mode & _MODE1_SLEEP:
            self._write_byte(_MODE1, (mode & ~_MODE1_SLEEP) | _MODE1_RESTART)
            time.sleep(0.005)

    def _set_frequency(self, freq_hz: int) -> None:
        prescale = int(round(25_000_000 / (4096 * freq_hz))) - 1
        prescale = max(3, min(255, prescale))
        old_mode = self._read_byte(_MODE1)
        self._write_byte(_MODE1, (old_mode & ~_MODE1_SLEEP) | _MODE1_SLEEP)
        self._write_byte(_PRESCALE, prescale)
        self._write_byte(_MODE1, (old_mode & ~_MODE1_SLEEP) | _MODE1_RESTART)
        time.sleep(0.005)
        self._write_byte(_MODE2, _MODE2_OUTDRV)

    def set_pulse_us(self, channel: int, pulse_us: int) -> None:
        if not 0 <= channel <= 15:
            raise ValueError(f"channel must be 0–15, got {channel}")
        pulse_us = max(0, min(4095 * 1_000_000 // self._freq_hz, pulse_us))
        period_us = 1_000_000 // self._freq_hz
        off = int(round(pulse_us * 4096 / period_us))
        off_l = off & 0xFF
        off_h = (off >> 8) & 0x0F
        base = _LED0_ON_L + 4 * channel
        # Per-register writes are more reliable than block write on some kernels.
        self._write_byte(base, 0)
        self._write_byte(base + 1, 0)
        self._write_byte(base + 2, off_l)
        self._write_byte(base + 3, off_h)

    def release(self, channel: int) -> None:
        """Stop PWM on a channel (servo may go limp)."""
        base = _LED0_ON_L + 4 * channel
        self._write_byte(base, 0)
        self._write_byte(base + 1, 0)
        self._write_byte(base + 2, 0)
        self._write_byte(base + 3, 0x10)  # full off

    def read_mode1(self) -> int:
        return self._read_byte(_MODE1)

    def read_channel_off(self, channel: int) -> int:
        base = _LED0_ON_L + 4 * channel
        off_l = self._read_byte(base + 2)
        off_h = self._read_byte(base + 3) & 0x0F
        return off_l | (off_h << 8)

    def close(self) -> None:
        self._bus.close()
