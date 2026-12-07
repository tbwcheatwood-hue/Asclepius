"""Event-driven PipeWire sink discovery.

The UI needs to know which physical sinks exist so it can retarget the filter
chain and apply a per-device preset.  Nothing here polls: :class:`DeviceWatcher`
subscribes to ``pactl subscribe`` (or ``pw-mon -p`` as a fallback) and refreshes
through a single debounced timer when a sink/server event arrives.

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
    "SinkInfo",
    "parse_pactl_sinks",
    "parse_pw_dump",
    "parse_wpctl_status",
    "pick_hardware_sink",
]

_LOGGER = logging.getLogger(__name__)

#: Node names of the sinks Copper EQ itself creates.
COPPER_PREFIX = "copper_eq"
COPPER_DESCRIPTION = "copper eq"

_SINK_CLASS = "Audio/Sink"
_DEBOUNCE_MS = 250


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

    @property
    def display_name(self) -> str:
        return self.description or self.nick or self.name or f"sink {self.id}"

    @property
    def key(self) -> str:
        """Stable identity used for per-device presets."""
        return self.name or str(self.id)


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


def _text(value: object, default: str = "") -> str:
    if value is None:
        return default
    try:
        return str(value)
    except Exception:  # pragma: no cover - defensive
        return default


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


def _sink_from_node(node: object) -> SinkInfo | None:
    """Convert one ``pw-dump`` object into a :class:`SinkInfo` (or ``None``)."""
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
    return SinkInfo(
        id=_as_int(node.get("id"), 0),
        name=name or f"node-{_as_int(node.get('id'), 0)}",
        description=description,
        nick=nick,
        media_class=media_class,
        priority=priority,
        is_hardware=False if is_copper else _looks_hardware(name, description, properties),
        is_copper=is_copper,
    )


def _dedupe(sinks: list[SinkInfo]) -> list[SinkInfo]:
    seen: set[str] = set()
    unique: list[SinkInfo] = []
    for sink in sinks:
        if sink.key in seen:
            continue
        seen.add(sink.key)
        unique.append(sink)
    unique.sort(key=lambda sink: (-sink.priority, sink.key))
    return unique


def parse_pw_dump(data: str | list | dict | None) -> list[SinkInfo]:
    """Parse ``pw-dump`` output into sinks.  Never raises."""
    if data is None:
        return []
    if isinstance(data, (str, bytes)):
        try:
            payload = json.loads(data)
        except (json.JSONDecodeError, UnicodeDecodeError, TypeError, ValueError):
            return []
    else:
        payload = data
    if isinstance(payload, dict):
        payload = payload.get("objects") or payload.get("data") or []
    if not isinstance(payload, list):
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


_PACTL_SINK_RE = re.compile(r"^Sink #(\d+)\s*$")
_PACTL_PROP_RE = re.compile(r'^\s+([\w.\-]+)\s*=\s*(.*)$')


def parse_pactl_sinks(text: str | None) -> list[SinkInfo]:
    """Parse ``pactl list sinks`` into sinks.  Never raises."""
    if not text:
        return []
    sinks: list[SinkInfo] = []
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
        hardware = (
            "HARDWARE" in flags
            or _looks_hardware(name, description, properties)
        )
        sinks.append(
            SinkInfo(
                id=_as_int(current.get("id"), 0),
                name=name,
                description=description,
                nick=_text(properties.get("node.nick")),
                media_class=_SINK_CLASS,
                priority=_as_int(properties.get("node.priority.session"), 0),
                is_hardware=False if is_copper else hardware,
                is_copper=is_copper,
            )
        )

    for raw_line in text.splitlines():
        match = _PACTL_SINK_RE.match(raw_line.strip())
        if match:
            flush()
            current = {"id": match.group(1), "properties": {}}
            in_properties = False
            continue
        if current is None:
            continue
        stripped = raw_line.strip()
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

    flush()
    return _dedupe(sinks)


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

    An explicitly *preferred* name always wins, then the highest priority
    non-copper sink, then any non-copper sink.
    """
    if not sinks:
        return None
    if preferred:
        for sink in sinks:
            if sink.name == preferred or sink.key == preferred:
                return sink
    hardware = [sink for sink in sinks if not sink.is_copper]
    if not hardware:
        return None
    return max(hardware, key=lambda sink: (sink.is_hardware, sink.priority))


class DeviceWatcher(QObject):
    """Watch PipeWire sinks without polling.

    ``sinksChanged`` carries ``list[SinkInfo]`` and ``defaultSinkChanged`` the
    :class:`SinkInfo` (or ``None``) that is currently the default output.
    """

    sinksChanged = Signal(list)
    defaultSinkChanged = Signal(object)

    def __init__(self, parent=None, *, debounce_ms: int = _DEBOUNCE_MS) -> None:
        super().__init__(parent)
        self._sinks: list[SinkInfo] = []
        self._default: SinkInfo | None = None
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
        """Start listening for sink events (idempotent)."""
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
        if not process.waitForStarted(1500):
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
        if process.waitForStarted(1500):
            self._event_process = process
        else:
            process.deleteLater()

    def _on_event_process_finished(self, *_args) -> None:
        self._event_process = None
        if self._running:
            self._timer.start(1000)

    def _on_event_data(self) -> None:
        process = self._event_process
        if process is None:
            return
        data = bytes(process.readAllStandardOutput().data()).lower()
        if not data:
            return
        if b"sink" in data or b"server" in data or b"node" in data:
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
                process.waitForFinished(500)
            except RuntimeError:  # pragma: no cover - already deleted
                pass
            process.deleteLater()

    # -- discovery --------------------------------------------------------- #
    def refresh(self) -> None:
        """Read the current sink list (debounced by the watcher)."""
        if not self._running:
            return
        if self._dump_process is not None:
            self._pending = True
            return
        process = QProcess(self)
        process.finished.connect(self._on_dump_finished)
        process.start("pw-dump", [])
        if not process.waitForStarted(1500):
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
        if not sinks:
            self._read_pactl_fallback()
            return
        self._finish_refresh(sinks)

    def _read_pactl_fallback(self) -> None:
        process = QProcess(self)
        process.finished.connect(self._on_pactl_finished)
        process.start("pactl", ["list", "sinks"])
        if not process.waitForStarted(1500):
            process.deleteLater()
            self._finish_refresh([])
            return
        self._dump_process = process

    def _on_pactl_finished(self, *_args) -> None:
        process = self._dump_process
        self._dump_process = None
        text = ""
        if process is not None:
            text = bytes(process.readAllStandardOutput().data()).decode("utf-8", "replace")
            process.deleteLater()
        self._finish_refresh(parse_pactl_sinks(text))

    def _finish_refresh(self, sinks: list[SinkInfo]) -> None:
        self._sinks = sinks
        self.sinksChanged.emit(list(sinks))
        self._read_default_sink()

    def _read_default_sink(self) -> None:
        process = QProcess(self)
        process.finished.connect(self._on_default_finished)
        process.start("pactl", ["get-default-sink"])
        if not process.waitForStarted(1500):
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
        if sink == self._default:
            return
        self._default = sink
        self.defaultSinkChanged.emit(sink)

    # -- accessors --------------------------------------------------------- #
    def current_sinks(self) -> list[SinkInfo]:
        return list(self._sinks)

    def current_default(self) -> SinkInfo | None:
        return self._default
