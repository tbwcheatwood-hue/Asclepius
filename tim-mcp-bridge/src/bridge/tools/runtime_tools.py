"""Runtime tools: local port inspection and tracked background processes.

Read tools inspect a local TCP port and the rolling logs of a named background
process. Exec tools start and stop allowlisted background processes with a
bounded registry (at most four concurrent processes), ring-buffered output and
``atexit`` cleanup. Every command runs with ``shell=False``.
"""

from __future__ import annotations

import atexit
import os
import re
import subprocess
import threading
from collections import deque
from datetime import UTC, datetime
from typing import Any

from ._common import (
    ToolError,
    child_env,
    ok,
    relative_to_workspace,
    resolve_workspace_path,
    tool,
    validate_allowlisted_binary,
    validate_args,
)
from .sys_tools import (
    _linux_port_owner,
    _observed_at,
    _port_is_bound,
    _validate_port,
    _windows_port_owner,
)

MAX_BACKGROUND_PROCESSES = 4
MAX_LOG_LINES = 500
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def _validate_name(name: Any) -> str:
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name.strip()):
        raise ToolError(
            "name must match ^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$", "INVALID_NAME"
        )
    return name.strip()


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class _ManagedProcess:
    """One tracked background process with ring-buffered stdout/stderr."""

    def __init__(
        self,
        *,
        name: str,
        popen: subprocess.Popen[str],
        command: list[str],
        cwd: str,
    ) -> None:
        self.name = name
        self.popen = popen
        self.command = command
        self.cwd = cwd
        self.started_at = _utc_now()
        self.stdout: deque[str] = deque(maxlen=MAX_LOG_LINES)
        self.stderr: deque[str] = deque(maxlen=MAX_LOG_LINES)
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []

    def _pump(self, stream: Any, target: deque[str]) -> None:
        if stream is None:
            return
        try:
            for raw_line in iter(stream.readline, ""):
                line = raw_line.rstrip("\r\n")
                with self._lock:
                    target.append(line)
        except (OSError, ValueError):
            pass
        finally:
            try:
                stream.close()
            except OSError:
                pass

    def start_readers(self) -> None:
        for stream, target in (
            (self.popen.stdout, self.stdout),
            (self.popen.stderr, self.stderr),
        ):
            thread = threading.Thread(
                target=self._pump,
                args=(stream, target),
                name=f"bridge-log-{self.name}",
                daemon=True,
            )
            thread.start()
            self._threads.append(thread)

    def join_readers(self, timeout: float = 2.0) -> None:
        for thread in self._threads:
            thread.join(timeout=timeout)

    def poll(self) -> int | None:
        return self.popen.poll()

    def snapshot(self, tail_lines: int) -> dict[str, Any]:
        exit_code = self.poll()
        running = exit_code is None
        with self._lock:
            stdout_lines = list(self.stdout)
            stderr_lines = list(self.stderr)
        out_tail = stdout_lines[-tail_lines:]
        err_tail = stderr_lines[-tail_lines:]
        return {
            "name": self.name,
            "pid": self.popen.pid,
            "command": self.command,
            "cwd": self.cwd,
            "started_at": self.started_at,
            "running": running,
            "status": "running" if running else "exited",
            "exit_code": exit_code,
            "stdout": "\n".join(out_tail),
            "stderr": "\n".join(err_tail),
            "stdout_lines": len(stdout_lines),
            "stderr_lines": len(stderr_lines),
            "stdout_tail_lines": len(out_tail),
            "stderr_tail_lines": len(err_tail),
            "truncated": len(stdout_lines) > tail_lines or len(stderr_lines) > tail_lines,
        }


_REGISTRY: dict[str, _ManagedProcess] = {}
_REGISTRY_LOCK = threading.Lock()


@tool("read")
def port_and_process_check(port: int) -> dict[str, Any]:
    """Check whether a local TCP port is bound and report the listening PID/process."""
    clean_port = _validate_port(port)
    bound = _port_is_bound(clean_port)
    data: dict[str, Any] = {
        "port": clean_port,
        "host": "127.0.0.1",
        "bound": bound,
        "pid": None,
        "process": None,
        "method": "socket",
        "observed_at": _observed_at(),
    }
    if not bound:
        return ok(data)

    if os.name == "nt":
        pid, process, method = _windows_port_owner(clean_port)
    else:
        pid, process, method = _linux_port_owner(clean_port)
    data.update({"pid": pid, "process": process, "method": method})
    return ok(data)


@tool("read")
def read_process_logs(name: str, tail_lines: int = 100) -> dict[str, Any]:
    """Return rolling stdout/stderr tails, status, exit code and PID for a named process."""
    clean_name = _validate_name(name)
    if isinstance(tail_lines, bool):
        raise ToolError("tail_lines must be an integer", "INVALID_ARGUMENT")
    try:
        tail = max(1, min(int(tail_lines), MAX_LOG_LINES))
    except (TypeError, ValueError) as exc:
        raise ToolError("tail_lines must be an integer", "INVALID_ARGUMENT") from exc
    with _REGISTRY_LOCK:
        entry = _REGISTRY.get(clean_name)
    if entry is None:
        raise ToolError(f"no tracked background process named {clean_name!r}", "NOT_FOUND")
    data = entry.snapshot(tail)
    data["tail_lines"] = tail
    return ok(data, truncated=bool(data["truncated"]))


@tool("exec")
def start_background_process(
    name: str,
    cmd: str,
    args: list[str] | None = None,
    cwd: str = ".",
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Start a named, tracked background process using an allowlisted binary."""
    clean_name = _validate_name(name)
    binary = validate_allowlisted_binary(cmd)
    clean_args = validate_args(args)
    directory = resolve_workspace_path(cwd, must_exist=True)
    if not directory.is_dir():
        raise ToolError("cwd must be a directory inside the workspace", "NOT_A_DIRECTORY")
    argv = [binary, *clean_args]

    with _REGISTRY_LOCK:
        existing = _REGISTRY.get(clean_name)
        if existing is not None:
            if existing.poll() is None:
                raise ToolError(
                    f"background process {clean_name!r} is already running", "ALREADY_RUNNING"
                )
            raise ToolError(
                f"background process {clean_name!r} already exists; stop it first",
                "ALREADY_EXISTS",
            )
        active = sum(1 for item in _REGISTRY.values() if item.poll() is None)
        if active >= MAX_BACKGROUND_PROCESSES:
            raise ToolError(
                f"at most {MAX_BACKGROUND_PROCESSES} background processes may run at once",
                "PROCESS_LIMIT",
            )
        try:
            popen = subprocess.Popen(  # noqa: S603 - shell=False and allowlisted argv
                argv,
                cwd=str(directory),
                env=child_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                shell=False,
                start_new_session=(os.name != "nt"),
            )
        except FileNotFoundError as exc:
            raise ToolError(f"command {binary!r} was not found", "COMMAND_MISSING") from exc
        except OSError as exc:
            raise ToolError(f"cannot start {binary!r}: {exc}", "START_FAILED") from exc
        entry = _ManagedProcess(
            name=clean_name,
            popen=popen,
            command=argv,
            cwd=relative_to_workspace(directory),
        )
        _REGISTRY[clean_name] = entry
    entry.start_readers()
    return ok(
        {
            "name": clean_name,
            "pid": entry.popen.pid,
            "command": argv,
            "cwd": entry.cwd,
            "started_at": entry.started_at,
            "running": True,
            "status": "running",
            "max_processes": MAX_BACKGROUND_PROCESSES,
        }
    )


@tool("exec")
def stop_background_process(name: str, *, approve: bool = False) -> dict[str, Any]:
    """Terminate a tracked background process cleanly and remove it from tracking."""
    clean_name = _validate_name(name)
    with _REGISTRY_LOCK:
        entry = _REGISTRY.get(clean_name)
    if entry is None:
        raise ToolError(f"no tracked background process named {clean_name!r}", "NOT_FOUND")
    was_running = entry.poll() is None
    if was_running:
        try:
            entry.popen.terminate()
        except OSError:
            pass
        try:
            entry.popen.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            try:
                entry.popen.kill()
            except OSError:
                pass
            try:
                entry.popen.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                pass
    entry.join_readers(timeout=2.0)
    exit_code = entry.poll()
    with _REGISTRY_LOCK:
        _REGISTRY.pop(clean_name, None)
    return ok(
        {
            "name": clean_name,
            "pid": entry.popen.pid,
            "stopped": True,
            "was_running": was_running,
            "exit_code": exit_code,
            "status": "stopped",
        }
    )


def cleanup_all_processes() -> None:
    """Terminate every tracked background process (used by atexit and shutdown)."""
    with _REGISTRY_LOCK:
        entries = list(_REGISTRY.values())
        _REGISTRY.clear()
    for entry in entries:
        if entry.poll() is None:
            try:
                entry.popen.terminate()
            except OSError:
                pass
            try:
                entry.popen.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                try:
                    entry.popen.kill()
                except OSError:
                    pass
                try:
                    entry.popen.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    pass
        entry.join_readers(timeout=1.0)


atexit.register(cleanup_all_processes)


__all__ = [
    "MAX_BACKGROUND_PROCESSES",
    "MAX_LOG_LINES",
    "cleanup_all_processes",
    "port_and_process_check",
    "read_process_logs",
    "start_background_process",
    "stop_background_process",
]
