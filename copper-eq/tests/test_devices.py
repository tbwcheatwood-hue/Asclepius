"""Sink discovery parsing: real fixtures plus hostile input."""

from __future__ import annotations

import pytest

from copper_eq.dsp.devices import (
    SinkInfo,
    parse_pactl_sinks,
    parse_pw_dump,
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
