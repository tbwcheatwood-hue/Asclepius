"""AutoEQ / EqualizerAPO text import and export."""

from __future__ import annotations

import pytest

from copper_eq.autoeq import guess_name, parse_autoeq, to_autoeq
from copper_eq.model import EQState, FilterType


def test_parse_parametric_profile(fixture_text) -> None:
    result = parse_autoeq(fixture_text("autoeq_parametric.txt"), name="HD600")
    state = result.state
    assert result.preamp == pytest.approx(-6.2)
    assert state.preamp == pytest.approx(-6.2)
    assert state.auto_gain is False
    assert result.graphic is False
    # the "OFF" filter is skipped
    assert len(state.bands) == 6
    shelf = state.bands[0]
    assert shelf.type is FilterType.LOW_SHELF
    assert shelf.freq == pytest.approx(105.0)
    assert shelf.gain == pytest.approx(6.1)
    assert shelf.q == pytest.approx(0.7)
    peak = state.bands[1]
    assert peak.type is FilterType.PEAKING
    assert peak.freq == pytest.approx(210.0)
    assert peak.q == pytest.approx(2.10)
    assert state.bands[-1].type is FilterType.HIGH_SHELF
    assert any("AutoEQ" in comment for comment in result.comments)


def test_parse_graphic_profile(fixture_text) -> None:
    result = parse_autoeq(fixture_text("autoeq_graphic.txt"), name="Graphic")
    state = result.state
    assert result.graphic is True
    assert result.preamp == pytest.approx(-4.5)
    assert len(state.bands) == 16
    assert all(band.type is FilterType.PEAKING for band in state.bands)
    assert state.bands[0].freq == pytest.approx(20.0)
    assert state.bands[0].gain == pytest.approx(-2.0)
    assert 0.1 <= state.bands[0].q <= 20.0
    assert state.bands[0].q == pytest.approx(state.bands[1].q)


def test_parse_handles_bandwidth_instead_of_q() -> None:
    result = parse_autoeq("Filter 1: ON PK Fc 1000 Hz Gain 3.0 dB BW Oct 1.0")
    assert result.state.bands[0].q == pytest.approx(1.414, abs=0.01)


def test_parse_skips_garbage_without_raising() -> None:
    result = parse_autoeq(
        "this is not a profile\n"
        "Filter 1: ON PK Fc notanumber Hz Gain 3 dB Q 1\n"
        "Filter 2: ON ZZZ Fc 100 Hz Gain 3 dB Q 1\n"
        "Preamp: nonsense dB\n"
        "GraphicEQ: 20 abc; 30 -1.0\n"
    )
    assert result.skipped >= 1
    assert all(isinstance(band.freq, float) for band in result.state.bands)


def test_parse_empty_profile() -> None:
    result = parse_autoeq("")
    assert result.state.bands == []
    assert result.preamp is None


def test_export_parametric_and_reimport(fixture_text) -> None:
    state = parse_autoeq(fixture_text("autoeq_parametric.txt")).state
    text = to_autoeq(state)
    assert text.startswith("Preamp:")
    assert "Filter 1: ON LSC" in text
    assert "Fc 105 Hz" in text
    assert "Gain +6.1 dB" in text
    reread = parse_autoeq(text).state
    assert len(reread.bands) == len(state.bands)
    for original, restored in zip(state.sorted_bands(), reread.sorted_bands(), strict=True):
        assert restored.freq == pytest.approx(original.freq, rel=1e-3)
        assert restored.gain == pytest.approx(original.gain, abs=0.06)
        assert restored.type is original.type


def test_export_graphic_format() -> None:
    state = EQState()
    state.add_band(freq=100.0, gain=3.0)
    state.add_band(freq=1000.0, gain=-2.0)
    text = to_autoeq(state, format="graphic")
    assert "GraphicEQ: 100 +3.0; 1000 -2.0" in text


def test_export_skips_disabled_bands() -> None:
    state = EQState()
    band = state.add_band(freq=100.0, gain=3.0)
    assert band is not None
    band.enabled = False
    assert "Filter" not in to_autoeq(state, format="parametric")


def test_export_uses_requested_role() -> None:
    state = EQState(channel_mode="left_right")
    band = state.add_band(freq=100.0, gain=1.0)
    assert band is not None
    band.set_gain_for("R", 6.0)
    text = to_autoeq(state, role="R")
    assert "Gain +6.0 dB" in text


def test_guess_name() -> None:
    assert guess_name("/tmp/Sennheiser HD600.txt") == "Sennheiser HD600"
    assert guess_name("# My Profile\nFilter 1: ON PK Fc 100 Hz") == "My Profile"
    assert guess_name("") == "Imported"
