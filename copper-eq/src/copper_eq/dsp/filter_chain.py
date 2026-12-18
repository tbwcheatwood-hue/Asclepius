"""Generate the PipeWire ``libpipewire-module-filter-chain`` configuration.

Graph layout (per channel role)
-------------------------------
::

    stream in -> copy -+- pre (preamp) -> band 1 ... band N
                       |     -> [loudness low/high shelves]
                       |     -> limiter
                       |     -> [convolver | dry] -> convolver mixer (wet/dry)
                       |     -> delay -> polarity -> out (wet/dry) -> stream out
                       `-----------------------------------------------------+

``copy`` lets the dry signal reach the output mixer so *Bypass* and the
A/B switch are a single control-port write instead of a chain restart.
Every stage after the preamp is always present except the loudness shelves and
the convolver, which are only generated when those optional stages are enabled
(so enabling them is a topology change, while their gains stay live).
The limiter is a ``clamp`` node that is always present; it is opened up to
±4.0 (effectively transparent) when the limiter is off.

Channel modes
-------------
* ``stereo``     one mono graph, PipeWire duplicates it for both channels
* ``left_right`` two explicit chains, ``inputs``/``outputs`` give the stereo graph
* ``mid_side``   matrix in (M = .5L+.5R, S = .5L-.5R), two chains, matrix out
  (the ``-`` taps are ``invert`` stages, because a mixer gain cannot go below 0)

Live control
------------
Every control port is addressable as ``<node>:<control>`` in the node's
``Props`` parameter, e.g.::

    pw-cli s <sink-node-id> Props '{ params = [ "b1a2b3c4:Freq" 250.0 ] }'

:func:`live_parameters` produces exactly that list, which is how slider drags
are applied without ever restarting the chain.  Frequency, gain, Q, preamp,
bypass, delay, polarity, loudness gains, convolver wet/dry/gain and the limiter
ceiling all travel that way; only a topology change (:func:`needs_reload`)
rewrites the configuration and restarts ``copper-eq-chain.service``.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..model import (
    DEFAULT_SAMPLE_RATE,
    ROLE_LEFT,
    ROLE_LINKED,
    ROLE_MID,
    ROLE_RIGHT,
    ROLE_SIDE,
    SURROUND_CHANNELS,
    TARGET_LFE,
    Band,
    ChannelMode,
    EQState,
    db_to_linear,
    inspect_ir_file,
)

__all__ = [
    "CONF_HEADER",
    "DEFAULT_CEILING_DB",
    "LIMITER_CLOSED",
    "LIMITER_OPEN",
    "PLAYBACK_NODE_NAME",
    "SINK_DESCRIPTION",
    "SINK_NODE_NAME",
    "GraphSpec",
    "NodeSpec",
    "build_graph",
    "channel_preamp_gain",
    "convolver_mix",
    "limiter_ceiling",
    "live_parameters",
    "needs_reload",
    "render_conf",
    "structural_signature",
    "topology_signature",
]

SINK_NODE_NAME = "copper_eq.sink"
PLAYBACK_NODE_NAME = "copper_eq.playback"
SINK_DESCRIPTION = "Copper EQ Sink"
CHAIN_DESCRIPTION = "Copper EQ"

#: Sample rates written into ``bq_raw`` coefficient tables (6 dB/oct filters).
RAW_RATES: tuple[int, ...] = (44_100, 48_000, 88_200, 96_000, 192_000)

#: Limiter clamp values: ±1.0 is 0 dBFS, the "off" value is ~12 dB of headroom.
LIMITER_CLOSED = 1.0
LIMITER_OPEN = 4.0
#: Default limiter ceiling in dBFS: 0.3 dB of headroom leaves room for
#: inter-sample (true) peaks that a sample-peak clamp cannot see.
DEFAULT_CEILING_DB = -0.3
#: Convolver partition size.  256 samples keeps the added latency (~5 ms at
#: 48 kHz) below the level where it is audible as a delay on speech.
CONVOLVER_BLOCKSIZE = 256
#: Control name of the builtin ``delay`` node.  PipeWire names the port
#: ``Delay (s)`` and takes seconds, not samples (checked against 1.6).
DELAY_CONTROL = "Delay (s)"
#: Largest delay the node can hold, in seconds.  The builtin ``delay`` filter
#: refuses to load without a ``config`` section, and that failure takes the
#: whole graph down (silence, all controls at 0), so this is not optional.
DELAY_MAX_SECONDS = 0.2

CONF_HEADER = (
    "# Copper EQ - generated filter-chain configuration.\n"
    "# This file is rewritten whenever the equalizer changes; edit presets instead.\n"
    "# It is loaded by `pipewire -c filter-chain.conf` (systemd --user filter-chain.service).\n"
)

_ROLE_SUFFIX = {
    ROLE_LINKED: "",
    ROLE_LEFT: "_L",
    ROLE_RIGHT: "_R",
    ROLE_MID: "_M",
    ROLE_SIDE: "_S",
    **{channel: f"_{channel}" for channel in SURROUND_CHANNELS},
}

#: Linkwitz-Riley 24 dB/oct = two cascaded Butterworth sections (Q = 0.7071).
LR4_Q = 0.7071067811865476


@dataclass
class NodeSpec:
    """One entry of ``filter.graph.nodes``."""

    name: str
    label: str
    control: dict[str, float] = field(default_factory=dict)
    config: dict[str, Any] | None = None


@dataclass
class GraphSpec:
    """The generated ``filter.graph`` plus the ports to hook into the streams."""

    nodes: list[NodeSpec]
    links: list[tuple[str, str]]
    inputs: list[str]
    outputs: list[str]
    channels: int
    #: ``(band_id, role) -> [stage node names]``
    band_nodes: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    #: ``role -> {"copy": ..., "pre": ..., "limiter": ..., "out": ...}``
    chain_nodes: dict[str, dict[str, str]] = field(default_factory=dict)

    def node(self, name: str) -> NodeSpec | None:
        for node in self.nodes:
            if node.name == name:
                return node
        return None

    def ports(self) -> set[str]:
        names = {node.name for node in self.nodes}
        found: set[str] = set()
        for node in self.nodes:
            found.add(f"{node.name}:In")
            found.add(f"{node.name}:Out")
            for index in range(1, 9):
                found.add(f"{node.name}:In {index}")
        return found | {f"{name}:Out" for name in names}


# --------------------------------------------------------------------------- #
# Naming helpers
# --------------------------------------------------------------------------- #


def _suffix(role: str) -> str:
    return _ROLE_SUFFIX[role]


def _stage_name(band: Band, role: str, stage: int) -> str:
    base = f"b{band.id}{_suffix(role)}"
    return base if stage == 0 else f"{base}_{stage + 1}"


# --------------------------------------------------------------------------- #
# Graph construction
# --------------------------------------------------------------------------- #


def limiter_ceiling(state: EQState) -> float:
    """Linear clamp ceiling: the threshold when the limiter is on, else open."""
    if not state.limiter:
        return LIMITER_OPEN
    return db_to_linear(state.limiter_threshold)


def convolver_active(state: EQState) -> bool:
    """True when the convolver stage really runs (enabled with a usable file)."""
    convolver = state.convolver
    if not convolver.enabled:
        return False
    return not convolver.validate()


def convolver_mix(state: EQState) -> tuple[float, float]:
    """``(wet, dry)`` gains of the convolver mixer.

    When the stage is off the mixer is a straight wire, so its controls can be
    updated live without ever re-rendering the graph.
    """
    convolver = state.convolver
    if not convolver_active(state):
        return 1.0, 0.0
    wet = convolver.wet * db_to_linear(convolver.gain_db)
    return wet, 1.0 - convolver.wet


def _convolver_config(state: EQState, channel: str = "") -> dict[str, Any]:
    """``filter.graph`` config for the builtin convolver node.

    A 6-channel impulse response gets one IR channel per speaker; a mono or
    stereo IR feeds the same channel to every speaker in the 5.1 chain.
    """
    index = 0
    if channel in SURROUND_CHANNELS and state.surround_active():
        try:
            info = inspect_ir_file(state.convolver.ir_path)
        except ValueError:
            info = None
        if info is not None and info.channels >= len(SURROUND_CHANNELS):
            index = SURROUND_CHANNELS.index(channel)
    return {
        "blocksize": CONVOLVER_BLOCKSIZE,
        # the trim lives in the mixer so it stays a live control
        "gain": 1.0,
        "filename": state.convolver.ir_path,
        "channel": index,
    }


def channel_preamp_gain(state: EQState, role: str) -> float:
    """Linear gain of one chain's preamp: global preamp plus channel trim.

    A muted channel or a channel that loses a solo goes to 0.0.  The stereo
    path keeps its historical value, a positive preamp included; in 5.1 a
    positive trim is applied only while the auto preamp leaves headroom, so the
    speaker never clips.
    """
    if not state.channel_audible(role):
        return 0.0
    gain = db_to_linear(state.effective_preamp() + state.trim_db_for(role))
    if state.surround_active():
        return max(0.0, min(1.0, gain))
    return max(0.0, gain)


def _append_biquad(
    nodes: list[NodeSpec],
    links: list[tuple[str, str]],
    name: str,
    label: str,
    freq: float,
    source: str,
    q: float = LR4_Q,
) -> str:
    """Append one ``bq_*`` node after *source*; return its output port."""
    nodes.append(NodeSpec(name, label, {"Freq": float(freq), "Q": float(q)}))
    links.append((source, f"{name}:In"))
    return f"{name}:Out"


def _bass_management_sources(
    state: EQState, nodes: list[NodeSpec], links: list[tuple[str, str]]
) -> dict[str, str]:
    """Split the bass off the small speakers and sum it into the LFE input.

    Every small channel gets a Linkwitz-Riley 24 dB/oct high pass in its own
    path and an identical low pass that feeds a summing mixer.  The mixer
    divides by the number of small speakers so five full-scale channels do not
    add 14 dB of bass.
    """
    sources: dict[str, str] = {}
    bass = state.bass_management
    small = [
        channel
        for channel in SURROUND_CHANNELS
        if channel != TARGET_LFE and state.channel_params(channel).small
    ]
    if not small:
        return sources
    share = 1.0 / float(len(small))
    nodes.append(
        NodeSpec(
            "bm_sum",
            "mixer",
            {f"Gain {index}": share for index in range(1, len(small) + 1)},
        )
    )
    for index, channel in enumerate(small, start=1):
        tap = f"xin_{channel}:Out"
        low = tap
        for stage in (1, 2):
            low = _append_biquad(
                nodes, links, f"bmlp_{channel}_{stage}", "bq_lowpass", bass.crossover_hz, low
            )
        links.append((low, f"bm_sum:In {index}"))
        high = tap
        for stage in (1, 2):
            high = _append_biquad(
                nodes, links, f"bmhp_{channel}_{stage}", "bq_highpass", bass.crossover_hz, high
            )
        sources[channel] = high
    nodes.append(NodeSpec("bm_lfe", "mixer", {"Gain 1": 1.0, "Gain 2": 1.0}))
    links.append(("xin_LFE:Out", "bm_lfe:In 1"))
    links.append(("bm_sum:Out", "bm_lfe:In 2"))
    sources[TARGET_LFE] = "bm_lfe:Out"
    return sources


def _control_for(band: Band, role: str, rate: int) -> dict[str, float]:
    """Initial control values for a ``bq_*`` node."""
    control: dict[str, float] = {"Freq": float(band.freq), "Q": float(band.q)}
    if band.type.uses_gain:
        control["Gain"] = float(band.gain_for(role))
    return control


def _raw_config(band: Band, rate: int) -> dict[str, Any]:
    """Coefficient table for a 6 dB/oct ``bq_raw`` node."""
    from .biquad import band_sections

    table = []
    for candidate in RAW_RATES:
        section = band_sections(band, rate=candidate)[0]
        b0, b1, b2, a0, a1, a2 = section.coefficients()
        table.append(
            {"rate": candidate, "b0": b0, "b1": b1, "b2": b2, "a0": a0, "a1": a1, "a2": a2}
        )
    return {"coefficients": table}


def _add_chain(
    nodes: list[NodeSpec],
    links: list[tuple[str, str]],
    *,
    role: str,
    source: str | None,
    state: EQState,
    rate: int,
    graph: GraphSpec,
) -> str:
    """Append one processing chain; return the name of its output mixer."""
    suffix = _suffix(role)
    copy = f"c{suffix}"
    pre = f"pre{suffix}"
    loud_low = f"lc_ls{suffix}"
    loud_high = f"lc_hs{suffix}"
    limiter = f"lim{suffix}"
    conv_node = f"cvn{suffix}"
    conv_mix = f"cv{suffix}"
    delay = f"dly{suffix}"
    invert = f"inv{suffix}"
    polarity = f"pol{suffix}"
    out = f"out{suffix}"

    nodes.append(NodeSpec(copy, "copy", {}))
    nodes.append(NodeSpec(pre, "mixer", {"Gain 1": channel_preamp_gain(state, role)}))
    links.append((f"{copy}:Out", f"{pre}:In 1"))

    previous = f"{pre}:Out"
    bass = state.bass_management
    subsonic: list[str] = []
    if role == TARGET_LFE and bass.enabled and bass.lfe_hpf_active:
        for stage in (1, 2):
            name = f"bmh_{stage}"
            previous = _append_biquad(
                nodes, links, name, "bq_highpass", bass.lfe_hpf_hz, previous
            )
            subsonic.append(name)

    for band in state.sorted_bands():
        if not band.enabled or not state.band_applies_to(band, role):
            continue
        labels = _stage_labels(band)
        stages: list[str] = []
        for index, label in enumerate(labels):
            name = _stage_name(band, role, index)
            spec = NodeSpec(name, label, _control_for(band, role, rate))
            if label == "bq_raw":
                spec.control = {}
                spec.config = _raw_config(band, rate)
            nodes.append(spec)
            links.append((previous, f"{name}:In"))
            previous = f"{name}:Out"
            stages.append(name)
        if stages:
            graph.band_nodes[(band.id, role)] = stages

    # -- optional ISO 226 equal-loudness shelves ------------------------ #
    loudness = state.loudness
    if loudness.enabled:
        low_gain, high_gain = state.loudness_gains()
        nodes.append(
            NodeSpec(
                loud_low,
                "bq_lowshelf",
                {"Freq": float(loudness.low_shelf_hz), "Q": 0.707, "Gain": low_gain},
            )
        )
        links.append((previous, f"{loud_low}:In"))
        nodes.append(
            NodeSpec(
                loud_high,
                "bq_highshelf",
                {"Freq": float(loudness.high_shelf_hz), "Q": 0.707, "Gain": high_gain},
            )
        )
        links.append((f"{loud_low}:Out", f"{loud_high}:In"))
        previous = f"{loud_high}:Out"

    ceiling = limiter_ceiling(state)
    nodes.append(NodeSpec(limiter, "clamp", {"Min": -ceiling, "Max": ceiling}))
    links.append((previous, f"{limiter}:In"))
    previous = f"{limiter}:Out"

    # -- convolver: node plus wet/dry mixer ----------------------------- #
    wet, dry = convolver_mix(state)
    if convolver_active(state):
        nodes.append(
            NodeSpec(conv_node, "convolver", {}, _convolver_config(state, role))
        )
        links.append((previous, f"{conv_node}:In"))
        nodes.append(NodeSpec(conv_mix, "mixer", {"Gain 1": wet, "Gain 2": dry}))
        links.append((f"{conv_node}:Out", f"{conv_mix}:In 1"))
        links.append((previous, f"{conv_mix}:In 2"))
    else:
        nodes.append(NodeSpec(conv_mix, "mixer", {"Gain 1": 1.0, "Gain 2": 0.0}))
        links.append((previous, f"{conv_mix}:In 1"))
    previous = f"{conv_mix}:Out"

    # -- per-channel delay and polarity --------------------------------- #
    nodes.append(
        NodeSpec(
            delay,
            "delay",
            {DELAY_CONTROL: state.delay_seconds_for(role)},
            {"max-delay": DELAY_MAX_SECONDS},
        )
    )
    links.append((previous, f"{delay}:In"))
    # A mixer gain cannot be negative: PipeWire clamps "Gain n" to [0, 1], so a
    # -1.0 gain mutes the path instead of inverting it.  The builtin ``invert``
    # stage is the fixed -1, and the mixer picks the plain or the inverted copy,
    # which keeps polarity a live control-port write.
    nodes.append(NodeSpec(invert, "invert", {}))
    links.append((f"{delay}:Out", f"{invert}:In"))
    nodes.append(NodeSpec(polarity, "mixer", polarity_mix(state.polarity_for(role))))
    links.append((f"{delay}:Out", f"{polarity}:In 1"))
    links.append((f"{invert}:Out", f"{polarity}:In 2"))

    # -- wet/dry + loudness-matched bypass ------------------------------ #
    wet_out = 0.0 if state.bypass else 1.0
    dry_out = (1.0 - wet_out) * db_to_linear(state.bypass_match_db)
    nodes.append(NodeSpec(out, "mixer", {"Gain 1": wet_out, "Gain 2": dry_out}))
    links.append((f"{polarity}:Out", f"{out}:In 1"))
    links.append((f"{copy}:Out", f"{out}:In 2"))  # fan-out: dry path

    if source is not None:
        links.append((source, f"{copy}:In"))

    graph.chain_nodes[role] = {
        "copy": copy,
        "pre": pre,
        "loudness_low": loud_low if loudness.enabled else "",
        "loudness_high": loud_high if loudness.enabled else "",
        "limiter": limiter,
        "convolver": conv_node if convolver_active(state) else "",
        "convolver_mix": conv_mix,
        "bass_hpf": subsonic[0] if subsonic else "",
        "delay": delay,
        "polarity": polarity,
        "out": out,
    }
    return out


def _stage_labels(band: Band) -> list[str]:
    from .biquad import stage_labels

    return stage_labels(band)


def build_graph(
    state: EQState, rate: int = DEFAULT_SAMPLE_RATE, channels: int = 2
) -> GraphSpec:
    """Build the filter graph description for *state*."""
    graph = GraphSpec(nodes=[], links=[], inputs=[], outputs=[], channels=channels)
    nodes, links = graph.nodes, graph.links

    if state.surround_active():
        return _build_surround_graph(state, rate=rate, graph=graph)

    if state.channel_mode is ChannelMode.MID_SIDE:
        nodes.append(NodeSpec("cL", "copy", {}))
        nodes.append(NodeSpec("cR", "copy", {}))
        # PipeWire clamps a mixer gain to [0, 1]: a negative gain mutes the tap
        # instead of inverting it (and config validation rejects it).  Each
        # difference tap therefore takes an inverted copy of the right input /
        # side output at plain positive gains.
        nodes.append(NodeSpec("invR", "invert", {}))
        nodes.append(NodeSpec("mxs", "mixer", {"Gain 1": 0.5, "Gain 2": 0.5}))
        nodes.append(NodeSpec("mxd", "mixer", {"Gain 1": 0.5, "Gain 2": 0.5}))
        links.extend(
            [
                ("cL:Out", "mxs:In 1"),
                ("cR:Out", "mxs:In 2"),
                ("cL:Out", "mxd:In 1"),
                ("cR:Out", "invR:In"),
                ("invR:Out", "mxd:In 2"),
            ]
        )
        out_mid = _add_chain(
            nodes, links, role=ROLE_MID, source="mxs:Out", state=state, rate=rate, graph=graph
        )
        out_side = _add_chain(
            nodes, links, role=ROLE_SIDE, source="mxd:Out", state=state, rate=rate, graph=graph
        )
        nodes.append(NodeSpec("rxs", "mixer", {"Gain 1": 1.0, "Gain 2": 1.0}))
        nodes.append(NodeSpec("rxd", "mixer", {"Gain 1": 1.0, "Gain 2": 1.0}))
        nodes.append(NodeSpec("invS", "invert", {}))
        links.extend(
            [
                (f"{out_mid}:Out", "rxs:In 1"),
                (f"{out_side}:Out", "rxs:In 2"),
                (f"{out_mid}:Out", "rxd:In 1"),
                (f"{out_side}:Out", "invS:In"),
                ("invS:Out", "rxd:In 2"),
            ]
        )
        graph.inputs = ["cL:In", "cR:In"]
        graph.outputs = ["rxs:Out", "rxd:Out"]
        return graph

    if state.channel_mode is ChannelMode.LEFT_RIGHT:
        left = _add_chain(
            nodes, links, role=ROLE_LEFT, source=None, state=state, rate=rate, graph=graph
        )
        right = _add_chain(
            nodes, links, role=ROLE_RIGHT, source=None, state=state, rate=rate, graph=graph
        )
        graph.inputs = [f"c{_suffix(ROLE_LEFT)}:In", f"c{_suffix(ROLE_RIGHT)}:In"]
        graph.outputs = [f"{left}:Out", f"{right}:Out"]
        return graph

    out = _add_chain(
        nodes, links, role=ROLE_LINKED, source=None, state=state, rate=rate, graph=graph
    )
    # inputs/outputs intentionally empty: PipeWire replicates the mono graph
    # for every stream channel (first node "c" in, last node "out" out).
    del out
    return graph


def _build_surround_graph(
    state: EQState, *, rate: int, graph: GraphSpec
) -> GraphSpec:
    """Six independent chains, one per speaker, in canonical HDMI order."""
    nodes, links = graph.nodes, graph.links
    # Dedicated input copies keep every graph input port an output source for
    # the bass redirect (a port cannot be both a graph input and a link sink).
    for channel in SURROUND_CHANNELS:
        nodes.append(NodeSpec(f"xin_{channel}", "copy", {}))
    sources: dict[str, str] = {
        channel: f"xin_{channel}:Out" for channel in SURROUND_CHANNELS
    }
    if state.bass_management.enabled:
        sources.update(_bass_management_sources(state, nodes, links))
    outputs: list[str] = []
    for channel in SURROUND_CHANNELS:
        out = _add_chain(
            nodes,
            links,
            role=channel,
            source=sources.get(channel),
            state=state,
            rate=rate,
            graph=graph,
        )
        outputs.append(f"{out}:Out")
    graph.inputs = [f"xin_{channel}:In" for channel in SURROUND_CHANNELS]
    graph.outputs = outputs
    graph.channels = len(SURROUND_CHANNELS)
    return graph


# --------------------------------------------------------------------------- #
# Live parameters
# --------------------------------------------------------------------------- #


def live_parameters(state: EQState, rate: int = DEFAULT_SAMPLE_RATE) -> list[tuple[str, str, float]]:
    """``(node, control, value)`` triples for a zero-glitch ``Props`` update."""
    params: list[tuple[str, str, float]] = []
    wet_out = 0.0 if state.bypass else 1.0
    dry_out = (1.0 - wet_out) * db_to_linear(state.bypass_match_db)
    ceiling = limiter_ceiling(state)
    conv_wet, conv_dry = convolver_mix(state)
    loudness = state.loudness

    for role in state.graph_channels():
        suffix = _suffix(role)
        params.append((f"pre{suffix}", "Gain 1", channel_preamp_gain(state, role)))
        params.append((f"lim{suffix}", "Min", -ceiling))
        params.append((f"lim{suffix}", "Max", ceiling))
        if loudness.enabled:
            low_gain, high_gain = state.loudness_gains()
            params.append((f"lc_ls{suffix}", "Freq", float(loudness.low_shelf_hz)))
            params.append((f"lc_ls{suffix}", "Gain", low_gain))
            params.append((f"lc_hs{suffix}", "Freq", float(loudness.high_shelf_hz)))
            params.append((f"lc_hs{suffix}", "Gain", high_gain))
        params.append((f"cv{suffix}", "Gain 1", conv_wet))
        params.append((f"cv{suffix}", "Gain 2", conv_dry))
        params.append((f"dly{suffix}", DELAY_CONTROL, state.delay_seconds_for(role)))
        for control, gain in polarity_mix(state.polarity_for(role)).items():
            params.append((f"pol{suffix}", control, gain))
        params.append((f"out{suffix}", "Gain 1", wet_out))
        params.append((f"out{suffix}", "Gain 2", dry_out))

        from .biquad import band_sections

        for band in state.sorted_bands():
            if not band.enabled or not state.band_applies_to(band, role):
                continue
            labels = _stage_labels(band)
            for index, label in enumerate(labels):
                name = _stage_name(band, role, index)
                if label == "bq_raw":
                    section = band_sections(band, rate=rate)[index]
                    for key, value in zip(
                        ("b0", "b1", "b2", "a0", "a1", "a2"),
                        section.coefficients(),
                        strict=True,
                    ):
                        params.append((name, key, value))
                else:
                    params.append((name, "Freq", float(band.freq)))
                    params.append((name, "Q", float(band.q)))
                    if band.type.uses_gain:
                        params.append((name, "Gain", float(band.gain_for(role))))

    bass = state.bass_management
    if state.surround_active() and bass.enabled:
        for channel in SURROUND_CHANNELS:
            if channel == TARGET_LFE or not state.channel_params(channel).small:
                continue
            for stage in (1, 2):
                params.append((f"bmlp_{channel}_{stage}", "Freq", float(bass.crossover_hz)))
                params.append((f"bmhp_{channel}_{stage}", "Freq", float(bass.crossover_hz)))
        if bass.lfe_hpf_active:
            for stage in (1, 2):
                params.append((f"bmh_{stage}", "Freq", float(bass.lfe_hpf_hz)))
    return params


def validate_conf_text(text: str) -> list[str]:
    """Cheap structural check of a rendered configuration before it is written.

    Catches unbalanced spa-json, missing sections, links to nodes that do not
    exist and non-finite numbers - the failure modes that make PipeWire load a
    broken graph (and leave the user without audio).
    """
    problems: list[str] = []
    for opener, closer in (("{", "}"), ("[", "]")):
        if text.count(opener) != text.count(closer):
            problems.append(f"unbalanced {opener}{closer}")
    for required in (
        "context.modules",
        "libpipewire-module-filter-chain",
        "filter.graph",
        "audio.channels",
        "capture.props",
        "playback.props",
    ):
        if required not in text:
            problems.append(f"missing {required}")
    names = set(re.findall(r"name = ([A-Za-z0-9_.-]+) label = ", text))
    for name, label, body in re.findall(
        r"\{ type = builtin name = ([A-Za-z0-9_.-]+) label = ([a-z_0-9]+)\n(.*?)^\s*\}",
        text,
        re.S | re.M,
    ):
        if label == "delay" and "config =" not in body:
            # the builtin delay filter fails to instantiate without it, which
            # takes down the whole graph (silence) instead of just the stage
            problems.append(f"delay node '{name}' has no config section")
        if label == "mixer":
            for amount in re.findall(r'"Gain \d+" = (-?[0-9.eE+-]+)', body):
                if float(amount) < 0.0:
                    # PipeWire clamps a mixer gain to [0, 1]: a negative gain
                    # mutes the path instead of inverting it
                    problems.append(f"mixer node '{name}' has a negative gain ({amount})")
    for output, sink in re.findall(r'\{ output = "([^"]+)" input = "([^"]+)" \}', text):
        for port in (output, sink):
            node = port.split(":", 1)[0]
            if node not in names:
                problems.append(f"link references unknown node '{node}'")
    for token in re.findall(r"[^\s{}\[\]\"]+", text.lower()):
        if token in ("nan", "inf", "-inf", "infinity", "-infinity"):
            problems.append("non-finite value in configuration")
            break
    for filename in re.findall(r'filename = "([^"]+)"', text):
        if not Path(filename).is_file():
            problems.append(f"impulse response not found: {filename}")
    return problems


def polarity_mix(inverted: bool) -> dict[str, float]:
    """Mixer gains that select the plain or the inverted tap.

    Both values stay inside the [0, 1] range the mixer accepts, so the write is
    never clamped and the audio never drops out while polarity is toggled.
    """
    return {"Gain 1": 0.0 if inverted else 1.0, "Gain 2": 1.0 if inverted else 0.0}


def topology_signature(state: EQState) -> tuple[Any, ...]:
    """Everything that can only change by regenerating the graph.

    Values deliberately excluded: band gain/frequency/Q/enabled-flag position,
    preamp, bypass, limiter state and ceiling, delay, polarity, loudness level
    and amounts, convolver wet and trim.  All of those are control ports, so the
    audio never glitches while they are dragged.
    """
    bands = tuple(
        (band.id, band.type.value, band.slope, band.target)
        for band in state.sorted_bands()
        if band.enabled
    )
    convolver = (bool(state.convolver.enabled), str(state.convolver.ir_path))
    loudness = (
        bool(state.loudness.enabled),
        round(float(state.loudness.low_shelf_hz), 3),
        round(float(state.loudness.high_shelf_hz), 3),
    )
    bass = state.bass_management
    surround = (
        state.channel_layout.value,
        state.upmix.value,
        bool(bass.enabled),
        round(float(bass.lfe_hpf_hz), 3),
        tuple(
            channel
            for channel in SURROUND_CHANNELS
            if state.channel_params(channel).small
        ),
    )
    return (state.channel_mode.value, bands, convolver, loudness, surround)


#: Backwards-compatible name used by older callers and tests.
structural_signature = topology_signature


def needs_reload(previous: EQState, current: EQState) -> bool:
    """True when *current* cannot be reached with control-port writes alone."""
    return topology_signature(previous) != topology_signature(current)


# --------------------------------------------------------------------------- #
# Configuration rendering
# --------------------------------------------------------------------------- #


def _fmt(value: float) -> str:
    """Format a float for a spa-json config (locale independent)."""
    if not math.isfinite(value):
        return "0.0"
    text = f"{value:.9g}"
    return text if any(char in text for char in ".eE") else f"{text}.0"


def _render_control(control: dict[str, float]) -> str:
    if not control:
        return ""
    items = " ".join(f'"{key}" = {_fmt(value)}' for key, value in control.items())
    return f" control = {{ {items} }}"


def _render_scalar(value: Any) -> str:
    """One spa-json config value: strings quoted, integers bare, floats via _fmt."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    if isinstance(value, int):
        return str(value)
    return _fmt(float(value))


def _render_node(node: NodeSpec) -> str:
    lines = [f"                {{ type = builtin name = {node.name} label = {node.label}"]
    if node.config:
        if "coefficients" in node.config:
            entries = []
            for row in node.config["coefficients"]:
                fields = " ".join(f"{key} = {_fmt(value)}" for key, value in row.items())
                entries.append("{ " + fields + " }")
            joined = "\n                        ".join(entries)
            lines.append(f"                    config = {{ coefficients = [\n                        {joined}\n                    ] }}")
        else:
            fields = " ".join(
                f"{key} = {_render_scalar(value)}" for key, value in node.config.items()
            )
            lines.append(f"                    config = {{ {fields} }}")
    rendered_control = _render_control(node.control)
    if rendered_control:
        lines.append(f"                    {rendered_control.strip()}")
    lines.append("                }")
    return "\n".join(lines)


def render_conf(
    state: EQState,
    *,
    target_sink: str | None = None,
    rate: int = DEFAULT_SAMPLE_RATE,
    channels: int | None = None,
) -> str:
    """Render the complete ``filter-chain.conf.d/eq-sink.conf`` file."""
    if target_sink is not None:
        target_sink = target_sink.strip()
        if not target_sink:
            target_sink = None
        elif target_sink in (SINK_NODE_NAME, PLAYBACK_NODE_NAME):
            raise ValueError("the filter-chain cannot target its own sink (feedback loop)")

    graph = build_graph(state, rate=rate, channels=6 if state.surround_active() else 2)
    if channels is None:
        channels = graph.channels
    positions = " ".join(state.graph_channels() if state.surround_active() else ("FL", "FR"))
    upmix_lines = "".join(
        f"                {key} = {_render_scalar(value)}\n"
        for key, value in state.upmix_props().items()
    )

    nodes = "\n".join(_render_node(node) for node in graph.nodes)
    links = "\n".join(
        f'                    {{ output = "{output}" input = "{sink}" }}'
        for output, sink in graph.links
    )
    inputs = (
        "                inputs = [ "
        + " ".join(f'"{port}"' for port in graph.inputs)
        + " ]\n"
        if graph.inputs
        else ""
    )
    outputs = (
        "                outputs = [ "
        + " ".join(f'"{port}"' for port in graph.outputs)
        + " ]\n"
        if graph.outputs
        else ""
    )

    routing = ""
    if target_sink:
        routing = (
            f'                node.target = "{target_sink}"\n'
            f'                target.object = "{target_sink}"\n'
        )

    return (
        CONF_HEADER
        + "\n"
        + "context.modules = [\n"
        + "    { name = libpipewire-module-filter-chain\n"
        + "        args = {\n"
        + f'            node.description = "{SINK_DESCRIPTION}"\n'
        + f'            media.name = "{CHAIN_DESCRIPTION}"\n'
        + "            filter.graph = {\n"
        + "                nodes = [\n"
        + nodes
        + "\n                ]\n"
        + "                links = [\n"
        + links
        + "\n                ]\n"
        + inputs
        + outputs
        + "            }\n"
        + f"            audio.channels = {channels}\n"
        + f"            audio.position = [ {positions} ]\n"
        + f"            audio.rate = {rate}\n"
        + "            capture.props = {\n"
        + f'                node.name = "{SINK_NODE_NAME}"\n'
        + f'                node.description = "{SINK_DESCRIPTION}"\n'
        + "                media.class = Audio/Sink\n"
        + "                node.virtual = true\n"
        + upmix_lines
        + "            }\n"
        + "            playback.props = {\n"
        + f'                node.name = "{PLAYBACK_NODE_NAME}"\n'
        + "                node.passive = true\n"
        + '                node.dont-reconnect = true\n'
        + routing
        + "            }\n"
        + "        }\n"
        + "    }\n"
        + "]\n"
    )
