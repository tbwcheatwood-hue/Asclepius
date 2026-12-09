"""Metering and spectrum analysis tests (pure NumPy, no audio hardware)."""

from __future__ import annotations

import time

import numpy as np
import pytest

from copper_eq.audio.meter import (
    FLOOR_DB,
    SpectrumFrame,
    level_db,
    spectrum_from_block,
    spectrum_peak,
)
from copper_eq.ui.widgets import GainReductionMeter, StereoMeter

RATE = 48_000


def _sine(freq: float, frames: int = 4096, amp: float = 1.0) -> np.ndarray:
    n = np.arange(frames, dtype=np.float64)
    return (amp * np.sin(2.0 * np.pi * freq * n / RATE)).astype(np.float32)


def test_spectrum_peak_detects_a_1khz_tone() -> None:
    freqs, magnitudes, _state = spectrum_from_block(_sine(1000.0), rate=RATE, fft_size=4096)
    peak_freq, peak_db = spectrum_peak(freqs, magnitudes)

    assert peak_freq == pytest.approx(1000.0, abs=12.0)
    # a full-scale sine is normalised to 0 dBFS at its bin (window loss allowed)
    assert peak_db == pytest.approx(0.0, abs=1.5)


def test_spectrum_peak_tracks_other_frequencies() -> None:
    for target in (100.0, 440.0, 5000.0, 12_000.0):
        freqs, magnitudes, _ = spectrum_from_block(_sine(target), rate=RATE, fft_size=8192)
        peak_freq, _level = spectrum_peak(freqs, magnitudes)
        bin_width = RATE / 8192
        assert peak_freq == pytest.approx(target, abs=bin_width)


def test_spectrum_silence_reports_floor() -> None:
    freqs, magnitudes, state = spectrum_from_block(np.zeros(4096, dtype=np.float32), rate=RATE)
    assert magnitudes.size == freqs.size
    assert float(magnitudes.max()) == pytest.approx(FLOOR_DB)
    assert float(state.min()) == pytest.approx(FLOOR_DB)
    assert spectrum_peak(freqs, magnitudes) == (0.0, pytest.approx(FLOOR_DB))


def test_spectrum_floor_and_ceiling_are_configurable() -> None:
    _freqs, magnitudes, _ = spectrum_from_block(
        _sine(1000.0), rate=RATE, floor_db=-70.0, ceiling_db=-6.0
    )
    assert float(magnitudes.min()) >= -70.0
    assert float(magnitudes.max()) <= -6.0
    assert float(magnitudes.max()) == pytest.approx(-6.0, abs=0.01)


def test_spectrum_smoothing_moves_towards_the_target() -> None:
    _freqs, first, state = spectrum_from_block(_sine(1000.0), rate=RATE, smoothing=0.8)
    _freqs, second, _ = spectrum_from_block(
        np.zeros(4096, dtype=np.float32), rate=RATE, smoothing=0.8, smoothing_state=state
    )
    index = int(np.argmax(first))
    assert FLOOR_DB < float(second[index]) < float(first[index])


def test_level_db_reports_rms_and_peak_for_a_sine() -> None:
    mono = _sine(1000.0, frames=4800, amp=0.5).reshape(-1, 1)
    (rms_l, rms_r), (peak_l, peak_r), clipping = level_db(mono)

    assert rms_l == pytest.approx(-9.03, abs=0.2)
    assert rms_r == pytest.approx(rms_l)
    assert peak_l == pytest.approx(-6.02, abs=0.2)
    assert peak_r == pytest.approx(peak_l)
    assert clipping is False


def test_level_db_reports_clipping() -> None:
    _rms, _peak, clipping = level_db(np.full((64, 2), 1.0, dtype=np.float32))
    assert clipping is True


def test_level_db_is_defensive() -> None:
    silence = level_db(np.empty((0,), dtype=np.float32))
    assert silence == ((FLOOR_DB, FLOOR_DB), (FLOOR_DB, FLOOR_DB), False)

    broken = np.array([[np.nan, np.inf], [-np.inf, 0.0]], dtype=np.float32)
    (rms_l, rms_r), (peak_l, _peak_r), _clipping = level_db(broken)
    assert rms_l == FLOOR_DB
    assert rms_r == FLOOR_DB
    assert peak_l == FLOOR_DB


def test_spectrum_frame_defaults_stay_backwards_compatible() -> None:
    frame = SpectrumFrame(
        freqs=np.zeros(4, dtype=np.float32),
        pre_db=np.zeros(4, dtype=np.float32),
        post_db=np.zeros(4, dtype=np.float32),
        rms_db=(FLOOR_DB, FLOOR_DB),
        peak_db=(FLOOR_DB, FLOOR_DB),
        clipping=False,
        timestamp=0.0,
    )
    assert frame.peak_freq == 0.0
    assert frame.floor_db == FLOOR_DB
    assert frame.ceiling_db == 0.0


def test_stereo_meter_holds_and_decays(qapp) -> None:
    meter = StereoMeter("TEST")
    meter.set_hold_seconds(0.0)
    meter.set_decay(200.0)
    meter.set_levels(-6.0, -12.0, 0.0, -3.0)

    (rms_l, rms_r), (peak_l, peak_r) = meter.levels()
    assert (rms_l, rms_r) == pytest.approx((-6.0, -12.0))
    assert (peak_l, peak_r) == pytest.approx((0.0, -3.0))
    assert meter.hold_levels()[0] == pytest.approx(0.0)

    time.sleep(0.15)
    meter.set_levels(-60.0, -60.0, -60.0, -60.0)
    assert meter.hold_levels()[0] < -20.0


def test_stereo_meter_latches_clipping_and_resets(qapp) -> None:
    meter = StereoMeter("TEST")
    meter.set_levels(-1.0, -1.0, 0.0, 0.0)
    assert meter.has_clipped() is True
    meter.reset_clip()
    assert meter.has_clipped() is False

    meter.set_levels(float("nan"), None, float("inf"), -200.0)
    assert meter.levels() == ((-60.0, -60.0), (-60.0, -60.0))


def test_gain_reduction_meter(qapp) -> None:
    meter = GainReductionMeter()
    assert meter.reduction() == 0.0

    meter.set_reduction(-6.0)
    assert meter.reduction() == pytest.approx(-6.0)
    assert not meter.grab().isNull()

    meter.set_reduction(3.0)  # a boost is not a reduction
    assert meter.reduction() == 0.0

    meter.set_reduction(-100.0)
    assert meter.reduction() == pytest.approx(-GainReductionMeter.MAX_REDUCTION)

    meter.set_reduction(float("nan"))
    assert meter.reduction() == 0.0

    meter.set_reduction(-2.5)
    meter.reset()
    assert meter.reduction() == 0.0
