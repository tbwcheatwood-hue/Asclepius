"""Per-speaker test tones for the 5.1 layout.

The tone is a six channel WAV file: pink noise on the channel under test and
silence on the other five, so the mapping (which speaker is which) and the
level can be checked by ear or with a meter.  Playback goes through ``pw-cat``
into the virtual sink and is non-blocking, so the GUI stays responsive and a
second press replaces the first tone instead of stacking streams.

Nothing here raises to the caller: a missing ``pw-cat``, a broken file or a
killed process all end up as a ``False`` return and no sound.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import wave
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np

__all__ = ["SURROUND_TEST_CHANNELS", "TestToneGenerator"]

#: Channels a 5.1 test tone can drive, in HDMI LPCM order.
SURROUND_TEST_CHANNELS: tuple[str, ...] = ("FL", "FR", "FC", "LFE", "RL", "RR")

#: Default level of the noise, in dBFS (RMS).
DEFAULT_LEVEL_DB = -20.0
#: Default length of one tone, in seconds.
DEFAULT_SECONDS = 3.0
#: LFE noise is band limited to this range (a sub should not see 1 kHz).
LFE_LOW_HZ = 30.0
LFE_HIGH_HZ = 100.0


def _pink_noise(samples: int, rate: int, rng: np.random.Generator) -> np.ndarray:
    """Pink noise with a ``1/sqrt(f)`` magnitude spectrum (RMS normalised)."""
    white = rng.standard_normal(max(8, int(samples)))
    spectrum = np.fft.rfft(white)
    freqs = np.fft.rfftfreq(white.size, 1.0 / float(rate))
    shape = np.ones_like(freqs)
    positive = freqs > 0.0
    shape[positive] = 1.0 / np.sqrt(freqs[positive])
    shaped = np.fft.irfft(spectrum * shape, n=white.size)
    rms = float(np.sqrt(np.mean(shaped * shaped))) or 1.0
    return shaped / rms


def _band_limit(signal: np.ndarray, rate: int, low: float, high: float) -> np.ndarray:
    """Keep only the bins between *low* and *high* Hz (soft 1/6 octave edges)."""
    spectrum = np.fft.rfft(signal)
    freqs = np.fft.rfftfreq(signal.size, 1.0 / float(rate))
    mask = np.zeros_like(freqs)
    for index, freq in enumerate(freqs):
        if freq <= 0.0:
            continue
        if low <= freq <= high:
            mask[index] = 1.0
        elif freq < low:
            mask[index] = max(0.0, 1.0 - abs(np.log2(low / freq)) * 6.0)
        else:
            mask[index] = max(0.0, 1.0 - abs(np.log2(freq / high)) * 6.0)
    shaped = np.fft.irfft(spectrum * mask, n=signal.size)
    rms = float(np.sqrt(np.mean(shaped * shaped)))
    return shaped / (rms or 1.0)


def build_tone_samples(
    channel: str,
    *,
    rate: int = 48_000,
    seconds: float = DEFAULT_SECONDS,
    level_db: float = DEFAULT_LEVEL_DB,
    seed: int = 20240501,
) -> np.ndarray:
    """Six channel float samples in ``[-1, 1]`` for one test *channel*.

    LFE gets 30-100 Hz pink noise, every other speaker gets full range pink
    noise, and the level is the requested RMS in dBFS.
    """
    name = str(channel or "").strip().upper()
    if name not in SURROUND_TEST_CHANNELS:
        raise ValueError(f"unknown test channel: {channel}")
    frames = max(1, round(float(seconds) * int(rate)))
    rng = np.random.default_rng(seed + SURROUND_TEST_CHANNELS.index(name))
    noise = _pink_noise(frames, rate, rng)
    if name == "LFE":
        noise = _band_limit(noise, rate, LFE_LOW_HZ, LFE_HIGH_HZ)
    amplitude = float(10.0 ** (float(level_db) / 20.0))
    noise = noise * amplitude
    # a short fade keeps the start and the end free of a click
    fade = min(frames // 2, max(1, int(0.01 * rate)))
    if fade > 1:
        ramp = np.linspace(0.0, 1.0, fade)
        noise[:fade] *= ramp
        noise[-fade:] *= ramp[::-1]
    samples = np.zeros((frames, len(SURROUND_TEST_CHANNELS)), dtype=np.float64)
    samples[:, SURROUND_TEST_CHANNELS.index(name)] = noise
    return np.clip(samples, -1.0, 1.0)


def write_tone_wav(
    path: Path,
    samples: np.ndarray,
    rate: int = 48_000,
) -> Path:
    """Write *samples* as a 16-bit PCM WAV, one channel per column."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.clip(samples, -1.0, 1.0)
    pcm = np.round(pcm * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(int(samples.shape[1]) or 2)
        handle.setsampwidth(2)
        handle.setframerate(int(rate))
        handle.writeframes(pcm.tobytes())
    return path


class TestToneGenerator:
    """Play a pink-noise test tone on one 5.1 channel at a time."""

    def __init__(
        self,
        sink: str = "copper_eq.sink",
        rate: int = 48_000,
        seconds: float = DEFAULT_SECONDS,
        level_db: float = DEFAULT_LEVEL_DB,
        starter: Callable[[Sequence[str]], Any] | None = None,
        tmp_dir: str | Path | None = None,
    ) -> None:
        self.sink = str(sink or "")
        self.rate = int(rate) if int(rate) > 0 else 48_000
        self.seconds = float(seconds) if float(seconds) > 0 else DEFAULT_SECONDS
        self.level_db = float(level_db)
        self._starter = starter
        self._tmp_root = Path(tmp_dir) if tmp_dir is not None else None
        self._process: Any = None
        self._channel: str | None = None
        self._lock = threading.RLock()

    # -- files ------------------------------------------------------------- #
    def _work_dir(self) -> Path:
        if self._tmp_root is None:
            self._tmp_root = Path(tempfile.mkdtemp(prefix="copper-eq-tone-"))
        return self._tmp_root

    def wav_path(self, channel: str) -> Path:
        """Where the tone for *channel* is written (built on demand)."""
        name = str(channel or "").strip().upper()
        if name not in SURROUND_TEST_CHANNELS:
            raise ValueError(f"unknown test channel: {channel}")
        return self._work_dir() / f"tone-{name.lower()}-{self.rate}.wav"

    def build_wav(self, channel: str) -> Path:
        """Create the six channel WAV for *channel* and return its path."""
        path = self.wav_path(channel)
        if path.is_file() and path.stat().st_size > 44:
            return path
        samples = build_tone_samples(
            channel, rate=self.rate, seconds=self.seconds, level_db=self.level_db
        )
        return write_tone_wav(path, samples, rate=self.rate)

    # -- playback ---------------------------------------------------------- #
    def command(self, channel: str) -> list[str]:
        """The playback argv for one channel (``[]`` when no player exists)."""
        path = self.build_wav(channel)
        player = shutil.which("pw-cat") or shutil.which("pw-play")
        if not player:
            return []
        args = [player, "--playback", "--channels=6", f"--rate={self.rate}"]
        if self.sink:
            args.append(f"--target={self.sink}")
        args.append(str(path))
        return args

    def _spawn(self, args: Sequence[str]) -> Any:
        if self._starter is not None:
            return self._starter(list(args))
        return subprocess.Popen(
            list(args),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

    def play(self, channel: str) -> bool:
        """Start *channel*'s tone, replacing any tone that is still playing."""
        name = str(channel or "").strip().upper()
        if name not in SURROUND_TEST_CHANNELS:
            return False
        with self._lock:
            self.stop()
            self._channel = None
            try:
                args = self.command(name)
            except (OSError, ValueError):
                return False
            if not args:
                return False
            try:
                process = self._spawn(args)
            except (OSError, ValueError):
                return False
            if process is None:
                return False
            self._process = process
            self._channel = name
            return True

    def stop(self) -> None:
        """Stop the tone that is playing (safe when nothing plays)."""
        with self._lock:
            process, self._process = self._process, None
            self._channel = None
            if process is not None:
                try:
                    process.terminate()
                    process.wait(timeout=0.3)
                except Exception:
                    try:
                        process.kill()
                        process.wait(timeout=0.3)
                    except Exception:
                        pass
            if self._tmp_root is not None:
                self._cleanup(self._tmp_root)

    @staticmethod
    def _cleanup(root: Path) -> None:
        try:
            for path in Path(root).glob("tone-*.wav"):
                path.unlink(missing_ok=True)
            if not os.listdir(root):
                os.rmdir(root)
        except OSError:
            return

    @property
    def active_channel(self) -> str | None:
        """The channel whose tone plays right now, or ``None``."""
        process = self._process
        if process is None:
            return None
        poll = getattr(process, "poll", None)
        if callable(poll):
            try:
                if poll() is not None:
                    self._process = None
                    self._channel = None
                    return None
            except Exception:
                self._process = None
                self._channel = None
                return None
        return self._channel

    @property
    def playing(self) -> bool:
        return self.active_channel is not None
