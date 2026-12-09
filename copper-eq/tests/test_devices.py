"""Sink discovery parsing: real fixtures plus hostile input."""

from __future__ import annotations

import pytest

from copper_eq.dsp.devices import (
    DeviceWatcher,
    SinkInfo,
    SourceInfo,
    classify_event_line,
    parse_pactl_sinks,
    parse_pactl_sources,
    parse_pw_dump,
    parse_pw_dump_sources,
    parse_wpctl_status,
    pick_hardware_sink,
)


def test_parse_pw_dump_finds_sinks(fixture_text) -> None:
    sinks = parse_pw_dump(fixture_text("pw_dump.json"))
    names = {sink.name for sink in sinks}
    assert "copper_eq.sink" in names
    assert "alsa_output.pci-0000_70_00.1.hdmi-stereo" in names
    assert "bluez_output.AC_80_0A_11_22_33.1" in names
    assert not any("Audio/Source" in sink.media_class for sink in sinks)
    copper = next(sink for sink in sinks if sink.name == "copper_eq.sink")
    assert copper.is_copper is True
    assert copper.is_hardware is False
    assert copper.id == 41


def test_parse_pw_dump_marks_hardware(fixture_text) -> None:
    sinks = parse_pw_dump(fixture_text("pw_dump.json"))
    hdmi = next(sink for sink in sinks if "hdmi" in sink.name)
    assert hdmi.is_hardware is True
    assert "HDMI" in hdmi.description
    assert hdmi.display_name == hdmi.description


def test_parse_pw_dump_accepts_parsed_data(fixture_text) -> None:
    import json

    data = json.loads(fixture_text("pw_dump.json"))
    assert len(parse_pw_dump(data)) == len(parse_pw_dump(json.dumps(data)))


@pytest.mark.parametrize(
    "payload",
    [
        "[]",
        "not json",
        "",
        None,
        "{}",
        '[{"type": "PipeWire:Interface:Node"}]',
        '[{"type": "PipeWire:Interface:Node", "info": {"props": null}}]',
        '[{"id": "x", "type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Sink"}}}]',
        '[{"type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Sink", "node.name": null}}}]',
    ],
)
def test_parse_pw_dump_never_raises(payload) -> None:
    assert isinstance(parse_pw_dump(payload), list)


def test_parse_pactl_sinks(fixture_text) -> None:
    sinks = parse_pactl_sinks(fixture_text("pactl_sinks.txt"))
    assert len(sinks) == 2
    names = {sink.name for sink in sinks}
    assert "alsa_output.usb-Generic_USB_Audio-00.analog-stereo" in names
    copper = next(sink for sink in sinks if sink.is_copper)
    assert copper.name == "copper_eq.sink"
    usb = next(sink for sink in sinks if not sink.is_copper)
    assert usb.is_hardware is True
    assert usb.id == 63


def test_parse_pactl_sinks_empty() -> None:
    assert parse_pactl_sinks("") == []
    assert parse_pactl_sinks("garbage\nName: \n") == []


def test_parse_wpctl_status() -> None:
    text = """
Audio
 ├─ Sinks:
 │  *   37. HDMI Sink [vol: 1.00]
 │      63. USB Headphones [vol: 0.80]
 ├─ Sources:
 │      65. Mic
"""
    parsed = parse_wpctl_status(text)
    # wpctl only prints descriptions, so the default is matched by name
    assert parsed["default_sink"] == "HDMI Sink"
    assert [entry[0] for entry in parsed["sinks"]] == [37, 63]
    assert [entry[1] for entry in parsed["sinks"]] == ["HDMI Sink", "USB Headphones"]


def test_parse_wpctl_status_empty() -> None:
    parsed = parse_wpctl_status("")
    assert parsed["default_sink"] == ""
    assert parsed["sinks"] == []


def test_pick_hardware_sink_prefers_named_then_priority() -> None:
    sinks = [
        SinkInfo(id=1, name="copper_eq.sink", description="EQ", is_copper=True),
        SinkInfo(id=2, name="a", description="A", priority=100, is_hardware=True),
        SinkInfo(id=3, name="b", description="B", priority=900, is_hardware=True),
    ]
    assert pick_hardware_sink(sinks).name == "b"
    assert pick_hardware_sink(sinks, preferred="a").name == "a"
    assert pick_hardware_sink([sinks[0]]) is None
    assert pick_hardware_sink([], preferred="x") is None


def test_sink_key_is_stable() -> None:
    sink = SinkInfo(id=4, name="alsa_output.x", description="X")
    assert sink.key == "alsa_output.x"
    assert SinkInfo(id=4, name="", description="Y").key == "4"


# --------------------------------------------------------------------------- #
# transport detail
# --------------------------------------------------------------------------- #


def _node(*, name, description="", props=None, state="running", params=None, node_id=10):
    properties = {"media.class": "Audio/Sink", "node.name": name, "node.description": description}
    properties.update(props or {})
    info: dict = {"props": properties, "state": state}
    if params is not None:
        info["params"] = params
    return {"id": node_id, "type": "PipeWire:Interface:Node", "info": info}


def test_usb_dac_is_identified() -> None:
    payload = [
        _node(
            name="alsa_output.usb-Focusrite_Scarlett_2i2-00.analog-stereo",
            description="Scarlett 2i2 USB",
            props={"device.api": "alsa", "api.alsa.path": "hw:USB,0", "audio.rate": "96000"},
        )
    ]
    sink = parse_pw_dump(payload)[0]
    assert sink.is_hardware is True
    assert sink.is_usb is True
    assert sink.is_bluetooth is False
    assert sink.kind == "usb"
    assert sink.rate == 96000
    assert "96 kHz" in sink.display_label
    assert sink.active is True


def test_bluetooth_sink_is_identified() -> None:
    payload = [
        _node(
            name="bluez_output.AC_80_0A_11_22_33.1",
            description="WH-1000XM4",
            props={"device.api": "bluez5", "api.bluez5.address": "AC:80:0A:11:22:33"},
            state="idle",
        )
    ]
    sink = parse_pw_dump(payload)[0]
    assert sink.is_bluetooth is True
    assert sink.is_usb is False
    assert sink.kind == "bluetooth"
    assert sink.serial == "AC:80:0A:11:22:33"
    assert sink.active is False


def test_hdmi_receiver_is_identified() -> None:
    payload = [
        _node(
            name="alsa_output.pci-0000_70_00.1.hdmi-stereo",
            description="HDMI / AVR",
            state="suspended",
        )
    ]
    sink = parse_pw_dump(payload)[0]
    assert sink.is_hdmi is True
    assert sink.kind == "hdmi"
    assert sink.available is True
    assert sink.active is False


def test_rate_and_channels_come_from_format_params() -> None:
    payload = [
        _node(
            name="alsa_output.usb-DAC-00.analog-stereo",
            params={"Format": [{"format": {"rate": 44100, "channels": 2}}]},
        )
    ]
    sink = parse_pw_dump(payload)[0]
    assert sink.rate == 44100
    assert sink.channels == 2


def test_pw_dump_tolerates_hostile_nodes() -> None:
    payload = [
        None,
        "nonsense",
        {"type": "PipeWire:Interface:Node"},
        {"type": "PipeWire:Interface:Node", "info": None},
        {"type": "PipeWire:Interface:Node", "info": {"props": None, "params": None}},
        {
            "id": {"bad": 1},
            "type": "PipeWire:Interface:Node",
            "info": {"props": {"media.class": "Audio/Sink", "node.name": "x", "audio.rate": None}},
        },
    ]
    sinks = parse_pw_dump(payload)
    assert [sink.name for sink in sinks] == ["x"]
    assert sinks[0].rate == 0


def test_sink_disappearing_is_handled() -> None:
    before = parse_pw_dump(
        [
            _node(name="alsa_output.usb-A-00.analog-stereo", node_id=1),
            _node(name="alsa_output.pci-0000_00_1f.3.analog-stereo", node_id=2),
        ]
    )
    assert pick_hardware_sink(before) is not None
    after = parse_pw_dump([_node(name="alsa_output.usb-A-00.analog-stereo", node_id=1)])
    chosen = pick_hardware_sink(after)
    assert chosen is not None
    assert chosen.key == "alsa_output.usb-A-00.analog-stereo"
    assert pick_hardware_sink([]) is None


# --------------------------------------------------------------------------- #
# sources
# --------------------------------------------------------------------------- #


def test_sources_and_monitors_are_parsed() -> None:
    payload = [
        {
            "id": 20,
            "type": "PipeWire:Interface:Node",
            "info": {
                "props": {
                    "media.class": "Audio/Source",
                    "node.name": "alsa_input.usb-Mic-00.mono-fallback",
                    "node.description": "USB Microphone",
                    "device.api": "alsa",
                    "audio.rate": 48000,
                },
                "state": "idle",
            },
        },
        {
            "id": 21,
            "type": "PipeWire:Interface:Node",
            "info": {
                "props": {
                    "media.class": "Audio/Source",
                    "node.name": "copper_eq.sink.monitor",
                    "node.description": "Monitor of Copper EQ Sink",
                },
                "state": "running",
            },
        },
    ]
    sources = parse_pw_dump_sources(payload)
    names = [source.name for source in sources]
    assert names == ["alsa_input.usb-Mic-00.mono-fallback", "copper_eq.sink.monitor"]
    assert isinstance(sources[0], SourceInfo)
    assert sources[0].is_usb is True
    assert sources[0].rate == 48000
    assert sources[1].is_monitor is True
    assert sources[1].kind == "monitor"


def test_pactl_sources_are_parsed() -> None:
    text = """
Source #5
\tState: RUNNING
\tName: alsa_input.pci-0000_00_1f.3.analog-stereo
\tDescription: Built-in Audio Analogue Stereo
\tDriver: PipeWire
\tSample Specification: s32le 2ch 48000Hz
\tFlags: HARDWARE DECIBEL_VOLUME LATENCY
\tProperties:
\t\tdevice.api = "alsa"
\t\tnode.nick = "Built-in Mic"
"""
    sources = parse_pactl_sources(text)
    assert len(sources) == 1
    source = sources[0]
    assert source.id == 5
    assert source.is_hardware is True
    assert source.state == "running"
    assert source.display_name == "Built-in Audio Analogue Stereo"


def test_pactl_sources_never_raise() -> None:
    assert parse_pactl_sources("") == []
    assert parse_pactl_sources(None) == []
    assert parse_pactl_sources("garbage\nSource #\n") == []


def test_pick_hardware_sink_prefers_available_non_monitor() -> None:
    sinks = [
        SinkInfo(id=1, name="monitor", description="M", is_monitor=True, priority=900),
        SinkInfo(id=2, name="suspended", description="S", is_hardware=True, priority=900,
                 state="suspended"),
        SinkInfo(id=3, name="idle", description="I", is_hardware=True, priority=100, state="idle"),
    ]
    assert pick_hardware_sink(sinks).name == "idle"
    assert pick_hardware_sink(sinks, preferred="suspended").name == "suspended"


# --------------------------------------------------------------------------- #
# watcher event contract
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("Event 'new' on sink #12", "sink"),
        ("Event 'change' on source #3", "source"),
        ("Event 'remove' on server", "server"),
        ("Event 'change' on sink-input #7", None),
        ("Event 'change' on card #2", None),
        ("", None),
        ("garbage", None),
        ("Event 'change' on server", "server"),
    ],
)
def test_classify_event_line(line, expected) -> None:
    assert classify_event_line(line) == expected


def test_watcher_schedules_refresh_for_device_events(qapp) -> None:
    watcher = DeviceWatcher(debounce_ms=600)
    watcher._running = True
    try:
        assert watcher.handle_event_text("Event 'new' on sink #4\n") is True
        assert watcher._timer.isActive() is True
        watcher._timer.stop()
        assert watcher.handle_event_text("Event 'change' on card #1") is False
        assert watcher._timer.isActive() is False
        assert watcher.handle_event_text("Event 'change' on source #2") is True
        assert watcher.current_sinks() == []
        assert watcher.current_sources() == []
    finally:
        watcher._running = False
        watcher.stop()


def test_watcher_stop_without_start_is_safe(qapp) -> None:
    watcher = DeviceWatcher()
    watcher.stop()
    assert watcher.is_running() is False
    assert watcher.current_default() is None
