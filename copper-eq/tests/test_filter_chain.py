"""Filter-chain generation: graph topology, control ports and config text."""

from __future__ import annotations

import pytest

from copper_eq.dsp import filter_chain
from copper_eq.model import Band, ChannelMode, EQState, FilterType, db_to_linear


def _state() -> EQState:
    state = EQState(auto_gain=False, preamp=-3.0)
    state.add_band(freq=100.0, gain=3.0, q=0.7)
    state.add_band(type=FilterType.LOW_SHELF, freq=80.0, gain=-2.0, q=0.7)
    state.add_band(type=FilterType.HIGH_PASS, freq=30.0, q=0.7, slope=24)
    return state


def _assert_graph_consistent(graph: filter_chain.GraphSpec) -> None:
    names = [node.name for node in graph.nodes]
    assert len(names) == len(set(names)), "node names must be unique"
    ports = graph.ports()
    for output, sink in graph.links:
        assert output in ports, f"missing output port {output}"
        assert sink in ports, f"missing input port {sink}"
    for port in graph.inputs + graph.outputs:
        assert port in ports, f"graph port {port} is not a filter port"
    # every node must be reachable from one of the declared inputs
    reachable = set()
    frontier = list(graph.inputs)
    while frontier:
        port = frontier.pop()
        if port in reachable:
            continue
        reachable.add(port)
        node = port.split(":", 1)[0]
        for output, sink in graph.links:
            if output.startswith(f"{node}:"):
                frontier.append(sink)
    if not graph.inputs:  # linked mode: first node is the stream input
        assert graph.nodes[0].name.startswith("c")


def test_linked_graph_is_mono_and_well_formed() -> None:
    graph = filter_chain.build_graph(_state())
    _assert_graph_consistent(graph)
    assert graph.inputs == [] and graph.outputs == []
    assert graph.nodes[0].label == "copy"
    assert graph.nodes[-1].label == "mixer"


def test_graph_has_preamp_copy_and_limiter() -> None:
    graph = filter_chain.build_graph(_state())
    labels = {node.label for node in graph.nodes}
    assert {"copy", "mixer", "clamp"} <= labels
    pre = graph.node("pre")
    assert pre is not None
    assert pre.control["Gain 1"] == pytest.approx(db_to_linear(-3.0), rel=1e-6)
    limiter = graph.node("lim")
    assert limiter is not None
    assert limiter.control["Max"] == pytest.approx(filter_chain.LIMITER_OPEN)


def test_24db_oct_band_creates_two_stages() -> None:
    state = _state()
    graph = filter_chain.build_graph(state)
    highpass = next(band for band in state.bands if band.type is FilterType.HIGH_PASS)
    stages = graph.band_nodes[(highpass.id, "linked")]
    assert len(stages) == 2
    assert all(graph.node(name).label == "bq_highpass" for name in stages)


def test_six_db_oct_uses_bq_raw_with_coefficient_table() -> None:
    state = EQState()
    band = state.add_band(type=FilterType.LOW_PASS, freq=500.0, q=0.7, slope=6)
    assert isinstance(band, Band)
    graph = filter_chain.build_graph(state)
    (stage,) = graph.band_nodes[(band.id, "linked")]
    node = graph.node(stage)
    assert node is not None
    assert node.label == "bq_raw"
    assert node.config is not None
    table = node.config["coefficients"]
    assert {row["rate"] for row in table} == set(filter_chain.RAW_RATES)
    assert all(row.keys() == {"rate", "b0", "b1", "b2", "a0", "a1", "a2"} for row in table)


def test_left_right_mode_has_two_independent_chains() -> None:
    state = _state()
    state.channel_mode = ChannelMode.LEFT_RIGHT
    graph = filter_chain.build_graph(state)
    _assert_graph_consistent(graph)
    assert graph.inputs == ["c_L:In", "c_R:In"]
    assert len(graph.outputs) == 2
    left = graph.node("pre_L")
    right = graph.node("pre_R")
    assert left is not None and right is not None
    band = state.bands[0]
    assert (band.id, "L") in graph.band_nodes
    assert (band.id, "R") in graph.band_nodes
    assert graph.band_nodes[(band.id, "L")] != graph.band_nodes[(band.id, "R")]


def test_mid_side_mode_uses_matrix() -> None:
    state = _state()
    state.channel_mode = ChannelMode.MID_SIDE
    graph = filter_chain.build_graph(state)
    _assert_graph_consistent(graph)
    matrix_in = graph.node("mxs")
    difference = graph.node("mxd")
    assert matrix_in is not None and difference is not None
    assert matrix_in.control == {"Gain 1": 0.5, "Gain 2": 0.5}
    # the -R tap is an inverted copy: a mixer gain below 0 would mute the tap
    assert difference.control == {"Gain 1": 0.5, "Gain 2": 0.5}
    assert ("cR:Out", "invR:In") in graph.links
    assert ("invR:Out", "mxd:In 2") in graph.links
    assert graph.inputs == ["cL:In", "cR:In"]
    assert graph.outputs == ["rxs:Out", "rxd:Out"]
    # mid + side reconstruct the original left channel, mid - side the right
    assert graph.node("rxs").control == {"Gain 1": 1.0, "Gain 2": 1.0}
    assert graph.node("rxd").control == {"Gain 1": 1.0, "Gain 2": 1.0}
    assert ("invS:Out", "rxd:In 2") in graph.links
    band = state.bands[0]
    assert (band.id, "M") in graph.band_nodes
    assert (band.id, "S") in graph.band_nodes


def test_mid_side_config_is_writable_and_has_no_negative_gains() -> None:
    """Regression: mid/side used -0.5 and -1.0 mixer gains, which PipeWire
    clamps to 0 (muting the difference taps) and which made validate_conf_text
    reject the whole configuration, so mid/side could never be applied."""
    state = _state()
    state.channel_mode = ChannelMode.MID_SIDE
    text = filter_chain.render_conf(state, rate=48000)
    assert filter_chain.validate_conf_text(text) == []
    graph = filter_chain.build_graph(state)
    _assert_graph_consistent(graph)
    for node in graph.nodes:
        if node.label == "mixer":
            assert all(gain >= 0.0 for gain in node.control.values()), node.name
    assert "Gain 2\" = -" not in text


def test_disabled_bands_are_not_built() -> None:
    state = EQState()
    band = state.add_band(freq=100.0)
    assert band is not None
    band.enabled = False
    graph = filter_chain.build_graph(state)
    assert (band.id, "linked") not in graph.band_nodes


def test_live_parameters_cover_every_control_port() -> None:
    state = _state()
    params = filter_chain.live_parameters(state)
    keys = {(node, control) for node, control, _value in params}
    assert ("pre", "Gain 1") in keys
    assert ("lim", "Min") in keys and ("lim", "Max") in keys
    assert ("out", "Gain 1") in keys and ("out", "Gain 2") in keys
    for band in state.bands:
        assert (f"b{band.id}", "Freq") in keys
        assert (f"b{band.id}", "Q") in keys
    preamp = dict(((node, control), value) for node, control, value in params)
    assert preamp[("pre", "Gain 1")] == pytest.approx(db_to_linear(state.effective_preamp()))


def test_live_parameters_respect_bypass_and_limiter() -> None:
    state = _state()
    values = {(node, control): value for node, control, value in filter_chain.live_parameters(state)}
    assert values[("out", "Gain 1")] == 1.0
    assert values[("out", "Gain 2")] == 0.0
    assert values[("lim", "Max")] == pytest.approx(filter_chain.LIMITER_OPEN)
    state.bypass = True
    state.limiter = True
    values = {(node, control): value for node, control, value in filter_chain.live_parameters(state)}
    assert values[("out", "Gain 1")] == 0.0
    assert values[("out", "Gain 2")] == 1.0
    assert values[("lim", "Max")] == pytest.approx(filter_chain.LIMITER_CLOSED)


def test_live_parameters_cover_both_roles() -> None:
    state = _state()
    state.channel_mode = ChannelMode.MID_SIDE
    keys = {(node, control) for node, control, _ in filter_chain.live_parameters(state)}
    for suffix in ("_M", "_S"):
        assert (f"pre{suffix}", "Gain 1") in keys
        assert (f"out{suffix}", "Gain 2") in keys


def test_live_parameters_send_raw_coefficients() -> None:
    state = EQState()
    band = state.add_band(type=FilterType.LOW_PASS, freq=800.0, q=0.7, slope=6)
    assert band is not None
    controls = {
        control for node, control, _value in filter_chain.live_parameters(state) if node == f"b{band.id}"
    }
    assert controls == {"b0", "b1", "b2", "a0", "a1", "a2"}


def test_needs_reload_only_for_structural_changes() -> None:
    state = _state()
    changed = state.copy()
    changed.bands[0].gain = 12.0
    changed.preamp = 6.0
    assert filter_chain.needs_reload(state, changed) is False

    typed = state.copy()
    typed.bands[0].type = FilterType.NOTCH
    assert filter_chain.needs_reload(state, typed) is True

    added = state.copy()
    added.add_band(freq=5000.0)
    assert filter_chain.needs_reload(state, added) is True

    mode = state.copy()
    mode.channel_mode = ChannelMode.MID_SIDE
    assert filter_chain.needs_reload(state, mode) is True


def test_render_conf_contains_module_and_routing() -> None:
    text = filter_chain.render_conf(_state(), target_sink="alsa_output.test")
    assert "context.modules = [" in text
    assert "libpipewire-module-filter-chain" in text
    assert f'node.name = "{filter_chain.SINK_NODE_NAME}"' in text
    assert 'media.class = Audio/Sink' in text
    assert "audio.channels = 2" in text
    assert "audio.rate = 48000" in text
    assert 'node.target = "alsa_output.test"' in text
    assert 'target.object = "alsa_output.test"' in text
    assert "filter.graph = {" in text
    assert "inputs =" not in text  # mono graph is replicated by PipeWire


def test_render_conf_omits_routing_without_target() -> None:
    text = filter_chain.render_conf(_state())
    assert "node.target" not in text
    assert "target.object" not in text


def test_render_conf_rejects_feedback_target() -> None:
    with pytest.raises(ValueError):
        filter_chain.render_conf(_state(), target_sink=filter_chain.SINK_NODE_NAME)


def test_render_conf_blank_target_is_ignored() -> None:
    text = filter_chain.render_conf(_state(), target_sink="   ")
    assert "node.target" not in text


def test_render_conf_independent_mode_declares_inputs_and_outputs() -> None:
    state = _state()
    state.channel_mode = ChannelMode.LEFT_RIGHT
    text = filter_chain.render_conf(state, target_sink="alsa_output.test")
    assert 'inputs = [ "c_L:In" "c_R:In" ]' in text
    assert "outputs = [ " in text
    assert "out_L:Out" in text


def test_render_conf_uses_dots_for_decimals() -> None:
    text = filter_chain.render_conf(_state())
    assert '"Freq" = 100.0' in text
    assert '"Gain" = -2.0' in text
    assert '"Gain 1" = 0.707945784' in text  # -3 dB preamp written as linear gain


def test_thirty_two_bands_have_unique_ports() -> None:
    state = EQState()
    for index in range(32):
        state.add_band(freq=40.0 * (1.25**index), gain=1.0, q=1.0)
    graph = filter_chain.build_graph(state)
    _assert_graph_consistent(graph)
    assert len(graph.band_nodes) == 32
