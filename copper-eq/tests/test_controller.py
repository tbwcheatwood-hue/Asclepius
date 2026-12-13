"""Controller behaviour against recorded pipewire CLI output."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from copper_eq.dsp import filter_chain
from copper_eq.dsp.controller import CommandResult, PipeWireController
from copper_eq.model import EQState

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "pw_dump.json"


class RecordingRunner:
    """Fake ``run_command`` returning canned output and recording argv."""

    def __init__(
        self,
        *,
        dump: object | None = None,
        default_sink: str = "",
        sink_inputs: str = "12\t71\t1234\tPipeWire\tfloat32le 2ch 48000Hz\n",
        sinks: str = "",
        fail: Sequence[str] = (),
    ) -> None:
        self.calls: list[list[str]] = []
        self.dump = dump if dump is not None else json.loads(FIXTURE.read_text())
        self.default_sink = default_sink
        self.sink_inputs = sink_inputs
        self.sinks = sinks
        self.fail = set(fail)

    def __call__(self, args: Sequence[str], timeout: float) -> CommandResult:
        call = [str(part) for part in args]
        self.calls.append(call)
        joined = " ".join(call[:2])
        if any(joined.startswith(token) for token in self.fail):
            return CommandResult(False, "", f"{call[0]} failed")
        if call[:1] == ["pw-dump"]:
            return CommandResult(True, json.dumps(self.dump))
        if call[:2] == ["pactl", "get-default-sink"]:
            return CommandResult(True, self.default_sink + ("\n" if self.default_sink else ""))
        if call[:4] == ["pactl", "list", "short", "sink-inputs"]:
            return CommandResult(True, self.sink_inputs)
        if call[:4] == ["pactl", "list", "short", "sinks"]:
            return CommandResult(True, self.sinks)
        if call[:2] == ["systemctl", "--user"] and call[2:3] == ["cat"]:
            return CommandResult(True, "# unit")
        if call[:2] == ["systemctl", "--user"] and call[2:3] == ["is-active"]:
            return CommandResult(True, "active")
        return CommandResult(True, "ok")


def _controller(runner: RecordingRunner, paths) -> PipeWireController:
    return PipeWireController(paths, runner)


def test_sink_node_id_from_pw_dump(paths) -> None:
    controller = _controller(RecordingRunner(), paths)
    assert controller.sink_node_id(refresh=True) == 41


def test_sink_node_id_is_none_without_chain(paths) -> None:
    controller = _controller(RecordingRunner(dump=[]), paths)
    assert controller.sink_node_id(refresh=True) is None
    assert controller.chain_running() is False


def test_control_values_parses_graph_props(paths) -> None:
    dump = [
        {
            "id": 41,
            "type": "PipeWire:Interface:Node",
            "info": {
                "props": {"node.name": filter_chain.SINK_NODE_NAME},
                "params": {
                    "Props": [
                        {"params": ["volume", 1.0, "mute", False]},
                        {"params": ["b1234567:Freq", 250.0, "b1234567:Gain", -4.5, "bad", None]},
                    ]
                },
            },
        }
    ]
    controller = _controller(RecordingRunner(dump=dump), paths)
    values = controller.control_values()
    assert values["b1234567:Freq"] == pytest.approx(250.0)
    assert values["b1234567:Gain"] == pytest.approx(-4.5)
    assert "volume" not in values


def test_apply_live_sends_all_control_ports(paths) -> None:
    state = EQState()
    band = state.add_band(freq=440.0, gain=3.0, q=1.5)
    assert band is not None
    runner = RecordingRunner()
    controller = _controller(runner, paths)
    result = controller.apply_live(state)
    assert result.ok
    call = next(call for call in runner.calls if call[:1] == ["pw-cli"])
    assert call[1] == "s"
    assert call[2] == "41"
    assert call[3] == "Props"
    pod = call[4]
    assert pod.startswith("{ params = [")
    assert f'"b{band.id}:Freq" 440' in pod
    assert f'"b{band.id}:Gain" 3' in pod
    assert '"pre:Gain 1"' in pod


def test_apply_live_fails_when_chain_is_not_running(paths) -> None:
    controller = _controller(RecordingRunner(dump=[]), paths)
    result = controller.apply_live(EQState())
    assert not result.ok
    assert "not running" in result.error


def test_apply_live_detects_error_output(paths) -> None:
    runner = RecordingRunner()
    controller = _controller(runner, paths)
    controller._run = lambda args, timeout: CommandResult(True, 'Error: "no such object"')  # type: ignore[assignment]
    result = controller.apply_live(EQState())
    assert not result.ok


def test_write_conf_is_atomic_and_renderable(paths) -> None:
    state = EQState()
    state.add_band(freq=100.0, gain=2.0)
    controller = _controller(RecordingRunner(), paths)
    result = controller.write_conf(state, target_sink="alsa_output.test")
    assert result.ok
    text = paths.chain_conf.read_text()
    assert "libpipewire-module-filter-chain" in text
    assert not paths.chain_conf.with_name(paths.chain_conf.name + ".tmp").exists()


def test_write_conf_reports_feedback_target(paths) -> None:
    controller = _controller(RecordingRunner(), paths)
    result = controller.write_conf(EQState(), target_sink=filter_chain.SINK_NODE_NAME)
    assert not result.ok
    assert "feedback" in result.error


def test_remove_conf(paths) -> None:
    controller = _controller(RecordingRunner(), paths)
    controller.write_conf(EQState())
    assert paths.chain_conf.exists()
    assert controller.remove_conf().ok
    assert not paths.chain_conf.exists()


def test_resolve_target_prefers_hardware(paths) -> None:
    controller = _controller(RecordingRunner(), paths)
    assert controller.resolve_target() == "bluez_output.AC_80_0A_11_22_33.1"
    assert controller.resolve_target("alsa_output.pci-0000_70_00.1.hdmi-stereo") == (
        "alsa_output.pci-0000_70_00.1.hdmi-stereo"
    )


def test_target_exists(paths) -> None:
    controller = _controller(RecordingRunner(), paths)
    assert controller.target_exists("copper_eq.sink")
    assert not controller.target_exists("nope")


def test_service_unit_prefers_distro_unit(paths) -> None:
    controller = _controller(RecordingRunner(), paths)
    assert controller.service_unit() == "filter-chain.service"
    assert controller.unit_active() is True


def test_panic_restores_hardware_routing(paths) -> None:
    runner = RecordingRunner(default_sink=filter_chain.SINK_NODE_NAME)
    controller = _controller(runner, paths)
    steps = controller.panic()
    assert steps and all(isinstance(step, tuple) for step in steps)
    joined = [" ".join(call) for call in runner.calls]
    assert any("pactl move-sink-input 12" in call for call in joined)
    assert any("pactl set-default-sink" in call for call in joined)
    assert any("pw-cli s 41 Props" in call for call in joined)


def test_panic_without_hardware_sink_still_flattens_chain(paths) -> None:
    dump = [obj for obj in json.loads(FIXTURE.read_text()) if obj.get("type") != "PipeWire:Interface:Node"]
    runner = RecordingRunner(dump=dump)
    controller = _controller(runner, paths)
    steps = controller.panic()
    assert steps[0][0].startswith("flatten")


def test_release_moves_streams_and_default(paths) -> None:
    runner = RecordingRunner()
    controller = _controller(runner, paths)
    steps = controller.release("alsa_output.test")
    assert all(ok for _name, ok in steps)
    joined = [" ".join(call) for call in runner.calls]
    assert any("move-sink-input 12 alsa_output.test" in call for call in joined)
    assert any("set-default-sink alsa_output.test" in call for call in joined)


def test_move_streams_skips_chain_and_dead_streams(paths) -> None:
    """Only app streams on another sink move; the chain's own stream stays."""
    runner = RecordingRunner(
        sinks="50\tcopper_eq.sink\tPipeWire\ts16le 2ch 48000Hz\tSUSPENDED\n",
        sink_inputs=(
            "12\t71\t1234\tPipeWire\tfloat32le 2ch 48000Hz\n"
            "13\t50\t1235\tPipeWire\tfloat32le 2ch 48000Hz\n"
            "14\t70\t-\tPipeWire\tfloat32le 2ch 48000Hz\n"
            "15\t4294967295\t1236\tPipeWire\tfloat32le 2ch 48000Hz\n"
        ),
    )
    controller = _controller(runner, paths)
    result = controller.move_streams(filter_chain.SINK_NODE_NAME)
    assert result.ok is True
    moves = [call for call in runner.calls if call[:2] == ["pactl", "move-sink-input"]]
    assert [call[2] for call in moves] == ["12"]
    assert "moved 1 stream(s)" in result.output


def test_move_streams_reports_a_stream_that_will_not_move(paths) -> None:
    runner = RecordingRunner(
        sink_inputs="12\t71\t1234\tPipeWire\tfloat32le 2ch 48000Hz\n",
        fail=("pactl move-sink-input",),
    )
    controller = _controller(runner, paths)
    result = controller.move_streams(filter_chain.SINK_NODE_NAME)
    assert result.ok is False
    assert "could not be moved" in result.error


def test_missing_tools_are_reported(paths) -> None:
    controller = PipeWireController(paths, lambda args, timeout: CommandResult(False, "", "not found"))
    assert controller.chain_running() is False
    tools = controller.available_tools()
    assert set(tools) == {"pipewire", "pw-cli", "pw-dump", "pactl", "wpctl", "systemctl"}
