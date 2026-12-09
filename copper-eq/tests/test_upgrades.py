"""Regression tests for the reliability, DSP-validation and settings upgrades."""

from __future__ import annotations

import json
from collections.abc import Sequence

import pytest

from copper_eq.dsp import biquad, filter_chain
from copper_eq.dsp.controller import CommandResult, PipeWireController
from copper_eq.model import (
    LIMITER_DB_MAX,
    LIMITER_DB_MIN,
    Band,
    EQState,
    FilterType,
    db_to_linear,
    snap_frequency,
)
from copper_eq.settings import Settings, load_settings, save_settings


# --------------------------------------------------------------------------- #
# model
# --------------------------------------------------------------------------- #
def test_snap_frequency_lands_on_the_grid() -> None:
    assert snap_frequency(1000.0) == pytest.approx(1000.0)
    assert snap_frequency(1010.0) == pytest.approx(1000.0)
    snapped = snap_frequency(1234.0)
    assert abs(1000.0 * 2.0 ** (round(__import__("math").log2(snapped / 1000.0) * 24) / 24) - snapped) < 1e-6
    assert snap_frequency(5.0) == pytest.approx(20.0)
    assert snap_frequency(30_000.0) == pytest.approx(20_000.0)


def test_limiter_threshold_is_clamped_and_round_trips() -> None:
    state = EQState(limiter=True, limiter_threshold=-6.0)
    assert state.limiter_threshold == pytest.approx(-6.0)
    state.limiter_threshold = 12.0
    assert state.to_dict()["limiter_threshold"] == pytest.approx(LIMITER_DB_MAX)
    state.limiter_threshold = -80.0
    assert state.to_dict()["limiter_threshold"] == pytest.approx(LIMITER_DB_MIN)
    restored = EQState.from_dict(state.to_dict())
    assert restored.limiter_threshold == pytest.approx(LIMITER_DB_MIN)


def test_band_reset_is_neutral_but_keeps_type_and_position() -> None:
    band = Band(type=FilterType.HIGH_PASS, freq=80.0, gain=9.0, q=4.0, slope=24)
    band.reset(freq=80.0)
    assert band.type is FilterType.HIGH_PASS
    assert band.freq == pytest.approx(80.0)
    assert band.gain == pytest.approx(0.0)
    assert band.q == pytest.approx(0.707)


# --------------------------------------------------------------------------- #
# filter chain
# --------------------------------------------------------------------------- #
def test_limiter_threshold_reaches_configuration_and_live_controls() -> None:
    state = EQState(limiter=True, limiter_threshold=-6.0)
    conf = filter_chain.render_conf(state, target_sink="alsa_output.test")
    ceiling = db_to_linear(-6.0)
    assert f'"Max" = {ceiling:.9g}' in conf
    assert f'"Min" = {-ceiling:.9g}' in conf
    live = dict((f"{name}:{control}", value) for name, control, value in filter_chain.live_parameters(state))
    assert live["lim:Max"] == pytest.approx(ceiling)
    assert live["lim:Min"] == pytest.approx(-ceiling)


def test_limiter_off_opens_the_clamp() -> None:
    state = EQState(limiter=False, limiter_threshold=-12.0)
    live = dict((f"{name}:{control}", value) for name, control, value in filter_chain.live_parameters(state))
    assert live["lim:Max"] == pytest.approx(filter_chain.LIMITER_OPEN)


def test_validate_conf_text_accepts_generated_config() -> None:
    state = EQState()
    state.add_band(freq=100.0, gain=3.0)
    state.add_band(type=FilterType.LOW_PASS, freq=60.0, slope=24)
    text = filter_chain.render_conf(state, target_sink="alsa_output.test")
    assert filter_chain.validate_conf_text(text) == []


def test_validate_conf_text_catches_broken_graphs() -> None:
    good = filter_chain.render_conf(EQState(bands=[]), target_sink="alsa_output.test")
    assert "link references unknown node" in " ".join(
        filter_chain.validate_conf_text(good.replace('"c:Out"', '"ghost:Out"'))
    )
    assert "non-finite" in " ".join(
        filter_chain.validate_conf_text(good.replace("audio.channels = 2", "audio.channels = nan"))
    )
    assert "unbalanced" in " ".join(filter_chain.validate_conf_text(good[:-3]))


def test_write_conf_refuses_invalid_configuration(paths, monkeypatch) -> None:
    controller = PipeWireController(paths, lambda args, timeout: CommandResult(True, "ok"))
    monkeypatch.setattr(filter_chain, "render_conf", lambda *args, **kwargs: "context.modules = [ {")
    result = controller.write_conf(EQState())
    assert not result.ok
    assert "invalid configuration" in result.error
    assert not paths.chain_conf.exists()


# --------------------------------------------------------------------------- #
# biquad stability
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("kind", list(FilterType))
def test_every_filter_type_is_stable_for_extremes(kind: FilterType) -> None:
    for freq, gain, q, slope in ((20.0, 24.0, 20.0, 6), (20_000.0, -24.0, 0.1, 24), (1000.0, 0.0, 1.0, 12)):
        band = Band(type=kind, freq=freq, gain=gain, q=q, slope=slope)
        assert biquad.band_stability(band) == [], (kind, freq, gain, q, slope)


def test_validate_section_flags_unstable_and_non_finite() -> None:
    unstable = biquad.Biquad(1.0, 0.0, 0.0, 1.0, -2.0, 1.0)
    assert not biquad.is_stable(unstable)
    assert any("unstable" in problem for problem in biquad.validate_section(unstable))
    broken = biquad.Biquad(float("nan"), 0.0, 0.0, 1.0, 0.0, 0.0)
    assert any("non-finite" in problem for problem in biquad.validate_section(broken))
    assert biquad.pole_radius(biquad.peaking(1000.0, 6.0, 1.0)) < 1.0


# --------------------------------------------------------------------------- #
# controller reliability
# --------------------------------------------------------------------------- #
def test_restart_is_refused_after_repeated_failures(paths) -> None:
    def failing(_args: Sequence[str], _timeout: float) -> CommandResult:
        return CommandResult(False, "", "systemctl failed")

    controller = PipeWireController(paths, failing)
    for _ in range(3):
        assert not controller.restart_chain().ok
    refused = controller.restart_chain()
    assert not refused.ok
    assert "refusing to restart" in refused.error


def test_ensure_routing_releases_a_dead_chain(paths) -> None:
    calls: list[list[str]] = []

    def runner(args: Sequence[str], timeout: float) -> CommandResult:
        call = [str(part) for part in args]
        calls.append(call)
        if call[:1] == ["pw-dump"]:
            return CommandResult(True, json.dumps([]))
        if call[:2] == ["pactl", "get-default-sink"]:
            return CommandResult(True, filter_chain.SINK_NODE_NAME + "\n")
        return CommandResult(True, "ok")

    controller = PipeWireController(paths, runner)
    steps = controller.ensure_routing("alsa_output.hw")
    assert steps
    assert any("set-default-sink alsa_output.hw" in " ".join(call) for call in calls)


def test_ensure_routing_is_silent_when_healthy(paths) -> None:
    from tests.test_controller import RecordingRunner

    runner = RecordingRunner()
    controller = PipeWireController(paths, runner)
    assert controller.ensure_routing() == []


# --------------------------------------------------------------------------- #
# settings
# --------------------------------------------------------------------------- #
def test_settings_persist_and_clamp_new_fields(tmp_path) -> None:
    settings = Settings(
        snap_frequency=True,
        meter_decay=900.0,
        meter_hold=-3.0,
        spectrum_floor=-500.0,
        minimize_to_tray=True,
        restore_on_start=False,
    )
    settings.meter_decay = min(60.0, max(3.0, settings.meter_decay))
    path = tmp_path / "settings.json"
    save_settings(path, settings)
    loaded = load_settings(path)
    assert loaded.snap_frequency is True
    assert loaded.minimize_to_tray is True
    assert loaded.restore_on_start is False
    assert loaded.meter_decay == pytest.approx(60.0)
    assert loaded.meter_hold == pytest.approx(0.0)
    assert loaded.spectrum_floor == pytest.approx(-140.0)


def test_settings_tolerate_corrupt_and_hostile_values(tmp_path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("{not json", encoding="utf-8")
    assert load_settings(path).meter_decay == pytest.approx(20.0)
    path.write_text(json.dumps({"meter_decay": "loud", "last_rate": 0, "device_presets": [1]}))
    loaded = load_settings(path)
    assert loaded.meter_decay == pytest.approx(20.0)
    assert loaded.last_rate == 48000
    assert loaded.device_presets == {}
