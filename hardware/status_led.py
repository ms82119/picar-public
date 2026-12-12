"""WS2812 status LED strip driver (rpi_ws281x).

Requires root on the Pi for DMA GPIO access:
  sudo .venv/bin/python3 tools/led_test.py
"""

from __future__ import annotations

import math
import subprocess
import threading
import time
from enum import Enum

from hardware.power_config import LOW_MODE_LED_PERIOD_S, LOW_MODE_LED_PULSE_S
from led_config import (
    COLOR_CONNECTED,
    COLOR_DRIVING,
    COLOR_ERROR,
    COLOR_LISTENING,
    COLOR_LOW_BATTERY,
    COLOR_OFF,
    COLOR_READY,
    LED_BRIGHTNESS,
    LED_CHANNEL,
    LED_COUNT,
    LED_DMA,
    LED_FREQ_HZ,
    LED_INVERT,
    LED_PIN,
)

try:
    from rpi_ws281x import Color, PixelStrip, ws
except ImportError as exc:
    raise ImportError(
        "rpi_ws281x not installed. On the Pi: pip install rpi-ws281x"
    ) from exc


class Status(Enum):
    OFF = "off"
    READY = "ready"
    CONNECTED = "connected"
    DRIVING = "driving"
    LISTENING = "listening"
    ERROR = "error"
    LOW_BATTERY = "low_battery"


_STATUS_COLORS: dict[Status, tuple[int, int, int]] = {
    Status.OFF: COLOR_OFF,
    Status.READY: COLOR_READY,
    Status.CONNECTED: COLOR_CONNECTED,
    Status.DRIVING: COLOR_DRIVING,
    Status.LISTENING: COLOR_LISTENING,
    Status.ERROR: COLOR_ERROR,
    Status.LOW_BATTERY: COLOR_LOW_BATTERY,
}


def _rgb_to_color(rgb: tuple[int, int, int]) -> int:
    r, g, b = rgb
    return Color(int(r), int(g), int(b))


def _park_led_data_pin() -> None:
    """Hold DIN low so motor EMI cannot clock new WS2812 bits."""
    try:
        subprocess.run(
            ["pinctrl", "set", str(LED_PIN), "op", "dl"],
            capture_output=True,
            check=False,
            timeout=1,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def _unpark_led_data_pin() -> None:
    """Restore GPIO10 as SPI0 MOSI so rpi_ws281x can clock the strip again."""
    try:
        subprocess.run(
            ["pinctrl", "set", str(LED_PIN), "a0"],
            capture_output=True,
            check=False,
            timeout=1,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


class StatusLED:
    """Drive a WS2812 strip for robot status feedback."""

    def __init__(self) -> None:
        self._strip = PixelStrip(
            LED_COUNT,
            LED_PIN,
            LED_FREQ_HZ,
            LED_DMA,
            LED_INVERT,
            LED_BRIGHTNESS,
            LED_CHANNEL,
            strip_type=ws.WS2811_STRIP_GRB,
        )
        self._strip.begin()
        self._lock = threading.Lock()
        self._status = Status.OFF
        self._anim_phase = 0.0
        self._brightness = LED_BRIGHTNESS
        self._low_power = False
        self._parked = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._apply_hw_brightness()
        self._render()

    @property
    def status(self) -> Status:
        return self._status

    def start(self) -> None:
        """Run the animation loop on its own thread (survives a busy asyncio loop)."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="status-led", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._thread = None
        self._stop.clear()

    def _loop(self) -> None:
        last = time.monotonic()
        while not self._stop.wait(0.05):
            now = time.monotonic()
            dt = now - last
            last = now
            with self._lock:
                self._anim_phase += dt
                self._render()

    def set_status(self, status: Status) -> None:
        with self._lock:
            if status != self._status:
                self._status = status
                if not self._low_power:
                    self._anim_phase = 0.0
            self._render()

    def set_low_power(self, enabled: bool) -> None:
        enabled = bool(enabled)
        with self._lock:
            if enabled == self._low_power:
                return
            self._low_power = enabled
            self._anim_phase = 0.0
            self._render()

    def get_brightness(self) -> int:
        return self._brightness

    def set_brightness(self, value: int) -> None:
        value = max(0, min(255, int(value)))
        with self._lock:
            if value == self._brightness:
                return
            self._brightness = value
            self._apply_hw_brightness()
            self._render()

    def tick(self, dt_s: float = 0.05) -> None:
        """Advance animation once (tests / led_test.py)."""
        with self._lock:
            self._anim_phase += dt_s
            self._render()

    def _apply_hw_brightness(self) -> None:
        # Brightness 0 can skip a valid WS2812 latch; keep a 1-scale and paint black.
        self._strip.setBrightness(1 if self._brightness <= 0 else self._brightness)

    def _heartbeat_on(self) -> bool:
        if self._status == Status.LOW_BATTERY:
            return int(self._anim_phase * 2) % 2 == 0
        return (self._anim_phase % LOW_MODE_LED_PERIOD_S) < LOW_MODE_LED_PULSE_S

    def _want_off(self) -> bool:
        if self._brightness <= 0 or self._status == Status.OFF:
            return True
        if self._low_power:
            return not self._heartbeat_on()
        return False

    def _latch_off(self) -> None:
        if self._parked:
            return
        self._fill(COLOR_OFF)
        self._show()
        _park_led_data_pin()
        self._parked = True

    def _render(self) -> None:
        if self._want_off():
            self._latch_off()
            return
        if self._parked:
            _unpark_led_data_pin()
            self._parked = False
        if self._low_power:
            self._fill(_STATUS_COLORS[self._status])
        elif self._status == Status.DRIVING:
            level = 0.35 + 0.25 * (1 + math.sin(self._anim_phase * 6))
            base = _STATUS_COLORS[Status.DRIVING]
            self._fill(tuple(int(c * level) for c in base))
        elif self._status == Status.LISTENING:
            level = 0.25 + 0.35 * (1 + math.sin(self._anim_phase * 3))
            base = _STATUS_COLORS[Status.LISTENING]
            self._fill(tuple(int(c * level) for c in base))
        elif self._status == Status.LOW_BATTERY:
            self._fill(_STATUS_COLORS[Status.LOW_BATTERY])
        else:
            self._fill(_STATUS_COLORS[self._status])
        self._show()

    def off(self) -> None:
        self.set_status(Status.OFF)

    def close(self) -> None:
        self.stop()
        with self._lock:
            self._status = Status.OFF
            self._brightness = 0
            self._apply_hw_brightness()
            self._parked = False
            self._render()

    def _fill(self, rgb: tuple[int, int, int]) -> None:
        color = _rgb_to_color(rgb)
        for i in range(LED_COUNT):
            self._strip.setPixelColor(i, color)

    def _show(self) -> None:
        self._strip.show()


def demo_cycle(strip: StatusLED, hold_s: float = 1.5) -> None:
    for status in Status:
        if status == Status.OFF:
            continue
        print(f"  {status.value}")
        strip.set_status(status)
        t0 = time.monotonic()
        while time.monotonic() - t0 < hold_s:
            strip.tick()
            time.sleep(0.05)
