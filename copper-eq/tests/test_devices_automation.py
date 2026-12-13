"""Device automation, the AutoEQ browser and per-app routing."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from copper_eq import autoeq
from copper_eq.dsp import filter_chain
from copper_eq.dsp.app_routing import AppRouter, PlaybackStream, parse_sink_inputs
from copper_eq.dsp.controller import CommandResult
from copper_eq.dsp.devices import (
    DeviceWatcher,
    PortInfo,
    SinkInfo,
    parse_pactl_ports,
    parse_pw_dump,
    parse_pw_dump_ports,
    port_signature,
)
from copper_eq.model import MAX_BANDS, EQState, FilterType
from copper_eq.paths import AppPaths
from copper_eq.presets import PresetManager
from copper_eq.settings import Settings, load_settings, save_settings


# --------------------------------------------------------------------------- #
# ports and output-change detection
# --------------------------------------------------------------------------- #
def _port_dump(active: str = "analog-output-headphones") -> str:
    """A pw-dump payload with one hardware sink and two ports."""
    ports = []
    for index, (name, alias) in enumerate(
        (
            ("analog-output-headphones", "Headphones"),
            ("analog-output-speaker", "Speaker"),
        )
    ):
        ports.append(
            {
                "id": 90 + index,
                "type": "PipeWire:Interface:Port",
                "info": {
                    "state": "running" if name == active else "idle",
                    "props": {
                        "port.name": name,
                        "port.alias": alias,
                        "port.direction": "in",
                        "node.id": 37,
                    },
                },
            }
        )
    payload = [
        {
            "id": 37,
            "type": "PipeWire:Interface:Node",
            "info": {
                "state": "running",
                "props": {
                    "node.name": "alsa_output.pci-0000_00_1f.3.analog-stereo",
                    "node.description": "Built-in Audio",
                    "media.class": "Audio/Sink",
                    "api.alsa.card.name": "HDA Intel",
                },
            },
        },
        {
            "id": 41,
            "type": "PipeWire:Interface:Node",
            "info": {
                "props": {
                    "node.name": "copper_eq.sink",
                    "node.description": "Copper EQ Sink",
                    "media.class": "Audio/Sink",
                }
            },
        },
        {
            "id": 55,
            "type": "PipeWire:Interface:Port",
            "info": {
                "props": {
                    "port.name": "playback_FL",
                    "port.direction": "out",
                    "node.id": 37,
                }
            },
        },
        *ports,
    ]
    return json.dumps(payload)


def test_parse_pw_dump_ports_reads_sink_input_ports() -> None:
    ports = parse_pw_dump_ports(_port_dump())
    names = {port.name for port in ports}
    assert names == {"analog-output-headphones", "analog-output-speaker"}
    # stream output ports are not sink ports
    assert "playback_FL" not in names
    headphone = next(port for port in ports if port.name == "analog-output-headphones")
    assert headphone.device == "alsa_output.pci-0000_00_1f.3.analog-stereo"
    assert headphone.key == "alsa_output.pci-0000_00_1f.3.analog-stereo:analog-output-headphones"
    assert headphone.display_name == "Headphones"
    assert headphone.available is True


def test_parse_pw_dump_ports_tolerates_junk() -> None:
    assert parse_pw_dump_ports(None) == []
    assert parse_pw_dump_ports("not json") == []
    assert parse_pw_dump_ports(json.dumps([{"type": "PipeWire:Interface:Port"}])) == []


def test_parse_pw_dump_ports_on_the_committed_fixture(fixture_text) -> None:
    # the fixture has no local ports; parsing must not invent any
    assert parse_pw_dump_ports(fixture_text("pw_dump.json")) == []


def test_parse_pactl_ports_reads_the_ports_block() -> None:
    text = (
        "Sink #1\n"
        "\tName: alsa_output.pci-0000_00_1f.3.analog-stereo\n"
        "\tActive Port: analog-output-headphones\n"
        "\tPorts:\n"
        "\t\tanalog-output-headphones: Headphones (type: Headphones, priority: 9900, "
        "availability group: Legacy 1, available: yes)\n"
        "\t\tanalog-output-speaker: Speaker (type: Speaker, priority: 1000, "
        "availability group: Legacy 2, not available)\n"
    )
    ports = parse_pactl_ports(text)
    assert [port.name for port in ports] == [
        "analog-output-headphones",
        "analog-output-speaker",
    ]
    assert ports[0].active is True
    assert ports[0].available is True
    assert ports[1].available is False
    assert ports[0].device == "alsa_output.pci-0000_00_1f.3.analog-stereo"


def test_port_signature_changes_with_the_active_port() -> None:
    sinks = parse_pw_dump(_port_dump())
    headphones = parse_pw_dump_ports(_port_dump("analog-output-headphones"))
    speaker = parse_pw_dump_ports(_port_dump("analog-output-speaker"))
    base = port_signature(sinks, headphones, "alsa_output.pci-0000_00_1f.3.analog-stereo")
    same = port_signature(sinks, headphones, "alsa_output.pci-0000_00_1f.3.analog-stereo")
    moved = port_signature(sinks, speaker, "alsa_output.pci-0000_00_1f.3.analog-stereo")
    assert base == same
    assert base != moved


def test_output_changed_only_fires_on_a_real_change(qapp, fixture_text) -> None:
    watcher = DeviceWatcher()
    seen: list[str] = []
    watcher.outputChanged.connect(seen.append)
    sinks = parse_pw_dump(fixture_text("pw_dump.json"))

    watcher._finish_refresh(sinks, [], parse_pw_dump_ports(_port_dump()))
    assert len(seen) == 1
    # the same state again must not emit
    watcher._finish_refresh(sinks, [], parse_pw_dump_ports(_port_dump()))
    assert len(seen) == 1
    # a different active port is a real switch
    watcher._finish_refresh(sinks, [], parse_pw_dump_ports(_port_dump("analog-output-speaker")))
    assert len(seen) == 2
    assert watcher.current_ports()
    assert watcher.current_output_signature()


def test_active_output_key_prefers_hardware(qapp) -> None:
    watcher = DeviceWatcher()
    sinks = parse_pw_dump(_port_dump())
    watcher._sinks = sinks
    watcher._default = next(sink for sink in sinks if sink.is_copper)
    assert watcher.active_output_key() == "alsa_output.pci-0000_00_1f.3.analog-stereo"


def test_port_info_key_is_stable() -> None:
    port = PortInfo(id=1, name="hdmi-stereo", device="alsa_output.hdmi")
    assert port.key == "alsa_output.hdmi:hdmi-stereo"
    assert PortInfo(id=2, name="solo").key == "solo"


# --------------------------------------------------------------------------- #
# AutoEQ / Squiglink index
# --------------------------------------------------------------------------- #
def test_index_works_offline_and_searches(tmp_path: Path) -> None:
    index = autoeq.AutoEQIndex(tmp_path / "cache")
    count = index.refresh()
    assert count >= 8
    entries = index.entries()
    assert entries
    assert all(entry.key and entry.label for entry in entries)
    assert index.search("").__len__() == len(entries)
    assert {entry.key for entry in index.search("hd 6")} >= {"sennheiser-hd-600"}
    assert index.search("no such headphone") == []
    assert index.entry("sennheiser-hd-650") is not None
    assert index.entry("") is None
    assert (tmp_path / "cache" / "autoeq-index.json").is_file()
    # the cache file round-trips
    reloaded = autoeq.AutoEQIndex(tmp_path / "cache")
    assert len(reloaded.entries()) == count


def test_index_state_for_applies_the_target_curve(tmp_path: Path) -> None:
    index = autoeq.AutoEQIndex(tmp_path / "cache")
    index.refresh()
    flat = index.state_for("sennheiser-hd-600", "Flat")
    harman = index.state_for("sennheiser-hd-600", "Harman")
    assert flat.bands and harman.bands
    assert len(harman.bands) == len(flat.bands) + 3
    assert flat.name.endswith("(Flat)")
    assert harman.name.endswith("(Harman)")
    with pytest.raises(autoeq.AutoEqError):
        index.state_for("unknown-headphone")


def test_index_refresh_picks_up_local_profiles(tmp_path: Path, fixture_text) -> None:
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "My Measured Headphone.txt").write_text(
        fixture_text("autoeq_parametric.txt"), encoding="utf-8"
    )
    index = autoeq.AutoEQIndex(cache)
    count = index.refresh()
    assert count >= 9
    entry = index.entry("my-measured-headphone")
    assert entry is not None
    assert entry.source == "local"
    assert entry.raw_path.endswith(".txt")
    state = index.state_for(entry.key, "Harman")
    assert state.bands


def test_index_survives_a_broken_cache_file(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "autoeq-index.json").write_text("{not json", encoding="utf-8")
    index = autoeq.AutoEQIndex(cache)
    assert index.entries()  # falls back to the seeds
    assert index.refresh() >= 8


def test_target_curves_are_the_documented_set() -> None:
    assert autoeq.AutoEQIndex.target_curves() == ("Flat", "Harman", "Diffuse")


# --------------------------------------------------------------------------- #
# morph_to_target
# --------------------------------------------------------------------------- #
def _measured_state() -> EQState:
    state = EQState(name="Measured")
    state.add_band(freq=100.0, gain=3.0, q=0.7)
    state.add_band(freq=3000.0, gain=-2.0, q=1.2)
    return state


def test_morph_is_deterministic_and_does_not_mutate() -> None:
    state = _measured_state()
    before = state.to_dict()
    first = autoeq.morph_to_target(state, "Harman")
    second = autoeq.morph_to_target(state, "Harman")
    assert state.to_dict() == before
    assert [band.to_dict() for band in first.bands] == [band.to_dict() for band in second.bands]
    assert first is not state
    assert first.bands is not state.bands


def test_morph_flat_keeps_the_measured_curve() -> None:
    state = _measured_state()
    flat = autoeq.morph_to_target(state, "Flat")
    assert len(flat.bands) == len(state.bands)
    assert [band.gain for band in flat.bands] == [band.gain for band in state.bands]
    assert flat.name == "Measured (Flat)"


def test_morph_unknown_target_falls_back_to_flat() -> None:
    state = _measured_state()
    morphed = autoeq.morph_to_target(state, "Nonexistent")
    assert len(morphed.bands) == len(state.bands)
    assert morphed.name.endswith("(Flat)")


def test_morph_clamps_gains_and_respects_the_band_limit() -> None:
    state = EQState(name="Full")
    for index in range(MAX_BANDS):
        state.add_band(freq=50.0 * (1.1**index), gain=0.0, q=1.0)
    morphed = autoeq.morph_to_target(state, "Harman")
    assert len(morphed.bands) <= MAX_BANDS
    for band in morphed.bands:
        assert -24.0 <= band.gain <= 24.0
    assert all(band.type in set(FilterType) for band in morphed.bands)


# --------------------------------------------------------------------------- #
# per-app routing
# --------------------------------------------------------------------------- #
_PACTL_INPUTS = """\
Sink Input #123
\tDriver: protocol-native.c
\tOwner Module: 9
\tClient: 42
\tSink: 2
\tProperties:
\t\tapplication.name = "Firefox"
\t\tapplication.process.binary = "firefox"
\t\tmedia.name = "YouTube"
\t\tapplication.process.user = "listener"
\tCorked: no

Sink Input #124
\tSink: 3
\tProperties:
\t\tmedia.name = "Unnamed stream"
"""


def test_parse_sink_inputs_reads_binary_and_media() -> None:
    streams = parse_sink_inputs(_PACTL_INPUTS)
    assert [stream.id for stream in streams] == [123, 124]
    assert streams[0].binary == "firefox"
    assert streams[0].name == "Firefox"
    assert streams[0].media == "YouTube"
    assert streams[0].sink == "2"
    assert streams[1].binary == ""
    assert streams[1].key == "Unnamed stream"
    assert "Firefox" in streams[0].label


def test_parse_sink_inputs_tolerates_empty_and_garbage() -> None:
    assert parse_sink_inputs("") == []
    assert parse_sink_inputs(None) == []
    assert parse_sink_inputs("Sink Input #nope\n\tProperties:\n") == []


class _Rig:
    """A controller stand-in that records every command."""

    def __init__(self, target: str = "alsa_output.test") -> None:
        self.calls: list[list[str]] = []
        self.applied: list[EQState] = []
        self.target = target
        self.sinks_list = [
            SinkInfo(id=7, name=target, description="Test Sink", is_hardware=True),
            SinkInfo(
                id=41,
                name=filter_chain.SINK_NODE_NAME,
                description="Copper EQ Sink",
                is_copper=True,
            ),
        ]

    def _run(self, args, timeout=8.0):
        call = [str(part) for part in args]
        self.calls.append(call)
        if call[:2] == ["pactl", "list"] and call[-1] == "sink-inputs":
            return CommandResult(True, _PACTL_INPUTS)
        return CommandResult(True, "ok")

    def sinks(self) -> list[SinkInfo]:
        return list(self.sinks_list)

    def resolve_target(self) -> str:
        return self.target

    def apply_live(self, state: EQState) -> CommandResult:
        self.applied.append(state)
        return CommandResult(True)


def _route_calls(rig: _Rig) -> list[list[str]]:
    return [call for call in rig.calls if call[:2] == ["pactl", "move-sink-input"]]


def test_router_lists_streams_and_defaults_to_eq() -> None:
    rig = _Rig()
    router = AppRouter(rig, Settings())
    streams = router.streams()
    assert [stream.id for stream in streams] == [123, 124]
    assert router.route_for(streams[0]) == "eq"


def test_router_bypass_moves_the_stream_to_hardware() -> None:
    rig = _Rig()
    settings = Settings()
    router = AppRouter(rig, settings)
    stream = PlaybackStream(id=123, binary="firefox", name="Firefox")
    message = router.route(stream, "bypass")
    assert "bypass" in message.lower()
    assert _route_calls(rig) == [["pactl", "move-sink-input", "123", "alsa_output.test"]]
    assert settings.app_routing == {"firefox": "bypass"}
    assert router.route_for(stream) == "bypass"


def test_router_flat_moves_to_the_eq_sink_and_applies_a_flat_curve() -> None:
    rig = _Rig()
    settings = Settings()
    router = AppRouter(rig, settings)
    stream = PlaybackStream(id=124, binary="mpv", name="mpv")
    message = router.route(stream, "flat")
    assert "flat" in message.lower()
    assert _route_calls(rig) == [
        ["pactl", "move-sink-input", "124", filter_chain.SINK_NODE_NAME]
    ]
    assert len(rig.applied) == 1
    assert rig.applied[0].bands == []
    assert settings.app_routing == {"mpv": "flat"}


def test_router_eq_clears_the_override() -> None:
    rig = _Rig()
    settings = Settings(app_routing={"firefox": "bypass"})
    router = AppRouter(rig, settings)
    stream = PlaybackStream(id=123, binary="firefox", name="Firefox")
    router.route(stream, "eq")
    assert settings.app_routing == {}
    assert _route_calls(rig) == [
        ["pactl", "move-sink-input", "123", filter_chain.SINK_NODE_NAME]
    ]


def test_router_never_raises_without_a_controller() -> None:
    router = AppRouter(object(), Settings())
    assert router.streams() == []
    message = router.route(PlaybackStream(id=1, binary="x"), "bypass")
    assert isinstance(message, str) and message
    assert router.route(PlaybackStream(id=1, binary="x"), "nonsense").startswith("unknown")


def test_router_unknown_mode_is_rejected() -> None:
    rig = _Rig()
    router = AppRouter(rig, Settings())
    assert "unknown" in router.route(PlaybackStream(id=1, binary="x"), "loud")
    assert rig.calls == []


# --------------------------------------------------------------------------- #
# paths and settings
# --------------------------------------------------------------------------- #
def test_app_paths_expose_cache_socket_and_ir_locations(paths: AppPaths) -> None:
    assert paths.cache_dir == paths.config_dir / "cache"
    assert paths.autoeq_index_file == paths.cache_dir / "autoeq-index.json"
    assert paths.autoeq_cache_dir == paths.cache_dir / "autoeq"
    assert paths.ir_dir == paths.config_dir / "irs"
    assert paths.ipc_socket.name == "copper-eq.sock"
    assert paths.cache_dir.is_dir()  # ensure() created it


def test_settings_round_trip_the_automation_fields(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    settings = Settings(
        auto_switch=False,
        delay_unit="mm",
        loudness_match=True,
        spectrum_tilt=4.5,
        peak_hold=False,
        autoeq_target="Harman",
        app_routing={"firefox": "bypass", "mpv": "flat"},
    )
    save_settings(path, settings)
    loaded = load_settings(path)
    assert loaded.auto_switch is False
    assert loaded.delay_unit == "mm"
    assert loaded.loudness_match is True
    assert loaded.spectrum_tilt == pytest.approx(4.5)
    assert loaded.peak_hold is False
    assert loaded.autoeq_target == "Harman"
    assert loaded.app_routing == {"firefox": "bypass", "mpv": "flat"}


def test_settings_migrate_an_old_file(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({"preset": "Flat", "target_sink": "alsa_output.test", "meter_decay": 12}),
        encoding="utf-8",
    )
    loaded = load_settings(path)
    assert loaded.preset == "Flat"
    assert loaded.meter_decay == pytest.approx(12.0)
    assert loaded.auto_switch is True
    assert loaded.delay_unit == "ms"
    assert loaded.app_routing == {}
    assert loaded.autoeq_target == "Flat"


def test_settings_reject_hostile_automation_values(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "delay_unit": "furlongs",
                "autoeq_target": "Loudness war",
                "spectrum_tilt": 7,
                "app_routing": {"firefox": "nuke", "mpv": "flat", 5: "bypass"},
            }
        ),
        encoding="utf-8",
    )
    loaded = load_settings(path)
    assert loaded.delay_unit == "ms"
    assert loaded.autoeq_target == "Flat"
    assert loaded.spectrum_tilt == pytest.approx(0.0)
    assert loaded.app_routing == {"mpv": "flat", "5": "bypass"}


# --------------------------------------------------------------------------- #
# preset device bindings
# --------------------------------------------------------------------------- #
def test_bound_preset_uses_settings_bindings_then_the_file(paths: AppPaths) -> None:
    manager = PresetManager(paths.preset_dir)
    manager.save_state("Headphones", EQState(name="Headphones"), device="bluez_output.WH")
    manager.save_state("Speakers", EQState(name="Speakers"))
    assert manager.bound_preset("bluez_output.WH").name == "Headphones"  # via file
    assert (
        manager.bound_preset("alsa_output.usb", {"alsa_output.usb": "Speakers"}).name
        == "Speakers"
    )
    assert manager.bound_preset("", {}) is None
    assert manager.bound_preset("unknown", {"unknown": "missing"}) is None


def test_sync_device_bindings_writes_only_unbound_presets(paths: AppPaths) -> None:
    manager = PresetManager(paths.preset_dir)
    manager.save_state("Free", EQState(name="Free"))
    manager.save_state("Taken", EQState(name="Taken"), device="alsa_output.other")
    updated = manager.sync_device_bindings(
        {"alsa_output.usb": "Free", "alsa_output.other": "Taken", "alsa_output.x": "gone"}
    )
    assert updated == 1
    assert manager.find_by_device("alsa_output.usb").name == "Free"
    assert manager.find_by_device("alsa_output.other").name == "Taken"
