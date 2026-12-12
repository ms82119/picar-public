"""PiCar robot-agent — network API for drive, camera, and telemetry."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from hardware.audio_player import AudioPlayer, list_samples
from hardware.audio_stream import (
    AudioStreamSession,
    CHANNELS,
    SAMPLE_RATE,
    find_playback_device,
    streaming_available,
)
from hardware.camera_device import resolve_camera_device
from hardware.camera_hub import CameraHub
from hardware.camera_controls import apply_preset, camera_snapshot, set_control
from hardware.drive import Drive
from hardware.drive_config import load as load_drive_config
from hardware.drive_config import update as update_drive_config
from hardware.pca9685 import Pca9685
from hardware.power_config import (
    MIN_TIMELAPSE_S,
    MAX_TIMELAPSE_S,
    effective_led_brightness,
    load as load_power_config,
    update as update_power_config,
)
from hardware.servos import CameraServos
from hardware.servo_mount_config import load as load_servo_mount_config
from hardware.servo_mount_config import update as update_servo_mount_config
from hardware.status_led import Status, StatusLED
from robot_agent.captures import delete_capture, list_captures, safe_capture_path
from robot_agent.state import RobotState, TELEMETRY_INTERVAL_S
from robot_agent.telemetry import read_telemetry
from robot_agent.vision_follow import VisionFollowController
from servo_config import PAN_MAX, PAN_MIN, TILT_MAX, TILT_MIN

logger = logging.getLogger(__name__)

_CONTROLS_TTL_S = 2.0
_controls_cache: tuple[float, dict[str, Any]] | None = None

ROOT = Path(__file__).resolve().parent.parent
CAPTURES = ROOT / "captures"

_state: RobotState | None = None
_camera: CameraHub | None = None
_vision: VisionFollowController | None = None
_power_config: dict[str, int | str] = load_power_config()
_ws_clients: set[WebSocket] = set()


def _apply_power_config(
    cfg: dict[str, int | str] | None = None,
    *,
    refresh_pattern: bool = True,
) -> dict[str, int | str]:
    global _power_config
    if cfg is not None:
        _power_config = cfg
    state = _state
    camera = _camera
    brightness = effective_led_brightness(_power_config)
    low = str(_power_config.get("power_mode", "normal")) == "low"
    if state is not None:
        state.set_configured_led_brightness(int(_power_config.get("led_brightness", 64)))
        state.set_low_power(low)
        if state.status_led is not None:
            state.status_led.set_brightness(brightness)
            if refresh_pattern:
                state.refresh_led()
    if camera is not None:
        camera.set_low_power(low)
    return _power_config


def _power_telemetry(state: RobotState) -> dict[str, Any]:
    camera = _camera
    cfg = _power_config
    effective = effective_led_brightness(cfg)
    led_on = (
        state.status_led is not None
        and int(cfg.get("led_brightness", 64)) > 0
        and effective > 0
        and state.current_led_status() != Status.OFF.value
    )
    tl = camera.timelapse_status() if camera is not None else {"active": False, "interval_s": 0}
    return {
        "mode": cfg.get("power_mode", "normal"),
        "led_brightness": cfg.get("led_brightness", 64),
        "led_brightness_effective": effective,
        "timelapse_interval_s": cfg.get("timelapse_interval_s", 30),
        "timelapse_active": tl.get("active", False),
        "timelapse_running_interval_s": tl.get("interval_s", 0),
        "timelapse_last_path": tl.get("last_path"),
        "camera_mode": camera.camera_mode() if camera is not None else "unknown",
        "camera_target_fps": camera.target_capture_fps() if camera is not None else None,
        "stream_clients": camera.stream_clients if camera is not None else 0,
        "components": {
            "camera": camera.camera_mode() if camera is not None else "unknown",
            "led": "on" if led_on else "off",
            "motors": "driving" if state.is_driving else "idle",
            "servos": "available" if state.servos is not None else "unavailable",
            "audio": "available" if state.audio is not None and state.audio.available else "unavailable",
        },
        "measurement": {
            "available": False,
            "note": "Pi reports under-voltage only. Per-rail watts need an INA219 on the buck rail.",
        },
    }


def _get_state() -> RobotState:
    if _state is None:
        raise RuntimeError("robot-agent not initialized")
    return _state


def _get_camera() -> CameraHub:
    if _camera is None:
        raise RuntimeError("camera not initialized")
    return _camera


def _empty_camera_controls(error: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": error is None,
        "controls": [],
        "autofocus": None,
        "auto_exposure": None,
    }
    if error:
        payload["error"] = error
    return payload


def _invalidate_controls_cache() -> None:
    global _controls_cache
    _controls_cache = None


def _camera_device() -> str:
    camera = _camera
    if camera is not None:
        return camera.device
    return resolve_camera_device()


def _capabilities(state: RobotState) -> dict[str, Any]:
    audio = state.audio
    servos = state.servos
    return {
        "servos": {
            "available": servos is not None,
            "tilt_min": TILT_MIN,
            "tilt_max": TILT_MAX,
            "pan_min": PAN_MIN,
            "pan_max": PAN_MAX,
            "tilt": servos.tilt_ui if servos else None,
            "pan": servos.pan_ui if servos else None,
            "mount": servos.get_mount_config() if servos else load_servo_mount_config(),
        },
        "led": {
            "available": state.status_led is not None,
            "statuses": [s.value for s in Status],
            "current": state.current_led_status(),
            "auto": state.led_override is None,
            "brightness": state.status_led.get_brightness() if state.status_led else None,
            "brightness_max": 255,
        },
        "power": {
            "modes": ["normal", "low"],
            "timelapse_min_s": MIN_TIMELAPSE_S,
            "timelapse_max_s": MAX_TIMELAPSE_S,
            "config": dict(_power_config),
        },
        "audio": {
            "available": audio is not None and audio.available,
            "samples": list_samples() if audio is not None else [],
            "stream": {
                "available": streaming_available(),
                "sample_rate": SAMPLE_RATE,
                "channels": CHANNELS,
                "formats": ["s16le", "f32le", "wav"],
            },
        },
        "camera": {
            "available": True,
            "presets": ["car_fixed", "autofocus", "manual_locked"],
        },
        "vision": {
            "available": True,
            "modes": ["aruco_follow"],
            "dictionary": "DICT_4X4_50",
        },
    }


def _get_vision() -> VisionFollowController:
    if _vision is None:
        raise RuntimeError("vision not initialized")
    return _vision


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _state, _camera, _vision
    logging.basicConfig(level=logging.INFO)
    drive = Drive()
    pca: Pca9685 | None = None
    servos: CameraServos | None = None
    status_led: StatusLED | None = None
    audio: AudioPlayer | None = None

    try:
        pca = Pca9685()
        servos = CameraServos(pca)
        logger.info("PCA9685 servos ready")
    except OSError as exc:
        logger.warning("Servos unavailable: %s", exc)

    try:
        status_led = StatusLED()
        logger.info("Status LEDs ready")
    except Exception as exc:
        logger.warning("Status LEDs unavailable (try sudo): %s", exc)

    audio = AudioPlayer(device=find_playback_device())
    if audio.available:
        logger.info("Audio playback device: %s", find_playback_device() or "default")
    if not audio.available:
        logger.warning("Audio unavailable — install alsa-utils and run setup_audio.sh")

    _camera = CameraHub(device=resolve_camera_device(), width=1280, height=720, captures_dir=CAPTURES)
    logger.info("Camera device: %s", _camera.device)
    _camera.start()
    for _ in range(50):
        if _camera.get_frame() is not None:
            break
        await asyncio.sleep(0.1)

    _state = RobotState(
        drive=drive,
        servos=servos,
        status_led=status_led,
        audio=audio,
    )
    _vision = VisionFollowController(_camera, _state)
    _state.set_status_listener(_on_led_status_change)
    _apply_power_config()
    _state.refresh_led()
    await _state.start_watchdog()
    await _state.start_led_loop()
    logger.info("robot-agent ready")
    try:
        yield
    finally:
        if _vision is not None:
            await _vision.stop()
        await _state.stop_led_loop()
        await _state.stop_watchdog()
        _state.shutdown()
        if pca is not None:
            pca.close()
        _camera.stop()
        _state = None
        _camera = None
        _vision = None


app = FastAPI(title="PiCar robot-agent", lifespan=lifespan)


@app.get("/")
async def root() -> dict[str, str]:
    return {
        "service": "picar-robot-agent",
        "status": "ok",
        "health": "/api/health",
        "status_url": "/api/status",
        "capabilities": "/api/capabilities",
        "power_config": "/api/power-config",
        "captures": "/api/captures",
        "stream": "/api/stream",
        "ws": "/ws",
    }


class DriveConfigUpdate(BaseModel):
    invert_linear: bool | None = None
    invert_angular: bool | None = None
    invert_left: bool | None = None
    invert_right: bool | None = None


class ServoMountUpdate(BaseModel):
    invert_tilt: bool | None = None
    invert_pan: bool | None = None


class CameraControlSet(BaseModel):
    id: str
    value: int


class CameraPreset(BaseModel):
    preset: str


class PowerConfigUpdate(BaseModel):
    led_brightness: int | None = None
    power_mode: str | None = None
    timelapse_interval_s: int | None = None


class TimelapseStart(BaseModel):
    interval_s: int | None = None


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/capabilities")
async def capabilities() -> dict[str, Any]:
    state = _get_state()
    return {"ok": True, **_capabilities(state)}


@app.get("/api/status")
async def status() -> dict[str, Any]:
    state = _get_state()
    cam = _get_camera().status()
    state.camera_fps = cam.fps
    tel = read_telemetry()
    payload: dict[str, Any] = {
        "camera": cam.__dict__,
        "telemetry": tel.to_dict(),
        "capabilities": _capabilities(state),
    }
    if state.servos is not None:
        payload["servos"] = {
            "tilt": state.servos.tilt_ui,
            "pan": state.servos.pan_ui,
        }
    return payload


@app.post("/api/stop")
async def stop() -> dict[str, bool]:
    state = _get_state()
    vision = _vision
    if vision is not None and vision.is_active:
        await vision.stop()
    state.stop_motors()
    return {"ok": True}


@app.get("/api/vision/status")
async def vision_status() -> dict[str, Any]:
    return {"ok": True, **_get_vision().get_status()}


@app.get("/api/vision/config")
async def vision_get_config() -> dict[str, Any]:
    vision = _get_vision()
    return {"ok": True, "config": vision.get_config()}


@app.put("/api/vision/config")
async def vision_put_config(body: dict[str, Any]) -> dict[str, Any]:
    vision = _get_vision()
    config = vision.set_config(body)
    return {"ok": True, "config": config}


@app.post("/api/vision/start")
async def vision_start() -> dict[str, Any]:
    vision = _get_vision()
    await vision.start()
    return {"ok": True, **vision.get_status()}


@app.post("/api/vision/stop")
async def vision_stop() -> dict[str, Any]:
    vision = _get_vision()
    await vision.stop()
    return {"ok": True, **vision.get_status()}


@app.get("/api/vision/debug.jpg")
async def vision_debug_jpeg() -> StreamingResponse:
    vision = _get_vision()
    jpeg = vision.get_debug_jpeg()
    if jpeg is None:
        raise HTTPException(status_code=404, detail="No debug frame yet")
    return StreamingResponse(iter([jpeg]), media_type="image/jpeg")


@app.get("/api/drive-config")
async def get_drive_config() -> dict[str, Any]:
    state = _get_state()
    return {"ok": True, "config": state.drive.get_config()}


@app.put("/api/drive-config")
async def put_drive_config(body: DriveConfigUpdate) -> dict[str, Any]:
    patch = body.model_dump(exclude_none=True)
    if not patch:
        cfg = load_drive_config()
    else:
        cfg = update_drive_config(patch)
    state = _get_state()
    state.drive.apply_config(cfg)
    logger.info("Drive config updated: %s", cfg)
    return {"ok": True, "config": cfg}


@app.get("/api/servo-config")
async def get_servo_config() -> dict[str, Any]:
    state = _get_state()
    if state.servos is not None:
        cfg = state.servos.get_mount_config()
    else:
        cfg = load_servo_mount_config()
    return {"ok": True, "config": cfg}


@app.put("/api/servo-config")
async def put_servo_config(body: ServoMountUpdate) -> dict[str, Any]:
    patch = body.model_dump(exclude_none=True)
    if not patch:
        cfg = load_servo_mount_config()
    else:
        cfg = update_servo_mount_config(patch)
    state = _get_state()
    if state.servos is not None:
        state.servos.apply_mount_config(cfg)
    logger.info("Servo mount config updated: %s", cfg)
    return {"ok": True, "config": cfg}


@app.get("/api/power-config")
async def get_power_config() -> dict[str, Any]:
    cfg = _apply_power_config(refresh_pattern=False)
    return {"ok": True, "config": cfg, "effective": _power_telemetry(_get_state())}


@app.put("/api/power-config")
async def put_power_config(body: PowerConfigUpdate) -> dict[str, Any]:
    patch = body.model_dump(exclude_none=True)
    old_brightness = int(_power_config.get("led_brightness", 64))
    if not patch:
        cfg = load_power_config()
    else:
        cfg = update_power_config(patch)
    new_brightness = int(cfg.get("led_brightness", 64))
    brightness_only = set(patch.keys()) == {"led_brightness"}
    skip_pattern_refresh = (
        brightness_only and old_brightness > 0 and new_brightness > 0
    )
    cfg = _apply_power_config(cfg, refresh_pattern=not skip_pattern_refresh)
    state = _get_state()
    logger.info("Power config updated: %s", cfg)
    return {"ok": True, "config": cfg, "effective": _power_telemetry(state)}


@app.post("/api/camera/photo")
async def take_camera_photo() -> dict[str, Any]:
    camera = _get_camera()
    try:
        path = camera.take_photo()
        return {"ok": True, "path": str(path), "name": path.name}
    except RuntimeError as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/camera/recover")
async def recover_camera() -> dict[str, Any]:
    camera = _get_camera()
    await asyncio.to_thread(camera.recover_camera, "api")
    _invalidate_controls_cache()
    status = camera.status()
    return {
        "ok": True,
        "device": camera.device,
        "running": status.running,
        "fps": status.fps,
    }

@app.get("/api/timelapse")
async def get_timelapse_status() -> dict[str, Any]:
    camera = _get_camera()
    return {"ok": True, **camera.timelapse_status()}


@app.post("/api/timelapse/start")
async def start_timelapse(body: TimelapseStart | None = None) -> dict[str, Any]:
    camera = _get_camera()
    cfg = load_power_config()
    interval = (body.interval_s if body and body.interval_s else None) or int(cfg.get("timelapse_interval_s", 30))
    interval = max(MIN_TIMELAPSE_S, min(MAX_TIMELAPSE_S, int(interval)))
    camera.start_timelapse(interval)
    logger.info("Timelapse started: every %ss", interval)
    state = _get_state()
    return {"ok": True, "interval_s": interval, "effective": _power_telemetry(state)}


@app.post("/api/timelapse/stop")
async def stop_timelapse() -> dict[str, Any]:
    camera = _get_camera()
    camera.stop_timelapse()
    logger.info("Timelapse stopped")
    state = _get_state()
    return {"ok": True, "effective": _power_telemetry(state)}


@app.get("/api/captures")
async def get_captures(
    kind: str | None = Query(default=None, description="Filter: image, photo, timelapse, audio, video"),
    since: float | None = Query(default=None, description="Only files with mtime >= this Unix timestamp"),
) -> dict[str, Any]:
    items = list_captures(CAPTURES, kind=kind, since=since)
    return {"ok": True, "items": items, "count": len(items)}


@app.get("/api/captures/{name}")
async def download_capture(name: str) -> FileResponse:
    path = safe_capture_path(CAPTURES, name)
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(path, filename=path.name)


@app.delete("/api/captures/{name}")
async def remove_capture(name: str) -> dict[str, bool]:
    if not delete_capture(CAPTURES, name):
        raise HTTPException(status_code=404, detail="Not found")
    logger.info("Capture deleted: %s", name)
    return {"ok": True}


@app.get("/api/camera/controls")
async def get_camera_controls() -> dict[str, Any]:
    global _controls_cache
    device = _camera_device()
    if not Path(device).exists():
        return _empty_camera_controls("camera unavailable")
    now = time.monotonic()
    if _controls_cache is not None and now - _controls_cache[0] < _CONTROLS_TTL_S:
        return _controls_cache[1]
    try:
        snap = camera_snapshot(device)
        payload = {"ok": True, **snap}
    except Exception as exc:
        payload = _empty_camera_controls(str(exc))
    _controls_cache = (now, payload)
    return payload


@app.post("/api/camera/controls")
async def set_camera_control(body: CameraControlSet) -> dict[str, Any]:
    try:
        result = set_control(body.id, body.value, device=_camera_device())
        _invalidate_controls_cache()
        return {"ok": True, **result}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/camera/controls/preset")
async def set_camera_preset(body: CameraPreset) -> dict[str, Any]:
    try:
        result = apply_preset(body.preset, device=_camera_device())
        _invalidate_controls_cache()
        return {
            "ok": result.get("ok", True),
            "controls": result.get("controls", []),
            "autofocus": result.get("autofocus"),
            "auto_exposure": result.get("auto_exposure"),
            "errors": result.get("errors", []),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.get("/api/stream")
async def stream() -> StreamingResponse:
    camera = _get_camera()
    camera.add_stream_client()

    async def generate():
        try:
            while True:
                jpeg = await asyncio.to_thread(camera.get_jpeg, 70)
                if jpeg is None:
                    await asyncio.sleep(0.05)
                    continue
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n"
                )
                await asyncio.sleep(camera.stream_interval_s())
        finally:
            camera.remove_stream_client()

    return StreamingResponse(
        generate(),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )


async def _handle_command(
    state: RobotState,
    msg: dict[str, Any],
    audio_session: AudioStreamSession | None = None,
) -> dict[str, Any] | None:
    cmd_type = msg.get("type")
    if cmd_type == "drive":
        linear = float(msg.get("linear", 0))
        angular = float(msg.get("angular", 0))
        ttl_ms = int(msg.get("ttl_ms", 300))
        vision = _vision
        if vision is not None and vision.is_active:
            if abs(linear) > 0.01 or abs(angular) > 0.01:
                await vision.stop()
        state.apply_drive(linear, angular, ttl_ms=ttl_ms)
        return {"type": "ack", "command": "drive"}
    if cmd_type == "stop":
        # Stop motors only — keep vision follow searching so it can re-acquire.
        # Use POST /api/vision/stop or a non-zero drive command to cancel follow.
        state.stop_motors()
        state.touch_command()
        return {"type": "ack", "command": "stop"}
    if cmd_type == "servo":
        if state.servos is None:
            return {"type": "error", "error": "servos unavailable"}
        if "tilt" in msg:
            state.servos.set_tilt(float(msg["tilt"]))
        if "pan" in msg:
            state.servos.set_pan(float(msg["pan"]))
        state.touch_command(int(msg.get("ttl_ms", 300)))
        return {
            "type": "ack",
            "command": "servo",
            "tilt": state.servos.tilt_ui,
            "pan": state.servos.pan_ui,
        }
    if cmd_type == "led":
        if state.status_led is None:
            return {"type": "error", "error": "led unavailable"}
        raw = str(msg.get("status", "auto"))
        if raw == "auto":
            state.set_led_override(None)
        else:
            try:
                state.set_led_override(Status(raw))
            except ValueError:
                return {"type": "error", "error": f"unknown led status: {raw}"}
        return {
            "type": "ack",
            "command": "led",
            "status": state.current_led_status(),
            "auto": state.led_override is None,
        }
    if cmd_type == "audio":
        if state.audio is None or not state.audio.available:
            return {"type": "error", "error": "audio unavailable"}
        if audio_session is not None and audio_session.talk_active:
            return {"type": "error", "error": "speaker in use for live talk"}
        sample = str(msg.get("sample", "beep"))
        asyncio.create_task(state.audio.play(sample))
        return {"type": "ack", "command": "audio", "sample": sample}
    if cmd_type == "audio_mic":
        if audio_session is None:
            return {"type": "error", "error": "audio session unavailable"}
        action = str(msg.get("action", "")).lower()
        if action == "start":
            state.set_listening(True)
            result = await audio_session.start_mic()
            if msg.get("rx_tone") and state.audio is not None and state.audio.available:
                if not audio_session.talk_active:
                    asyncio.create_task(state.audio.play("chime"))
            return result
        if action == "stop":
            state.set_listening(False)
            return await audio_session.stop_mic()
        return {"type": "error", "error": "audio_mic action must be start or stop"}
    if cmd_type == "audio_talk":
        if audio_session is None:
            return {"type": "error", "error": "audio session unavailable"}
        action = str(msg.get("action", "")).lower()
        if action == "start":
            state.set_listening(False)
            sample_rate = int(msg.get("sample_rate", SAMPLE_RATE))
            channels = int(msg.get("channels", CHANNELS))
            return await audio_session.start_talk(sample_rate=sample_rate, channels=channels)
        if action == "stop":
            return await audio_session.stop_talk()
        return {"type": "error", "error": "audio_talk action must be start or stop"}
    if cmd_type == "timelapse":
        camera = _camera
        if camera is None:
            return {"type": "error", "error": "camera unavailable"}
        action = str(msg.get("action", "")).lower()
        if action == "start":
            cfg = load_power_config()
            interval = int(msg.get("interval_s") or cfg.get("timelapse_interval_s", 30))
            interval = max(MIN_TIMELAPSE_S, min(MAX_TIMELAPSE_S, interval))
            camera.start_timelapse(interval)
            return {"type": "ack", "command": "timelapse", "action": "start", "interval_s": interval}
        if action == "stop":
            camera.stop_timelapse()
            return {"type": "ack", "command": "timelapse", "action": "stop"}
        return {"type": "error", "error": "timelapse action must be start or stop"}
    if cmd_type == "vision":
        vision = _vision
        if vision is None:
            return {"type": "error", "error": "vision unavailable"}
        action = str(msg.get("action", "")).lower()
        if action == "start":
            await vision.start()
            return {"type": "ack", "command": "vision", "action": "start"}
        if action == "stop":
            await vision.stop()
            return {"type": "ack", "command": "vision", "action": "stop"}
        return {"type": "error", "error": "vision action must be start or stop"}
    if cmd_type == "ping":
        return {"type": "pong", "ts": time.time()}
    return {"type": "error", "error": f"unknown command: {cmd_type}"}


def _status_message(state: RobotState) -> dict[str, Any]:
    return {
        "type": "status",
        "led_status": state.current_led_status(),
        "auto": state.led_override is None,
    }


async def _broadcast_status(state: RobotState) -> None:
    if not _ws_clients:
        return
    msg = _status_message(state)
    dead: list[WebSocket] = []
    for ws in list(_ws_clients):
        try:
            await ws.send_json(msg)
        except Exception:
            dead.append(ws)
    for ws in dead:
        _ws_clients.discard(ws)


def _on_led_status_change(_status: str) -> None:
    state = _state
    if state is None:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    loop.create_task(_broadcast_status(state))


def _telemetry_message(state: RobotState) -> dict[str, Any]:
    cam = _get_camera().status()
    state.camera_fps = cam.fps
    tel = read_telemetry()
    state.set_low_voltage(bool(tel.throttled))
    msg: dict[str, Any] = {
        "type": "telemetry",
        "camera_fps": cam.fps,
        "led_status": state.current_led_status(),
        "power": _power_telemetry(state),
        **tel.to_dict(),
    }
    if state.servos is not None:
        msg["tilt"] = state.servos.tilt_ui
        msg["pan"] = state.servos.pan_ui
    vision = _vision
    if vision is not None:
        msg["vision"] = vision.get_status()
    return msg


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    state = _get_state()
    _ws_clients.add(ws)
    state.ws_connected()
    await ws.send_json(_status_message(state))
    audio_session = AudioStreamSession(ws)
    logger.info("WebSocket client connected")
    last_telemetry = 0.0
    try:
        while True:
            try:
                message = await asyncio.wait_for(ws.receive(), timeout=TELEMETRY_INTERVAL_S)
            except asyncio.TimeoutError:
                message = None
            except RuntimeError as exc:
                if "disconnect message has been received" in str(exc):
                    break
                raise

            if message is not None and message.get("type") == "websocket.disconnect":
                break

            if message and message.get("type") == "websocket.receive":
                if message.get("bytes"):
                    await audio_session.feed_talk(message["bytes"])
                elif message.get("text"):
                    try:
                        msg = json.loads(message["text"])
                    except json.JSONDecodeError:
                        continue
                    if isinstance(msg, dict):
                        reply = await _handle_command(state, msg, audio_session)
                        if reply is not None:
                            await ws.send_json(reply)

            now = time.monotonic()
            if now - last_telemetry >= TELEMETRY_INTERVAL_S:
                try:
                    await ws.send_json(_telemetry_message(state))
                    last_telemetry = now
                except Exception:
                    break
    except WebSocketDisconnect:
        logger.info("WebSocket client disconnected")
    except Exception:
        logger.exception("WebSocket error")
    finally:
        await audio_session.stop_all()
        state.set_listening(False)
        vision = _vision
        if vision is not None and vision.is_active:
            await vision.stop()
        state.stop_motors()
        _ws_clients.discard(ws)
        state.ws_disconnected()


def main() -> None:
    import uvicorn

    uvicorn.run(
        "robot_agent.main:app",
        host="0.0.0.0",
        port=8765,
        log_level="info",
    )


if __name__ == "__main__":
    main()
