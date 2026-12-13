"""Everything Copper EQ does to PipeWire.

The controller is deliberately thin and synchronous: each operation is a small
``subprocess`` call with a timeout, wrapped in :class:`CommandResult` so the UI
can report failures instead of raising.  Live slider updates go through
:meth:`PipeWireController.apply_live`, which writes the filter graph's control
ports with ``pw-cli`` - no daemon restart, no audible glitch.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from ..model import VOLUME_PERCENT_MAX, VOLUME_PERCENT_MIN, EQState, clamp
from ..paths import AppPaths
from . import filter_chain
from .devices import SinkInfo, parse_pactl_sinks, parse_pw_dump, pick_hardware_sink

__all__ = [
    "CommandResult",
    "PipeWireController",
    "run_command",
]

DEFAULT_UNIT = "copper-eq-chain.service"
DISTRO_UNIT = "filter-chain.service"
COMMAND_TIMEOUT = 8.0
LIVE_TIMEOUT = 4.0


@dataclass
class CommandResult:
    """Outcome of one external command."""

    ok: bool
    output: str = ""
    error: str = ""

    def __bool__(self) -> bool:
        return self.ok

    def summary(self) -> str:
        if self.ok:
            return self.output.strip() or "ok"
        return self.error.strip() or self.output.strip() or "failed"


def run_command(args: Sequence[str], timeout: float = COMMAND_TIMEOUT) -> CommandResult:
    """Run *args*, capturing output; never raise for a failing command."""
    command = [str(part) for part in args]
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        return CommandResult(False, "", f"{command[0]} not found: {exc}")
    except subprocess.TimeoutExpired:
        return CommandResult(False, "", f"{command[0]} timed out after {timeout:.0f}s")
    except OSError as exc:  # pragma: no cover - unusual environment
        return CommandResult(False, "", str(exc))
    ok = proc.returncode == 0
    return CommandResult(ok, proc.stdout or "", proc.stderr or "")


class PipeWireController:
    """Owns the generated filter-chain config and talks to PipeWire."""

    def __init__(
        self,
        paths: AppPaths | None = None,
        runner: Callable[[Sequence[str], float], CommandResult] = run_command,
    ) -> None:
        self.paths = paths or AppPaths.default()
        self._run = runner
        self._unit: str | None = None
        self._sink_id: int | None = None
        self._sink_stamp = 0.0
        self._restart_failures: list[float] = []

    # ------------------------------------------------------------------ #
    # discovery
    # ------------------------------------------------------------------ #
    def pw_dump(self) -> list[dict[str, Any]]:
        """Parsed ``pw-dump`` output (empty list when PipeWire is unavailable)."""
        result = self._run(["pw-dump"], COMMAND_TIMEOUT)
        if not result.ok or not result.output.strip():
            return []
        try:
            data = json.loads(result.output)
        except json.JSONDecodeError:
            return []
        return data if isinstance(data, list) else []

    def sinks(self) -> list[SinkInfo]:
        """All audio sinks, preferring ``pw-dump`` and falling back to pactl."""
        sinks = parse_pw_dump(self.pw_dump())
        if sinks:
            return sinks
        result = self._run(["pactl", "list", "sinks"], COMMAND_TIMEOUT)
        return parse_pactl_sinks(result.output) if result.ok else []

    def hardware_sinks(self) -> list[SinkInfo]:
        return [sink for sink in self.sinks() if not sink.is_copper]

    def sink_node_id(self, *, refresh: bool = False) -> int | None:
        """PipeWire node id of our virtual sink, cached for a moment."""
        now = time.monotonic()
        if not refresh and self._sink_id is not None and now - self._sink_stamp < 2.0:
            return self._sink_id
        self._sink_stamp = now
        self._sink_id = None
        for obj in self.pw_dump():
            if obj.get("type") != "PipeWire:Interface:Node":
                continue
            props = (obj.get("info") or {}).get("props") or {}
            if props.get("node.name") == filter_chain.SINK_NODE_NAME:
                node_id = obj.get("id")
                if node_id is None:
                    return None
                try:
                    self._sink_id = int(node_id)
                except (TypeError, ValueError):
                    return None
                return self._sink_id
        return None

    def control_values(self) -> dict[str, float]:
        """Current control-port values of the running chain (``band:Freq`` ...)."""
        node = self.sink_node_id(refresh=True)
        if node is None:
            return {}
        values: dict[str, float] = {}
        for obj in self.pw_dump():
            if obj.get("type") != "PipeWire:Interface:Node":
                continue
            if obj.get("id") != node:
                continue
            for entry in ((obj.get("info") or {}).get("params") or {}).get("Props", []):
                params = entry.get("params") or []
                for key, value in zip(params[0::2], params[1::2], strict=False):
                    # filter-graph controls are namespaced as "<node>:<port>";
                    # everything else is audioconvert bookkeeping.
                    if isinstance(key, str) and ":" in key and isinstance(value, (int, float)):
                        values[key] = float(value)
        return values

    def chain_running(self) -> bool:
        return self.sink_node_id(refresh=True) is not None

    def default_sink(self) -> str:
        result = self._run(["pactl", "get-default-sink"], COMMAND_TIMEOUT)
        return result.output.strip() if result.ok else ""

    def sink_volume_percent(self) -> float:
        """Current volume of the default output, in percent (100.0 if unknown).

        The ISO 226 loudness stage scales its bass/treble lift with this value,
        so it is read live and never written into the generated configuration.
        """
        result = self._run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], COMMAND_TIMEOUT)
        if result.ok:
            match = re.search(r"Volume:\s*([0-9]*\.?[0-9]+)", result.output)
            if match:
                return _volume_percent(float(match.group(1)) * 100.0)
        sink = self.default_sink()
        target = sink or "@DEFAULT_SINK@"
        result = self._run(["pactl", "get-sink-volume", target], COMMAND_TIMEOUT)
        if result.ok:
            match = re.search(r"(\d+)%", result.output)
            if match:
                return _volume_percent(float(match.group(1)))
        return 100.0

    def is_chain_default(self) -> bool:
        return self.default_sink() == filter_chain.SINK_NODE_NAME

    # ------------------------------------------------------------------ #
    # service lifecycle
    # ------------------------------------------------------------------ #
    def service_unit(self) -> str:
        """The distro ``filter-chain.service`` when present, else our own unit."""
        if self._unit is not None:
            return self._unit
        result = self._run(["systemctl", "--user", "cat", DISTRO_UNIT], COMMAND_TIMEOUT)
        self._unit = DISTRO_UNIT if result.ok else DEFAULT_UNIT
        return self._unit

    def unit_active(self) -> bool:
        result = self._run(
            ["systemctl", "--user", "is-active", "--quiet", self.service_unit()],
            COMMAND_TIMEOUT,
        )
        return result.ok

    def restart_chain(self) -> CommandResult:
        """Restart the chain, with a circuit breaker for a service that keeps dying."""
        self._sink_id = None
        now = time.monotonic()
        self._restart_failures = [
            stamp for stamp in self._restart_failures if now - stamp < 120.0
        ]
        if len(self._restart_failures) >= 3:
            unit = self.service_unit()
            return CommandResult(
                False,
                "",
                f"refusing to restart {unit}: 3 failed attempts in 2 minutes "
                f"(check journalctl --user -u {unit})",
            )
        result = self._run(
            ["systemctl", "--user", "restart", self.service_unit()], COMMAND_TIMEOUT
        )
        if not result.ok:
            self._restart_failures.append(now)
        else:
            self._restart_failures.clear()
        return result

    def ensure_routing(self, preferred: str | None = None) -> list[tuple[str, bool]]:
        """Self-heal a dead chain: never leave the default sink pointing at it."""
        if self.chain_running() or not self.is_chain_default():
            return []
        steps = self.release(preferred)
        steps.append(("chain unavailable: default output restored to hardware", True))
        return steps

    def stop_chain(self) -> CommandResult:
        self._sink_id = None
        return self._run(
            ["systemctl", "--user", "stop", self.service_unit()], COMMAND_TIMEOUT
        )

    def wait_for_sink(self, timeout: float = 5.0) -> bool:
        """Poll until the virtual sink shows up after a restart."""
        deadline = time.monotonic() + max(0.0, timeout)
        while time.monotonic() < deadline:
            if self.sink_node_id(refresh=True) is not None:
                return True
            time.sleep(0.15)
        return False

    # ------------------------------------------------------------------ #
    # configuration
    # ------------------------------------------------------------------ #
    def write_conf(
        self,
        state: EQState,
        *,
        target_sink: str | None = None,
        rate: int = 48000,
    ) -> CommandResult:
        """Atomically write the ``filter-chain.conf.d/eq-sink.conf`` fragment."""
        try:
            text = filter_chain.render_conf(state, target_sink=target_sink, rate=rate)
        except ValueError as exc:
            return CommandResult(False, "", str(exc))
        problems = filter_chain.validate_conf_text(text)
        if problems:
            return CommandResult(
                False, "", "refusing to write an invalid configuration: " + "; ".join(problems)
            )
        path = self.paths.chain_conf
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            return CommandResult(False, "", f"cannot write {path}: {exc}")
        return CommandResult(True, str(path))

    def read_conf(self) -> str:
        try:
            return self.paths.chain_conf.read_text(encoding="utf-8")
        except OSError:
            return ""

    def remove_conf(self) -> CommandResult:
        path = self.paths.chain_conf
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            return CommandResult(False, "", str(exc))
        return CommandResult(True, str(path))

    # ------------------------------------------------------------------ #
    # live tuning
    # ------------------------------------------------------------------ #
    def apply_live(self, state: EQState, rate: int = 48000) -> CommandResult:
        """Push every control port of *state* to the running chain.

        One batched ``Props`` write: no config rewrite, no service restart, so
        dragging a slider never interrupts playback.
        """
        return self.apply_live_partial(filter_chain.live_parameters(state, rate=rate))

    def apply_live_partial(
        self, params: Sequence[tuple[str, str, float]]
    ) -> CommandResult:
        """Write an explicit ``(node, control, value)`` list to the running chain."""
        entries = [(str(node), str(control), float(value)) for node, control, value in params]
        if not entries:
            return CommandResult(True, "nothing to update")
        node = self.sink_node_id(refresh=True)
        if node is None:
            return CommandResult(False, "", "filter chain is not running")
        body = " ".join(
            f'"{name}:{control}" {value:.9g}' for name, control, value in entries
        )
        result = self._run(
            ["pw-cli", "s", str(node), "Props", "{ params = [ " + body + " ] }"],
            LIVE_TIMEOUT,
        )
        if result.ok and "Error" in result.output:
            return CommandResult(False, result.output, "pw-cli rejected the update")
        return result

    # ------------------------------------------------------------------ #
    # routing
    # ------------------------------------------------------------------ #
    def set_default_sink(self, name: str) -> CommandResult:
        return self._run(["pactl", "set-default-sink", name], COMMAND_TIMEOUT)

    def move_streams(self, target: str) -> CommandResult:
        """Move every app stream to *target* (``pactl list short sink-inputs``).

        The chain's own playback stream (no client) and streams without a sink
        cannot be moved, and a stream already on *target* needs no move.
        """
        target_id = ""
        sinks = self._run(["pactl", "list", "short", "sinks"], COMMAND_TIMEOUT)
        if sinks.ok:
            for line in sinks.output.splitlines():
                parts = line.split()
                if len(parts) > 1 and parts[1] == target:
                    target_id = parts[0]
                    break
        result = self._run(["pactl", "list", "short", "sink-inputs"], COMMAND_TIMEOUT)
        if not result.ok:
            return result
        failures = 0
        moved = 0
        for line in result.output.splitlines():
            parts = line.split()
            if len(parts) < 3:
                continue
            stream_id, sink_id, client = parts[0], parts[1], parts[2]
            if client == "-" or not sink_id.isdigit() or sink_id == "4294967295":
                continue
            if sink_id == target_id:
                continue
            move = self._run(["pactl", "move-sink-input", stream_id, target], COMMAND_TIMEOUT)
            if move.ok:
                moved += 1
            else:
                failures += 1
        return CommandResult(
            failures == 0,
            f"moved {moved} stream(s) to {target}",
            "" if failures == 0 else f"{failures} stream(s) could not be moved",
        )

    def resolve_target(self, preferred: str | None = None) -> str | None:
        """Pick the hardware sink the chain should play into."""
        sinks = self.sinks()
        chosen = pick_hardware_sink(sinks, preferred)
        return chosen.key if chosen is not None else None

    def target_exists(self, name: str | None) -> bool:
        if not name:
            return False
        return any(sink.key == name or sink.name == name for sink in self.sinks())

    def take_over(self, target: str | None = None) -> list[tuple[str, bool]]:
        """Make the virtual sink the default so every app is equalized."""
        steps: list[tuple[str, bool]] = []
        if target:
            result = self.set_default_sink(filter_chain.SINK_NODE_NAME)
            steps.append((f"route default output through {filter_chain.SINK_NODE_NAME}", result.ok))
        else:
            steps.append(("no hardware sink available", False))
        return steps

    def release(self, target: str | None = None) -> list[tuple[str, bool]]:
        """Route playback back to the physical hardware sink."""
        target = target or self.resolve_target()
        steps: list[tuple[str, bool]] = []
        if target is None:
            steps.append(("no hardware sink found", False))
            return steps
        steps.append((f"move playback streams to {target}", self.move_streams(target).ok))
        steps.append((f"set default sink to {target}", self.set_default_sink(target).ok))
        return steps

    # ------------------------------------------------------------------ #
    # panic
    # ------------------------------------------------------------------ #
    def panic(self, preferred: str | None = None) -> list[tuple[str, bool]]:
        """Restore audio immediately: flat chain first, then plain hardware.

        Step 1 is a live bypass so audio keeps flowing even if the filter graph
        is misbehaving; step 2 hands playback back to the hardware sink and
        step 3 is the last resort (the chain never came back).
        """
        steps: list[tuple[str, bool]] = []
        flat = EQState(name="Panic", bypass=True)
        live = self.apply_live(flat)
        steps.append(("flatten filter chain (bypass)", live.ok))

        target = self.resolve_target(preferred)
        if target:
            steps.extend(self.release(target))
        else:
            steps.append(("no hardware sink found", False))

        if not self.is_chain_default() or all(not ok for _name, ok in steps):
            stopped = self.stop_chain()
            steps.append((f"stop {self.service_unit()}", stopped.ok))
        return steps

    def recover(self, preferred: str | None = None) -> list[tuple[str, bool]]:
        """Re-arm the chain after a panic: restart it and take the default back."""
        steps: list[tuple[str, bool]] = []
        restarted = self.restart_chain()
        steps.append((f"restart {self.service_unit()}", restarted.ok))
        ready = self.wait_for_sink(5.0)
        steps.append((f"wait for {filter_chain.SINK_NODE_NAME}", ready))
        if ready:
            result = self.set_default_sink(filter_chain.SINK_NODE_NAME)
            steps.append((f"route default output through {filter_chain.SINK_NODE_NAME}", result.ok))
        return steps

    # ------------------------------------------------------------------ #
    # environment
    # ------------------------------------------------------------------ #
    def available_tools(self) -> dict[str, bool]:
        return {
            tool: shutil.which(tool) is not None
            for tool in ("pipewire", "pw-cli", "pw-dump", "pactl", "wpctl", "systemctl")
        }

    def version(self) -> str:
        result = self._run(["pipewire", "--version"], COMMAND_TIMEOUT)
        return (result.output or result.error).strip().splitlines()[0] if result.ok else ""


def _volume_percent(value: float) -> float:
    return clamp(float(value), VOLUME_PERCENT_MIN, VOLUME_PERCENT_MAX)


def format_steps(steps: Iterable[tuple[str, bool]]) -> str:
    """Render ``[("did thing", True)]`` as a short human readable log."""
    return "\n".join(f"{'ok  ' if ok else 'fail'}  {name}" for name, ok in steps)


