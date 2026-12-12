"""Live audio streaming — USB camera mic capture and I2S speaker playback."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import struct
import subprocess
import tempfile
from typing import Any

from fastapi import WebSocket

logger = logging.getLogger(__name__)

SAMPLE_RATE = 48_000
CHANNELS = 1
SAMPLE_WIDTH = 2
CHUNK_BYTES = 1920  # 20 ms @ 48 kHz mono S16_LE
CAPTURE_DEVICE_DEFAULT = "plughw:Camera,0"
PLAYBACK_SKIP_NAMES = ("camera", "usb", "hdmi")
PLAYBACK_PREFER_NAMES = ("hifiberry", "dac", "i2s", "sndrpihifiberry", "max98357")


def streaming_available() -> bool:
    return shutil.which("arecord") is not None and shutil.which("aplay") is not None


def _parse_aplay_cards(output: str) -> list[tuple[str, str, str, str]]:
    cards: list[tuple[str, str, str, str]] = []
    for line in output.splitlines():
        match = re.match(r"card (\d+): (\S+) \[([^\]]+)\].*device (\d+):", line)
        if match:
            cards.append(match.groups())
    return cards


def find_capture_device() -> str:
    try:
        out = subprocess.check_output(["arecord", "-l"], text=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return CAPTURE_DEVICE_DEFAULT
    for _num, card_id, card_name, device in _parse_aplay_cards(out):
        blob = f"{card_id} {card_name}".lower()
        if "camera" in blob or "usb" in blob:
            return f"plughw:{card_id},{device}"
    return CAPTURE_DEVICE_DEFAULT


def find_playback_device() -> str | None:
    """Return ALSA device for the I2S speaker, avoiding USB camera HDMI defaults."""
    override = os.environ.get("PICAR_SPEAKER_DEVICE", "").strip()
    if override:
        return override
    try:
        out = subprocess.check_output(["aplay", "-l"], text=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None

    cards = _parse_aplay_cards(out)
    for _num, card_id, card_name, device in cards:
        blob = f"{card_id} {card_name}".lower()
        if any(name in blob for name in PLAYBACK_PREFER_NAMES):
            return f"plughw:{card_id},{device}"
    for _num, card_id, card_name, device in cards:
        blob = f"{card_id} {card_name}".lower()
        if any(skip in blob for skip in PLAYBACK_SKIP_NAMES):
            continue
        return f"plughw:{card_id},{device}"
    return None


def _peak_s16(data: bytes) -> int:
    count = len(data) // 2
    if count <= 0:
        return 0
    samples = struct.unpack(f"<{count}h", data[: count * 2])
    return max(abs(sample) for sample in samples)


def _looks_like_float32(data: bytes) -> bool:
    count = len(data) // 4
    if count < 8:
        return False
    if _peak_s16(data) > 500:
        return False
    floats = struct.unpack(f"<{count}f", data[: count * 4])
    in_range = sum(1 for value in floats if -1.0 <= value <= 1.0)
    if in_range / len(floats) < 0.95:
        return False
    near_zero = sum(1 for value in floats if abs(value) < 1e-6)
    return near_zero / len(floats) < 0.5


def _float32_to_s16le(data: bytes) -> bytes:
    count = len(data) // 4
    if count <= 0:
        return b""
    floats = struct.unpack(f"<{count}f", data[: count * 4])
    return b"".join(
        struct.pack("<h", int(max(-32767, min(32767, value * 32767))))
        for value in floats
    )


class AudioStreamSession:
    """Per-WebSocket live audio session."""

    def __init__(self, ws: WebSocket) -> None:
        self._ws = ws
        self._mic_task: asyncio.Task | None = None
        self._mic_proc: asyncio.subprocess.Process | None = None
        self._talk_proc: asyncio.subprocess.Process | None = None
        self._mic_active = False
        self._talk_active = False
        self._speaker_lock = asyncio.Lock()
        self._talk_chunks = 0
        self._talk_bytes = 0
        self._talk_pcm_peak = 0
        self._playback_device = find_playback_device()
        self._talk_mode: str | None = None
        self._wav_buffer: bytearray | None = None
        self._pending_pcm = bytearray()
        self._pcm_format = "s16le"
        self._sample_rate = SAMPLE_RATE
        self._channels = CHANNELS

    @property
    def mic_active(self) -> bool:
        return self._mic_active

    @property
    def talk_active(self) -> bool:
        return self._talk_active

    async def start_mic(self) -> dict[str, Any]:
        if not streaming_available():
            return {"type": "error", "error": "audio streaming unavailable"}
        if self._mic_active:
            return {"type": "ack", "command": "audio_mic", "action": "start"}
        device = find_capture_device()
        logger.info("audio_mic start (capture device %s)", device)
        self._mic_active = True
        self._mic_task = asyncio.create_task(self._mic_loop())
        return {
            "type": "ack",
            "command": "audio_mic",
            "action": "start",
            "sample_rate": SAMPLE_RATE,
            "channels": CHANNELS,
        }

    async def stop_mic(self) -> dict[str, Any]:
        logger.info("audio_mic stop")
        self._mic_active = False
        if self._mic_task is not None:
            self._mic_task.cancel()
            try:
                await self._mic_task
            except asyncio.CancelledError:
                pass
            self._mic_task = None
        await self._stop_proc(self._mic_proc)
        self._mic_proc = None
        return {"type": "ack", "command": "audio_mic", "action": "stop"}

    async def start_talk(
        self,
        *,
        sample_rate: int = SAMPLE_RATE,
        channels: int = CHANNELS,
    ) -> dict[str, Any]:
        if not streaming_available():
            return {"type": "error", "error": "audio streaming unavailable", "command": "audio_talk"}
        if self._talk_active:
            await self.stop_talk()
        device = self._playback_device
        logger.info(
            "audio_talk start (playback device %s, %s Hz, %s ch)",
            device or "default",
            sample_rate,
            channels,
        )
        self._talk_chunks = 0
        self._talk_bytes = 0
        self._talk_pcm_peak = 0
        self._talk_mode = None
        self._wav_buffer = None
        self._pending_pcm = bytearray()
        self._pcm_format = "s16le"
        self._sample_rate = sample_rate
        self._channels = channels
        self._talk_pcm_peak = 0
        self._talk_active = True
        return {
            "type": "ack",
            "command": "audio_talk",
            "action": "start",
            "sample_rate": self._sample_rate,
            "channels": self._channels,
        }

    async def stop_talk(self) -> dict[str, Any]:
        mode = self._talk_mode or "none"
        if self._talk_chunks:
            logger.info(
                "audio_talk stop (%s, %d chunks, %.1f KB, peak=%d)",
                mode,
                self._talk_chunks,
                self._talk_bytes / 1024,
                self._talk_pcm_peak,
            )
            if self._talk_mode == "pcm" and self._talk_pcm_peak < 200:
                logger.warning(
                    "audio_talk: very quiet PCM (peak=%d) — check browser mic input",
                    self._talk_pcm_peak,
                )
        else:
            logger.info("audio_talk stop (no audio received)")
        self._talk_active = False
        async with self._speaker_lock:
            if self._talk_mode == "wav" and self._wav_buffer:
                await self._play_wav_buffer(bytes(self._wav_buffer))
            await self._close_talk_proc()
        self._talk_mode = None
        self._wav_buffer = None
        self._pending_pcm = bytearray()
        self._talk_chunks = 0
        self._talk_bytes = 0
        self._talk_pcm_peak = 0
        return {"type": "ack", "command": "audio_talk", "action": "stop"}

    async def feed_talk(self, chunk: bytes) -> None:
        if not self._talk_active or not chunk:
            return

        self._talk_chunks += 1
        self._talk_bytes += len(chunk)
        if self._talk_chunks == 1:
            logger.info("audio_talk: first chunk (%d bytes)", len(chunk))

        if self._talk_mode == "wav":
            assert self._wav_buffer is not None
            self._wav_buffer.extend(chunk)
            return

        if self._talk_mode is None:
            if chunk[:4] == b"RIFF":
                self._talk_mode = "wav"
                self._wav_buffer = bytearray(chunk)
                logger.info("audio_talk: buffering WAV file for playback on stop")
                return
            self._pending_pcm.extend(chunk)
            if len(self._pending_pcm) < 64:
                return
            probe = bytes(self._pending_pcm)
            if _looks_like_float32(probe):
                self._pcm_format = "f32le"
                logger.info("audio_talk: float32 PCM stream, converting to s16")
            else:
                self._pcm_format = "s16le"
                peak = _peak_s16(probe)
                self._talk_pcm_peak = max(self._talk_pcm_peak, peak)
                logger.info("audio_talk: s16 PCM stream, peak=%d", peak)
            self._talk_mode = "pcm"
            await self._ensure_aplay_started()
            await self._write_pcm(bytes(self._pending_pcm))
            self._pending_pcm.clear()
            return

        if self._talk_mode == "pcm":
            await self._ensure_aplay_started()
            if self._pcm_format == "s16le":
                self._talk_pcm_peak = max(self._talk_pcm_peak, _peak_s16(chunk))
            await self._write_pcm(chunk)

    async def stop_all(self) -> None:
        await self.stop_mic()
        await self.stop_talk()

    async def _ensure_aplay_started(self) -> None:
        if self._talk_proc is not None and self._talk_proc.returncode is None:
            return
        async with self._speaker_lock:
            if self._talk_proc is not None and self._talk_proc.returncode is None:
                return
            device = self._playback_device
            cmd = ["aplay", "-q"]
            if device:
                cmd.extend(["-D", device])
            cmd.extend(
                [
                    "-f",
                    "S16_LE",
                    "-r",
                    str(self._sample_rate),
                    "-c",
                    str(self._channels),
                    "-t",
                    "raw",
                    "-",
                ]
            )
            self._talk_proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            await asyncio.sleep(0.05)
            proc = self._talk_proc
            if proc is None or proc.returncode is not None:
                err = b""
                if proc is not None and proc.stderr is not None:
                    err = await proc.stderr.read()
                logger.error(
                    "aplay exited immediately (code %s): %s",
                    None if proc is None else proc.returncode,
                    err.decode(errors="replace").strip(),
                )
                self._talk_proc = None
                raise RuntimeError("speaker playback failed to start")

    async def _write_pcm(self, chunk: bytes) -> None:
        if self._pcm_format == "f32le":
            chunk = _float32_to_s16le(chunk)
        if not chunk:
            return
        proc = self._talk_proc
        if proc is None or proc.stdin is None:
            return
        if proc.returncode is not None:
            logger.warning("Ignoring talk audio: aplay already exited (%s)", proc.returncode)
            await self.stop_talk()
            return
        try:
            proc.stdin.write(chunk)
            await proc.stdin.drain()
            if self._talk_chunks % 50 == 0:
                logger.info(
                    "audio_talk: %d chunks, %.1f KB",
                    self._talk_chunks,
                    self._talk_bytes / 1024,
                )
        except (BrokenPipeError, ConnectionResetError):
            logger.warning("Talk playback pipe closed after %d chunks", self._talk_chunks)
            await self.stop_talk()

    async def _play_wav_buffer(self, data: bytes) -> None:
        """Play a complete WAV buffer. Caller must hold _speaker_lock."""
        path = ""
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
                handle.write(data)
                path = handle.name
            cmd = ["aplay", "-q"]
            if self._playback_device:
                cmd.extend(["-D", self._playback_device])
            cmd.append(path)
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            _stdout, stderr = await proc.communicate()
            if proc.returncode != 0:
                logger.error(
                    "WAV playback failed (code %s): %s",
                    proc.returncode,
                    stderr.decode(errors="replace").strip(),
                )
            else:
                logger.info("audio_talk: played WAV buffer (%.1f KB)", len(data) / 1024)
        finally:
            if path:
                try:
                    os.unlink(path)
                except OSError:
                    pass

    async def _close_talk_proc(self) -> None:
        proc = self._talk_proc
        self._talk_proc = None
        if proc is not None and proc.stdin is not None:
            try:
                proc.stdin.close()
                await proc.stdin.wait_closed()
            except (BrokenPipeError, ConnectionResetError):
                pass
        if proc is not None and proc.stderr is not None:
            err = await proc.stderr.read()
            if err.strip():
                logger.warning("aplay stderr: %s", err.decode(errors="replace").strip())
        await self._stop_proc(proc)

    async def _mic_loop(self) -> None:
        device = find_capture_device()
        try:
            self._mic_proc = await asyncio.create_subprocess_exec(
                "arecord",
                "-D",
                device,
                "-f",
                "S16_LE",
                "-r",
                str(SAMPLE_RATE),
                "-c",
                str(CHANNELS),
                "-t",
                "raw",
                "-",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            assert self._mic_proc.stdout is not None
            while self._mic_active:
                chunk = await self._mic_proc.stdout.read(CHUNK_BYTES)
                if not chunk:
                    break
                await self._ws.send_bytes(chunk)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Mic stream error")
        finally:
            await self._stop_proc(self._mic_proc)
            self._mic_proc = None
            self._mic_active = False

    @staticmethod
    async def _stop_proc(proc: asyncio.subprocess.Process | None) -> None:
        if proc is None:
            return
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
