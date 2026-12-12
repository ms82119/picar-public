# PiCar

Raspberry Pi robot car: keyboard teleop, PCA9685 camera mount, USB webcam, I2S audio, and WS2812 status LEDs.

Built for a Pi 3B+ with TB6612 motor driver, PCA9685 servo driver (tilt/pan), MAX98357A amp, and a USB camera.

This repo runs **on the Pi** mounted on the car. It is a public source snapshot for the [PiCar workshop](https://www.martinandtheresa.com/stuff/picar/build-guide/), without the original development history. The companion PiCarHub repository is separate and is not included.

**Safety and scope:** Source availability is not hardware validation. Follow the workshop’s release holds; powered tests and autonomous motion are not cleared by this snapshot. The robot agent and legacy web interface are not intended for internet exposure. Use a trusted local network only; do not forward ports. The motor and servo diagnostics were tested with mocks on Linux, not on the live Pi.

## Quick Command Guide
PiCar agent installed (system service as root — status LEDs enabled).
  status:  sudo systemctl status picar-agent
  logs:    sudo tail -f /var/log/picar-agent/picar-agent.log
  restart: sudo systemctl restart picar-agent
  stop:    sudo systemctl stop picar-agent

## Project layout

```text
PiCar/
├── motor_test.py       # keyboard teleop (SSH fallback)
├── robot_agent/        # network API for PiCarHub
├── gpio_config.py      # motor, I2S, and LED pin map
├── servo_config.py     # PCA9685 channels and pulse limits
├── led_config.py       # LED count, brightness, colours
├── hardware/           # device drivers
│   ├── drive.py
│   ├── servos.py
│   ├── camera_hub.py
│   ├── audio_player.py
│   ├── audio_stream.py
│   ├── camera_controls.py
│   ├── pca9685.py
│   └── status_led.py
├── scripts/
│   ├── setup_venv.sh
│   ├── setup_audio.sh
│   ├── run_agent.sh
│   └── install_picar_agent_service.sh
├── tools/              # diagnostics
└── webapp/             # legacy camera console (optional)
```

## Development workflow

Use a separate development checkout and review changes before updating any Pi installation.

```text
Development checkout  →  reviewed source  →  separate Pi installation
```

**On the Pi:**

```bash
ssh pi@<pi-ip>
cd ~/projects/picar
git pull
source .venv/bin/activate
pip install -r requirements.txt   # if dependencies changed
```

**First-time setup on the Pi:**

```bash
git clone https://github.com/ms82119/picar-public.git ~/projects/picar
cd ~/projects/picar
bash scripts/setup_venv.sh
```

The base Pi setup does not require a Mac. In the original build, the separate PiCarHub service ran on a Mac.

## Setup

Pi OS blocks `pip install` on the system Python. Use a venv:

```bash
cd ~/projects/picar
bash scripts/setup_venv.sh
source .venv/bin/activate
```

Or manually: install `python3-venv python3-lgpio python3-gpiozero i2c-tools` from apt, then `python3 -m venv .venv --system-site-packages` and `pip install -r requirements.txt`.

## Hardware

### Motors (TB6612)

| Signal | GPIO |
|--------|------|
| PWMA | 12 (moved from 18 for I2S audio) |
| AIN1 | 23 |
| AIN2 | 24 |
| PWMB | 13 |
| BIN1 | 17 |
| BIN2 | 27 |
| STBY | 25 |

Left channel motors are inverted in software.

### Camera servos (PCA9685, I2C `0x40`)

| Signal | Pi physical pin |
|--------|-----------------|
| SDA | 3 (GPIO 2) |
| SCL | 5 (GPIO 3) |
| VCC | 17 (3.3 V) |
| GND | 6 |
| OE | GND |
| V+ | 5 V buck rail |

| Servo | Channel |
|-------|---------|
| Tilt | 14 |
| Pan | 15 |

Verify: `i2cdetect -y 1` (expect `40`).

### Audio (MAX98357A)

| Amp pin | Pi (BCM) | Physical pin |
|---------|----------|--------------|
| VIN | 5 V buck | — |
| GND | GND | 6 |
| BCLK | GPIO 18 | 12 |
| LRC | GPIO 19 | 35 |
| DIN | GPIO 21 | 40 |
| SD | 3.3 V or 5 V | 1 or 17 |

```bash
bash scripts/setup_audio.sh
sudo reboot
python3 tools/audio_test.py
```

### Status LEDs (WS2812)

| Strip | Connect to |
|-------|------------|
| +5V | 5 V buck rail |
| GND | Common ground |
| Din | GPIO 10 (physical pin 19 / MOSI on breakout) |

GPIO 10 avoids conflicts with motor PWM (13) and I2S (18/19).

| Status | Pattern |
|--------|---------|
| `ready` | Solid green |
| `connected` | Solid blue |
| `driving` | White pulse |
| `listening` | Purple breathe |
| `low_battery` | Orange flash |
| `error` | Solid red |

```bash
pip install rpi-ws281x   # included in requirements.txt on Linux
sudo .venv/bin/python3 tools/led_test.py --cycle
```

Tune `LED_COUNT` and `LED_BRIGHTNESS` in `led_config.py`.

## Usage

### Remote control (PiCarHub)

Start the PiCar agent on the Pi, then run PiCarHub on your Mac. See [PiCarHub README](../PiCarHub).

**Foreground (SSH session):**

```bash
bash scripts/run_agent.sh          # sudo for status LEDs
```

**Background (recommended — survives Mac sleep / SSH disconnect):**

```bash
bash scripts/install_picar_agent_service.sh          # user service
bash scripts/install_picar_agent_service.sh --root # + status LEDs (needs root)
```

After pulling code changes:

```bash
git pull
systemctl --user restart picar-agent
# or: sudo systemctl restart picar-agent   (if installed with --root)
```

View logs (Pi OS user journal is often unavailable):

```bash
tail -f ~/.local/state/picar-agent/picar-agent.log
```

Listens on `http://0.0.0.0:8765` — WebSocket at `/ws`, camera at `/api/stream`, capabilities at `/api/capabilities`.

**REST highlights:**

| Endpoint | Purpose |
|----------|---------|
| `GET /api/stream` | MJPEG live view |
| `GET /api/capabilities` | Servos, LED, audio, camera presets |
| `GET/PUT /api/drive-config` | Motor invert settings |
| `GET/PUT /api/servo-config` | Tilt/pan mount invert |
| `GET/PUT /api/power-config` | Power mode, LED brightness |
| `GET/POST /api/camera/controls` | v4l2 controls |
| `POST /api/camera/photo` | Still capture |
| `POST /api/timelapse/start` · `stop` | Timelapse to `captures/` |
| `GET /api/captures` | List capture files |

**WebSocket commands** (from PiCarHub):

| Command | Purpose |
|---------|---------|
| `drive` | `linear`, `angular`, `ttl_ms` |
| `stop` | Stop motors |
| `servo` | `tilt`, `pan` (UI degrees) |
| `led` | `status` name or `"auto"` |
| `audio` | Play sample: `beep`, `honk`, `chime` |
| `audio_mic` | Stream camera mic to hub (`start` / `stop`; optional `rx_tone` for chime on receive) |
| `audio_talk` | Play browser mic on I2S speaker (`start` with `sample_rate`; binary PCM chunks) |
| `timelapse` | `start` / `stop` with `interval_s` |

Status LEDs update automatically: `ready` → `connected` → `driving` / `listening` / `low_battery`. `listening` is set while the camera mic stream is active (walky-talky receive).

**Captures API** (for PiCarHub sync):

| Endpoint | Purpose |
|----------|---------|
| `GET /api/captures` | List files (`?kind=timelapse&since=<unix>` for incremental sync) |
| `GET /api/captures/{name}` | Download a file |
| `DELETE /api/captures/{name}` | Remove after hub has copied it |

The agent does not auto-delete captures. PiCarHub downloads what you import, then deletes from the Pi to free SD card space.

Captures are written to `captures/` on the Pi (`*_photo.jpg`, `*_timelapse.jpg`, etc.).

**WebSocket status events** (same values as the LED patterns):

| Message | When |
|---------|------|
| `{"type":"status","led_status":"connected","auto":true}` | Pushed immediately when status changes |
| `{"type":"telemetry",...,"led_status":"connected",...}` | Also included every ~1s in telemetry |

`led_status` values: `off`, `ready`, `connected`, `driving`, `listening`, `error`, `low_battery`. `auto: false` means a manual override is active.

### Keyboard teleop (SSH fallback)

```bash
python3 motor_test.py
```

| Key | Action |
|-----|--------|
| W / Space | Forward |
| S | Reverse |
| Q / E | Turn left / right |
| R / F | Tilt up / down |
| A / D | Pan left / right |

### Motor direction (after rewiring)

If forward/back or left/right are swapped after reconnecting motor cables, save a mapping on the Pi (persists across reboots in `drive_config.json`):

```bash
python3 tools/drive_config.py                    # show current settings
python3 tools/drive_config.py --invert-linear on   # flip forward ↔ reverse
python3 tools/drive_config.py --invert-left off    # per-motor tweaks if needed
```

Restart robot-agent after changing settings via SSH. From PiCarHub, changes apply immediately via **Settings → Drive**.

### USB camera web app (legacy)

```bash
cd webapp && ./run.sh
```

Open `http://<pi-ip>:5000`. Superseded by `robot-agent` + PiCarHub for daily use.

## Roadmap

**Platform (done):** unified `robot-agent`, PiCarHub mobile UI, servos, LEDs, I2S audio, live listen/talk, timelapse, capture sync, motor watchdog, power modes, **ArUco marker follow v0**.

**Next:**

| Goal | Approach |
|------|----------|
| Vision tuning / tape mode | Hub replay UI, HSV blob follow |
| LLM voice conversation | Mac STT/LLM/TTS over existing audio stream |
| Real battery % | INA219 (or similar) on I2C bus with servos |
| Overnight timelapse | Low-power scheduling, Wi-Fi batch upload |
| Room navigation | Later — encoders/IMU + Mac-side mapping |

## Tools

Bench diagnostic modes: `python3 motor_test.py --motors-only` skips servo initialization; `--servos-only` skips GPIO motor initialization. With no flag, both subsystems are selected. The flags are mutually exclusive. Motor output stops before a servo input is processed in combined mode. These interfaces are documented for source review; keep motor power disconnected until the workshop’s validation gates are met.

Run from the repo root with the venv active:

| Command | Purpose |
|---------|---------|
| `python3 tools/servo_test.py --find` | Find PCA9685 channel numbers |
| `python3 tools/servo_test.py` | Interactive tilt/pan test |
| `python3 tools/pca9685_diag.py` | I2C + wiring checklist |
| `python3 tools/audio_test.py` | Play test beep |
| `python3 tools/drive_config.py --invert-linear on` | Flip forward/reverse mapping |
| `sudo python3 tools/led_test.py --cycle` | Cycle LED status patterns |
| `python3 tools/capture_usb.py --list` | List USB cameras |

## License

The original project README identifies the source as MIT. This snapshot retains that notice.
