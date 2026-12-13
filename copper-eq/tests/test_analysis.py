"""Real-time analysis: EBU R128 loudness, true peak, RTA overlay and graph gestures."""

from __future__ import annotations

import numpy as np
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from copper_eq.audio.meter import (
    CLIP_DB,
    FLOOR_DB,
    LOUDNESS_FLOOR,
    LoudnessMeter,
    SpectrumFrame,
    k_weighting_coefficients,
    lufs_from_blocks,
    spectrum_from_block,
    true_peak,
)
from copper_eq.model import EQState
from copper_eq.ui.eq_graph import EQGraphCanvas

RATE = 48_000


def _sine(freq: float, frames: int, amp: float = 1.0, phase: float = 0.0) -> np.ndarray:
    n = np.arange(frames, dtype=np.float64)
    return (amp * np.sin(2.0 * np.pi * freq * n / RATE + phase)).astype(np.float32)


def _stereo(mono: np.ndarray) -> np.ndarray:
    return np.stack([mono, mono], axis=1)


def _settle(qapp, frames: int = 6) -> None:
    for _ in range(frames):
        qapp.processEvents()


# --------------------------------------------------------------------------- #
# EBU R128 loudness
# --------------------------------------------------------------------------- #
def test_k_weighting_coefficients_are_normalised_biquads() -> None:
    for rate in (44_100, 48_000, 96_000):
        shelf_b, shelf_a, hp_b, hp_a = k_weighting_coefficients(rate)
        for coefficients in (shelf_b, shelf_a, hp_b, hp_a):
            assert len(coefficients) == 3
            assert all(np.isfinite(value) for value in coefficients)
        assert shelf_a[0] == pytest.approx(1.0)
        assert hp_a[0] == pytest.approx(1.0)


def test_lufs_of_minus_20_dbfs_sine_is_about_minus_20() -> None:
    block = _stereo(_sine(1000.0, RATE, amp=0.1))
    assert lufs_from_blocks([block], RATE) == pytest.approx(-20.0, abs=2.0)


def test_lufs_of_silence_is_at_the_floor() -> None:
    silence = np.zeros((RATE // 2, 2), dtype=np.float32)
    assert lufs_from_blocks([silence], RATE) == pytest.approx(LOUDNESS_FLOOR)


def test_lufs_ignores_blocks_it_cannot_read() -> None:
    assert lufs_from_blocks([], RATE) == pytest.approx(LOUDNESS_FLOOR)
    assert lufs_from_blocks([np.empty((0,), dtype=np.float32)], RATE) == pytest.approx(
        LOUDNESS_FLOOR
    )


def test_momentary_moves_faster_than_short_term() -> None:
    meter = LoudnessMeter(RATE)
    loud = _stereo(_sine(1000.0, RATE // 2, amp=0.5))
    for _ in range(4):
        meter.feed(loud)
    loud_momentary, loud_short, _peak = meter.feed(loud)

    quiet = _stereo(_sine(1000.0, RATE // 4, amp=0.005))
    quiet_momentary, quiet_short, _peak = meter.feed(quiet)

    momentary_drop = loud_momentary - quiet_momentary
    short_drop = loud_short - quiet_short
    assert momentary_drop > 0.0
    assert short_drop > 0.0
    assert short_drop < momentary_drop
    assert quiet_short > quiet_momentary  # the 3 s window still remembers the loud part


def test_loudness_meter_reports_a_true_peak_per_block() -> None:
    meter = LoudnessMeter(RATE)
    _momentary, _short, peak_db = meter.feed(_stereo(_sine(1000.0, 2048, amp=0.5)))
    assert peak_db == pytest.approx(-6.02, abs=0.6)


# --------------------------------------------------------------------------- #
# true peak
# --------------------------------------------------------------------------- #
def test_true_peak_exceeds_the_sample_peak_for_an_inter_sample_peak() -> None:
    # fs/4 at 45 degrees: every sample is +-0.707 but the waveform reaches 1.0
    samples = _sine(RATE / 4.0, 256, amp=1.0, phase=np.pi / 4.0)
    sample_peak = float(np.max(np.abs(samples)))
    estimate = true_peak(samples)
    assert sample_peak == pytest.approx(0.7071, abs=1e-3)
    assert estimate > sample_peak + 0.1
    assert estimate == pytest.approx(1.0, abs=0.1)


def test_true_peak_never_drops_below_the_sample_peak() -> None:
    rng = np.random.default_rng(1234)
    noise = rng.normal(0.0, 0.2, 512).astype(np.float32)
    assert true_peak(noise) >= float(np.max(np.abs(noise)))


def test_true_peak_clip_latch_survives_until_reset() -> None:
    meter = LoudnessMeter(RATE)
    meter.feed(np.full((256, 2), 1.0, dtype=np.float32))
    assert meter.true_peak_clipped is True

    _momentary, _short, peak_db = meter.feed(_stereo(np.zeros(2048, dtype=np.float32)))
    assert peak_db >= CLIP_DB  # the retained peak is latched
    assert meter.true_peak_clipped is True

    meter.reset_true_peak()
    assert meter.true_peak_clipped is False
    _momentary, _short, peak_db = meter.feed(_stereo(np.zeros(256, dtype=np.float32)))
    assert peak_db == pytest.approx(FLOOR_DB)


def test_spectrum_frame_carries_loudness_fields() -> None:
    frame = SpectrumFrame(
        freqs=np.zeros(4),
        pre_db=np.zeros(4),
        post_db=np.zeros(4),
        rms_db=(-20.0, -20.0),
        peak_db=(-10.0, -10.0),
        clipping=True,
        timestamp=0.0,
        lufs_momentary_db=-18.5,
        lufs_short_db=-19.5,
        true_peak_db=-0.2,
        true_peak_clipped=True,
    )
    assert frame.lufs_momentary_db == pytest.approx(-18.5)
    assert frame.lufs_short_db == pytest.approx(-19.5)
    assert frame.true_peak_db == pytest.approx(-0.2)
    assert frame.true_peak_clipped is True


# --------------------------------------------------------------------------- #
# FFT binning
# --------------------------------------------------------------------------- #
def test_fft_bins_are_monotonic_and_complete() -> None:
    for fft_size in (1024, 4096):
        freqs, magnitudes, _state = spectrum_from_block(
            _sine(1000.0, fft_size), rate=RATE, fft_size=fft_size
        )
        assert freqs.size == fft_size // 2 + 1
        assert magnitudes.size == freqs.size
        assert freqs[0] == pytest.approx(0.0)
        assert np.all(np.diff(freqs) > 0.0)
        assert float(freqs[-1]) == pytest.approx(RATE / 2.0, rel=1e-6)


# --------------------------------------------------------------------------- #
# RTA overlay: tilt and peak hold
# --------------------------------------------------------------------------- #
def test_spectrum_tilt_changes_the_drawing_not_the_measurement(qapp) -> None:
    canvas = EQGraphCanvas()
    freqs = np.array([100.0, 1000.0, 10000.0], dtype=np.float64)
    values = np.array([-20.0, -20.0, -20.0], dtype=np.float64)
    canvas.set_spectrum(freqs, None, values)
    before = np.asarray(canvas._spectrum_post.yData, dtype=float).copy()

    canvas.set_spectrum_tilt(3.0)
    assert canvas.spectrum_tilt() == pytest.approx(3.0)
    after = np.asarray(canvas._spectrum_post.yData, dtype=float).copy()

    assert not np.allclose(before, after)
    assert after[1] == pytest.approx(before[1])  # tilts around 1 kHz
    assert after[2] > after[1] > after[0]  # highs lifted, lows cut
    # the measured data itself is untouched
    assert np.allclose(canvas._spectrum_post_db, values)


def test_peak_hold_decays_over_frames(qapp) -> None:
    canvas = EQGraphCanvas()
    freqs = np.array([100.0, 1000.0, 10000.0], dtype=np.float64)
    canvas.set_peak_hold(True)
    canvas.set_spectrum(freqs, None, np.array([-10.0, -10.0, -10.0]))
    first = canvas.peak_hold_values()
    assert first is not None

    for _ in range(8):
        canvas.set_spectrum(freqs, None, np.array([-60.0, -60.0, -60.0]))
    later = canvas.peak_hold_values()
    assert later is not None
    assert later[1] < first[1]
    assert later[1] > -60.0

    canvas.set_peak_hold(False)
    assert canvas.peak_hold_values() is None
    canvas.set_spectrum(freqs, None, np.array([-30.0, -30.0, -30.0]))
    assert canvas.peak_hold_values() is None


def test_peak_hold_resets_when_the_bin_count_changes(qapp) -> None:
    canvas = EQGraphCanvas()
    canvas.set_spectrum(np.array([100.0, 1000.0]), None, np.array([-10.0, -10.0]))
    hold = canvas.peak_hold_values()
    assert hold is not None and hold.size == 2
    canvas.set_spectrum(
        np.array([100.0, 500.0, 1000.0]), None, np.array([-50.0, -50.0, -50.0])
    )
    hold = canvas.peak_hold_values()
    assert hold is not None and hold.size == 3
    canvas.set_spectrum(None)
    assert canvas.peak_hold_values() is None


# --------------------------------------------------------------------------- #
# phase and group delay overlays
# --------------------------------------------------------------------------- #
def test_overlay_toggles_flip_their_accessors(qapp) -> None:
    canvas = EQGraphCanvas()
    assert canvas.phase_visible() is False
    assert canvas.group_delay_visible() is False

    canvas.set_phase_visible(True)
    assert canvas.phase_visible() is True
    canvas.set_group_delay_visible(True)
    assert canvas.group_delay_visible() is True
    assert len(canvas._phase_curve.xData) == canvas._x.size
    assert len(canvas._group_curve.xData) == canvas._x.size

    canvas.set_phase_visible(False)
    canvas.set_group_delay_visible(False)
    assert canvas.phase_visible() is False
    assert canvas.group_delay_visible() is False
    assert not canvas._phase_curve.isVisible() if hasattr(canvas._phase_curve, "isVisible") else True


def test_overlays_survive_empty_and_full_states(qapp) -> None:
    canvas = EQGraphCanvas()
    canvas.set_phase_visible(True)
    canvas.set_group_delay_visible(True)
    canvas.set_state(EQState())
    _settle(qapp, 2)
    assert np.all(np.isfinite(np.asarray(canvas._group_curve.xData, dtype=float)))

    state = EQState()
    for index in range(10):
        state.add_band(freq=32.0 * (2.0**index), gain=(index - 4) * 1.5, q=1.4)
    canvas.set_state(state)
    _settle(qapp, 2)
    group_y = np.asarray(canvas._group_curve.yData, dtype=float)
    phase_y = np.asarray(canvas._phase_curve.yData, dtype=float)
    assert np.all(np.isfinite(group_y))
    assert np.all(np.isfinite(phase_y))
    assert float(np.max(np.abs(group_y))) <= 24.0 + 1e-6
    assert float(np.max(np.abs(phase_y))) <= 24.0 + 1e-6


# --------------------------------------------------------------------------- #
# canvas gestures
# --------------------------------------------------------------------------- #
def _canvas_with_band(qapp) -> tuple[EQGraphCanvas, object]:
    canvas = EQGraphCanvas()
    canvas.resize(900, 500)
    state = EQState()
    band = state.add_band(freq=1000.0, gain=6.0, q=1.0)
    assert band is not None
    canvas.set_state(state)
    canvas.show()
    _settle(qapp)
    return canvas, band


def test_alt_press_soloes_and_release_restores(qapp) -> None:
    canvas, band = _canvas_with_band(qapp)
    events: list[tuple[str, bool]] = []
    canvas.bandSoloChanged.connect(lambda band_id, active: events.append((band_id, active)))

    point = canvas._widget_pos(canvas._scene_point_for_band(band))
    QTest.mousePress(
        canvas.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.AltModifier,
        point,
    )
    qapp.processEvents()
    assert events == [(band.id, True)]
    assert canvas._solo_id == band.id
    assert canvas._drag_id == ""  # solo is not a drag
    assert canvas.state.band(band.id).gain == pytest.approx(6.0)

    QTest.mouseRelease(
        canvas.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.AltModifier,
        point,
    )
    qapp.processEvents()
    assert events[-1] == ("", False)
    assert canvas._solo_id == ""


def test_double_click_on_a_node_requests_removal(qapp) -> None:
    canvas, band = _canvas_with_band(qapp)
    removed: list[str] = []
    canvas.bandRemoveRequested.connect(removed.append)
    point = canvas._widget_pos(canvas._scene_point_for_band(band))
    QTest.mouseDClick(
        canvas.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point
    )
    qapp.processEvents()
    assert removed == [band.id]
    assert canvas.selected_band_id == band.id


def test_double_click_on_empty_space_still_adds_a_band(qapp) -> None:
    canvas = EQGraphCanvas()
    canvas.resize(900, 500)
    canvas.show()
    _settle(qapp)
    added: list[tuple[float, float]] = []
    canvas.bandAddRequested.connect(lambda freq, gain: added.append((freq, gain)))
    empty = QPoint(int(canvas.viewport().width() * 0.5), int(canvas.viewport().height() * 0.2))
    QTest.mouseDClick(
        canvas.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, empty
    )
    qapp.processEvents()
    assert len(added) == 1


def test_wheel_over_a_node_changes_q(qapp) -> None:
    canvas, band = _canvas_with_band(qapp)
    changes: list[tuple[str, float]] = []
    canvas.bandQChanged.connect(lambda band_id, q: changes.append((band_id, q)))
    point = canvas._scene_point_for_band(band)

    assert canvas._handle_wheel(point, 120, Qt.KeyboardModifier.NoModifier) is True
    assert band.q > 1.0
    assert changes[-1][0] == band.id

    coarse = band.q
    assert canvas._handle_wheel(point, 120, Qt.KeyboardModifier.ShiftModifier) is True
    fine_step = band.q - coarse
    band.q = 1.0
    assert canvas._handle_wheel(point, 120, Qt.KeyboardModifier.NoModifier) is True
    coarse_step = band.q - 1.0
    assert 0.0 < fine_step < coarse_step


def test_wheel_far_from_a_node_is_ignored(qapp) -> None:
    canvas, _band = _canvas_with_band(qapp)
    far = canvas._view_to_scene(3.5, -20.0)
    assert canvas._handle_wheel(far, 120, Qt.KeyboardModifier.NoModifier) is False
