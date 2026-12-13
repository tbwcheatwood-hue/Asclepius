"""Per-application routing for the virtual equalizer sink.

Every application talks to a *sink* in PipeWire.  Copper EQ normally owns the
default sink, so all playback is equalized.  This module lets one application
opt out (``bypass``: move its streams straight to the hardware sink) or run on
the ``flat`` profile, and remembers the decision by binary name so the same
application is routed the same way the next time it plays something.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..model import EQState
from . import filter_chain

__all__ = [
    "ROUTE_MODES",
    "AppRouter",
    "PlaybackStream",
    "parse_sink_inputs",
    "route_key",
]

#: ``eq`` (equalized, the default), ``bypass`` (hardware, no processing) or
#: ``flat`` (through the chain with a flat curve).
ROUTE_MODES: tuple[str, ...] = ("eq", "bypass", "flat")

_SINK_INPUT_RE = re.compile(r"^Sink Input #(\d+)")
_PROPERTY_RE = re.compile(r"^\s+([\w.-]+)\s*=\s*(.*)$")


@dataclass(frozen=True, slots=True)
class PlaybackStream:
    """One active playback stream (player, browser tab, game...)."""

    id: int
    binary: str = ""
    name: str = ""
    sink: str = ""
    media: str = ""
    client: str = ""

    @property
    def key(self) -> str:
        """Identity used for the persisted route: binary first, name second."""
        return self.binary or self.name or f"stream-{self.id}"

    @property
    def label(self) -> str:
        owner = self.name or self.binary or f"stream {self.id}"
        if self.media and self.media != owner:
            return f"{owner} - {self.media[:40]}"
        return owner


def route_key(stream: PlaybackStream) -> str:
    """The key a route is stored under (a binary name is preferred)."""
    return stream.binary or stream.name


def _unquote(value: str) -> str:
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


def parse_sink_inputs(text: str | None) -> list[PlaybackStream]:
    """Parse ``pactl list sink-inputs`` into :class:`PlaybackStream` objects."""
    streams: list[PlaybackStream] = []
    current: dict[str, str] | None = None
    stream_id = 0
    in_properties = False

    def flush() -> None:
        if current is None or not stream_id:
            return
        media = current.get("media.name", "")
        title = current.get("media.title", "")
        binary = _unquote(current.get("application.process.binary", ""))
        streams.append(
            PlaybackStream(
                id=stream_id,
                binary=binary,
                name=_unquote(current.get("application.name", ""))
                or binary
                or _unquote(title or media),
                sink=current.get("sink-id", "") or current.get("sink", ""),
                media=_unquote(title or media),
                client=_unquote(current.get("application.process.user", "")),
            )
        )

    for raw in (text or "").splitlines():
        line = raw.rstrip()
        match = _SINK_INPUT_RE.match(line.strip())
        if match:
            flush()
            current = {}
            stream_id = int(match.group(1))
            in_properties = False
            continue
        if current is None:
            continue
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.endswith(":") and "=" not in stripped:
            in_properties = stripped.lower().startswith("properties:")
            continue
        if not in_properties:
            if stripped.lower().startswith("sink:"):
                current["sink"] = stripped.split(":", 1)[1].strip()
            continue
        prop = _PROPERTY_RE.match(line)
        if prop:
            current[prop.group(1)] = prop.group(2)
    flush()
    return streams


class AppRouter:
    """Decide and apply the per-application routing policy."""

    def __init__(self, controller: object, settings: object) -> None:
        self.controller = controller
        self.settings = settings

    # ------------------------------------------------------------------ #
    # inspection
    # ------------------------------------------------------------------ #
    def streams(self) -> list[PlaybackStream]:
        """Active playback streams as reported by ``pactl``."""
        result = self._run(["pactl", "list", "sink-inputs"])
        if result is None:
            return []
        if not getattr(result, "ok", False):
            return []
        return parse_sink_inputs(getattr(result, "output", "") or "")

    def route_for(self, stream: PlaybackStream) -> str:
        routes = getattr(self.settings, "app_routing", {}) or {}
        mode = str(routes.get(route_key(stream), "eq"))
        return mode if mode in ROUTE_MODES else "eq"

    # ------------------------------------------------------------------ #
    # actions
    # ------------------------------------------------------------------ #
    def route(self, stream: PlaybackStream, mode: str) -> str:
        """Apply *mode* to *stream* and remember it for this binary."""
        if mode not in ROUTE_MODES:
            return f"unknown routing mode: {mode}"
        key = route_key(stream)
        routes = getattr(self.settings, "app_routing", None)
        if isinstance(routes, dict):
            if mode == "eq":
                routes.pop(key, None)
            else:
                routes[key] = mode

        if mode == "bypass":
            target = self._hardware_target()
            if target is None:
                return "no hardware sink available to bypass into"
            moved = self._move(stream, target)
            if not moved:
                return f"cannot move {stream.label} to {target}"
            return f"{stream.label}: bypassed to {target}"

        if mode == "flat":
            moved = self._move(stream, filter_chain.SINK_NODE_NAME)
            applied = self._apply_flat()
            if not moved:
                return f"cannot move {stream.label} to the equalizer sink"
            if not applied:
                return f"{stream.label}: moved to the equalizer sink (flat curve not applied)"
            return f"{stream.label}: equalizer on the flat profile"

        moved = self._move(stream, filter_chain.SINK_NODE_NAME)
        if not moved:
            return f"cannot return {stream.label} to the equalizer sink"
        return f"{stream.label}: equalized again"

    # ------------------------------------------------------------------ #
    # helpers
    # ------------------------------------------------------------------ #
    def _run(self, args: list[str]) -> object | None:
        runner = getattr(self.controller, "_run", None)
        if runner is None:
            return None
        try:
            return runner(args, 8.0)
        except Exception:  # pragma: no cover - the runner never raises by design
            return None

    def _hardware_target(self) -> str | None:
        resolver = getattr(self.controller, "resolve_target", None)
        if callable(resolver):
            try:
                target = resolver()
            except Exception:  # pragma: no cover - defensive
                target = None
            if target:
                return str(target)
        sinks = getattr(self.controller, "sinks", None)
        if not callable(sinks):
            return None
        try:
            for sink in sinks():
                if not getattr(sink, "is_copper", False) and getattr(sink, "is_hardware", False):
                    return str(getattr(sink, "key", "") or getattr(sink, "name", ""))
        except Exception:  # pragma: no cover - defensive
            return None
        return None

    def _move(self, stream: PlaybackStream, target: str) -> bool:
        if not target:
            return False
        result = self._run(["pactl", "move-sink-input", str(stream.id), target])
        return bool(result is not None and getattr(result, "ok", False))

    def _apply_flat(self) -> bool:
        apply = getattr(self.controller, "apply_live", None)
        if not callable(apply):
            return False
        flat = EQState(name="Flat")
        flat.clear()
        try:
            result = apply(flat)
        except Exception:  # pragma: no cover - defensive
            return False
        return bool(result is not None and getattr(result, "ok", False))
