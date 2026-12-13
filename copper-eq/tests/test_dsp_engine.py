"""DSP engine: live control ports, topology reloads and the optional stages.

These tests pin the two speed classes of the filter chain:

* live edits (gain, frequency, Q, preamp, bypass, limiter ceiling, delay,
  polarity, loudness level, convolver wet/trim) must be reachable with a single
  batched ``Props`` write,
* topology edits (band count/type/slope, channel mode, convolver enable/IR,
  loudness enable/shelf frequencies) must ask for a config rewrite and a
  service restart.

No PipeWire is needed: the controller runs against a fake ``run_command``.
"""

from __future__ import annotations

import json
import math
import wave
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pytest

from copper_eq.dsp import biquad, filter_chain
from copper_eq.dsp.controller import CommandResult, PipeWireController
from copper_eq.model import (
    DELAY_MS_MAX,
    Band,
    ChannelMode,
    EQState,
    FilterType,
    db_to_linear,
    inspect_ir_file,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "pw_dump.json"


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def write_ir(path: Path, *, rate: int = 48_000, channels: int = 1, frames: int = 480) -> Path:
    """Write a tiny, valid one-channel impulse response."""
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x01" * frames * channels)
    return path


class FakeRunner:
    """Fake ``run_command``: canned pw-dump, records every argv and never fails."""

    def __init__(
        self,
        *,
        dump: object | None = None,
        wpctl: str | None = None,
        pactl_volume: str = "",
        default_sink: str = "alsa_output.test",
    ) -> None:
        self.calls: list[list[str]] = []
        self.dump = dump if dump is not None else json.loads(FIXTURE.read_text())
        self.wpctl = wpctl
        self.pactl_volume = pactl_volume
        self.default_sink = default_sink

    def __call__(self, args: Sequence[str], timeout: float) -> CommandResult:
        call = [str(part) for part in args]
        self.calls.append(call)
        if call[:1] == ["pw-dump"]:
            return CommandResult(True, json.dumps(self.dump))
        if call[:1] == ["wpctl"]:
            if self.wpctl is None:
                return CommandResult(False, "", "wpctl not available")
            return CommandResult(True, self.wpctl)
        if call[:2] == ["pactl", "get-default-sink"]:
            return CommandResult(True, self.default_sink + "\n")
        if call[:2] == ["pactl", "get-sink-volume"]:
            if not self.pactl_volume:
                return CommandResult(False, "", "no volume")
            return CommandResult(True, self.pactl_volume)
        return CommandResult(True, "ok")

    def commands(self, first: str) -> list[list[str]]:
        return [call for call in self.calls if call[:1] == [first]]


def live_map(state: EQState, rate: int = 48_000) -> dict[tuple[str, str], float]:
    return {
        (node, control): value
        for node, control, value in filter_chain.live_parameters(state, rate=rate)
    }


def graph_labels(state: EQState) -> set[str]:
    return {node.label for node in filter_chain.build_graph(state).nodes}


def _assert_links_exist(graph: filter_chain.GraphSpec) -> None:
    ports = graph.ports()
    for output, sink in graph.links:
        assert output in ports, f"missing output port {output}"
        assert sink in ports, f"missing input port {sink}"
    names = [node.name for node in graph.nodes]
    assert len(names) == len(set(names)), "node names must be unique"


# --------------------------------------------------------------------------- #
# live control coverage
# --------------------------------------------------------------------------- #
def test_live_parameters_cover_delay_polarity_and_convolver_mixer() -> None:
    state = EQState(channel_mode=ChannelMode.LEFT_RIGHT, auto_gain=False)
    state.delay_l_ms = 1.5
    state.delay_r_ms = 0.25
    state.polarity_r = True
    values = live_map(state)

    # PipeWire's delay port takes seconds, not samples
    assert values[("dly_L", filter_chain.DELAY_CONTROL)] == pytest.approx(0.0015)
    assert values[("dly_R", filter_chain.DELAY_CONTROL)] == pytest.approx(0.00025)
    # polarity is a tap select: mixer gains stay in [0, 1] because PipeWire
    # clamps a negative gain to 0 (which would mute the channel instead)
    assert values[("pol_L", "Gain 1")] == pytest.approx(1.0)
    assert values[("pol_L", "Gain 2")] == pytest.approx(0.0)
    assert values[("pol_R", "Gain 1")] == pytest.approx(0.0)
    assert values[("pol_R", "Gain 2")] == pytest.approx(1.0)
    # convolver off: the mixer is a straight wire
    assert values[("cv_L", "Gain 1")] == pytest.approx(1.0)
    assert values[("cv_L", "Gain 2")] == pytest.approx(0.0)


def test_live_parameters_cover_mid_side_roles() -> None:
    state = EQState(channel_mode=ChannelMode.MID_SIDE)
    values = live_map(state)
    for suffix in ("_M", "_S"):
        assert (f"dly{suffix}", filter_chain.DELAY_CONTROL) in values
        assert (f"pol{suffix}", "Gain 2") in values
        assert (f"cv{suffix}", "Gain 1") in values


def test_live_parameters_cover_the_loudness_stage() -> None:
    state = EQState()
    state.loudness.enabled = True
    state.loudness.reference_spl = 80.0
    state.loudness.volume_percent = 40.0
    values = live_map(state)
    assert values[("lc_ls", "Gain")] > 0.0
    assert values[("lc_hs", "Gain")] > 0.0
    assert values[("lc_ls", "Freq")] == pytest.approx(state.loudness.low_shelf_hz)
    # disabled: no controls, because the nodes are not in the graph
    state.loudness.enabled = False
    assert not any(node.startswith("lc_") for node, _control in live_map(state))


def test_loudness_gains_are_capped_and_reference_is_neutral() -> None:
    state = EQState()
    state.loudness.enabled = True
    state.loudness.reference_spl = 80.0
    state.loudness.volume_percent = 100.0
    low, high = state.loudness_gains()
    assert low == pytest.approx(0.0, abs=0.2)
    assert high == pytest.approx(0.0, abs=0.2)
    state.loudness.volume_percent = 1.0
    low, high = state.loudness_gains()
    assert 0.0 < low <= state.loudness.max_boost_db
    assert 0.0 < high <= state.loudness.max_boost_db
    state.loudness.amount = 0.0
    assert state.loudness_gains() == (0.0, 0.0)


# --------------------------------------------------------------------------- #
# convolver slot
# --------------------------------------------------------------------------- #
def test_convolver_stage_appears_only_with_a_valid_ir(tmp_path) -> None:
    state = EQState()
    assert "convolver" not in graph_labels(state)

    state.convolver.enabled = True
    assert "convolver" not in graph_labels(state)  # no file yet
    assert state.convolver.validate()

    missing = tmp_path / "missing.wav"
    state.convolver.ir_path = str(missing)
    assert "convolver" not in graph_labels(state)

    ir = write_ir(tmp_path / "room.wav")
    state.convolver.ir_path = str(ir)
    graph = filter_chain.build_graph(state)
    _assert_links_exist(graph)
    assert "convolver" in {node.label for node in graph.nodes}
    node = graph.node("cvn")
    assert node is not None
    assert node.config is not None
    assert node.config["filename"] == str(ir)
    assert node.config["blocksize"] == filter_chain.CONVOLVER_BLOCKSIZE


def test_convolver_mix_is_live_and_trim_applies_to_the_wet_path(tmp_path) -> None:
    state = EQState()
    state.convolver = state.convolver.__class__(
        enabled=True, ir_path=str(write_ir(tmp_path / "ir.wav")), gain_db=6.0, wet=0.5
    )
    wet, dry = filter_chain.convolver_mix(state)
    assert wet == pytest.approx(0.5 * db_to_linear(6.0))
    assert dry == pytest.approx(0.5)
    values = live_map(state)
    assert values[("cv", "Gain 1")] == pytest.approx(wet)
    assert values[("cv", "Gain 2")] == pytest.approx(dry)

    # changing the mix must not be a topology change
    changed = state.copy()
    changed.convolver.wet = 0.9
    changed.convolver.gain_db = -3.0
    assert filter_chain.needs_reload(state, changed) is False

    # enabling it or swapping the file must be
    enabled = state.copy()
    enabled.convolver.enabled = False
    assert filter_chain.needs_reload(state, enabled) is True
    swapped = state.copy()
    swapped.convolver.ir_path = str(write_ir(tmp_path / "other.wav"))
    assert filter_chain.needs_reload(state, swapped) is True


def test_convolver_rejects_non_wave_files(tmp_path) -> None:
    bogus = tmp_path / "not_audio.wav"
    bogus.write_bytes(b"RIFF....nonsense")
    state = EQState()
    state.convolver.enabled = True
    state.convolver.ir_path = str(bogus)
    problems = state.convolver.validate()
    assert problems and "cannot read" in problems[0]
    assert "convolver" not in graph_labels(state)


def test_render_conf_renders_the_convolver_config(tmp_path) -> None:
    ir = write_ir(tmp_path / "headphones.wav")
    state = EQState()
    state.convolver.enabled = True
    state.convolver.ir_path = str(ir)
    text = filter_chain.render_conf(state, target_sink="alsa_output.test")
    assert "label = convolver" in text
    assert f'filename = "{ir}"' in text
    assert "blocksize = 256" in text
    assert filter_chain.validate_conf_text(text) == []


def test_validate_conf_text_flags_a_missing_ir(tmp_path) -> None:
    ir = write_ir(tmp_path / "gone.wav")
    state = EQState()
    state.convolver.enabled = True
    state.convolver.ir_path = str(ir)
    text = filter_chain.render_conf(state)
    ir.unlink()
    problems = filter_chain.validate_conf_text(text)
    assert any("impulse response not found" in problem for problem in problems)


# --------------------------------------------------------------------------- #
# bypass, limiter and delay
# --------------------------------------------------------------------------- #
def test_bypass_match_scales_the_dry_gain() -> None:
    state = EQState(bypass=True, auto_gain=False)
    state.bypass_match_db = -6.0
    values = live_map(state)
    assert values[("out", "Gain 1")] == pytest.approx(0.0)
    assert values[("out", "Gain 2")] == pytest.approx(db_to_linear(-6.0))
    graph = filter_chain.build_graph(state)
    out = graph.node("out")
    assert out is not None
    assert out.control["Gain 2"] == pytest.approx(db_to_linear(-6.0))


def test_limiter_ceiling_stays_live() -> None:
    state = EQState(limiter=True, limiter_threshold=-0.3)
    values = live_map(state)
    ceiling = db_to_linear(-0.3)
    assert values[("lim", "Max")] == pytest.approx(ceiling)
    assert values[("lim", "Min")] == pytest.approx(-ceiling)
    state.limiter = False
    assert live_map(state)[("lim", "Max")] == pytest.approx(filter_chain.LIMITER_OPEN)
    assert pytest.approx(-0.3) == filter_chain.DEFAULT_CEILING_DB


def test_delay_node_carries_the_config_pipewire_requires() -> None:
    # The builtin delay filter refuses to instantiate without a config section,
    # and that error takes the whole graph down: every control stays at 0 and the
    # chain outputs silence.  Regression guard for exactly that failure.
    state = EQState(auto_gain=False)
    text = filter_chain.render_conf(state)
    delay = next(node for node in filter_chain.build_graph(state).nodes if node.label == "delay")
    assert delay.config == {"max-delay": filter_chain.DELAY_MAX_SECONDS}
    assert f"config = {{ max-delay = {filter_chain.DELAY_MAX_SECONDS} }}" in text
    assert filter_chain.DELAY_MAX_SECONDS * 1000.0 >= DELAY_MS_MAX
    assert filter_chain.validate_conf_text(text) == []

    broken = text.replace(
        f"config = {{ max-delay = {filter_chain.DELAY_MAX_SECONDS} }}\n", ""
    )
    assert any("delay node" in problem for problem in filter_chain.validate_conf_text(broken))


def test_polarity_inverts_with_an_invert_stage_not_a_negative_gain() -> None:
    # PipeWire clamps mixer gains to [0, 1], so a -1.0 "Gain 1" mutes the channel
    # instead of inverting it.  The invert stage is the fixed -1; the mixer only
    # selects between the plain and the inverted tap, and stays in range.
    state = EQState(auto_gain=False, channel_mode=ChannelMode.LEFT_RIGHT)
    state.polarity_l = True
    graph = filter_chain.build_graph(state)
    invert = graph.node("inv_L")
    assert invert is not None and invert.label == "invert"
    assert graph.node("pol_L").control == filter_chain.polarity_mix(True)
    assert graph.node("pol_L").control == {"Gain 1": 0.0, "Gain 2": 1.0}
    text = filter_chain.render_conf(state)
    assert filter_chain.validate_conf_text(text) == []

    broken = text.replace('"Gain 1" = 0.0 "Gain 2" = 1.0', '"Gain 1" = -1.0 "Gain 2" = 0.0')
    assert any("negative gain" in problem for problem in filter_chain.validate_conf_text(broken))


def test_delay_and_polarity_are_live_only() -> None:
    state = EQState()
    changed = state.copy()
    changed.delay_l_ms = 12.0
    changed.polarity_l = True
    assert filter_chain.needs_reload(state, changed) is False
    assert live_map(changed)[("dly", filter_chain.DELAY_CONTROL)] == pytest.approx(0.012)
    assert live_map(changed)[("pol", "Gain 1")] == pytest.approx(0.0)
    assert live_map(changed)[("pol", "Gain 2")] == pytest.approx(1.0)


# --------------------------------------------------------------------------- #
# needs_reload matrix
# --------------------------------------------------------------------------- #
def _base_state() -> EQState:
    state = EQState(auto_gain=False, preamp=-3.0)
    state.add_band(freq=100.0, gain=3.0, q=0.7)
    state.add_band(type=FilterType.LOW_SHELF, freq=80.0, gain=-2.0, q=0.7)
    return state


def test_live_edits_never_reload() -> None:
    state = _base_state()
    for mutate in (
        lambda s: setattr(s.bands[0], "gain", 12.0),
        lambda s: setattr(s.bands[0], "freq", 400.0),
        lambda s: setattr(s.bands[0], "q", 5.0),
        lambda s: setattr(s, "preamp", 6.0),
        lambda s: setattr(s, "bypass", True),
        lambda s: setattr(s, "bypass_match_db", -3.0),
        lambda s: setattr(s, "limiter", True),
        lambda s: setattr(s, "limiter_threshold", -6.0),
        lambda s: setattr(s, "delay_l_ms", 4.0),
        lambda s: setattr(s, "polarity_l", True),
        lambda s: setattr(s.loudness, "volume_percent", 20.0),
        lambda s: setattr(s.loudness, "amount", 0.5),
        lambda s: setattr(s.loudness, "reference_spl", 70.0),
        lambda s: setattr(s.convolver, "wet", 0.25),
    ):
        changed = state.copy()
        mutate(changed)
        assert filter_chain.needs_reload(state, changed) is False, mutate


def test_topology_edits_always_reload(tmp_path) -> None:
    state = _base_state()
    typed = state.copy()
    typed.bands[0].type = FilterType.NOTCH
    assert filter_chain.needs_reload(state, typed) is True

    added = state.copy()
    added.add_band(freq=5000.0)
    assert filter_chain.needs_reload(state, added) is True

    slope = state.copy()
    lowpass = slope.add_band(type=FilterType.LOW_PASS, freq=60.0, slope=24)
    assert lowpass is not None
    steeper = slope.copy()
    steeper.band(lowpass.id).slope = 12
    assert filter_chain.needs_reload(slope, steeper) is True

    mode = state.copy()
    mode.channel_mode = ChannelMode.MID_SIDE
    assert filter_chain.needs_reload(state, mode) is True

    loud = state.copy()
    loud.loudness.enabled = True
    assert filter_chain.needs_reload(state, loud) is True

    shelf = state.copy()
    shelf.loudness.enabled = True
    moved = shelf.copy()
    moved.loudness.low_shelf_hz = 180.0
    assert filter_chain.needs_reload(shelf, moved) is True

    conv = state.copy()
    conv.convolver.enabled = True
    conv.convolver.ir_path = str(write_ir(tmp_path / "ir.wav"))
    assert filter_chain.needs_reload(state, conv) is True


# --------------------------------------------------------------------------- #
# auto-preamp maths
# --------------------------------------------------------------------------- #
def test_composite_peak_exceeds_the_largest_single_boost() -> None:
    single = EQState(auto_gain=False)
    single.add_band(freq=100.0, gain=6.0, q=1.0)
    one = biquad.composite_max_gain_db(single)

    stacked = EQState(auto_gain=False)
    stacked.add_band(freq=100.0, gain=6.0, q=1.0)
    stacked.add_band(freq=103.0, gain=6.0, q=1.0)
    both = biquad.composite_max_gain_db(stacked)

    assert one == pytest.approx(6.0, abs=0.05)
    assert both > max(band.gain for band in stacked.bands)
    assert both > one


def test_composite_peak_is_zero_for_empty_and_bypassed_states() -> None:
    assert biquad.composite_max_gain_db(EQState()) == 0.0
    bypassed = EQState(bypass=True)
    bypassed.add_band(freq=100.0, gain=12.0)
    assert biquad.composite_max_gain_db(bypassed) == 0.0
    assert EQState().max_composite_gain_db() == 0.0


def test_composite_peak_stays_finite_for_extreme_bands() -> None:
    state = EQState(auto_gain=False)
    for kind in FilterType:
        state.add_band(type=kind, freq=20_000.0, gain=24.0, q=20.0, slope=24)
    value = biquad.composite_max_gain_db(state)
    assert math.isfinite(value)
    assert value > 0.0


def test_auto_preamp_lock_freezes_the_value() -> None:
    state = EQState()
    state.add_band(freq=100.0, gain=6.0, q=1.0)
    unlocked = state.auto_preamp()
    assert unlocked == pytest.approx(-6.0, abs=0.06)
    locked = state.lock_auto_preamp()
    assert locked == pytest.approx(unlocked)
    state.add_band(freq=200.0, gain=12.0, q=1.0)
    assert state.auto_preamp() == pytest.approx(locked)
    state.unlock_auto_preamp()
    assert state.auto_preamp() < locked


# --------------------------------------------------------------------------- #
# phase and group delay
# --------------------------------------------------------------------------- #
def test_phase_and_group_delay_are_finite_and_smooth() -> None:
    state = EQState(auto_gain=False)
    state.add_band(type=FilterType.LOW_PASS, freq=120.0, q=0.7, slope=24)
    state.add_band(freq=3000.0, gain=-6.0, q=1.2)
    freqs = biquad.response_grid(48_000)

    phase = biquad.phase_response_deg(state, freqs)
    delay = biquad.group_delay_ms(state, freqs)
    assert phase.shape == freqs.shape
    assert np.all(np.isfinite(phase))
    assert np.all(np.isfinite(delay))
    # unwrapped: no 360 degree jumps between adjacent points
    assert np.max(np.abs(np.diff(phase))) < 180.0
    # a 24 dB/oct low pass at 120 Hz is not instantaneous
    low_band = biquad.group_delay_ms(state, np.array([100.0]))
    assert low_band[0] > 0.0


def test_phase_and_group_delay_are_zero_when_flat() -> None:
    state = EQState(auto_gain=False)
    freqs = np.array([100.0, 1000.0, 8000.0])
    assert biquad.phase_response_deg(state, freqs) == pytest.approx([0.0, 0.0, 0.0])
    assert biquad.group_delay_ms(state, freqs) == pytest.approx([0.0, 0.0, 0.0], abs=1e-3)


def test_composite_response_includes_the_preamp() -> None:
    state = EQState(auto_gain=False, preamp=-6.0)
    state.add_band(freq=1000.0, gain=6.0, q=1.0)
    value = biquad.composite_response_db(state, np.array([1000.0]))[0]
    assert value == pytest.approx(0.0, abs=0.05)


# --------------------------------------------------------------------------- #
# controller: live writes and sink volume
# --------------------------------------------------------------------------- #
def test_apply_live_is_a_single_batched_write(paths) -> None:
    runner = FakeRunner()
    controller = PipeWireController(paths, runner)
    state = _base_state()
    result = controller.apply_live(state)
    assert result.ok
    writes = runner.commands("pw-cli")
    assert len(writes) == 1
    body = writes[0][-1]
    assert '"pre:Gain 1"' in body
    assert '"lim:Max"' in body
    assert '"out:Gain 1"' in body
    assert '"dly:Delay (s)"' in body
    assert '"pol:Gain 1"' in body
    assert '"pol:Gain 2"' in body
    assert '"cv:Gain 1"' in body
    # a slider drag must never rewrite the config or restart the service
    assert not runner.commands("systemctl")
    assert not paths.chain_conf.exists()


def test_apply_live_partial_writes_only_the_given_controls(paths) -> None:
    runner = FakeRunner()
    controller = PipeWireController(paths, runner)
    result = controller.apply_live_partial([("b1", "Gain", 3.5)])
    assert result.ok
    writes = runner.commands("pw-cli")
    assert len(writes) == 1
    assert writes[0][-1] == '{ params = [ "b1:Gain" 3.5 ] }'
    assert not paths.chain_conf.exists()
    assert not runner.commands("systemctl")


def test_apply_live_reports_a_stopped_chain(paths) -> None:
    runner = FakeRunner(dump=[])
    controller = PipeWireController(paths, runner)
    result = controller.apply_live(EQState())
    assert not result.ok
    assert "not running" in result.error
    # nothing to update is still a success
    running = PipeWireController(paths, FakeRunner())
    assert running.apply_live_partial([]).ok


def test_sink_volume_percent_parses_wpctl(paths) -> None:
    controller = PipeWireController(paths, FakeRunner(wpctl="Volume: 0.42\n"))
    assert controller.sink_volume_percent() == pytest.approx(42.0)


def test_sink_volume_percent_clamps_and_falls_back(paths) -> None:
    loud = PipeWireController(paths, FakeRunner(wpctl="Volume: 2.00 [MUTED]\n"))
    assert loud.sink_volume_percent() == pytest.approx(150.0)

    pactl = FakeRunner(
        pactl_volume=(
            "Sink #0\n"
            "\tVolume: front-left: 32768 /  50% / -18.06 dB,   front-right: 32768 /  50% / -18.06 dB\n"
        )
    )
    fallback = PipeWireController(paths, pactl)
    assert fallback.sink_volume_percent() == pytest.approx(50.0)

    nothing = PipeWireController(paths, FakeRunner(wpctl=None, pactl_volume=""))
    assert nothing.sink_volume_percent() == pytest.approx(100.0)


# --------------------------------------------------------------------------- #
# graph shape after the new stages
# --------------------------------------------------------------------------- #
def test_chain_order_is_stable_and_ends_in_the_output_mixer() -> None:
    state = _base_state()
    state.loudness.enabled = True
    graph = filter_chain.build_graph(state)
    _assert_links_exist(graph)
    labels = [node.label for node in graph.nodes]
    assert labels[0] == "copy"
    assert labels[-1] == "mixer"
    # loudness sits between the bands and the limiter
    assert labels.index("bq_lowshelf") < labels.index("clamp")
    order = [node.name for node in graph.nodes]
    assert order.index("lim") < order.index("cv") < order.index("dly")
    assert order.index("dly") < order.index("inv") < order.index("pol") < order.index("out")


def test_left_right_graph_keeps_both_chains_consistent() -> None:
    state = _base_state()
    state.channel_mode = ChannelMode.LEFT_RIGHT
    state.loudness.enabled = True
    graph = filter_chain.build_graph(state)
    _assert_links_exist(graph)
    for suffix in ("_L", "_R"):
        assert graph.node(f"dly{suffix}") is not None
        assert graph.node(f"pol{suffix}") is not None
        assert graph.node(f"lc_ls{suffix}") is not None


def test_graph_chain_nodes_describe_every_stage() -> None:
    state = _base_state()
    graph = filter_chain.build_graph(state)
    stages = graph.chain_nodes["linked"]
    assert stages["copy"] == "c"
    assert stages["pre"] == "pre"
    assert stages["limiter"] == "lim"
    assert stages["delay"] == "dly"
    assert stages["polarity"] == "pol"
    assert stages["out"] == "out"
    assert stages["convolver"] == ""
    assert stages["loudness_low"] == ""


def test_band_type_is_still_reported_per_stage() -> None:
    state = EQState()
    band = state.add_band(type=FilterType.LOW_PASS, freq=500.0, q=0.7, slope=6)
    assert isinstance(band, Band)
    graph = filter_chain.build_graph(state)
    (stage,) = graph.band_nodes[(band.id, "linked")]
    assert graph.node(stage).label == "bq_raw"


def test_inspect_ir_file_round_trips(tmp_path) -> None:
    ir = write_ir(tmp_path / "stereo.wav", channels=2, frames=960)
    info = inspect_ir_file(ir)
    assert info.rate == 48_000
    assert info.channels == 2
    assert info.frames == 960
    assert info.duration == pytest.approx(0.02)
    with pytest.raises(ValueError):
        inspect_ir_file(tmp_path / "absent.wav")
