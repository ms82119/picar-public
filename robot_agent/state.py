"""Shared robot state and command watchdog."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from hardware.drive import Drive
from hardware.servos import CameraServos
from hardware.status_led import Status, StatusLED

if TYPE_CHECKING:
    from hardware.audio_player import AudioPlayer

COMMAND_TIMEOUT_S = 0.35
WATCHDOG_INTERVAL_S = 0.05
TELEMETRY_INTERVAL_S = 1.0


@dataclass
class RobotState:
    drive: Drive
    servos: CameraServos | None
    status_led: StatusLED | None = None
    audio: AudioPlayer | None = None
    camera_fps: float = 0.0
    last_command_at: float = field(default_factory=time.monotonic)
    command_ttl_s: float = COMMAND_TIMEOUT_S
    ws_clients: int = 0
    is_driving: bool = False
    is_listening: bool = False
    low_voltage: bool = False
    configured_led_brightness: int = 64
    low_power: bool = False
    led_override: Status | None = None
    _last_led_status: str = field(default=Status.OFF.value, repr=False)
    _status_listener: Callable[[str], None] | None = field(default=None, repr=False)
    _watchdog_task: asyncio.Task | None = field(default=None, repr=False)

    def touch_command(self, ttl_ms: int | None = None) -> None:
        self.last_command_at = time.monotonic()
        if ttl_ms is not None:
            self.command_ttl_s = max(COMMAND_TIMEOUT_S, ttl_ms / 1000.0)

    def stop_motors(self) -> None:
        self.drive.stop()
        if self.is_driving:
            self.is_driving = False
            self.refresh_led()

    def apply_drive(self, linear: float, angular: float, ttl_ms: int = 300) -> None:
        self.touch_command(ttl_ms)
        driving = abs(linear) > 0.01 or abs(angular) > 0.01
        if driving != self.is_driving:
            self.is_driving = driving
            self.refresh_led()
        self.drive.set_twist(linear, angular)

    def set_low_voltage(self, active: bool) -> None:
        if active != self.low_voltage:
            self.low_voltage = active
            self.refresh_led()

    def ws_connected(self) -> None:
        self.ws_clients += 1
        self.refresh_led()

    def ws_disconnected(self) -> None:
        self.ws_clients = max(0, self.ws_clients - 1)
        if self.ws_clients == 0:
            self.is_driving = False
            self.is_listening = False
        self.refresh_led()

    def set_configured_led_brightness(self, value: int) -> None:
        self.configured_led_brightness = max(0, min(255, int(value)))

    def set_low_power(self, enabled: bool) -> None:
        self.low_power = bool(enabled)
        if self.status_led is not None:
            self.status_led.set_low_power(self.low_power)

    def set_listening(self, active: bool) -> None:
        if active != self.is_listening:
            self.is_listening = active
            self.refresh_led()

    def set_led_override(self, status: Status | None) -> None:
        self.led_override = status
        self.refresh_led()

    def set_status_listener(self, listener: Callable[[str], None] | None) -> None:
        self._status_listener = listener

    def resolve_led_status(self) -> Status:
        # User turned LEDs off via brightness slider / toggle — beats battery warning.
        if self.configured_led_brightness <= 0:
            return Status.OFF
        if self.led_override is not None:
            return self.led_override
        if self.low_voltage:
            return Status.LOW_BATTERY
        if self.is_driving:
            # Eco: never run the solid white drive pattern (motor EMI latches it on).
            if self.low_power:
                return Status.OFF
            return Status.DRIVING
        if self.is_listening:
            return Status.LISTENING
        if self.ws_clients > 0:
            return Status.CONNECTED
        return Status.READY

    def refresh_led(self) -> None:
        status = self.resolve_led_status()
        if self.status_led is not None:
            self.status_led.set_status(status)
        new = status.value
        if new != self._last_led_status:
            self._last_led_status = new
            if self._status_listener is not None:
                self._status_listener(new)

    def current_led_status(self) -> str:
        return self.resolve_led_status().value

    async def start_watchdog(self) -> None:
        if self._watchdog_task is not None:
            return

        async def loop() -> None:
            while True:
                if time.monotonic() - self.last_command_at > self.command_ttl_s:
                    self.stop_motors()
                await asyncio.sleep(WATCHDOG_INTERVAL_S)

        self._watchdog_task = asyncio.create_task(loop())

    async def start_led_loop(self) -> None:
        if self.status_led is not None:
            self.status_led.start()

    async def stop_led_loop(self) -> None:
        if self.status_led is not None:
            self.status_led.stop()

    async def stop_watchdog(self) -> None:
        if self._watchdog_task is not None:
            self._watchdog_task.cancel()
            try:
                await self._watchdog_task
            except asyncio.CancelledError:
                pass
            self._watchdog_task = None

    def shutdown(self) -> None:
        self.stop_motors()
        if self.servos is not None:
            self.servos.close()
        self.drive.close()
        if self.status_led is not None:
            self.status_led.close()
