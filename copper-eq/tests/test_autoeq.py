"""AutoEQ / EqualizerAPO text import and export."""

from __future__ import annotations

import pytest

from copper_eq.autoeq import (
    AutoEqError,
    guess_name,
    load_state,
    parse_autoeq,
    parse_file,
    to_autoeq,
)
from copper_eq.model import EQState, FilterType


def test_parse_parametric_profile(fixture_text) -> None:
    result = parse_autoeq(fixture_text("autoeq_parametric.txt"), name="HD600")
    state = result.state
    assert result.preamp == pytest.approx(-6.2)
    assert state.preamp == pytest.approx(-6.2)
    assert state.auto_gain is False
    assert result.graphic is False
    assert result.source_format == "parametric"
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


def test_off_filter_is_reported_not_silently_dropped(fixture_text) -> None:
    result = parse_autoeq(fixture_text("autoeq_parametric.txt"))
    assert any("OFF" in warning for warning in result.warnings)
    assert result.errors == []


def test_parse_graphic_profile(fixture_text) -> None:
    result = parse_autoeq(fixture_text("autoeq_graphic.txt"), name="Graphic")
    state = result.state
    assert result.graphic is True
    assert result.source_format == "graphic"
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
    assert len(result.errors) >= 4


def test_errors_carry_line_numbers_and_reason() -> None:
    result = parse_autoeq(
        "# header\n"
        "Filter 1: ON PK Fc 100 Hz Gain 3 dB Q 1\n"
        "Filter 2: ON PK Fc abc Hz Gain 3 dB Q 1\n"
        "Filter 3: SIDEWAYS PK Fc 200 Hz Q 1\n"
    )
    assert any("line 3" in error and "Fc" in error for error in result.errors)
    assert any("line 4" in error for error in result.errors)
    assert len(result.state.bands) == 1


def test_out_of_range_values_are_clamped_with_warnings() -> None:
    result = parse_autoeq(
        "Filter 1: ON PK Fc 5 Hz Gain 60 dB Q 40\n"
        "Filter 2: ON PK Fc 40000 Hz Gain -60 dB Q 0.001\n"
    )
    assert len(result.state.bands) == 2
    assert result.state.bands[0].freq == pytest.approx(20.0)
    assert result.state.bands[0].gain == pytest.approx(24.0)
    assert result.state.bands[0].q == pytest.approx(20.0)
    assert result.state.bands[1].freq == pytest.approx(20000.0)
    assert result.state.bands[1].gain == pytest.approx(-24.0)
    assert any("clamped" in warning for warning in result.warnings)
    assert result.errors == []


def test_strict_mode_rejects_instead_of_clamping() -> None:
    result = parse_autoeq(
        "Filter 1: ON PK Fc 5 Hz Gain 60 dB Q 40\n"
        "Filter 2: ON PK Fc 1000 Hz Gain 3 dB Q 1\n",
        strict=True,
    )
    assert len(result.state.bands) == 1
    assert result.state.bands[0].freq == pytest.approx(1000.0)
    assert any("strict" in error for error in result.errors)


def test_parse_handles_crlf_bom_and_comments() -> None:
    text = (
        "\ufeff# BOM + CRLF profile\r\n"
        "// slash comment\r\n"
        "; semicolon comment\r\n"
        "\r\n"
        "Preamp: -3.0 dB\r\n"
        "Filter 1: ON PK Fc 1000 Hz Gain 2.5 dB Q 1.20\r\n"
    )
    result = parse_autoeq(text)
    assert result.preamp == pytest.approx(-3.0)
    assert len(result.state.bands) == 1
    assert result.state.bands[0].freq == pytest.approx(1000.0)
    assert result.errors == []


def test_graphic_accepts_commas_and_multiple_lines() -> None:
    text = (
        "GraphicEQ: 100 +3.0, 200 +1.0\n"
        "GraphicEQ: 400 -1.0; 800 -3.0\n"
    )
    result = parse_autoeq(text)
    assert [round(band.freq) for band in result.state.bands] == [100, 200, 400, 800]
    assert result.state.bands[0].gain == pytest.approx(3.0)


def test_graphic_snaps_to_iso_layout() -> None:
    points = " ".join(f"{f} {g}" for f, g in zip(
        (20, 25, 31, 40, 50, 63, 80, 100, 125, 160, 200, 250, 315, 400, 500, 630),
        (-3, -3, -2, -2, -1, -1, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4),
        strict=True,
    ))
    result = parse_autoeq(f"GraphicEQ: {points}", snap_to_iso=10)
    assert len(result.state.bands) == 10
    assert [round(band.freq, 1) for band in result.state.bands][:3] == [31.5, 63.0, 125.0]
    assert any("ISO" in warning for warning in result.warnings)
    # interpolated, monotonic gain
    gains = [band.gain for band in result.state.bands]
    assert gains == sorted(gains)


def test_unsupported_iso_layout_falls_back() -> None:
    result = parse_autoeq("GraphicEQ: 100 0.0; 200 1.0", snap_to_iso=7)
    assert len(result.state.bands) == 2
    assert any("ISO" in warning for warning in result.warnings)


def test_shelf_slope_s_is_converted_to_q() -> None:
    result = parse_autoeq("Filter 1: ON LSC Fc 100 Hz Gain 4 dB S 1.0")
    assert result.state.bands[0].q == pytest.approx(0.7071, abs=0.01)
    assert any("approximated" in warning for warning in result.warnings)


def test_gain_is_ignored_for_cut_filters() -> None:
    result = parse_autoeq("Filter 1: ON LPQ Fc 80 Hz Gain 6 dB Q 0.7")
    assert result.state.bands[0].gain == pytest.approx(0.0)
    assert any("ignored" in warning for warning in result.warnings)


def test_parse_empty_profile() -> None:
    result = parse_autoeq("")
    assert result.state.bands == []
    assert result.preamp is None
    assert result.ok is False


def test_load_state_helper() -> None:
    state = load_state("Filter 1: ON PK Fc 1000 Hz Gain 3 dB Q 1", name="Loaded")
    assert state.name == "Loaded"
    assert len(state.bands) == 1
    with pytest.raises(AutoEqError):
        load_state("nothing useful here")
    with pytest.raises(AutoEqError):
        load_state("")


def test_parse_file_tolerates_invalid_utf8(tmp_path) -> None:
    path = tmp_path / "broken.txt"
    path.write_bytes(b"# caf\xe9\nFilter 1: ON PK Fc 500 Hz Gain 2 dB Q 1\n")
    result = parse_file(path)
    assert len(result.state.bands) == 1
    assert result.state.bands[0].freq == pytest.approx(500.0)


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
        assert restored.q == pytest.approx(original.q, abs=0.01)


def test_round_trip_all_filter_types() -> None:
    state = EQState(auto_gain=False)
    for kind, freq, gain, q in (
        (FilterType.HIGH_PASS, 35.0, 0.0, 0.707),
        (FilterType.NOTCH, 55.0, 0.0, 6.0),
        (FilterType.BAND_PASS, 1200.0, 0.0, 2.5),
        (FilterType.HIGH_SHELF, 9000.0, -3.5, 0.8),
    ):
        band = state.add_band(type=kind, freq=freq, gain=gain, q=q)
        assert band is not None
    restored = parse_autoeq(to_autoeq(state)).state
    assert len(restored.bands) == 4
    for original, copy in zip(state.sorted_bands(), restored.sorted_bands(), strict=True):
        assert copy.type is original.type
        assert copy.freq == pytest.approx(original.freq, rel=1e-3)
        assert copy.q == pytest.approx(original.q, abs=0.01)


def test_export_graphic_format() -> None:
    state = EQState()
    state.add_band(freq=100.0, gain=3.0)
    state.add_band(freq=1000.0, gain=-2.0)
    text = to_autoeq(state, format="graphic")
    assert "GraphicEQ: 100 +3.0; 1000 -2.0" in text


def test_graphic_round_trip() -> None:
    state = EQState(auto_gain=False)
    for freq, gain in ((63.0, -2.0), (250.0, 1.5), (4000.0, 3.0)):
        state.add_band(freq=freq, gain=gain)
    text = to_autoeq(state, format="graphic")
    restored = parse_autoeq(text).state
    assert [round(band.freq) for band in restored.bands] == [63, 250, 4000]
    assert [round(band.gain, 1) for band in restored.bands] == [-2.0, 1.5, 3.0]


def test_export_reports_lossy_details() -> None:
    state = EQState(auto_gain=False)
    band = state.add_band(freq=80.0, gain=0.0)
    assert band is not None
    band.type = FilterType.LOW_PASS
    band.slope = 24
    band.q = 0.707
    band.enabled = False
    warnings: list[str] = []
    to_autoeq(state, warnings=warnings)
    assert any("disabled" in warning for warning in warnings)
    band.enabled = True
    warnings.clear()
    to_autoeq(state, warnings=warnings)
    assert any("12 dB/oct" in warning for warning in warnings)


def test_export_skips_disabled_bands() -> None:
    state = EQState()
    band = state.add_band(freq=100.0, gain=3.0)
    assert band is not None
    band.enabled = False
    assert "Filter" not in to_autoeq(state, format="parametric")


def test_export_rejects_unknown_format() -> None:
    with pytest.raises(ValueError):
        to_autoeq(EQState(), format="csv")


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
