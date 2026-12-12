"""BCM GPIO pin assignments (shared across motor and audio setup)."""

from __future__ import annotations

# TB6612 motor driver
# PWMA moved from GPIO 18 → 12 so GPIO 18 is free for I2S audio (MAX98357 BCLK).
PWMA = 12  # left motor PWM (physical pin 32) — was GPIO 18
AIN1 = 23
AIN2 = 24
PWMB = 13  # right motor PWM
BIN1 = 17
BIN2 = 27
STBY = 25

# MAX98357A I2S (do not use these for GPIO output when audio is enabled)
I2S_BCLK = 18   # physical pin 12
I2S_LRCLK = 19  # physical pin 35
I2S_DIN = 21    # physical pin 40

# WS2812 NeoPixel data (SPI-capable pin — avoids motor PWM on GPIO 13)
LED_PIN = 10    # physical pin 19
