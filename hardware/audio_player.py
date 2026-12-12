"""Play WAV samples through the Pi I2S speaker (aplay)."""

from __future__ import annotations

import asyncio
import logging
import math
import shutil
import struct
import wave
from pathlib import Path

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
SOUNDS_DIR = ROOT / "sounds"

# Bump when tone synthesis changes so built-ins are regenerated on the Pi.
TONE_CACHE_VERSION = 2

# Built-in samples generated on first use if missing from sounds/.
BUILTIN_SAMPLES: dict[str, tuple[float, float]] = {
    "beep": (440.0, 0.25),
    "honk": (220.0, 0.35),
    "chime": (880.0, 0.15),
}

SAMPLE_RATE = 48_000
LEAD_SILENCE_S = 0.02
TRAIL_SILENCE_S = 0.03
FADE_S = 0.03
DEFAULT_AMPLITUDE = 0.25


def list_samples() -> list[str]:
    names = set(BUILTIN_SAMPLES)
    if SOUNDS_DIR.is_dir():
        names.update(p.stem for p in SOUNDS_DIR.glob("*.wav"))
    return sorted(names)


def _cosine_fade(i: int, total: int, fade_samples: int) -> float:
    """Smooth 0→1 envelope at start/end of a buffer."""
    if total <= 0 or fade_samples <= 0:
        return 1.0
    fade_samples = min(fade_samples, total // 2)
    if fade_samples <= 0:
        return 1.0
    if i < fade_samples:
        return 0.5 * (1.0 - math.cos(math.pi * i / fade_samples))
    tail = total - 1 - i
    if tail < fade_samples:
        return 0.5 * (1.0 - math.cos(math.pi * tail / fade_samples))
    return 1.0


def _pcm_silence(count: int) -> bytes:
    return b"\x00\x00" * count


def _write_tone_wav(path: Path, *, freq_hz: float, duration_s: float, amplitude: float = DEFAULT_AMPLITUDE) -> None:
    """Write a tone with lead/trail silence and cosine fades to avoid I2S pops."""
    lead_n = int(SAMPLE_RATE * LEAD_SILENCE_S)
    trail_n = int(SAMPLE_RATE * TRAIL_SILENCE_S)
    tone_n = max(1, int(SAMPLE_RATE * duration_s))
    fade_n = int(SAMPLE_RATE * FADE_S)
    path.parent.mkdir(parents=True, exist_ok=True)

    frames = bytearray()
    frames.extend(_pcm_silence(lead_n))
    for i in range(tone_n):
        t = i / SAMPLE_RATE
        env = _cosine_fade(i, tone_n, fade_n)
        sample = amplitude * env * math.sin(2 * math.pi * freq_hz * t)
        frames.extend(struct.pack("<h", int(max(-32767, min(32767, sample * 32767)))))
    frames.extend(_pcm_silence(trail_n))

    with wave.open(str(path), "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(frames)


def _builtin_paths(name: str) -> tuple[Path, Path]:
    wav = SOUNDS_DIR / f"{name}.wav"
    meta = SOUNDS_DIR / f"{name}.wav.version"
    return wav, meta


def resolve_sample(name: str) -> Path | None:
    safe = "".join(c for c in name if c.isalnum() or c in ("_", "-"))
    if not safe:
        return None
    path = SOUNDS_DIR / f"{safe}.wav"
    if safe in BUILTIN_SAMPLES:
        wav_path, meta_path = _builtin_paths(safe)
        needs_write = True
        if wav_path.is_file() and meta_path.is_file():
            try:
                needs_write = int(meta_path.read_text(encoding="utf-8").strip()) != TONE_CACHE_VERSION
            except ValueError:
                needs_write = True
        if needs_write:
            freq, duration = BUILTIN_SAMPLES[safe]
            _write_tone_wav(wav_path, freq_hz=freq, duration_s=duration)
            meta_path.write_text(f"{TONE_CACHE_VERSION}\n", encoding="utf-8")
        return wav_path
    if path.is_file():
        return path
    return None


class AudioPlayer:
    def __init__(self, device: str | None = None) -> None:
        self.device = device
        self._lock = asyncio.Lock()

    @property
    def available(self) -> bool:
        return shutil.which("aplay") is not None

    async def play(self, sample: str) -> bool:
        if not self.available:
            logger.warning("aplay not installed")
            return False
        path = resolve_sample(sample)
        if path is None:
            logger.warning("Unknown audio sample: %s", sample)
            return False
        async with self._lock:
            cmd = ["aplay", "-q"]
            if self.device:
                cmd.extend(["-D", self.device])
            cmd.append(str(path))
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await proc.wait()
                return proc.returncode == 0
            except OSError:
                logger.exception("Failed to play %s", path)
                return False
