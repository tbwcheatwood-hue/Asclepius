"""Generate the PipeWire ``libpipewire-module-filter-chain`` configuration.

Graph layout (per channel role)
-------------------------------
::

    stream in -> copy -+- pre (preamp) -> band 1 -> ... -> band N -> limiter -+-> out (wet/dry) -> stream out
                       `-----------------------------------------------------+

``copy`` lets the dry signal reach the output mixer so *Bypass* and the
A/B switch are a single control-port write instead of a chain restart.
The limiter is a ``clamp`` node that is always present; it is opened up to
±4.0 (effectively transparent) when the limiter is off.

Channel modes
-------------
* ``stereo``     one mono graph, PipeWire duplicates it for both channels
* ``left_right`` two explicit chains, ``inputs``/``outputs`` give the stereo graph
* ``mid_side``   matrix in (M = .5L+.5R, S = .5L-.5R), two chains, matrix out

Live control
------------
Every control port is addressable as ``<node>:<control>`` in the node's
``Props`` parameter, e.g.::

    pw-cli s <sink-node-id> Props '{ params = [ "b1a2b3c4:Freq" 250.0 ] }'

:func:`live_parameters` produces exactly that list, which is how slider drags
are applied without ever restarting the chain.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

from ..model import (
    DEFAULT_SAMPLE_RATE,
    ROLE_LEFT,
    ROLE_LINKED,
    ROLE_MID,
    ROLE_RIGHT,
    ROLE_SIDE,
    Band,
    ChannelMode,
    EQState,
    db_to_linear,
)

__all__ = [
    "CONF_HEADER",
    "PLAYBACK_NODE_NAME",
    "SINK_DESCRIPTION",
    "SINK_NODE_NAME",
    "GraphSpec",
    "NodeSpec",
    "build_graph",
    "live_parameters",
    "needs_reload",
    "render_conf",
    "structural_signature",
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
}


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
    limiter = f"lim{suffix}"
    out = f"out{suffix}"

    nodes.append(NodeSpec(copy, "copy", {}))
    nodes.append(
        NodeSpec(pre, "mixer", {"Gain 1": db_to_linear(state.effective_preamp())})
    )
    links.append((f"{copy}:Out", f"{pre}:In 1"))

    previous = f"{pre}:Out"
    for band in state.sorted_bands():
        if not band.enabled:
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

    ceiling = limiter_ceiling(state)
    nodes.append(NodeSpec(limiter, "clamp", {"Min": -ceiling, "Max": ceiling}))
    links.append((previous, f"{limiter}:In"))

    wet = 0.0 if state.bypass else 1.0
    dry = 1.0 - wet
    nodes.append(NodeSpec(out, "mixer", {"Gain 1": wet, "Gain 2": dry}))
    links.append((f"{limiter}:Out", f"{out}:In 1"))
    links.append((f"{copy}:Out", f"{out}:In 2"))  # fan-out: dry path

    if source is not None:
        links.append((source, f"{copy}:In"))

    graph.chain_nodes[role] = {"copy": copy, "pre": pre, "limiter": limiter, "out": out}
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

    if state.channel_mode is ChannelMode.MID_SIDE:
        nodes.append(NodeSpec("cL", "copy", {}))
        nodes.append(NodeSpec("cR", "copy", {}))
        nodes.append(NodeSpec("mxs", "mixer", {"Gain 1": 0.5, "Gain 2": 0.5}))
        nodes.append(NodeSpec("mxd", "mixer", {"Gain 1": 0.5, "Gain 2": -0.5}))
        links.extend(
            [
                ("cL:Out", "mxs:In 1"),
                ("cR:Out", "mxs:In 2"),
                ("cL:Out", "mxd:In 1"),
                ("cR:Out", "mxd:In 2"),
            ]
        )
        out_mid = _add_chain(
            nodes, links, role=ROLE_MID, source="mxs:Out", state=state, rate=rate, graph=graph
        )
        out_side = _add_chain(
            nodes, links, role=ROLE_SIDE, source="mxd:Out", state=state, rate=rate, graph=graph
        )
        nodes.append(NodeSpec("rxs", "mixer", {"Gain 1": 1.0, "Gain 2": 1.0}))
        nodes.append(NodeSpec("rxd", "mixer", {"Gain 1": 1.0, "Gain 2": -1.0}))
        links.extend(
            [
                (f"{out_mid}:Out", "rxs:In 1"),
                (f"{out_side}:Out", "rxs:In 2"),
                (f"{out_mid}:Out", "rxd:In 1"),
                (f"{out_side}:Out", "rxd:In 2"),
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


# --------------------------------------------------------------------------- #
# Live parameters
# --------------------------------------------------------------------------- #


def live_parameters(state: EQState, rate: int = DEFAULT_SAMPLE_RATE) -> list[tuple[str, str, float]]:
    """``(node, control, value)`` triples for a zero-glitch ``Props`` update."""
    params: list[tuple[str, str, float]] = []
    preamp = db_to_linear(state.effective_preamp())
    wet = 0.0 if state.bypass else 1.0
    ceiling = limiter_ceiling(state)

    for role in state.roles:
        suffix = _suffix(role)
        params.append((f"pre{suffix}", "Gain 1", preamp))
        params.append((f"lim{suffix}", "Min", -ceiling))
        params.append((f"lim{suffix}", "Max", ceiling))
        params.append((f"out{suffix}", "Gain 1", wet))
        params.append((f"out{suffix}", "Gain 2", 1.0 - wet))

        from .biquad import band_sections

        for band in state.sorted_bands():
            if not band.enabled:
                continue
            stages = len(_stage_labels(band))
            for index in range(stages):
                name = _stage_name(band, role, index)
                if _stage_labels(band)[index] == "bq_raw":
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
    for output, sink in re.findall(r'\{ output = "([^"]+)" input = "([^"]+)" \}', text):
        for port in (output, sink):
            node = port.split(":", 1)[0]
            if node not in names:
                problems.append(f"link references unknown node '{node}'")
    for token in re.findall(r"[^\s{}\[\]\"]+", text.lower()):
        if token in ("nan", "inf", "-inf", "infinity", "-infinity"):
            problems.append("non-finite value in configuration")
            break
    return problems


def structural_signature(state: EQState) -> tuple[Any, ...]:
    """Everything that can only change by regenerating the graph."""
    bands = tuple(
        (band.id, band.type.value, band.slope)
        for band in state.sorted_bands()
        if band.enabled
    )
    return (state.channel_mode.value, bands)


def needs_reload(previous: EQState, current: EQState) -> bool:
    """True when *current* cannot be reached with control-port writes alone."""
    return structural_signature(previous) != structural_signature(current)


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
        else:  # pragma: no cover - future config types
            lines.append(f"                    config = {{ {node.config} }}")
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
    channels: int = 2,
) -> str:
    """Render the complete ``filter-chain.conf.d/eq-sink.conf`` file."""
    if target_sink is not None:
        target_sink = target_sink.strip()
        if not target_sink:
            target_sink = None
        elif target_sink in (SINK_NODE_NAME, PLAYBACK_NODE_NAME):
            raise ValueError("the filter-chain cannot target its own sink (feedback loop)")

    graph = build_graph(state, rate=rate, channels=channels)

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
        + "            audio.position = [ FL FR ]\n"
        + f"            audio.rate = {rate}\n"
        + "            capture.props = {\n"
        + f'                node.name = "{SINK_NODE_NAME}"\n'
        + f'                node.description = "{SINK_DESCRIPTION}"\n'
        + "                media.class = Audio/Sink\n"
        + "                node.virtual = true\n"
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
