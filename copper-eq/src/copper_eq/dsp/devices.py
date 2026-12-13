"""Event-driven PipeWire sink/source discovery.

The UI needs to know which physical sinks exist so it can retarget the filter
chain and apply a per-device preset, and it needs to know about input devices
so the metering panel can explain what is available.  Nothing here polls:
:class:`DeviceWatcher` subscribes to ``pactl subscribe`` (or ``pw-mon -p`` as a
fallback) and refreshes through a single debounced timer when an event arrives.

All parsers are defensive on purpose: PipeWire's JSON changes between releases,
objects can be missing ``info``/``props``/``params`` and ``pactl`` output is
localised and free-form.  They never raise, they skip what they cannot read.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

__all__ = [
    "DeviceWatcher",
    "PortInfo",
    "SinkInfo",
    "SourceInfo",
    "classify_event_line",
    "parse_card_profiles",
    "parse_pactl_ports",
    "parse_pactl_sinks",
    "parse_pactl_sources",
    "parse_pw_dump",
    "parse_pw_dump_ports",
    "parse_pw_dump_sources",
    "parse_wpctl_status",
    "pick_hardware_sink",
    "pick_stereo_profile",
    "pick_surround_profile",
    "port_signature",
    "profile_command",
]

_LOGGER = logging.getLogger(__name__)

#: Node names of the sinks Copper EQ itself creates.
COPPER_PREFIX = "copper_eq"
COPPER_DESCRIPTION = "copper eq"

_SINK_CLASS = "Audio/Sink"
_SOURCE_CLASSES = ("Audio/Source", "Audio/Source/Virtual")
_DEBOUNCE_MS = 250
_START_TIMEOUT_MS = 800


def _as_int(value: object, default: int = 0) -> int:
    try:
        if value is None:
            return default
        if isinstance(value, bool):
            return default
        if isinstance(value, str):
            return int(value, 10)
        if isinstance(value, (int, float)):
            return int(value)
        return default
    except (TypeError, ValueError):
        return default


def _as_float(value: object, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        if isinstance(value, bool):
            return default
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            return float(value)
        return default
    except (TypeError, ValueError):
        return default


def _text(value: object, default: str = "") -> str:
    if value is None:
        return default
    try:
        return str(value)
    except Exception:  # pragma: no cover - defensive
        return default


def _truthy(value: object) -> bool:
    """PipeWire serialises booleans as ``true``/``"true"``/``1``."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return _text(value).strip().lower() in ("true", "1", "yes", "on")


@dataclass(frozen=True, slots=True)
class SinkInfo:
    """One audio sink as reported by PipeWire or PulseAudio."""

    id: int
    name: str
    description: str
    nick: str = ""
    media_class: str = _SINK_CLASS
    priority: int = 0
    is_hardware: bool = False
    is_copper: bool = False
    # -- added detail, all optional so old constructions keep working ------ #
    rate: int = 0
    #: Negotiated channel count; 0 means "not reported" (treated as stereo).
    channels: int = 0
    #: Speaker names in stream order (``("FL", "FR", "FC", "LFE", "RL", "RR")``).
    channel_map: tuple[str, ...] = ()
    form_factor: str = ""
    bus: str = ""
    serial: str = ""
    state: str = ""
    is_bluetooth: bool = False
    is_usb: bool = False
    is_hdmi: bool = False
    is_monitor: bool = False
    is_default: bool = False
    available: bool = True

    @property
    def display_name(self) -> str:
        return self.description or self.nick or self.name or f"sink {self.id}"

    @property
    def is_surround(self) -> bool:
        """True when this sink carries a 5.1 (or bigger) multichannel stream."""
        return self.channels >= 6 or "LFE" in self.channel_map

    @property
    def channel_count(self) -> int:
        """Negotiated channel count, at least 2."""
        return self.channels if self.channels > 0 else 2

    @property
    def key(self) -> str:
        """Stable identity used for per-device presets."""
        return self.name or str(self.id)

    @property
    def kind(self) -> str:
        """Coarse transport label used for icons and grouping."""
        if self.is_copper:
            return "virtual"
        if self.is_bluetooth:
            return "bluetooth"
        if self.is_usb:
            return "usb"
        if self.is_hdmi:
            return "hdmi"
        if self.bus:
            return self.bus
        return "analog" if self.is_hardware else "unknown"

    @property
    def active(self) -> bool:
        """Whether the node is currently processing (not merely available)."""
        return self.available and self.state.lower() == "running"

    @property
    def display_label(self) -> str:
        """``Name · usb · 48 kHz · 2 ch`` for device lists."""
        parts = [self.display_name]
        if self.kind and self.kind != "unknown":
            parts.append(self.kind)
        if self.rate > 0:
            parts.append(f"{self.rate / 1000:g} kHz")
        if self.channels > 0:
            parts.append(f"{self.channels} ch")
        return " · ".join(parts)


@dataclass(frozen=True, slots=True)
class PortInfo:
    """One hardware port of an audio sink (headphones, speakers, HDMI...).

    Ports matter because a single USB DAC or an ALSA card usually exposes
    several of them and the user changes between them with a jack instead of
    switching the whole device.  ``key`` therefore combines the owning node
    and the port, which makes it a stable identity for preset binding.
    """

    id: int
    name: str
    description: str = ""
    device: str = ""
    direction: str = ""
    available: bool = True
    active: bool = False

    @property
    def display_name(self) -> str:
        return self.description or self.name or f"port {self.id}"

    @property
    def key(self) -> str:
        return f"{self.device}:{self.name}" if self.device else self.name


@dataclass(frozen=True, slots=True)
class SourceInfo:
    """One capture device (microphone, monitor or virtual source)."""

    id: int
    name: str
    description: str
    nick: str = ""
    media_class: str = "Audio/Source"
    priority: int = 0
    is_hardware: bool = False
    is_monitor: bool = False
    rate: int = 0
    channels: int = 0
    form_factor: str = ""
    bus: str = ""
    state: str = ""
    is_bluetooth: bool = False
    is_usb: bool = False
    available: bool = True

    @property
    def display_name(self) -> str:
        return self.description or self.nick or self.name or f"source {self.id}"

    @property
    def key(self) -> str:
        return self.name or str(self.id)

    @property
    def kind(self) -> str:
        if self.is_monitor:
            return "monitor"
        if self.is_bluetooth:
            return "bluetooth"
        if self.is_usb:
            return "usb"
        return self.bus or ("analog" if self.is_hardware else "unknown")

    @property
    def display_label(self) -> str:
        parts = [self.display_name]
        if self.kind and self.kind != "unknown":
            parts.append(self.kind)
        if self.rate > 0:
            parts.append(f"{self.rate / 1000:g} kHz")
        if self.channels > 0:
            parts.append(f"{self.channels} ch")
        return " · ".join(parts)


# --------------------------------------------------------------------------- #
# shared property interpretation
# --------------------------------------------------------------------------- #


def _looks_hardware(name: str, description: str, properties: dict[str, object]) -> bool:
    haystack = f"{name} {description}".lower()
    if "null" in haystack and "alsa" not in haystack:
        return False
    if any(str(key).startswith("api.alsa") for key in properties):
        return True
    if any(str(key).startswith("api.bluez") for key in properties):
        return True
    device_api = _text(properties.get("device.api")).lower()
    if device_api in ("alsa", "bluez5", "bluez"):
        return True
    return any(marker in haystack for marker in ("alsa", "bluez", "usb audio", "hdmi"))


def _transport(name: str, description: str, properties: dict[str, object]) -> dict[str, object]:
    """Detect the physical transport of a node from its properties."""
    haystack = f"{name} {description}".lower()
    api = _text(properties.get("device.api")).lower()
    bus = _text(properties.get("device.bus")).lower()
    alsa_path = _text(properties.get("api.alsa.path")).lower()
    bluetooth = (
        name.startswith(("bluez_output", "bluez_input"))
        or "bluez" in api
        or bus in ("bluetooth", "bluez")
        or any(str(key).startswith("api.bluez") for key in properties)
    )
    usb = "usb" in name.lower() or "usb" in alsa_path or bus == "usb"
    hdmi = "hdmi" in haystack or "displayport" in haystack or bus in ("hdmi", "displayport")
    if bluetooth:
        bus = "bluetooth"
    elif usb:
        bus = "usb"
    elif hdmi:
        bus = "hdmi"
    return {
        "bus": bus,
        "is_bluetooth": bluetooth,
        "is_usb": usb and not bluetooth,
        "is_hdmi": hdmi and not bluetooth and not usb,
        "form_factor": _text(properties.get("device.form_factor")).lower()
        or _text(properties.get("device.profile.description")).lower(),
        "serial": _text(properties.get("api.bluez5.address"))
        or _text(properties.get("device.serial"))
        or _text(properties.get("alsa.card_name")),
    }


def _rate_and_channels(info: dict[str, object], properties: dict[str, object]) -> tuple[int, int]:
    """Read the negotiated format, falling back to node properties."""
    rate = _as_int(properties.get("audio.rate"), 0)
    channels = _as_int(properties.get("audio.channels"), 0)
    params = info.get("params")
    if isinstance(params, dict):
        for key in ("Format", "EnumFormat"):
            entries = params.get(key)
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                fmt = entry.get("format")
                if not isinstance(fmt, dict):
                    continue
                rate = _as_int(fmt.get("rate"), rate)
                channels = _as_int(fmt.get("channels"), channels)
                if rate or channels:
                    return rate, channels
    return rate, channels


#: Plain names the parsers map onto the canonical HDMI LPCM order.
_CHANNEL_ALIASES: dict[str, str] = {
    "FL": "FL",
    "FRONT-LEFT": "FL",
    "FRONT_LEFT": "FL",
    "FR": "FR",
    "FRONT-RIGHT": "FR",
    "FRONT_RIGHT": "FR",
    "FC": "FC",
    "FRONT-CENTER": "FC",
    "FRONT_CENTER": "FC",
    "MONO": "FC",
    "LFE": "LFE",
    "LFE1": "LFE",
    "LOW-FREQUENCY": "LFE",
    "LOW_FREQUENCY": "LFE",
    "RL": "RL",
    "REAR-LEFT": "RL",
    "REAR_LEFT": "RL",
    "SL": "RL",
    "SIDE-LEFT": "RL",
    "SIDE_LEFT": "RL",
    "RR": "RR",
    "REAR-RIGHT": "RR",
    "REAR_RIGHT": "RR",
    "SR": "RR",
    "SIDE-RIGHT": "RR",
    "SIDE_RIGHT": "RR",
}


def normalize_channel_names(values: object) -> tuple[str, ...]:
    """Canonical speaker names from a list or a bracketed spa-json string."""
    names: list[str] = []
    if isinstance(values, str):
        text = values.strip().strip("[]")
        parts = [part.strip().strip('"') for part in re.split(r"[\s,]+", text)]
    elif isinstance(values, (list, tuple)):
        parts = [_text(part).strip() for part in values]
    else:
        return ()
    for part in parts:
        key = part.upper().replace(" ", "")
        canonical = _CHANNEL_ALIASES.get(key)
        if canonical and canonical not in names:
            names.append(canonical)
    return tuple(names)


def _channel_map(properties: dict[str, object], info: dict[str, object]) -> tuple[str, ...]:
    """Speaker names from node properties or the negotiated format params."""
    for key in ("audio.position", "audio.channelmap", "channelmap", "channel.map"):
        found = normalize_channel_names(properties.get(key))
        if found:
            return found
    params = info.get("params")
    if isinstance(params, dict):
        for key in ("Format", "EnumFormat"):
            entries = params.get(key)
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                fmt = entry.get("format")
                if not isinstance(fmt, dict):
                    continue
                found = normalize_channel_names(fmt.get("position") or fmt.get("channels"))
                if found:
                    return found
    return ()


def _is_monitor_node(name: str, properties: dict[str, object]) -> bool:
    return (
        name.endswith(".monitor")
        or ".monitor" in name
        or _truthy(properties.get("stream.monitor"))
        or _truthy(properties.get("monitor.channel-volumes"))
    )


def _node_info(node: object) -> tuple[dict[str, object], dict[str, object], str] | None:
    """Return ``(info, props, state)`` for a node object, or ``None``."""
    if not isinstance(node, dict):
        return None
    if node.get("type") != "PipeWire:Interface:Node":
        return None
    info = node.get("info")
    if not isinstance(info, dict):
        return None
    properties = info.get("props")
    if not isinstance(properties, dict):
        properties = {}
    return info, properties, _text(info.get("state")).lower()


def _sink_from_node(node: object) -> SinkInfo | None:
    """Convert one ``pw-dump`` object into a :class:`SinkInfo` (or ``None``)."""
    if not isinstance(node, dict):
        return None
    parsed = _node_info(node)
    if parsed is None:
        return None
    info, properties, state = parsed
    media_class = _text(properties.get("media.class"))
    if media_class != _SINK_CLASS:
        return None
    name = _text(properties.get("node.name"))
    description = _text(properties.get("node.description")) or _text(properties.get("node.nick"))
    nick = _text(properties.get("node.nick"))
    lowered = f"{name} {description}".lower()
    is_copper = name.startswith(COPPER_PREFIX) or COPPER_DESCRIPTION in lowered
    priority = _as_int(
        properties.get("priority.session"),
        _as_int(properties.get("priority.driver"), 0),
    )
    rate, channels = _rate_and_channels(info, properties)
    transport = _transport(name, description, properties)
    channel_map = _channel_map(properties, info)
    return SinkInfo(
        id=_as_int(node.get("id"), 0),
        name=name or f"node-{_as_int(node.get('id'), 0)}",
        description=description,
        nick=nick,
        media_class=media_class,
        priority=priority,
        is_hardware=False if is_copper else _looks_hardware(name, description, properties),
        is_copper=is_copper,
        rate=rate,
        channels=channels or len(channel_map),
        channel_map=channel_map,
        form_factor=_text(transport["form_factor"]),
        bus=_text(transport["bus"]),
        serial=_text(transport["serial"]),
        state=state,
        is_bluetooth=bool(transport["is_bluetooth"]),
        is_usb=bool(transport["is_usb"]),
        is_hdmi=bool(transport["is_hdmi"]),
        is_monitor=_is_monitor_node(name, properties),
        available=state not in ("error",),
    )


def _source_from_node(node: object) -> SourceInfo | None:
    """Convert one ``pw-dump`` object into a :class:`SourceInfo` (or ``None``)."""
    if not isinstance(node, dict):
        return None
    parsed = _node_info(node)
    if parsed is None:
        return None
    info, properties, state = parsed
    media_class = _text(properties.get("media.class"))
    if media_class not in _SOURCE_CLASSES:
        return None
    name = _text(properties.get("node.name"))
    description = _text(properties.get("node.description")) or _text(properties.get("node.nick"))
    rate, channels = _rate_and_channels(info, properties)
    transport = _transport(name, description, properties)
    return SourceInfo(
        id=_as_int(node.get("id"), 0),
        name=name or f"node-{_as_int(node.get('id'), 0)}",
        description=description,
        nick=_text(properties.get("node.nick")),
        media_class=media_class,
        priority=_as_int(properties.get("priority.session"), 0),
        is_hardware=_looks_hardware(name, description, properties),
        is_monitor=_is_monitor_node(name, properties),
        rate=rate,
        channels=channels,
        form_factor=_text(transport["form_factor"]),
        bus=_text(transport["bus"]),
        state=state,
        is_bluetooth=bool(transport["is_bluetooth"]),
        is_usb=bool(transport["is_usb"]),
        available=state not in ("error",),
    )


def _payload(data: str | bytes | list | dict | None) -> list | None:
    if data is None:
        return None
    if isinstance(data, (str, bytes)):
        try:
            payload = json.loads(data)
        except (json.JSONDecodeError, UnicodeDecodeError, TypeError, ValueError):
            return None
    else:
        payload = data
    if isinstance(payload, dict):
        payload = payload.get("objects") or payload.get("data") or []
    return payload if isinstance(payload, list) else None


def _dedupe(sinks: list[SinkInfo]) -> list[SinkInfo]:
    seen: set[str] = set()
    unique: list[SinkInfo] = []
    for sink in sinks:
        if sink.key in seen:
            continue
        seen.add(sink.key)
        unique.append(sink)
    unique.sort(key=lambda sink: (not sink.available, -sink.priority, sink.key))
    return unique


def _dedupe_sources(sources: list[SourceInfo]) -> list[SourceInfo]:
    seen: set[str] = set()
    unique: list[SourceInfo] = []
    for source in sources:
        if source.key in seen:
            continue
        seen.add(source.key)
        unique.append(source)
    # Monitors last: they are useful for metering but never a default input.
    unique.sort(key=lambda src: (src.is_monitor, not src.available, -src.priority, src.key))
    return unique


def parse_pw_dump_ports(data: str | list | dict | None) -> list[PortInfo]:
    """Every sink port reported by ``pw-dump`` (headphones, speakers, HDMI)."""
    objects = _payload(data)
    if not objects:
        return []
    node_names: dict[int, str] = {}
    for node in objects:
        if not isinstance(node, dict) or node.get("type") != "PipeWire:Interface:Node":
            continue
        info = node.get("info")
        props = (info or {}).get("props") if isinstance(info, dict) else {}
        props = props if isinstance(props, dict) else {}
        node_id = _as_int(node.get("id"), 0)
        name = _text(props.get("node.name"))
        if node_id and name:
            node_names[node_id] = name

    ports: list[PortInfo] = []
    seen: set[tuple[str, str]] = set()
    for port in objects:
        if not isinstance(port, dict) or port.get("type") != "PipeWire:Interface:Port":
            continue
        info = port.get("info")
        props = (info or {}).get("props") if isinstance(info, dict) else {}
        props = props if isinstance(props, dict) else {}
        name = _text(props.get("port.name")) or _text(props.get("port.alias"))
        if not name:
            continue
        direction = _text(props.get("port.direction")).lower()
        # Audio reaches a sink through its input ports; ignore stream ports.
        if direction and direction not in ("in", "input"):
            continue
        node_id = _as_int(props.get("node.id"), 0)
        device = node_names.get(node_id, "")
        if not device:
            continue
        state = _text(info.get("state")).lower() if isinstance(info, dict) else ""
        identifier = (device, name)
        if identifier in seen:
            continue
        seen.add(identifier)
        ports.append(
            PortInfo(
                id=_as_int(port.get("id"), 0),
                name=name,
                description=_text(props.get("port.alias")) or name,
                device=device,
                direction="in",
                available=state not in ("error", "unavailable"),
                active=state == "running",
            )
        )
    return ports


def parse_pactl_ports(text: str | None) -> list[PortInfo]:
    """Parse the ``Ports:`` blocks of ``pactl list sinks``."""
    ports: list[PortInfo] = []
    device = ""
    active_port = ""
    in_ports = False
    for raw in (text or "").splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if stripped.startswith("Name:") and not device:
            device = stripped.split(":", 1)[1].strip()
            continue
        if stripped.startswith("Active Port:"):
            active_port = stripped.split(":", 1)[1].strip()
            continue
        if stripped.startswith("Ports:"):
            in_ports = True
            continue
        if in_ports:
            if not line.startswith("\t\t") and not line.startswith("    "):
                in_ports = False
                continue
            name = stripped.split(":", 1)[0].strip()
            if not name or ":" not in stripped:
                continue
            description = stripped.split(":", 1)[1].strip()
            lowered = description.lower()
            available = not ("available: no" in lowered or "not available" in lowered)
            ports.append(
                PortInfo(
                    id=len(ports),
                    name=name,
                    description=description.split("(type:")[0].strip() or name,
                    device=device,
                    direction="in",
                    available=available,
                    active=name == active_port,
                )
            )
    return ports


def port_signature(
    sinks: list[SinkInfo],
    ports: list[PortInfo] | None = None,
    default_name: str = "",
) -> str:
    """A compact fingerprint of the active output device *and* its port.

    Any change to the sink set, the active port or the default sink produces a
    different string, so the watcher can tell a real switch from a poll tick.
    """
    names = ",".join(sorted(sink.key for sink in sinks))
    active_ports = ",".join(
        sorted(f"{info.device}:{info.name}" for info in (ports or []) if info.active)
    )
    return f"{default_name}|{active_ports}|{names}"


def parse_pw_dump(data: str | list | dict | None) -> list[SinkInfo]:
    """Parse ``pw-dump`` output into sinks.  Never raises."""
    payload = _payload(data)
    if payload is None:
        return []
    sinks: list[SinkInfo] = []
    for node in payload:
        try:
            sink = _sink_from_node(node)
        except Exception:  # pragma: no cover - absolute last resort
            continue
        if sink is not None:
            sinks.append(sink)
    return _dedupe(sinks)


def parse_pw_dump_sources(data: str | list | dict | None) -> list[SourceInfo]:
    """Parse ``pw-dump`` output into capture sources.  Never raises."""
    payload = _payload(data)
    if payload is None:
        return []
    sources: list[SourceInfo] = []
    for node in payload:
        try:
            source = _source_from_node(node)
        except Exception:  # pragma: no cover - absolute last resort
            continue
        if source is not None:
            sources.append(source)
    return _dedupe_sources(sources)


_PACTL_SINK_RE = re.compile(r"^Sink #(\d+)\s*$")
_PACTL_SOURCE_RE = re.compile(r"^Source #(\d+)\s*$")
_PACTL_PROP_RE = re.compile(r'^\s+([\w.\-]+)\s*=\s*(.*)$')


def parse_pactl_sinks(text: str | None) -> list[SinkInfo]:
    """Parse ``pactl list sinks`` into sinks.  Never raises."""
    return _parse_pactl_objects(text, _PACTL_SINK_RE, sink=True)  # type: ignore[return-value]


def parse_pactl_sources(text: str | None) -> list[SourceInfo]:
    """Parse ``pactl list sources`` into sources.  Never raises."""
    return _parse_pactl_objects(text, _PACTL_SOURCE_RE, sink=False)  # type: ignore[return-value]


def _parse_pactl_objects(
    text: str | None,
    header: re.Pattern[str],
    *,
    sink: bool,
) -> list[SinkInfo] | list[SourceInfo]:
    if not text:
        return []
    objects: list = []
    current: dict[str, object] | None = None
    in_properties = False

    def flush() -> None:
        if not current:
            return
        name = _text(current.get("name"))
        if not name:
            return
        properties = current.get("properties") or {}
        if not isinstance(properties, dict):
            properties = {}
        description = _text(current.get("description")) or name
        lowered = f"{name} {description}".lower()
        is_copper = name.startswith(COPPER_PREFIX) or COPPER_DESCRIPTION in lowered
        flags = _text(current.get("flags")).upper()
        hardware = "HARDWARE" in flags or _looks_hardware(name, description, properties)
        transport = _transport(name, description, properties)
        object_id = _as_int(current.get("id"), 0)
        nick = _text(properties.get("node.nick"))
        priority = _as_int(properties.get("node.priority.session"), 0)
        rate = _as_int(properties.get("sample.specification.rate"), 0) or _as_int(
            properties.get("audio.rate"), 0
        )
        channels = _as_int(properties.get("audio.channels"), 0)
        sample = current.get("sample_specification")
        if isinstance(sample, str):
            match = re.search(r"(\d+)ch", sample)
            if match:
                channels = max(channels, _as_int(match.group(1), 0))
            rate_match = re.search(r"(\d+)\s*Hz", sample)
            if rate_match:
                rate = rate or _as_int(rate_match.group(1), 0)
        channel_map = normalize_channel_names(current.get("channel_map"))
        channels = channels or len(channel_map)
        form_factor = _text(transport["form_factor"])
        bus = _text(transport["bus"])
        state = _text(current.get("state")).lower()
        is_bluetooth = bool(transport["is_bluetooth"])
        is_usb = bool(transport["is_usb"])
        if sink:
            objects.append(
                SinkInfo(
                    id=object_id,
                    name=name,
                    description=description,
                    nick=nick,
                    media_class=_SINK_CLASS,
                    priority=priority,
                    is_hardware=False if is_copper else hardware,
                    is_copper=is_copper,
                    rate=rate,
                    channels=channels,
                    channel_map=channel_map,
                    form_factor=form_factor,
                    bus=bus,
                    state=state,
                    is_bluetooth=is_bluetooth,
                    is_usb=is_usb,
                    is_hdmi=bool(transport["is_hdmi"]),
                )
            )
        else:
            objects.append(
                SourceInfo(
                    id=object_id,
                    name=name,
                    description=description,
                    nick=nick,
                    media_class="Audio/Source",
                    priority=priority,
                    is_hardware=hardware,
                    is_monitor="monitor" in lowered or name.endswith(".monitor"),
                    rate=rate,
                    channels=channels,
                    form_factor=form_factor,
                    bus=bus,
                    state=state,
                    is_bluetooth=is_bluetooth,
                    is_usb=is_usb,
                )
            )

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        match = header.match(stripped)
        if match:
            flush()
            current = {"id": match.group(1), "properties": {}}
            in_properties = False
            continue
        if current is None:
            continue
        if not stripped:
            continue
        if stripped.startswith("Properties:"):
            in_properties = True
            continue
        if in_properties:
            prop = _PACTL_PROP_RE.match(raw_line)
            if prop:
                value = prop.group(2).strip().strip('"')
                properties = current.setdefault("properties", {})
                if isinstance(properties, dict):
                    properties[prop.group(1)] = value
                continue
            if not raw_line.startswith((" ", "\t")):
                in_properties = False
        if stripped.startswith("Name:"):
            current["name"] = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("Description:"):
            current["description"] = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("Flags:"):
            current["flags"] = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("State:"):
            current["state"] = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("Sample Specification:"):
            current["sample_specification"] = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("Channel Map:"):
            current["channel_map"] = stripped.split(":", 1)[1].strip()

    flush()
    if sink:
        return _dedupe(list(objects))
    return _dedupe_sources(list(objects))


#: Card profile rows as ``pactl list cards`` prints them.
_CARD_PROFILE_RE = re.compile(r"^(output:[^:\s]+):\s")


def parse_card_profiles(text: str | None) -> list[str]:
    """Profile names from ``pactl list cards`` (e.g. ``output:hdmi-surround``)."""
    profiles: list[str] = []
    for raw in (text or "").splitlines():
        match = _CARD_PROFILE_RE.match(raw.strip())
        if not match:
            continue
        name = match.group(1)
        if name not in profiles:
            profiles.append(name)
    return profiles


def _extra_index(name: str) -> int:
    match = re.search(r"-extra(\d+)$", name)
    return _as_int(match.group(1), 0) if match else 0


def pick_surround_profile(profiles: list[str] | tuple[str, ...]) -> str | None:
    """The HDMI 5.1 profile to switch to, or ``None`` when the card has none."""
    names = [str(name) for name in (profiles or [])]
    if "output:hdmi-surround" in names:
        return "output:hdmi-surround"
    extra = sorted(
        (name for name in names if re.fullmatch(r"output:hdmi-surround-extra\d+", name)),
        key=_extra_index,
    )
    if extra:
        return extra[0]
    for name in names:
        if "surround" in name.lower():
            return name
    return None


def pick_stereo_profile(profiles: list[str] | tuple[str, ...]) -> str | None:
    """The stereo profile to switch back to, or ``None``."""
    names = [str(name) for name in (profiles or [])]
    if "output:hdmi-stereo" in names:
        return "output:hdmi-stereo"
    for name in names:
        if "hdmi-stereo" in name.lower():
            return name
    for name in names:
        lowered = name.lower()
        if "stereo" in lowered and "surround" not in lowered:
            return name
    return None


def profile_command(card: str, profile: str) -> list[str]:
    """``pactl`` argv that switches *card* to *profile* (empty when invalid)."""
    card_text = _text(card).strip()
    profile_text = _text(profile).strip()
    if not card_text or not profile_text:
        return []
    return ["pactl", "set-card-profile", card_text, profile_text]


def parse_wpctl_status(text: str | None) -> dict[str, object]:
    """Best-effort parse of ``wpctl status``; never raises.

    Returns ``{"default_sink": str, "sinks": [(id, description), ...]}``.
    ``wpctl`` prints descriptions rather than node names, so this is only used
    as a last-resort fallback for the default sink.
    """
    result: dict[str, object] = {"default_sink": "", "sinks": []}
    if not text:
        return result
    sinks: list[tuple[int, str]] = []
    in_sinks = False
    for line in text.splitlines():
        if "Sinks:" in line and not line.strip().startswith(("│", "└")):
            in_sinks = True
            continue
        if in_sinks and ("Sources:" in line or "Filters:" in line or "Streams:" in line):
            break
        if not in_sinks:
            continue
        match = re.search(r"(\d+)\.\s+(.+?)(?:\s+\[.*)?$", line.strip().lstrip("│├└─ "))
        if not match:
            continue
        sinks.append((_as_int(match.group(1), 0), match.group(2).strip()))
        if "*" in line:
            result["default_sink"] = match.group(2).strip()
    result["sinks"] = sinks
    return result


def pick_hardware_sink(sinks: list[SinkInfo], preferred: str | None = None) -> SinkInfo | None:
    """Choose the physical sink the chain should feed.

    An explicitly *preferred* name always wins (the user picked it), then the
    best available non-copper, non-monitor sink: hardware nodes first, higher
    session priority next, and running/idle nodes over suspended ones.
    """
    if not sinks:
        return None
    if preferred:
        for sink in sinks:
            if sink.name == preferred or sink.key == preferred:
                return sink
    candidates = [sink for sink in sinks if not sink.is_copper and not sink.is_monitor]
    if not candidates:
        return None
    ranked = sorted(
        candidates,
        key=lambda sink: (
            not sink.available,
            not sink.is_hardware,
            sink.state.lower() == "suspended",
            -sink.priority,
            sink.key,
        ),
    )
    return ranked[0]


_EVENT_RE = re.compile(r"event '[^']*' on ([a-z][a-z-]*)", re.IGNORECASE)


def classify_event_line(line: str) -> str | None:
    """Classify one ``pactl subscribe`` line: ``sink``/``source``/``server``.

    Returns ``None`` for anything else (including malformed or localised text)
    so the watcher can ignore it safely.
    """
    if not line:
        return None
    match = _EVENT_RE.search(line.strip().lower())
    if not match:
        return None
    kind = match.group(1)
    return kind if kind in ("sink", "source", "server") else None


class DeviceWatcher(QObject):
    """Watch PipeWire sinks and sources without polling.

    ``sinksChanged`` carries ``list[SinkInfo]``, ``sourcesChanged`` carries
    ``list[SourceInfo]`` and ``defaultSinkChanged`` the :class:`SinkInfo` (or
    ``None``) that is currently the default output.
    """

    sinksChanged = Signal(list)
    sourcesChanged = Signal(list)
    defaultSinkChanged = Signal(object)
    #: Emitted with the active hardware sink key when the output or its port
    #: changes.  Never emitted for a poll tick that found nothing new.
    outputChanged = Signal(str)

    def __init__(self, parent=None, *, debounce_ms: int = _DEBOUNCE_MS) -> None:
        super().__init__(parent)
        self._sinks: list[SinkInfo] = []
        self._sources: list[SourceInfo] = []
        self._ports: list[PortInfo] = []
        self._default: SinkInfo | None = None
        self._output_signature = ""
        self._event_process: QProcess | None = None
        self._dump_process: QProcess | None = None
        self._default_process: QProcess | None = None
        self._pending = False
        self._running = False
        self._warned = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(max(50, int(debounce_ms)))
        self._timer.timeout.connect(self.refresh)

    # -- lifecycle --------------------------------------------------------- #
    def start(self) -> None:
        """Start listening for sink/source events (idempotent)."""
        if self._running:
            return
        self._running = True
        self._start_event_listener()
        self.refresh()

    def _start_event_listener(self) -> None:
        process = QProcess(self)
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        process.readyReadStandardOutput.connect(self._on_event_data)
        process.finished.connect(self._on_event_process_finished)
        process.start("pactl", ["subscribe"])
        if not process.waitForStarted(_START_TIMEOUT_MS):
            process.deleteLater()
            self._start_pw_mon_fallback()
            return
        self._event_process = process

    def _start_pw_mon_fallback(self) -> None:
        """Fall back to ``pw-mon -p`` when PulseAudio tooling is unavailable."""
        if not self._warned:
            self._warned = True
            _LOGGER.warning("pactl subscribe unavailable, falling back to pw-mon")
        process = QProcess(self)
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        process.readyReadStandardOutput.connect(self._on_pw_mon_data)
        process.start("pw-mon", ["-p"])
        if process.waitForStarted(_START_TIMEOUT_MS):
            self._event_process = process
        else:
            process.deleteLater()

    def _on_event_process_finished(self, *_args) -> None:
        self._event_process = None
        if self._running:
            self._timer.start(1000)

    def handle_event_text(self, text: str) -> bool:
        """Schedule a refresh when *text* contains a relevant event.

        Split out from the QProcess slot so the event contract can be tested
        without a live PulseAudio server.
        """
        relevant = False
        for line in (text or "").splitlines():
            kind = classify_event_line(line)
            if kind in ("sink", "source", "server"):
                relevant = True
                break
        if relevant and self._running:
            self._timer.start()
            return True
        return False

    def _on_event_data(self) -> None:
        process = self._event_process
        if process is None:
            return
        data = bytes(process.readAllStandardOutput().data()).decode("utf-8", "replace")
        if self.handle_event_text(data):
            return
        # pulseaudio emits "Event 'change' on sink #1"; pw-mon does not, so a
        # generic node/device mention still triggers a debounced refresh.
        lowered = data.lower()
        if self._running and ("node" in lowered or "device" in lowered):
            self._timer.start()

    def _on_pw_mon_data(self) -> None:
        process = self._event_process
        if process is None:
            return
        data = bytes(process.readAllStandardOutput().data()).lower()
        if b"node" in data or b"device" in data:
            self._timer.start()

    def stop(self) -> None:
        """Stop listening and kill every child process."""
        self._running = False
        self._timer.stop()
        for attribute in ("_event_process", "_dump_process", "_default_process"):
            process: QProcess | None = getattr(self, attribute)
            setattr(self, attribute, None)
            if process is None:
                continue
            try:
                process.kill()
                process.waitForFinished(300)
            except RuntimeError:  # pragma: no cover - already deleted
                pass
            process.deleteLater()
        self._pending = False

    # -- discovery --------------------------------------------------------- #
    def refresh(self) -> None:
        """Read the current sink/source list (debounced by the watcher)."""
        if not self._running:
            return
        if self._dump_process is not None:
            self._pending = True
            return
        process = QProcess(self)
        process.finished.connect(self._on_dump_finished)
        process.start("pw-dump", [])
        if not process.waitForStarted(_START_TIMEOUT_MS):
            process.deleteLater()
            self._read_pactl_fallback()
            return
        self._dump_process = process

    def _on_dump_finished(self, *_args) -> None:
        process = self._dump_process
        self._dump_process = None
        text = ""
        if process is not None:
            text = bytes(process.readAllStandardOutput().data()).decode("utf-8", "replace")
            process.deleteLater()
        sinks = parse_pw_dump(text)
        sources = parse_pw_dump_sources(text)
        if not sinks:
            self._read_pactl_fallback()
            return
        self._finish_refresh(sinks, sources, parse_pw_dump_ports(text))

    def _read_pactl_fallback(self) -> None:
        process = QProcess(self)
        process.finished.connect(self._on_pactl_finished)
        process.start("pactl", ["list", "sinks"])
        if not process.waitForStarted(_START_TIMEOUT_MS):
            process.deleteLater()
            self._finish_refresh([], [])
            return
        self._dump_process = process

    def _on_pactl_finished(self, *_args) -> None:
        process = self._dump_process
        self._dump_process = None
        text = ""
        if process is not None:
            text = bytes(process.readAllStandardOutput().data()).decode("utf-8", "replace")
            process.deleteLater()
        self._finish_refresh(parse_pactl_sinks(text), [], parse_pactl_ports(text))

    def _finish_refresh(
        self,
        sinks: list[SinkInfo],
        sources: list[SourceInfo] | None = None,
        ports: list[PortInfo] | None = None,
    ) -> None:
        self._sinks = sinks
        self.sinksChanged.emit(list(sinks))
        if sources is not None:
            self._sources = sources
            self.sourcesChanged.emit(list(sources))
        if ports is not None:
            self._ports = ports
        self._update_output()
        self._read_default_sink()

    def _read_default_sink(self) -> None:
        process = QProcess(self)
        process.finished.connect(self._on_default_finished)
        process.start("pactl", ["get-default-sink"])
        if not process.waitForStarted(_START_TIMEOUT_MS):
            process.deleteLater()
            self._set_default(None)
            return
        self._default_process = process

    def _on_default_finished(self, *_args) -> None:
        process = self._default_process
        self._default_process = None
        name = ""
        if process is not None:
            name = bytes(process.readAllStandardOutput().data()).decode("utf-8", "replace").strip()
            process.deleteLater()
        sink = next((s for s in self._sinks if s.name == name or s.key == name), None)
        self._set_default(sink)

    def _set_default(self, sink: SinkInfo | None) -> None:
        changed = sink != self._default
        self._default = sink
        if changed:
            self.defaultSinkChanged.emit(sink)
        self._update_output()

    # -- output / port tracking --------------------------------------------
    def active_output_key(self) -> str:
        """The hardware sink the equalizer should play into."""
        default = self._default
        if default is not None and not default.is_copper:
            return default.key
        hardware = pick_hardware_sink(self._sinks)
        return hardware.key if hardware is not None else ""

    def _update_output(self) -> None:
        """Emit :attr:`outputChanged` only when device or port really changed."""
        signature = port_signature(self._sinks, self._ports, self.active_output_key())
        if signature == self._output_signature:
            return
        first = not self._output_signature
        self._output_signature = signature
        key = self.active_output_key()
        if key or not first:
            self.outputChanged.emit(key)

    def current_ports(self) -> list[PortInfo]:
        return list(self._ports)

    def current_output_signature(self) -> str:
        return self._output_signature

    # -- accessors --------------------------------------------------------- #
    def current_sinks(self) -> list[SinkInfo]:
        return list(self._sinks)

    def current_sources(self) -> list[SourceInfo]:
        return list(self._sources)

    def current_default(self) -> SinkInfo | None:
        return self._default

    def is_running(self) -> bool:
        return self._running
