"""Analytical biquad maths.

The ``MEASURED`` table below was read back from a live
``libpipewire-module-filter-chain`` via ``pw-dump`` (see
``scripts/verify_coefficients.py``); it pins our maths to what PipeWire really
does, so the UI curve cannot silently drift from the audio.
"""

from __future__ import annotations

import numpy as np
import pytest

from copper_eq.dsp import biquad
from copper_eq.model import Band, EQState, FilterType

#: (factory, args, expected (b0, b1, b2, a0, a1, a2)) measured from PipeWire 1.6
MEASURED = [
    ("peaking", (1000.0, 6.0, 1.0), (1.043953, -1.895321, 0.867722, 1.0, -1.895321, 0.911675)),
    ("peaking", (120.0, -9.0, 0.7), (0.988072, -1.962784, 0.974953, 1.0, -1.962784, 0.963026)),
    ("low_shelf", (200.0, 6.0, 0.707), (1.006446, -1.968608, 0.963115, 1.0, -1.968845, 0.969323)),
    ("high_shelf", (6000.0, -8.0, 1.0), (0.496746, -0.403335, 0.207868, 1.0, -1.240881, 0.542160)),
    ("lowpass", (500.0, 0.707), (0.001023, 0.002046, 0.001023, 1.0, -1.907489, 0.911582)),
    ("highpass", (80.0, 1.2), (0.995628, -1.991257, 0.995628, 1.0, -1.991202, 0.991311)),
    ("notch", (1000.0, 4.0), (0.983946, -1.951057, 0.983946, 1.0, -1.951057, 0.967892)),
    ("bandpass", (1000.0, 2.0), (0.031600, 0.0, -0.031600, 1.0, -1.920230, 0.936799)),
]


def _design(factory: str, args: tuple[float, ...]) -> biquad.Biquad:
    if factory in ("peaking", "low_shelf", "high_shelf"):
        return getattr(biquad, factory)(*args)
    return getattr(biquad, factory)(*args)


@pytest.mark.parametrize(("factory", "args", "expected"), MEASURED)
def test_coefficients_match_pipewire(factory, args, expected) -> None:
    got = _design(factory, args).coefficients()
    for measured, ours in zip(expected, got, strict=True):
        assert ours == pytest.approx(measured, abs=1e-5)


def test_peaking_gain_at_centre() -> None:
    section = biquad.peaking(1000.0, 6.0, 1.0)
    assert section.magnitude_db(np.array([1000.0]))[0] == pytest.approx(6.0, abs=0.02)


def test_peaking_is_flat_far_from_centre() -> None:
    section = biquad.peaking(1000.0, -9.0, 2.0)
    assert section.magnitude_db(np.array([1000.0]))[0] == pytest.approx(-9.0, abs=0.02)
    assert abs(section.magnitude_db(np.array([20.0]))[0]) < 0.5


def test_shelves_reach_half_gain_at_corner() -> None:
    low = biquad.low_shelf(200.0, 8.0, 0.707)
    high = biquad.high_shelf(4000.0, -8.0, 0.707)
    assert low.magnitude_db(np.array([200.0]))[0] == pytest.approx(4.0, abs=0.6)
    assert high.magnitude_db(np.array([4000.0]))[0] == pytest.approx(-4.0, abs=0.6)


def test_lowpass_is_minus_three_at_cutoff() -> None:
    section = biquad.lowpass(500.0, 0.7071)
    assert section.magnitude_db(np.array([500.0]))[0] == pytest.approx(-3.01, abs=0.1)


def test_highpass_blocks_low_frequencies() -> None:
    section = biquad.highpass(100.0, 0.707)
    assert section.magnitude_db(np.array([10.0]))[0] < -30.0


def test_first_order_slope_is_six_db_per_octave() -> None:
    # measured well above the corner, where the asymptotic slope applies
    section = biquad.first_order_lowpass(100.0)
    magnitudes = section.magnitude_db(np.array([400.0, 800.0]))
    assert magnitudes[0] - magnitudes[1] == pytest.approx(5.83, abs=0.25)


def test_first_order_highpass_slope() -> None:
    section = biquad.first_order_highpass(100.0)
    magnitudes = section.magnitude_db(np.array([25.0, 12.5]))
    assert magnitudes[0] - magnitudes[1] == pytest.approx(5.83, abs=0.25)


def test_slopes_cascade_sections() -> None:
    band12 = Band(type=FilterType.LOW_PASS, freq=1000.0, q=0.707, slope=12)
    band24 = Band(type=FilterType.LOW_PASS, freq=1000.0, q=0.707, slope=24)
    band6 = Band(type=FilterType.LOW_PASS, freq=1000.0, q=0.707, slope=6)
    freqs = np.array([4000.0, 8000.0])
    twelve = biquad.band_response_db(band12, freqs)
    twentyfour = biquad.band_response_db(band24, freqs)
    six = biquad.band_response_db(band6, freqs)
    assert len(biquad.band_sections(band24)) == 2
    assert len(biquad.band_sections(band12)) == 1
    assert len(biquad.band_sections(band6)) == 1
    assert (twentyfour[0] - twentyfour[1]) == pytest.approx(
        2 * (twelve[0] - twelve[1]), abs=0.02
    )
    assert (six[0] - six[1]) == pytest.approx((twelve[0] - twelve[1]) / 2, rel=0.12)


def test_stage_labels_follow_sections() -> None:
    band6 = Band(type=FilterType.HIGH_PASS, freq=100.0, slope=6)
    band24 = Band(type=FilterType.HIGH_PASS, freq=100.0, slope=24)
    assert biquad.stage_labels(band6) == ["bq_raw"]
    assert biquad.stage_labels(band24) == ["bq_highpass", "bq_highpass"]


def test_combined_response_includes_preamp_and_bypass() -> None:
    state = EQState(auto_gain=False, preamp=0.0)
    state.add_band(freq=1000.0, gain=6.0, q=1.0)
    freqs = np.array([1000.0])
    assert biquad.combined_response_db(state, freqs)[0] == pytest.approx(6.0, abs=0.05)
    state.preamp = -6.0
    assert biquad.combined_response_db(state, freqs)[0] == pytest.approx(0.0, abs=0.05)
    state.bypass = True
    assert biquad.combined_response_db(state, freqs)[0] == pytest.approx(0.0)


def test_combined_response_supports_roles() -> None:
    state = EQState(channel_mode="left_right", auto_gain=False)
    band = state.add_band(freq=1000.0, gain=3.0, q=1.0)
    assert band is not None
    band.set_gain_for("R", -12.0)
    freqs = np.array([1000.0])
    assert biquad.combined_response_db(state, freqs, "L")[0] == pytest.approx(3.0, abs=0.05)
    assert biquad.combined_response_db(state, freqs, "R")[0] == pytest.approx(-12.0, abs=0.05)


def test_empty_state_is_flat() -> None:
    freqs = np.logspace(np.log10(20.0), np.log10(20000.0), 32)
    assert np.allclose(biquad.combined_response_db(EQState(), freqs), 0.0)


def test_design_frequency_is_clamped_below_nyquist() -> None:
    section = biquad.peaking(40000.0, 6.0, 1.0, rate=48000)
    assert np.isfinite(section.magnitude_db(np.array([1000.0]))[0])
