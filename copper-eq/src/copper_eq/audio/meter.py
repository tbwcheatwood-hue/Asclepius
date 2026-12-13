"""Non-blocking FFT spectrum + level metering for the Copper EQ sink.

A dedicated :class:`QThread` drives ``pw-record`` (falling back to ``parec``)
against the monitor of the virtual sink.  Audio never touches the GUI thread:
the worker reads raw ``float32`` interleaved stereo from the child process'
stdout with non-blocking ``select()``, keeps a rolling buffer, windowed-FFTs it
with NumPy and emits at most 60 frames per second.

A single monitor tap is used, so a "pre-EQ" curve is not physically available
without a second capture stream: the sink monitor is *post* processing.  The
``mode`` setting therefore only decides what the UI should draw -- with
``"both"`` the same measured spectrum is handed back for both curves and the
UI renders one of them (see :meth:`AudioMeterWorker.configure`).

Capture command, verified on Ubuntu 26.04 / PipeWire 1.6.2::

    pw-record --target <sink name> --rate 48000 --channels 2 --format f32 --raw -

writes interleaved little-endian float32 (4800 frames -> 38400 bytes).  The
fallback is ``parec --device=<sink>.monitor --format=float32le ... --raw``.
"""

from __future__ import annotations

import contextlib
import math
import os
import select
import subprocess
import threading
import time
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from PySide6.QtCore import QThread, Signal

from ..dsp.devices import parse_pw_dump
from ..model import SURROUND_CHANNELS

#: Everything below this is treated as silence.
FLOOR_DB = -100.0
#: Peak level (dBFS) at which the clipping LEDs light up.
CLIP_DB = -0.3
#: Emit at most this many frames per second.
MAX_FPS = 60.0
#: Seconds without any audio before a reader is considered stalled.
STALL_TIMEOUT = 1.5
#: Restart backoff bounds in seconds.
BACKOFF_MIN = 0.5
BACKOFF_MAX = 5.0
#: Byte alignment of one stereo float32 frame.
FRAME_BYTES = 8
#: Bytes per float32 sample.
SAMPLE_BYTES = 4
#: Channel counts the meter can capture: stereo and 5.1.
SUPPORTED_CHANNEL_COUNTS: tuple[int, ...] = (2, 6)
#: EBU R128 integration windows in seconds.
MOMENTARY_SECONDS = 0.4
SHORT_TERM_SECONDS = 3.0
#: EBU R128 LUFS offset for a K-weighted stereo mean square.
LUFS_OFFSET = -0.691
#: Oversampling factor used for the inter-sample (true) peak estimate.
TRUE_PEAK_OVERSAMPLE = 4
#: Floor reported when a block carries no measurable loudness.
LOUDNESS_FLOOR = -100.0


@dataclass(slots=True)
class SpectrumFrame:
    """One metering update, ready for the UI.

    ``peak_freq`` / ``peak_freq_db`` describe the strongest bin of the measured
    spectrum (parabolic interpolation, 0.0 when the frame is silent), so the
    UI can label the loudest partial without another pass over the data.
    """

    freqs: np.ndarray
    pre_db: np.ndarray
    post_db: np.ndarray
    rms_db: tuple[float, float]
    peak_db: tuple[float, float]
    clipping: bool
    timestamp: float
    peak_freq: float = 0.0
    peak_freq_db: float = FLOOR_DB
    floor_db: float = FLOOR_DB
    ceiling_db: float = 0.0
    #: EBU R128 momentary (400 ms) and short-term (3 s) loudness in LUFS.
    lufs_momentary_db: float = LOUDNESS_FLOOR
    lufs_short_db: float = LOUDNESS_FLOOR
    #: Inter-sample (4x oversampled) true peak in dBTP and its latching flag.
    true_peak_db: float = FLOOR_DB
    true_peak_clipped: bool = False
    #: Per-speaker levels when 5.1 is running (empty in stereo).
    channel_names: tuple[str, ...] = ()
    channel_rms_db: tuple[float, ...] = ()
    channel_peak_db: tuple[float, ...] = ()
    channel_clipped: tuple[bool, ...] = ()
    #: EBU R128 loudness summed over every captured channel.
    lufs_multi_db: float = LOUDNESS_FLOOR


def _db(value: float | np.ndarray) -> np.ndarray | float:
    return 20.0 * np.log10(np.maximum(value, 1e-10))


@lru_cache(maxsize=16)
def _window(fft_size: int) -> np.ndarray:
    """Cached Hann window (read-only, shared between frames)."""
    window = np.hanning(fft_size).astype(np.float32)
    window.setflags(write=False)
    return window


@lru_cache(maxsize=16)
def _freqs(rate: int, fft_size: int) -> np.ndarray:
    """Cached rfft bin centres (read-only, shared between frames)."""
    freqs = np.fft.rfftfreq(int(fft_size), 1.0 / float(rate)).astype(np.float32)
    freqs.setflags(write=False)
    return freqs


def spectrum_peak(
    freqs: np.ndarray,
    magnitudes_db: np.ndarray,
    floor_db: float = FLOOR_DB,
) -> tuple[float, float]:
    """Locate the strongest spectral peak.

    Returns ``(frequency_hz, level_db)`` with the frequency refined by
    parabolic interpolation over the three bins around the maximum, which is
    accurate to a small fraction of a bin for windowed tones.  Silence (or a
    malformed frame) reports ``(0.0, floor_db)``.
    """
    frequencies = np.asarray(freqs, dtype=np.float64)
    values = np.asarray(magnitudes_db, dtype=np.float32)
    if frequencies.size < 3 or values.size != frequencies.size:
        return 0.0, float(floor_db)
    # skip the DC bin: a DC offset is not a tone worth labelling
    index = int(np.nanargmax(values[1:])) + 1
    level = float(values[index])
    if not math.isfinite(level) or level <= float(floor_db) + 0.01:
        return 0.0, float(floor_db)
    delta = 0.0
    if 0 < index < values.size - 1:
        left = float(values[index - 1])
        right = float(values[index + 1])
        denominator = left - 2.0 * level + right
        if denominator != 0.0:
            delta = max(-0.5, min(0.5, 0.5 * (left - right) / denominator))
    step = float(frequencies[1] - frequencies[0])
    return float(frequencies[index]) + delta * step, level


def spectrum_from_block(
    block: np.ndarray,
    rate: int = 48_000,
    fft_size: int = 4096,
    smoothing_state: np.ndarray | None = None,
    smoothing: float = 0.6,
    floor_db: float = FLOOR_DB,
    ceiling_db: float = 0.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Windowed FFT of *block* plus exponential smoothing.

    ``block`` is either mono (``frames``) or (``frames, channels``); channels
    are averaged for the spectrum.  Returns
    ``(freqs, magnitudes_db, new_smoothing_state)`` where the magnitudes are
    dBFS clamped to ``[floor_db, ceiling_db]`` -- a full scale sine reads 0 dB.

    The window and the bin-centre array are cached, so a 60 FPS meter run does
    not rebuild them for every frame.
    """
    block = np.asarray(block, dtype=np.float32)
    if block.ndim == 2:
        if block.shape[0] == 0:
            block = np.zeros((fft_size,), dtype=np.float32)
        else:
            block = block.mean(axis=1)
    if block.ndim != 1:
        raise ValueError("block must be 1-D mono or 2-D (frames, channels)")

    fft_size = max(64, int(fft_size))
    rate = max(8_000, int(rate))
    floor_db = float(floor_db)
    ceiling_db = max(float(ceiling_db), floor_db + 1.0)
    freqs = _freqs(rate, fft_size)
    if block.size == 0:
        silence = np.full(freqs.shape, floor_db, dtype=np.float32)
        return freqs, silence, silence.copy()

    window = _window(fft_size)
    segment = np.zeros(fft_size, dtype=np.float32)
    tail = block[-fft_size:]
    if not np.all(np.isfinite(tail)):
        tail = np.nan_to_num(tail, nan=0.0, posinf=0.0, neginf=0.0)
    segment[-tail.size :] = tail

    spectrum = np.fft.rfft(segment * window)
    # Normalise so that a full-scale sine reads 0 dBFS at its bin.
    norm = 2.0 / (fft_size * float(window.mean()))
    magnitude = np.abs(spectrum) * norm
    magnitudes = np.clip(_db(magnitude), floor_db, ceiling_db).astype(np.float32)

    if smoothing_state is not None and np.shape(smoothing_state) == magnitudes.shape:
        previous = np.asarray(smoothing_state, dtype=np.float32)
        coefficient = float(min(max(smoothing, 0.0), 0.98))
        rising = magnitudes > previous
        alpha = np.where(rising, coefficient * 0.5, coefficient).astype(np.float32)
        magnitudes = (alpha * previous + (1.0 - alpha) * magnitudes).astype(np.float32)

    return freqs, magnitudes, magnitudes.copy()


def level_db(block: np.ndarray) -> tuple[tuple[float, float], tuple[float, float], bool]:
    """Vectorised RMS/peak per channel (dBFS) plus a clipping flag.

    Never raises: empty blocks, ``NaN``/``Inf`` samples and >2 channel blocks
    are reduced to silence or to the first two channels.  A mono block is
    reported on both channels.
    """
    samples = np.asarray(block, dtype=np.float32)
    if samples.ndim == 1:
        samples = samples.reshape(-1, 1)
    if samples.ndim != 2 or samples.size == 0:
        return (FLOOR_DB, FLOOR_DB), (FLOOR_DB, FLOOR_DB), False
    samples = np.nan_to_num(samples, nan=0.0, posinf=0.0, neginf=0.0)
    samples = (
        np.repeat(samples, 2, axis=1) if samples.shape[1] == 1 else samples[:, :2]
    )

    rms = np.sqrt(np.mean(np.square(samples, dtype=np.float64), axis=0))
    peaks = np.max(np.abs(samples), axis=0)
    rms_db = np.clip(_db(rms), FLOOR_DB, 0.0)
    peak_db = np.clip(_db(peaks), FLOOR_DB, 0.0)
    clipping = bool(float(peak_db.max()) >= CLIP_DB)
    return (
        (float(rms_db[0]), float(rms_db[1])),
        (float(peak_db[0]), float(peak_db[1])),
        clipping,
    )


#: Backwards compatible alias used by older call sites.
_level_db = level_db


def channel_levels(
    block: np.ndarray,
    channels: tuple[str, ...] = SURROUND_CHANNELS,
) -> tuple[dict[str, float], dict[str, float], dict[str, bool]]:
    """Per-speaker RMS, peak (dBFS) and clip flag of one interleaved block.

    ``block`` holds channels in speaker order (``FL FR FC LFE RL RR``).  Extra
    speakers report silence; a short block never raises.
    """
    samples = np.asarray(block, dtype=np.float32)
    if samples.ndim == 1:
        samples = samples.reshape(-1, 1)
    names = tuple(channels)
    rms_out = {name: FLOOR_DB for name in names}
    peak_out = {name: FLOOR_DB for name in names}
    clip_out = {name: False for name in names}
    if samples.ndim != 2 or samples.size == 0 or not names:
        return rms_out, peak_out, clip_out
    samples = np.nan_to_num(samples, nan=0.0, posinf=0.0, neginf=0.0)
    for index, name in enumerate(names):
        if index >= samples.shape[1]:
            continue
        column = samples[:, index]
        rms = float(np.sqrt(np.mean(np.square(column, dtype=np.float64))))
        peak = float(np.max(np.abs(column)))
        rms_out[name] = float(np.clip(_db(max(rms, 1e-10)), FLOOR_DB, 0.0))
        peak_out[name] = float(np.clip(_db(max(peak, 1e-10)), FLOOR_DB, 0.0))
        clip_out[name] = peak_out[name] >= CLIP_DB
    return rms_out, peak_out, clip_out


# --------------------------------------------------------------------------- #
# EBU R128 loudness (K-weighting) and true-peak detection
# --------------------------------------------------------------------------- #

#: BS.1770 K-weighting coefficients at 48 kHz (shelf + high pass).
_K_SHELF_48K = (
    (1.53512485958697, -2.69169618940638, 1.19839281085285),
    (1.0, -1.69065929318241, 0.73248077421585),
)
_K_HIGHPASS_48K = (
    (1.0, -2.0, 1.0),
    (1.0, -1.99004745483398, 0.99007225036621),
)


def _normalise(b: tuple[float, float, float], a: tuple[float, float, float]):
    a0 = a[0] or 1.0
    return (
        (b[0] / a0, b[1] / a0, b[2] / a0),
        (1.0, a[1] / a0, a[2] / a0),
    )


def _shelf_1500(rate: int, gain_db: float = 4.0, q: float = 0.7071):
    """RBJ high shelf used for non-48 kHz K-weighting."""
    freq = min(1500.0, 0.45 * float(rate))
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * freq / float(rate)
    cos_w0 = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * q)
    two = 2.0 * math.sqrt(a) * alpha
    b = (
        a * ((a + 1) + (a - 1) * cos_w0 + two),
        -2.0 * a * ((a - 1) + (a + 1) * cos_w0),
        a * ((a + 1) + (a - 1) * cos_w0 - two),
    )
    den = (
        (a + 1) - (a - 1) * cos_w0 + two,
        2.0 * ((a - 1) - (a + 1) * cos_w0),
        (a + 1) - (a - 1) * cos_w0 - two,
    )
    return _normalise(b, den)


def _highpass_38(rate: int, q: float = 0.5003):
    """RBJ high pass at ~38 Hz used for non-48 kHz K-weighting."""
    freq = min(38.0, 0.4 * float(rate))
    w0 = 2.0 * math.pi * freq / float(rate)
    cos_w0 = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * q)
    b = ((1.0 + cos_w0) / 2.0, -(1.0 + cos_w0), (1.0 + cos_w0) / 2.0)
    a = (1.0 + alpha, -2.0 * cos_w0, 1.0 - alpha)
    return _normalise(b, a)


@lru_cache(maxsize=16)
def k_weighting_coefficients(rate: int) -> tuple[tuple[float, ...], ...]:
    """BS.1770 K-weighting as ``(shelf_b, shelf_a, highpass_b, highpass_a)``."""
    rate = max(8_000, int(rate))
    if rate == 48_000:
        return (_K_SHELF_48K[0], _K_SHELF_48K[1], _K_HIGHPASS_48K[0], _K_HIGHPASS_48K[1])
    shelf_b, shelf_a = _shelf_1500(rate)
    hp_b, hp_a = _highpass_38(rate)
    return (shelf_b, shelf_a, hp_b, hp_a)


def _iir(signal: np.ndarray, b: tuple[float, ...], a: tuple[float, ...]) -> np.ndarray:
    """Direct form I biquad (short signals only: used to build kernels)."""
    x = np.asarray(signal, dtype=np.float64)
    out = np.zeros_like(x)
    x1 = x2 = y1 = y2 = 0.0
    for index, sample in enumerate(x):
        value = b[0] * sample + b[1] * x1 + b[2] * x2 - a[1] * y1 - a[2] * y2
        x2, x1 = x1, sample
        y2, y1 = y1, value
        out[index] = value
    return out


@lru_cache(maxsize=16)
def k_weighting_impulse(rate: int, length: int = 1024) -> np.ndarray:
    """FIR approximation of the K-weighting chain (fast FFT convolution)."""
    shelf_b, shelf_a, hp_b, hp_a = k_weighting_coefficients(rate)
    impulse = np.zeros(int(length), dtype=np.float64)
    impulse[0] = 1.0
    kernel = _iir(_iir(impulse, shelf_b, shelf_a), hp_b, hp_a)
    kernel.setflags(write=False)
    return kernel


def k_weight(block: np.ndarray, rate: int = 48_000) -> np.ndarray:
    """Apply the R128 K-weighting to a mono *block* (FFT convolution)."""
    samples = np.asarray(block, dtype=np.float64).ravel()
    if samples.size == 0:
        return samples
    if samples.size < 16:
        shelf_b, shelf_a, hp_b, hp_a = k_weighting_coefficients(rate)
        return _iir(_iir(samples, shelf_b, shelf_a), hp_b, hp_a)
    kernel = k_weighting_impulse(max(8_000, int(rate)))
    size = samples.size + kernel.size - 1
    spectrum = np.fft.rfft(samples, size) * np.fft.rfft(kernel, size)
    return np.fft.irfft(spectrum, size)[: samples.size]


def _strip(block: np.ndarray) -> np.ndarray:
    """Coerce a block to ``(frames, channels)`` float, dropping junk samples."""
    samples = np.asarray(block, dtype=np.float32)
    if samples.ndim == 1:
        samples = samples.reshape(-1, 1)
    if samples.ndim != 2 or samples.size == 0:
        return np.zeros((0, 0), dtype=np.float32)
    return np.nan_to_num(samples, nan=0.0, posinf=0.0, neginf=0.0)


def lufs_from_blocks(blocks, rate: int = 48_000) -> float:
    """EBU R128 loudness of the concatenated *blocks* in LUFS.

    Ungated: the K-weighted mean square is summed over channels and the
    standard ``-0.691`` offset is applied, so digital silence reports
    :data:`LOUDNESS_FLOOR`.  Callers own the momentary (400 ms) and short-term
    (3 s) windows; this helper measures whatever it is given.
    """
    if isinstance(blocks, np.ndarray):
        blocks = [blocks]
    chunks = [chunk for chunk in (_strip(block) for block in blocks) if chunk.size]
    if not chunks:
        return LOUDNESS_FLOOR
    total_power = 0.0
    total_frames = 0
    for chunk in chunks:
        for channel in range(chunk.shape[1]):
            weighted = k_weight(chunk[:, channel], rate)
            total_power += float(np.sum(np.square(weighted)))
        total_frames += int(chunk.shape[0])
    if total_frames == 0 or total_power <= 0.0:
        return LOUDNESS_FLOOR
    mean_square = total_power / float(total_frames)
    value = LUFS_OFFSET + 10.0 * math.log10(max(mean_square, 1e-20))
    return float(max(value, LOUDNESS_FLOOR))


@lru_cache(maxsize=8)
def _interpolation_kernel(oversample: int, taps: int = 8) -> np.ndarray:
    """Windowed-sinc interpolation kernel for the true-peak estimate."""
    half = max(1, taps // 2)
    positions = np.arange(-half * oversample, half * oversample + 1, dtype=np.float64)
    kernel = np.sinc(positions / float(oversample)) * np.kaiser(positions.size, 8.0)
    kernel /= kernel.sum()
    kernel.setflags(write=False)
    return kernel


def true_peak(samples: np.ndarray, oversample: int = TRUE_PEAK_OVERSAMPLE) -> float:
    """Inter-sample peak magnitude of *samples*, 4x oversampled."""
    data = np.asarray(samples, dtype=np.float64).ravel()
    if data.size == 0:
        return 0.0
    data = np.nan_to_num(data, nan=0.0, posinf=0.0, neginf=0.0)
    sample_peak = float(np.max(np.abs(data)))
    factor = max(1, int(oversample))
    if factor == 1 or data.size < 3:
        return sample_peak
    upsampled = np.zeros(data.size * factor, dtype=np.float64)
    upsampled[::factor] = data * factor
    kernel = _interpolation_kernel(factor)
    interpolated = np.convolve(upsampled, kernel, mode="same")
    refined = float(np.max(np.abs(interpolated)))
    # interpolation is an estimate: never report less than the sample peak
    return max(sample_peak, refined)


class LoudnessMeter:
    """EBU R128 momentary/short-term loudness plus a latching true peak."""

    def __init__(
        self,
        rate: int = 48_000,
        *,
        momentary_seconds: float = MOMENTARY_SECONDS,
        short_seconds: float = SHORT_TERM_SECONDS,
        clip_db: float = CLIP_DB,
    ) -> None:
        self._rate = max(8_000, int(rate))
        self._momentary_len = max(256, int(self._rate * momentary_seconds))
        self._short_len = max(self._momentary_len, int(self._rate * short_seconds))
        self._buffer = np.zeros((0, 0), dtype=np.float32)
        self._clip_db = float(clip_db)
        self._true_peak = 0.0
        self._clipped = False
        #: Per-channel latching clip flags (index matches SURROUND_CHANNELS).
        self._channel_clip = np.zeros(len(SURROUND_CHANNELS), dtype=bool)

    @property
    def rate(self) -> int:
        return self._rate

    def configure(self, rate: int) -> None:
        """Follow a sample-rate change (clears the windows)."""
        rate = max(8_000, int(rate))
        if rate == self._rate:
            return
        self._rate = rate
        self._momentary_len = max(256, int(rate * MOMENTARY_SECONDS))
        self._short_len = max(self._momentary_len, int(rate * SHORT_TERM_SECONDS))
        self._buffer = np.zeros((0, 0), dtype=np.float32)

    def feed(self, block: np.ndarray) -> tuple[float, float, float]:
        """Add one block; returns ``(momentary_lufs, short_lufs, true_peak_db)``."""
        chunk = _strip(block)
        if chunk.size:
            if chunk.shape[1] == 1:
                chunk = np.repeat(chunk, 2, axis=1)
            if self._buffer.size and self._buffer.shape[1] != chunk.shape[1]:
                self._buffer = np.zeros((0, chunk.shape[1]), dtype=np.float32)
            if self._buffer.size == 0:
                self._buffer = chunk[-self._short_len :].copy()
            else:
                self._buffer = np.concatenate((self._buffer, chunk))[-self._short_len :]
            peaks = [true_peak(chunk[:, index]) for index in range(chunk.shape[1])]
            peak = max(peaks) if peaks else 0.0
            if peak > self._true_peak:
                self._true_peak = float(peak)
            peak_db = float(_db(self._true_peak)) if self._true_peak > 0.0 else FLOOR_DB
            if peak_db >= self._clip_db:
                self._clipped = True
            measured = [float(_db(max(value, 1e-10))) for value in peaks]
            for index in range(min(len(measured), self._channel_clip.size)):
                if measured[index] >= self._clip_db:
                    self._channel_clip[index] = True
        momentary = self._lufs(self._buffer[-self._momentary_len :])
        short = self._lufs(self._buffer)
        peak_db = float(_db(self._true_peak)) if self._true_peak > 0.0 else FLOOR_DB
        return momentary, short, peak_db

    def reset_true_peak(self) -> None:
        """Clear the latching clip flag and the retained peak."""
        self._true_peak = 0.0
        self._clipped = False
        self._channel_clip = np.zeros(len(SURROUND_CHANNELS), dtype=bool)

    @property
    def true_peak_clipped(self) -> bool:
        return self._clipped

    def channel_clipped(self) -> tuple[bool, ...]:
        """Latching clip flags in speaker order (shorter than six in stereo)."""
        return tuple(bool(value) for value in self._channel_clip)

    @property
    def momentary_lufs(self) -> float:
        return self._lufs(self._buffer[-self._momentary_len :])

    def _lufs(self, window: np.ndarray) -> float:
        if window.size == 0:
            return LOUDNESS_FLOOR
        return lufs_from_blocks([window], self._rate)


class AudioMeterWorker(QThread):
    """Reads the sink monitor and emits :class:`SpectrumFrame` at up to 60 fps.

    ``configure()`` may be called from the GUI thread at any time; the new
    settings are picked up on the next capture loop iteration.
    """

    frame = Signal(object)
    error = Signal(str)

    def __init__(
        self,
        parent=None,
        *,
        device: str = "copper_eq.sink",
        rate: int = 48_000,
        fft_size: int = 4096,
        smoothing: float = 0.6,
        mode: str = "both",
    ) -> None:
        super().__init__(parent)
        self._lock = threading.Lock()
        self._device = device
        self._rate = int(rate)
        self._fft_size = int(fft_size)
        self._smoothing = float(smoothing)
        self._mode = mode if mode in ("off", "pre", "post", "both") else "both"
        #: Captured channels: 2 for stereo, 6 for a 5.1 chain.
        self._channels = 2
        self._floor_db = FLOOR_DB
        self._ceiling_db = 0.0
        self._stop = threading.Event()
        self._process: subprocess.Popen[bytes] | None = None
        self._smoothing_state: np.ndarray | None = None
        self._sent_error = False
        self._fps = MAX_FPS
        self._loudness = LoudnessMeter(self._rate)
        self.last_frame: SpectrumFrame | None = None

    # -- configuration ----------------------------------------------------- #
    def configure(
        self,
        device: str | None = None,
        fft_size: int | None = None,
        smoothing: float | None = None,
        mode: str | None = None,
        rate: int | None = None,
        floor_db: float | None = None,
        ceiling_db: float | None = None,
        channels: int | None = None,
    ) -> None:
        """Update capture settings (thread safe, applied on the next loop)."""
        with self._lock:
            if floor_db is not None:
                self._floor_db = float(min(max(floor_db, -160.0), -20.0))
            if ceiling_db is not None:
                self._ceiling_db = float(min(max(ceiling_db, -20.0), 24.0))
            if device is not None:
                self._device = device
                self._sent_error = False
            if rate is not None:
                self._rate = max(8_000, int(rate))
                self._loudness.configure(self._rate)
            if fft_size is not None:
                size = max(256, int(fft_size))
                self._fft_size = int(min(2 ** int(math.log2(size)), 16384))
                self._smoothing_state = None
            if smoothing is not None:
                self._smoothing = float(min(max(smoothing, 0.0), 0.98))
            if mode in ("off", "pre", "post", "both"):
                self._mode = mode
            if channels is not None:
                count = int(channels)
                if count in SUPPORTED_CHANNEL_COUNTS:
                    self._channels = count

    @property
    def channels(self) -> int:
        with self._lock:
            return self._channels

    def _settings(self) -> tuple[str, int, int, float, str, int]:
        with self._lock:
            return (
                self._device,
                self._rate,
                self._fft_size,
                self._smoothing,
                self._mode,
                self._channels,
            )

    def target_fps(self) -> float:
        with self._lock:
            return self._fps

    def reset_true_peak(self) -> None:
        """Clear the latching inter-sample clip indicator."""
        self._loudness.reset_true_peak()

    @property
    def loudness(self) -> LoudnessMeter:
        return self._loudness

    def stop(self) -> None:
        """Ask the worker to finish and tear the capture process down."""
        self._stop.set()
        self._kill_process()
        if self.isRunning():
            self.wait(2500)

    # -- capture command --------------------------------------------------- #
    @staticmethod
    def monitor_name(device: str) -> str:
        return device if device.endswith(".monitor") else f"{device}.monitor"

    @staticmethod
    def _base_device(device: str) -> str:
        return device[: -len(".monitor")] if device.endswith(".monitor") else device

    def _sink_names(self) -> set[str] | None:
        """Current sink node names, or ``None`` when it cannot be determined."""
        try:
            result = subprocess.run(
                ["pactl", "list", "short", "sinks"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            result = None
        names: set[str] = set()
        if result is not None and result.returncode == 0:
            for line in result.stdout.splitlines():
                fields = line.split("\t")
                if len(fields) >= 2 and fields[1].strip():
                    names.add(fields[1].strip())
            return names
        try:
            dump = subprocess.run(
                ["pw-dump"], capture_output=True, text=True, timeout=3.0, check=False
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if dump.returncode != 0:
            return None
        for sink in parse_pw_dump(dump.stdout):
            names.add(sink.name)
        return names

    def device_available(self, device: str) -> bool:
        """Whether *device* is a sink that currently exists.

        ``pw-record --target`` silently autoconnects somewhere else when the
        named node is missing, so the capture loop must check first -- otherwise
        the meters would show unrelated audio.  Unknown tooling counts as
        available so a missing ``pactl`` never blocks metering.
        """
        names = self._sink_names()
        if names is None:
            return True
        return self._base_device(device) in names

    def _commands(self, device: str, rate: int, channels: int = 2) -> list[list[str]]:
        primary = [
            "pw-record",
            "--target",
            device,
            "--rate",
            str(rate),
            "--channels",
            str(int(channels)),
            "--format",
            "f32",
            "--raw",
            "-",
        ]
        fallback = [
            "parec",
            f"--device={self.monitor_name(device)}",
            "--format=float32le",
            f"--rate={rate}",
            f"--channels={int(channels)}",
            "--latency-msec=20",
            "--raw",
        ]
        return [primary, fallback]

    # -- worker loop ------------------------------------------------------- #
    def run(self) -> None:
        backoff = BACKOFF_MIN
        while not self._stop.is_set():
            device, rate, fft_size, smoothing, _mode, channels = self._settings()
            produced = False
            for command in self._commands(device, rate, channels):
                if self._stop.is_set():
                    break
                if self._stream(command, device, rate, fft_size, smoothing, channels):
                    produced = True
                    break
            if self._stop.is_set():
                break
            if produced:
                backoff = BACKOFF_MIN
                self._sent_error = False
                continue
            if self._stop.wait(backoff):  # interruptible sleep
                break
            backoff = min(BACKOFF_MAX, backoff * 2.0)

    def _stream(
        self,
        command: list[str],
        device: str,
        rate: int,
        fft_size: int,
        smoothing: float,
        channels: int = 2,
    ) -> bool:
        """Run one capture process; returns True if it produced audio."""
        if not self.device_available(device):
            self._fail(f"device not available: {device}")
            return False
        try:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
            )
        except OSError as exc:
            self._fail(f"cannot start {command[0]}: {exc}")
            return False
        self._process = process

        assert process.stdout is not None
        descriptor = process.stdout.fileno()
        with contextlib.suppress(OSError):
            os.set_blocking(descriptor, False)

        fps = max(1.0, min(MAX_FPS, self.target_fps()))
        frames_per_emit = max(256, int(rate / fps))
        frame_bytes = SAMPLE_BYTES * max(1, int(channels))
        bytes_per_read = max(4096, frames_per_emit * frame_bytes)
        buffer = np.empty(0, dtype=np.float32)
        carry = b""
        last_emit = 0.0
        last_data = time.monotonic()
        got_audio = False

        try:
            while not self._stop.is_set():
                try:
                    ready, _, _ = select.select([descriptor], [], [], 0.1)
                except (OSError, ValueError):  # fd closed under us
                    break
                now = time.monotonic()
                if self._stop.is_set():
                    break
                if not ready:
                    if now - last_data > STALL_TIMEOUT:
                        self._fail(f"no audio from {command[0]} (device {device})")
                        break
                    if process.poll() is not None:
                        break
                    continue

                try:
                    chunk = os.read(descriptor, bytes_per_read)
                except BlockingIOError:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                last_data = now
                got_audio = True

                payload = carry + chunk
                usable = (len(payload) // frame_bytes) * frame_bytes
                carry = payload[usable:]
                if usable == 0:
                    continue
                samples = np.frombuffer(payload[:usable], dtype="<f4")
                buffer = np.concatenate((buffer, samples))
                keep = fft_size * 2 * max(1, int(channels))
                if buffer.size > keep:
                    buffer = buffer[-keep:]

                if now - last_emit < 1.0 / fps:
                    continue
                last_emit = now
                self._emit_frame(buffer, rate, fft_size, smoothing, channels)
                if process.poll() is not None:
                    break
        finally:
            self._kill_process()

        if not got_audio and not self._stop.is_set():
            self._fail(f"no audio from {command[0]} (device {device})")
        return got_audio

    def _emit_frame(
        self,
        buffer: np.ndarray,
        rate: int,
        fft_size: int,
        smoothing: float,
        channels: int = 2,
    ) -> None:
        _device, rate, fft_size, smoothing, mode, channels = self._settings()
        count = max(1, int(channels))
        with self._lock:
            floor_db, ceiling_db = self._floor_db, self._ceiling_db
        frames = buffer[-(fft_size * 2 * count) :]
        interleaved = frames[: (frames.size // count) * count].reshape(-1, count)
        # the spectrum and the two classic bars always follow the front pair
        stereo = interleaved[:, :2] if count > 2 else interleaved
        freqs, magnitudes, state = spectrum_from_block(
            stereo,
            rate,
            fft_size,
            self._smoothing_state,
            smoothing,
            floor_db=floor_db,
            ceiling_db=ceiling_db,
        )
        self._smoothing_state = state

        if mode == "off":
            pre = np.full(freqs.shape, floor_db, dtype=np.float32)
            post = pre.copy()
        else:
            # A single monitor tap is post-processing; "pre" and "both" reuse it.
            post = magnitudes
            pre = magnitudes

        peak_freq, peak_freq_db = spectrum_peak(freqs, magnitudes, floor_db)
        rms_db, peak_db, clipping = level_db(stereo)
        momentary, short_term, true_peak_db = self._loudness.feed(interleaved)
        names = tuple(SURROUND_CHANNELS[:count]) if count > 2 else ()
        channel_rms: tuple[float, ...] = ()
        channel_peak: tuple[float, ...] = ()
        channel_clip: tuple[bool, ...] = ()
        if names:
            rms_map, peak_map, instant_clip = channel_levels(interleaved, names)
            latched = self._loudness.channel_clipped()
            channel_rms = tuple(rms_map[name] for name in names)
            channel_peak = tuple(peak_map[name] for name in names)
            channel_clip = tuple(
                bool(instant_clip[name] or (latched[index] if index < len(latched) else False))
                for index, name in enumerate(names)
            )
        frame = SpectrumFrame(
            freqs=freqs,
            pre_db=pre,
            post_db=post,
            rms_db=rms_db,
            peak_db=peak_db,
            clipping=clipping,
            timestamp=time.time(),
            peak_freq=peak_freq,
            peak_freq_db=peak_freq_db,
            floor_db=floor_db,
            ceiling_db=ceiling_db,
            lufs_momentary_db=momentary,
            lufs_short_db=short_term,
            true_peak_db=true_peak_db,
            true_peak_clipped=self._loudness.true_peak_clipped,
            channel_names=names,
            channel_rms_db=channel_rms,
            channel_peak_db=channel_peak,
            channel_clipped=channel_clip,
            lufs_multi_db=momentary,
        )
        self.last_frame = frame
        self.frame.emit(frame)

    def _kill_process(self) -> None:
        process = self._process
        self._process = None
        if process is None:
            return
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=1.0)
        except OSError:  # pragma: no cover - already reaped
            pass
        finally:
            try:
                if process.stdout is not None:
                    process.stdout.close()
            except OSError:  # pragma: no cover
                pass

    def _fail(self, message: str) -> None:
        if not self._sent_error:
            self._sent_error = True
            self.error.emit(message)
