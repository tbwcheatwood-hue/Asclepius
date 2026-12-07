"""Test doubles for the PipeWire controller."""

from __future__ import annotations

from typing import Any

from copper_eq.dsp import filter_chain
from copper_eq.dsp.controller import CommandResult
from copper_eq.dsp.devices import SinkInfo
from copper_eq.model import EQState


class FakeController:
    """In-memory stand-in for :class:`copper_eq.dsp.controller.PipeWireController`."""

    def __init__(
        self,
        paths: Any = None,
        *,
        target: str = "alsa_output.test",
        running: bool = True,
        sinks: list[SinkInfo] | None = None,
    ) -> None:
        self.paths = paths
        self.conf = ""
        self.applied: list[EQState] = []
        self.current_default = ""
        self.running = running
        self.unit = "filter-chain.service"
        self.panic_calls = 0
        self.restarts = 0
        self.released: list[str | None] = []
        self._target = target
        self._sinks = sinks or [
            SinkInfo(
                id=7,
                name=target,
                description="Test Sink",
                priority=1000,
                is_hardware=True,
            )
        ]

    # -- configuration --------------------------------------------------- #
    def write_conf(self, state: EQState, *, target_sink: str | None = None, rate: int = 48000):
        try:
            self.conf = filter_chain.render_conf(state, target_sink=target_sink, rate=rate)
        except ValueError as exc:
            return CommandResult(False, "", str(exc))
        return CommandResult(True, str(getattr(self.paths, "chain_conf", "memory")))

    def read_conf(self) -> str:
        return self.conf

    def remove_conf(self) -> CommandResult:
        self.conf = ""
        return CommandResult(True)

    # -- service --------------------------------------------------------- #
    def service_unit(self) -> str:
        return self.unit

    def restart_chain(self) -> CommandResult:
        self.restarts += 1
        self.running = True
        return CommandResult(True)

    def stop_chain(self) -> CommandResult:
        self.running = False
        return CommandResult(True)

    def wait_for_sink(self, timeout: float = 5.0) -> bool:
        return self.running

    def chain_running(self) -> bool:
        return self.running

    def unit_active(self) -> bool:
        return self.running

    # -- live control ----------------------------------------------------- #
    def apply_live(self, state: EQState, rate: int = 48000) -> CommandResult:
        self.applied.append(state.copy())
        return CommandResult(True, "ok")

    def control_values(self) -> dict[str, float]:
        return {}

    # -- routing ---------------------------------------------------------- #
    def sinks(self) -> list[SinkInfo]:
        return list(self._sinks)

    def hardware_sinks(self) -> list[SinkInfo]:
        return [sink for sink in self._sinks if not sink.is_copper]

    def default_sink(self) -> str:
        return self.current_default

    def set_default_sink(self, name: str) -> CommandResult:
        self.current_default = name
        return CommandResult(True)

    def is_chain_default(self) -> bool:
        return self.current_default == filter_chain.SINK_NODE_NAME

    def move_streams(self, target: str) -> CommandResult:
        return CommandResult(True, f"moved 0 stream(s) to {target}")

    def resolve_target(self, preferred: str | None = None) -> str | None:
        return self._target

    def target_exists(self, name: str | None) -> bool:
        return bool(name) and any(sink.key == name for sink in self._sinks)

    def release(self, target: str | None = None) -> list[tuple[str, bool]]:
        self.released.append(target)
        self.current_default = target or ""
        return [(f"set default sink to {target}", True)]

    def panic(self, preferred: str | None = None) -> list[tuple[str, bool]]:
        self.panic_calls += 1
        self.current_default = self._target
        return [("flatten filter chain (bypass)", True), ("set default sink", True)]

    def recover(self, preferred: str | None = None) -> list[tuple[str, bool]]:
        return [("restart", True)]

    def available_tools(self) -> dict[str, bool]:
        return {"pw-cli": True}

    def version(self) -> str:
        return "fake"
