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
        self._floor_db = FLOOR_DB
        self._ceiling_db = 0.0
        self._stop = threading.Event()
        self._process: subprocess.Popen[bytes] | None = None
        self._smoothing_state: np.ndarray | None = None
        self._sent_error = False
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
            if fft_size is not None:
                size = max(256, int(fft_size))
                self._fft_size = int(min(2 ** int(math.log2(size)), 16384))
                self._smoothing_state = None
            if smoothing is not None:
                self._smoothing = float(min(max(smoothing, 0.0), 0.98))
            if mode in ("off", "pre", "post", "both"):
                self._mode = mode

    def _settings(self) -> tuple[str, int, int, float, str]:
        with self._lock:
            return self._device, self._rate, self._fft_size, self._smoothing, self._mode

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

    def _commands(self, device: str, rate: int) -> list[list[str]]:
        primary = [
            "pw-record",
            "--target",
            device,
            "--rate",
            str(rate),
            "--channels",
            "2",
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
            "--channels=2",
            "--latency-msec=20",
            "--raw",
        ]
        return [primary, fallback]

    # -- worker loop ------------------------------------------------------- #
    def run(self) -> None:
        backoff = BACKOFF_MIN
        while not self._stop.is_set():
            device, rate, fft_size, smoothing, _mode = self._settings()
            produced = False
            for command in self._commands(device, rate):
                if self._stop.is_set():
                    break
                if self._stream(command, device, rate, fft_size, smoothing):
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

        frames_per_emit = max(256, int(rate / MAX_FPS))
        bytes_per_read = max(4096, frames_per_emit * FRAME_BYTES)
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
                usable = (len(payload) // FRAME_BYTES) * FRAME_BYTES
                carry = payload[usable:]
                if usable == 0:
                    continue
                samples = np.frombuffer(payload[:usable], dtype="<f4")
                buffer = np.concatenate((buffer, samples))
                keep = fft_size * 2 * 4
                if buffer.size > keep:
                    buffer = buffer[-keep:]

                if now - last_emit < 1.0 / MAX_FPS:
                    continue
                last_emit = now
                self._emit_frame(buffer, rate, fft_size, smoothing)
                if process.poll() is not None:
                    break
        finally:
            self._kill_process()

        if not got_audio and not self._stop.is_set():
            self._fail(f"no audio from {command[0]} (device {device})")
        return got_audio

    def _emit_frame(self, buffer: np.ndarray, rate: int, fft_size: int, smoothing: float) -> None:
        _device, rate, fft_size, smoothing, mode = self._settings()
        with self._lock:
            floor_db, ceiling_db = self._floor_db, self._ceiling_db
        frames = buffer[-(fft_size * 2) :]
        stereo = frames[: (frames.size // 2) * 2].reshape(-1, 2)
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
