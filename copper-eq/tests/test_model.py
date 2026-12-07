"""Model behaviour: ranges, gain staging, graphic layouts, serialisation."""

from __future__ import annotations

import pytest

from copper_eq.model import (
    GAIN_MAX,
    MAX_BANDS,
    Band,
    ChannelMode,
    EQState,
    FilterType,
    ViewMode,
    clamp,
    graphic_centers,
    graphic_q,
)


def test_band_clamps_out_of_range_values() -> None:
    band = Band(freq=5.0, gain=99.0, q=0.0, slope=13)
    assert band.freq == 20.0
    assert band.gain == GAIN_MAX
    assert band.q == 0.1
    assert band.slope == 12


def test_band_accepts_string_type() -> None:
    band = Band(type="highshelf")  # type: ignore[arg-type]
    assert band.type is FilterType.HIGH_SHELF


def test_per_role_gain_falls_back_to_linked() -> None:
    band = Band(gain=3.0)
    assert band.gain_for("linked") == 3.0
    assert band.gain_for("L") == 3.0
    band.set_gain_for("L", -2.0)
    assert band.gain_for("L") == -2.0
    assert band.gain_for("R") == 3.0
    band.clear_overrides()
    assert band.gain_for("L") == 3.0


def test_auto_gain_compensates_largest_boost() -> None:
    state = EQState(auto_gain=True)
    state.add_band(freq=100.0, gain=6.0, q=1.0)
    state.add_band(freq=1000.0, gain=-9.0, q=1.0)
    assert state.max_positive_gain() == pytest.approx(6.0)
    assert state.auto_preamp() == pytest.approx(-6.0)
    assert state.effective_preamp() == pytest.approx(-6.0)
    state.preamp = 2.0
    assert state.effective_preamp() == pytest.approx(-4.0)
    state.auto_gain = False
    assert state.effective_preamp() == pytest.approx(2.0)


def test_disabled_and_gainless_bands_do_not_drive_auto_gain() -> None:
    state = EQState()
    band = state.add_band(freq=100.0, gain=12.0)
    assert band is not None
    band.enabled = False
    assert state.max_positive_gain() == 0.0
    state.add_band(freq=8000.0, type=FilterType.HIGH_PASS, gain=12.0, q=0.7)
    assert state.max_positive_gain() == 0.0


def test_band_limit() -> None:
    state = EQState()
    for _ in range(MAX_BANDS):
        assert state.add_band(freq=1000.0) is not None
    assert state.add_band(freq=1000.0) is None
    assert len(state.bands) == MAX_BANDS


def test_graphic_layout_is_iso_and_keeps_neighbouring_gains() -> None:
    state = EQState()
    state.add_band(freq=1000.0, gain=5.0, q=1.0)
    state.apply_graphic(31)
    assert state.view is ViewMode.GRAPHIC
    assert state.graphic_size == 31
    assert len(state.bands) == 31
    assert [band.freq for band in state.sorted_bands()] == list(graphic_centers(31))
    thousand = next(band for band in state.bands if band.freq == 1000.0)
    assert thousand.gain == pytest.approx(5.0)
    assert thousand.q == pytest.approx(graphic_q(31), rel=1e-6)


def test_graphic_sizes_are_ordered_by_frequency() -> None:
    for size in (10, 15, 31):
        centres = graphic_centers(size)
        assert list(centres) == sorted(centres)
        assert len(set(centres)) == size


def test_channel_mode_roles() -> None:
    assert ChannelMode.STEREO.roles == ("linked",)
    assert ChannelMode.LEFT_RIGHT.roles == ("L", "R")
    assert ChannelMode.MID_SIDE.roles == ("M", "S")


def test_state_round_trip() -> None:
    state = EQState(name="Round", preamp=-3.5, auto_gain=False, limiter=True, bypass=True)
    state.add_band(freq=250.0, gain=4.5, q=1.4)
    state.channel_mode = ChannelMode.MID_SIDE
    band = state.bands[0]
    band.set_gain_for("M", 9.0)
    restored = EQState.from_dict(state.to_dict())
    assert restored.name == "Round"
    assert restored.preamp == pytest.approx(-3.5)
    assert restored.auto_gain is False
    assert restored.limiter is True
    assert restored.bypass is True
    assert restored.channel_mode is ChannelMode.MID_SIDE
    assert len(restored.bands) == 1
    assert restored.bands[0].gain_for("M") == pytest.approx(9.0)


def test_from_dict_ignores_broken_entries() -> None:
    state = EQState.from_dict(
        {
            "name": "Broken",
            "bands": [{"freq": 100.0}, "nope", {"freq": "bad"}, {"type": "unknown"}],
            "channel_mode": "nonsense",
            "graphic_size": 99,
        }
    )
    assert state.name == "Broken"
    assert state.channel_mode is ChannelMode.STEREO
    assert state.graphic_size == 10
    # "nope" and the non-numeric freq are dropped; the unknown type falls back
    assert len(state.bands) == 2
    assert state.bands[0].freq == pytest.approx(100.0)
    assert state.bands[1].type is FilterType.PEAKING
    assert state.bands[1].freq == pytest.approx(1000.0)


def test_copy_is_independent() -> None:
    state = EQState()
    state.add_band(freq=100.0)
    clone = state.copy()
    clone.bands[0].freq = 5000.0
    clone.preamp = 6.0
    assert state.bands[0].freq == 100.0
    assert state.preamp == 0.0


def test_clamp_handles_nan() -> None:
    assert clamp(float("nan"), -1.0, 1.0) == -1.0
    assert clamp(5.0, 0.0, 1.0) == 1.0
    assert clamp(-5.0, 0.0, 1.0) == 0.0
