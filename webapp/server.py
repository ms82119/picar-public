#!/usr/bin/env python3
"""PiCar camera web app — preview and capture from a USB webcam."""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

import imageio_ffmpeg
from flask import Flask, Response, jsonify, render_template, request, send_from_directory

from hardware.camera_device import resolve_camera_device
from hardware.camera_controls import apply_preset, get_controls, set_control
from hardware.camera_hub import CameraHub
from mic_controls import get_mic_controls, set_mic_control

ROOT = Path(__file__).resolve().parent.parent
CAPTURES = ROOT / "captures"
CAPTURES.mkdir(parents=True, exist_ok=True)

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
AUDIO_DEVICE_DEFAULT = "plughw:Camera,0"
CAMERA_DEVICE = resolve_camera_device()

app = Flask(__name__)
hub = CameraHub(device=CAMERA_DEVICE, width=1280, height=720, captures_dir=CAPTURES)

_audio_proc: subprocess.Popen[bytes] | None = None
_audio_path: Path | None = None
_audio_lock = threading.Lock()

_movie_audio_proc: subprocess.Popen[bytes] | None = None
_movie_audio_path: Path | None = None
_movie_lock = threading.Lock()


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def find_audio_device() -> str:
    """Prefer the USB camera ALSA capture device by name."""
    try:
        out = subprocess.check_output(["arecord", "-l"], text=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return AUDIO_DEVICE_DEFAULT
    # card 1: Camera [8MP USB Camera], device 0: USB Audio [USB Audio]
    for line in out.splitlines():
        m = re.match(r"card (\d+): (\S+) \[([^\]]+)\].*device (\d+):", line)
        if not m:
            continue
        card, card_id, card_name, device = m.groups()
        blob = f"{card_id} {card_name}".lower()
        if "camera" in blob or "usb" in blob:
            return f"plughw:{card_id},{device}"
    return AUDIO_DEVICE_DEFAULT


def _start_arecord(path: Path) -> subprocess.Popen[bytes]:
    device = find_audio_device()
    cmd = [
        "arecord",
        "-D",
        device,
        "-f",
        "S16_LE",
        "-r",
        "48000",
        "-c",
        "1",
        str(path),
    ]
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def _stop_proc(proc: subprocess.Popen[bytes] | None) -> None:
    if proc is None:
        return
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)


def mux_av(video_path: Path, audio_path: Path, out_path: Path) -> Path:
    cmd = [
        FFMPEG,
        "-y",
        "-i",
        str(video_path),
        "-i",
        str(audio_path),
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-crf",
        "28",
        "-c:a",
        "aac",
        "-shortest",
        "-movflags",
        "+faststart",
        str(out_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0 or not out_path.exists():
        raise RuntimeError((result.stderr or result.stdout or "ffmpeg mux failed")[-800:])
    return out_path


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/status")
def api_status():
    s = hub.status()
    with _audio_lock:
        audio_rec = _audio_proc is not None and _audio_proc.poll() is None
    with _movie_lock:
        movie_rec = hub.status().recording_video
    return jsonify(
        {
            "camera": s.__dict__,
            "recording_audio": audio_rec,
            "recording_movie": movie_rec,
            "audio_device": find_audio_device(),
        }
    )


@app.route("/api/stream")
def api_stream():
    def generate():
        while True:
            jpeg = hub.get_jpeg(quality=70)
            if jpeg is None:
                time.sleep(0.05)
                continue
            yield (
                b"--frame\r\n"
                b"Content-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n"
            )
            time.sleep(hub.stream_interval_s())

    return Response(
        generate(),
        mimetype="multipart/x-mixed-replace; boundary=frame",
    )


@app.route("/api/photo", methods=["POST"])
def api_photo():
    try:
        path = hub.take_photo()
        return jsonify({"ok": True, "file": path.name, "url": f"/media/{path.name}"})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/controls")
def api_controls_get():
    try:
        controls = get_mic_controls() + get_controls(CAMERA_DEVICE)
        return jsonify({"ok": True, "controls": controls})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/controls", methods=["POST"])
def api_controls_set():
    body = request.get_json(silent=True) or {}
    name = body.get("id") or body.get("name")
    if name is None or "value" not in body:
        return jsonify({"ok": False, "error": "Expected JSON {id, value}"}), 400
    try:
        name_s = str(name)
        if name_s.startswith("mic_"):
            set_mic_control(name_s, int(body["value"]))
        else:
            set_control(name_s, int(body["value"]), device=CAMERA_DEVICE)
        controls = get_mic_controls() + get_controls(CAMERA_DEVICE)
        return jsonify({"ok": True, "controls": controls})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/controls/preset", methods=["POST"])
def api_controls_preset():
    body = request.get_json(silent=True) or {}
    preset = body.get("preset")
    if not preset:
        return jsonify({"ok": False, "error": "Expected JSON {preset}"}), 400
    try:
        result = apply_preset(str(preset), device=CAMERA_DEVICE)
        controls = get_mic_controls() + result.get("controls", [])
        return jsonify(
            {
                "ok": result.get("ok", True),
                "controls": controls,
                "errors": result.get("errors", []),
            }
        ), (200 if result.get("ok") else 207)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/audio/start", methods=["POST"])
def api_audio_start():
    global _audio_proc, _audio_path
    with _audio_lock:
        if _audio_proc is not None and _audio_proc.poll() is None:
            return jsonify({"ok": False, "error": "Audio already recording"}), 400
        path = CAPTURES / f"{_stamp()}_audio.wav"
        try:
            _audio_proc = _start_arecord(path)
            _audio_path = path
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500
        time.sleep(0.2)
        if _audio_proc.poll() is not None:
            err = (_audio_proc.stderr.read() if _audio_proc.stderr else b"").decode()
            _audio_proc = None
            _audio_path = None
            return jsonify({"ok": False, "error": err or "arecord failed to start"}), 500
        return jsonify({"ok": True, "file": path.name})


@app.route("/api/audio/stop", methods=["POST"])
def api_audio_stop():
    global _audio_proc, _audio_path
    with _audio_lock:
        path = _audio_path
        _stop_proc(_audio_proc)
        _audio_proc = None
        _audio_path = None
    if path is None or not path.exists():
        return jsonify({"ok": False, "error": "No audio recording"}), 400
    return jsonify({"ok": True, "file": path.name, "url": f"/media/{path.name}"})


@app.route("/api/movie/start", methods=["POST"])
def api_movie_start():
    global _movie_audio_proc, _movie_audio_path
    with _movie_lock:
        if hub.status().recording_video:
            return jsonify({"ok": False, "error": "Movie already recording"}), 400
        try:
            video_path = hub.start_video()
            audio_path = CAPTURES / f"{video_path.stem}_track.wav"
            _movie_audio_proc = _start_arecord(audio_path)
            _movie_audio_path = audio_path
            time.sleep(0.2)
            if _movie_audio_proc.poll() is not None:
                hub.stop_video()
                err = (_movie_audio_proc.stderr.read() if _movie_audio_proc.stderr else b"").decode()
                _movie_audio_proc = None
                _movie_audio_path = None
                return jsonify({"ok": False, "error": err or "audio start failed"}), 500
            return jsonify({"ok": True, "video": video_path.name, "audio": audio_path.name})
        except Exception as e:
            hub.stop_video()
            _stop_proc(_movie_audio_proc)
            _movie_audio_proc = None
            _movie_audio_path = None
            return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/movie/stop", methods=["POST"])
def api_movie_stop():
    global _movie_audio_proc, _movie_audio_path
    with _movie_lock:
        video_path = hub.stop_video()
        audio_path = _movie_audio_path
        _stop_proc(_movie_audio_proc)
        _movie_audio_proc = None
        _movie_audio_path = None

    if video_path is None or not video_path.exists():
        return jsonify({"ok": False, "error": "No video recording"}), 400
    if audio_path is None or not audio_path.exists():
        return jsonify(
            {
                "ok": True,
                "file": video_path.name,
                "url": f"/media/{video_path.name}",
                "warning": "Video saved without audio track",
            }
        )

    out_path = CAPTURES / f"{video_path.stem}.mp4"
    try:
        mux_av(video_path, audio_path, out_path)
        # Keep raw wav sidecar optional; remove intermediate avi to save space
        video_path.unlink(missing_ok=True)
        audio_path.unlink(missing_ok=True)
        return jsonify({"ok": True, "file": out_path.name, "url": f"/media/{out_path.name}"})
    except Exception as e:
        return jsonify(
            {
                "ok": False,
                "error": str(e),
                "video": video_path.name,
                "audio": audio_path.name,
            }
        ), 500


@app.route("/api/library")
def api_library():
    items = []
    for path in sorted(CAPTURES.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if not path.is_file():
            continue
        if path.name.startswith("."):
            continue
        ext = path.suffix.lower()
        if ext not in {".jpg", ".jpeg", ".png", ".wav", ".mp4", ".avi", ".webm"}:
            continue
        if ext in {".jpg", ".jpeg", ".png"}:
            kind = "image"
        elif ext == ".wav":
            kind = "audio"
        else:
            kind = "video"
        items.append(
            {
                "name": path.name,
                "kind": kind,
                "size": path.stat().st_size,
                "mtime": path.stat().st_mtime,
                "url": f"/media/{path.name}",
            }
        )
    return jsonify({"items": items})


@app.route("/api/library/<path:name>", methods=["DELETE"])
def api_library_delete(name: str):
    # Prevent path traversal
    safe = Path(name).name
    path = CAPTURES / safe
    if not path.exists() or not path.is_file():
        return jsonify({"ok": False, "error": "Not found"}), 404
    path.unlink()
    return jsonify({"ok": True})


@app.route("/media/<path:name>")
def media(name: str):
    safe = Path(name).name
    return send_from_directory(CAPTURES, safe, conditional=True)


def main() -> None:
    hub.start()
    # Wait briefly for first frame
    for _ in range(50):
        if hub.get_frame() is not None:
            break
        time.sleep(0.1)
    print("Camera hub ready")
    print(f"Open on your Mac: http://{detect_ip()}:8080")
    try:
        app.run(host="0.0.0.0", port=8080, threaded=True, debug=False)
    finally:
        with _audio_lock:
            _stop_proc(_audio_proc)
        with _movie_lock:
            _stop_proc(_movie_audio_proc)
            hub.stop_video()
        hub.stop()


def detect_ip() -> str:
    try:
        out = subprocess.check_output(["hostname", "-I"], text=True).strip()
        return out.split()[0] if out else "raspberrypi.local"
    except Exception:
        return "raspberrypi.local"


if __name__ == "__main__":
    main()
