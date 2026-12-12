"""WS2812 / NeoPixel strip settings."""

from __future__ import annotations

from gpio_config import LED_PIN

# How many LEDs to drive in software (can be fewer than the physical strip length).
LED_COUNT = 5

# 0–255; keep modest on battery power and to reduce heat/current draw.
LED_BRIGHTNESS = 64

# rpi_ws281x channel for GPIO 10 (SPI).
LED_FREQ_HZ = 800_000
LED_DMA = 10
LED_INVERT = False
LED_CHANNEL = 0

# Status colours as (R, G, B) — applied to all active LEDs unless noted.
COLOR_OFF = (0, 0, 0)
COLOR_READY = (0, 80, 0)
COLOR_CONNECTED = (0, 0, 80)
COLOR_DRIVING = (60, 60, 60)
COLOR_LISTENING = (80, 0, 80)
COLOR_ERROR = (80, 0, 0)
COLOR_LOW_BATTERY = (80, 20, 0)
