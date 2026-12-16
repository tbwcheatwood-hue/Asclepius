"""Debug Adapter Protocol (DAP) tools for the Tim MCP bridge.

Managed DAP sessions speak JSON-RPC with ``Content-Length`` framing over stdio
or a local TCP socket. At most two sessions run at once, every request has a
strict timeout, and all child processes are torn down through
``SHUTDOWN_HOOKS``. Missing adapters return a clear structured refusal instead
of pretending debugger support exists.
"""

from __future__ import annotations

import atexit
import importlib.util
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from collections import deque
from pathlib import Path
from typing import Any

from ._common import (
    ToolError,
    child_env,
    clamp_timeout,
    ok,
    register_shutdown_hook,
    relative_to_workspace,
    resolve_workspace_path,
    tool,
    truncate_output,
    validate_args,
    validate_mesh_host,
)

MAX_SESSIONS = 2
REQUEST_TIMEOUT_SEC = 10.0
LAUNCH_TIMEOUT_SEC = 20.0
EVENT_TIMEOUT_SEC = 10.0
MAX_DAP_MESSAGE_BYTES = 16 * 1024 * 1024
MAX_STDERR_LINES = 200
MAX_EVAL_CHARS = 4000
MAX_VARIABLE_VALUE_CHARS = 1000
MAX_BREAKPOINTS = 100

_SECRET_ENV_RE = re.compile(
    r"(api[_-]?key|apikey|token|secret|password|passwd|credential|cookie|authorization|auth[_-]?key)",
    re.IGNORECASE,
)
_NODE_ADAPTERS = ("js-debug-adapter", "node-debug2-adapter", "node-debug-adapter")
_VALID_STEP_ACTIONS = {
    "continue": "continue",
    "next": "next",
    "stepIn": "stepIn",
    "stepOut": "stepOut",
    "pause": "pause",
}


def _utc_now() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat(timespec="seconds")


def _raw_request(session_id: Any) -> str:
    if not isinstance(session_id, str) or not session_id.strip():
        raise ToolError("session_id must be a non-empty string", "INVALID_SESSION")
    return session_id.strip()


def _validate_program(program: Any) -> Path:
    if not isinstance(program, str) or not program.strip():
        raise ToolError("program must be a non-empty workspace path", "INVALID_PROGRAM")
    try:
        target = resolve_workspace_path(program, must_exist=True, allow_root=False)
    except ToolError:
        raise
    if not target.is_file():
        raise ToolError("program must be a file inside the workspace", "INVALID_PROGRAM")
    return target


def _validate_cwd(cwd: Any) -> Path:
    if not isinstance(cwd, str) or not cwd.strip():
        raise ToolError("cwd must be a workspace directory", "INVALID_CWD")
    target = resolve_workspace_path(cwd, must_exist=True)
    if not target.is_dir():
        raise ToolError("cwd must be a directory inside the workspace", "INVALID_CWD")
    return target


def _sanitize_env(env: Any) -> dict[str, str]:
    """Keep explicit non-secret overrides only; never copy host secrets."""
    if env is None:
        return {}
    if not isinstance(env, dict):
        raise ToolError("env must be an object of string values", "INVALID_ENV")
    clean: dict[str, str] = {}
    for raw_key, raw_value in env.items():
        if not isinstance(raw_key, str) or not raw_key.strip():
            raise ToolError("env keys must be non-empty strings", "INVALID_ENV")
        if not isinstance(raw_value, str):
            raise ToolError("env values must be strings", "INVALID_ENV")
        if "\x00" in raw_key or "\x00" in raw_value or "=" in raw_key:
            raise ToolError("env contains invalid characters", "INVALID_ENV")
        if _SECRET_ENV_RE.search(raw_key):
            raise ToolError(
                f"env key {raw_key!r} looks secret and is not passed to debuggers",
                "ENV_DENIED",
            )
        clean[raw_key] = raw_value
    return clean


def _which_or_error(names: tuple[str, ...], label: str) -> str:
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    raise ToolError(
        f"{label} is not installed; install one of: {', '.join(names)}",
        "ADAPTER_NOT_AVAILABLE",
    )


def _resolve_adapter(adapter: Any, program: Path) -> dict[str, Any]:
    """Map an adapter name (or local tcp:// endpoint) to a launch description."""
    raw = str(adapter or "auto").strip()
    if not raw:
        raw = "auto"
    if raw.startswith(("tcp://", "socket://")):
        parsed = urllib.parse.urlparse(raw)
        host = parsed.hostname or ""
        if not host:
            raise ToolError("socket adapter URL needs a host", "INVALID_ADAPTER")
        validate_mesh_host(host)
        try:
            port = int(parsed.port or 5678)
        except (TypeError, ValueError) as exc:
            raise ToolError("socket adapter URL has an invalid port", "INVALID_ADAPTER") from exc
        if not 1 <= port <= 65535:
            raise ToolError("socket adapter port must be 1..65535", "INVALID_ADAPTER")
        return {
            "adapter_id": "dap",
            "kind": "socket",
            "host": host.lower(),
            "port": port,
            "argv": [],
            "label": raw,
        }

    name = raw.lower()
    suffix = program.suffix.lower()
    if name == "auto":
        if suffix in {".py", ".pyw"}:
            name = "debugpy"
        elif suffix in {".rs", ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp"}:
            name = "codelldb"
        elif suffix in {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"}:
            name = "node"
        else:
            name = "debugpy"
    if name in {"python", "debugpy"}:
        if importlib.util.find_spec("debugpy") is None:
            raise ToolError(
                "debugpy is not installed in the bridge Python environment; "
                "install it with 'python -m pip install debugpy'",
                "ADAPTER_NOT_AVAILABLE",
            )
        return {
            "adapter_id": "debugpy",
            "kind": "stdio",
            "argv": [sys.executable, "-m", "debugpy.adapter"],
            "label": "debugpy",
        }
    if name in {"codelldb", "lldb"}:
        found = shutil.which("codelldb") or shutil.which("lldb-dap")
        if not found:
            raise ToolError(
                "codelldb/lldb-dap is not installed; install codelldb or lldb-dap",
                "ADAPTER_NOT_AVAILABLE",
            )
        return {
            "adapter_id": "lldb",
            "kind": "stdio",
            "argv": [found],
            "label": name,
        }
    if name == "gdb":
        found = shutil.which("gdb")
        if not found:
            raise ToolError(
                "gdb is not installed; install gdb with DAP support",
                "ADAPTER_NOT_AVAILABLE",
            )
        return {
            "adapter_id": "gdb",
            "kind": "stdio",
            "argv": [found, "-i", "dap"],
            "label": "gdb",
        }
    if name in {"node", "javascript", "js"}:
        found = shutil.which(_NODE_ADAPTERS[0])
        if not found:
            found = next(
                (candidate for alias in _NODE_ADAPTERS[1:] if (candidate := shutil.which(alias))),
                None,
            )
        if not found:
            raise ToolError(
                "no Node DAP adapter is installed (looked for "
                + ", ".join(_NODE_ADAPTERS)
                + ")",
                "ADAPTER_NOT_AVAILABLE",
            )
        return {
            "adapter_id": "node",
            "kind": "stdio",
            "argv": [found],
            "label": "node",
        }
    raise ToolError(
        "adapter must be auto, debugpy, python, codelldb, gdb, node or a local tcp://host:port",
        "INVALID_ADAPTER",
    )


def _read_exact(stream: Any, length: int) -> bytes:
    chunks: list[bytes] = []
    remaining = length
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            raise EOFError("adapter stream closed")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _write_message(stream: Any, message: dict[str, Any]) -> None:
    body = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    stream.write(header + body)
    stream.flush()


class _DAPSession:
    """One DAP connection with a reader thread and bounded pending requests."""

    def __init__(
        self,
        *,
        session_id: str,
        adapter_id: str,
        label: str,
        process: subprocess.Popen[bytes] | None = None,
        sock: socket.socket | None = None,
    ) -> None:
        self.session_id = session_id
        self.adapter_id = adapter_id
        self.label = label
        self.process = process
        self.sock = sock
        self.created_at = _utc_now()
        self.stdin = process.stdin if process is not None else None
        self.stdout = process.stdout if process is not None else None
        self.stderr = process.stderr if process is not None else None
        self._socket_in: Any = None
        self._socket_out: Any = None
        if sock is not None:
            self._socket_in = sock.makefile("rb")
            self._socket_out = sock.makefile("wb")
            self.stdin = self._socket_out
            self.stdout = self._socket_in
        self._send_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._condition = threading.Condition(self._state_lock)
        self._pending: dict[int, queue.Queue[dict[str, Any] | None]] = {}
        self._next_id = 1
        self._events: list[dict[str, Any]] = []
        self._event_cursor = 0
        self._eof = threading.Event()
        self._closed = threading.Event()
        self._stderr_lines: deque[str] = deque(maxlen=MAX_STDERR_LINES)
        self._stderr_truncated = False
        self.capabilities: dict[str, Any] = {}
        self.last_thread_id = 1
        self._reader_threads: list[threading.Thread] = []

    # -- lifecycle ---------------------------------------------------------
    def start_reader(self) -> None:
        reader = threading.Thread(
            target=self._read_loop,
            name=f"dap-reader-{self.session_id}",
            daemon=True,
        )
        reader.start()
        self._reader_threads.append(reader)
        if self.stderr is not None:
            err_thread = threading.Thread(
                target=self._stderr_loop,
                name=f"dap-stderr-{self.session_id}",
                daemon=True,
            )
            err_thread.start()
            self._reader_threads.append(err_thread)

    def _read_loop(self) -> None:
        stream = self.stdout
        try:
            while not self._closed.is_set() and stream is not None:
                length: int | None = None
                while True:
                    line = stream.readline()
                    if not line:
                        raise EOFError("adapter closed stdout")
                    if line in {b"\r\n", b"\n"}:
                        break
                    lowered = line.lower()
                    if lowered.startswith(b"content-length:"):
                        try:
                            length = int(line.split(b":", 1)[1].strip())
                        except ValueError as exc:
                            raise ValueError("invalid Content-Length header") from exc
                if length is None or length <= 0 or length > MAX_DAP_MESSAGE_BYTES:
                    raise ValueError("missing or oversized Content-Length header")
                payload = _read_exact(stream, length)
                message = json.loads(payload.decode("utf-8"))
                if not isinstance(message, dict):
                    continue
                self._dispatch(message)
        except (EOFError, OSError, ValueError, json.JSONDecodeError):
            pass
        finally:
            self._handle_eof()

    def _dispatch(self, message: dict[str, Any]) -> None:
        is_response = message.get("type") == "response" or "success" in message
        if not is_response and "event" not in message and isinstance(message.get("id"), int):
            is_response = True
        if is_response:
            msg_id = message.get("request_seq")
            if not isinstance(msg_id, int):
                msg_id = message.get("id")
            if isinstance(msg_id, int):
                with self._state_lock:
                    waiter = self._pending.pop(msg_id, None)
                if waiter is not None:
                    waiter.put(message)
            return
        if message.get("type") == "event" or "event" in message:
            with self._condition:
                self._events.append(message)
                self._condition.notify_all()

    def _stderr_loop(self) -> None:
        stream = self.stderr
        if stream is None:
            return
        try:
            while not self._closed.is_set():
                chunk = stream.readline()
                if not chunk:
                    break
                text = chunk.decode("utf-8", "replace").rstrip("\r\n") if isinstance(chunk, bytes) else str(chunk).rstrip("\r\n")
                if len(self._stderr_lines) >= MAX_STDERR_LINES:
                    self._stderr_truncated = True
                self._stderr_lines.append(text[:500])
        except (OSError, ValueError):
            pass
        finally:
            try:
                stream.close()
            except OSError:
                pass

    def _handle_eof(self) -> None:
        self._eof.set()
        with self._state_lock:
            waiters = list(self._pending.values())
            self._pending.clear()
            self._condition.notify_all()
        for waiter in waiters:
            waiter.put(None)

    def stderr_tail(self, max_chars: int = 1000) -> str:
        text = "\n".join(self._stderr_lines)
        truncated, _ = truncate_output(text, max_chars)
        return truncated

    def close(self, *, disconnect: bool = False) -> None:
        if disconnect and not self._closed.is_set() and not self._eof.is_set():
            try:
                self.request("disconnect", {"terminateDebuggee": True}, timeout=2.0)
            except Exception:  # noqa: BLE001 - best effort disconnect
                pass
        self._closed.set()
        with self._condition:
            self._condition.notify_all()
        self._handle_eof()
        for stream in (self.stdin, self._socket_out, self._socket_in):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        if self.process is not None:
            try:
                if self.process.poll() is None:
                    self.process.terminate()
                    try:
                        self.process.wait(timeout=1.5)
                    except subprocess.TimeoutExpired:
                        self.process.kill()
                        self.process.wait(timeout=1.5)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    self.process.kill()
                except OSError:
                    pass
            for stream in (self.process.stdin, self.process.stdout):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
        for thread in self._reader_threads:
            if thread is not threading.current_thread():
                thread.join(timeout=0.5)

    # -- messaging ---------------------------------------------------------
    def request(
        self,
        command: str,
        arguments: dict[str, Any] | None = None,
        *,
        timeout: float = REQUEST_TIMEOUT_SEC,
    ) -> dict[str, Any]:
        if self._closed.is_set():
            raise ToolError("DAP session is closed", "SESSION_CLOSED")
        if self._eof.is_set():
            raise ToolError(
                "DAP adapter connection is closed" + (f": {self.stderr_tail(400)}" if self._stderr_lines else ""),
                "ADAPTER_CLOSED",
            )
        waiter: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=1)
        with self._state_lock:
            msg_id = self._next_id
            self._next_id += 1
            self._pending[msg_id] = waiter
        message = {
            "seq": msg_id,
            "id": msg_id,
            "type": "request",
            "command": command,
            "arguments": arguments or {},
        }
        try:
            with self._send_lock:
                if self.stdin is None:
                    raise OSError("adapter stdin is unavailable")
                _write_message(self.stdin, message)
        except (OSError, ValueError) as exc:
            with self._state_lock:
                self._pending.pop(msg_id, None)
            raise ToolError(f"cannot write to DAP adapter: {exc}", "ADAPTER_WRITE_FAILED") from exc
        try:
            response = waiter.get(timeout=max(0.1, float(timeout)))
        except queue.Empty as exc:
            with self._state_lock:
                self._pending.pop(msg_id, None)
            raise ToolError(
                f"DAP request {command!r} timed out after {timeout:.1f}s",
                "DAP_TIMEOUT",
            ) from exc
        if response is None:
            raise ToolError(
                "DAP adapter closed the connection" + (f": {self.stderr_tail(400)}" if self._stderr_lines else ""),
                "ADAPTER_CLOSED",
            )
        if response.get("success") is False or (
            "error" in response and response.get("success") is not True
        ):
            error = response.get("message") or response.get("error") or "adapter rejected request"
            body = response.get("body") if isinstance(response.get("body"), dict) else {}
            detail = body.get("error", {}).get("format") if isinstance(body.get("error"), dict) else None
            if detail:
                error = f"{error}: {detail}"
            raise ToolError(f"DAP {command} failed: {error}", "DAP_ERROR")
        result = response.get("body", response.get("result", {}))
        return result if isinstance(result, dict) else {"value": result}

    def event_cursor(self) -> int:
        with self._state_lock:
            return len(self._events)

    def wait_event(
        self,
        names: set[str],
        *,
        timeout: float,
        start_index: int | None = None,
    ) -> dict[str, Any] | None:
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._condition:
            index = self._event_cursor if start_index is None else max(0, int(start_index))
            while True:
                for pos in range(index, len(self._events)):
                    event = self._events[pos]
                    if event.get("event") in names:
                        self._event_cursor = max(self._event_cursor, pos + 1)
                        return event
                index = len(self._events)
                if self._eof.is_set() and index == 0:
                    return None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._condition.wait(remaining)


_SESSIONS: dict[str, _DAPSession] = {}
_SESSIONS_LOCK = threading.RLock()
_SESSION_COUNTER = 0


def _next_session_id() -> str:
    global _SESSION_COUNTER
    with _SESSIONS_LOCK:
        _SESSION_COUNTER += 1
        return f"dap-{_SESSION_COUNTER}"


def _get_session(session_id: Any) -> _DAPSession:
    clean_id = _raw_request(session_id)
    with _SESSIONS_LOCK:
        session = _SESSIONS.get(clean_id)
    if session is None:
        raise ToolError(f"unknown DAP session: {clean_id}", "INVALID_SESSION")
    if session._closed.is_set() or session._eof.is_set():
        raise ToolError(f"DAP session {clean_id} is closed", "SESSION_CLOSED")
    return session


def cleanup_all_sessions() -> None:
    """Terminate every managed DAP session (shutdown hook)."""
    with _SESSIONS_LOCK:
        sessions = list(_SESSIONS.items())
        _SESSIONS.clear()
    for _, session in sessions:
        try:
            session.close(disconnect=True)
        except Exception:  # noqa: BLE001 - cleanup continues
            pass


register_shutdown_hook(cleanup_all_sessions)
atexit.register(cleanup_all_sessions)


def _open_session(adapter: Any, program: Path, cwd: Path, env: dict[str, str]) -> _DAPSession:
    spec = _resolve_adapter(adapter, program)
    with _SESSIONS_LOCK:
        if len(_SESSIONS) >= MAX_SESSIONS:
            raise ToolError(
                f"at most {MAX_SESSIONS} concurrent DAP sessions are allowed; terminate one first",
                "SESSION_LIMIT",
            )
        session_id = _next_session_id()
    process: subprocess.Popen[bytes] | None = None
    sock: socket.socket | None = None
    try:
        if spec["kind"] == "socket":
            sock = socket.create_connection((spec["host"], int(spec["port"])), timeout=5.0)
            sock.settimeout(None)
        else:
            extra_env = {"PYTHONUNBUFFERED": "1"}
            extra_env.update(env)
            process = subprocess.Popen(  # noqa: S603 - validated adapter argv, shell=False
                list(spec["argv"]),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(cwd),
                env=child_env(extra_env),
                shell=False,
                bufsize=0,
                start_new_session=(os.name != "nt"),
            )
        session = _DAPSession(
            session_id=session_id,
            adapter_id=str(spec["adapter_id"]),
            label=str(spec["label"]),
            process=process,
            sock=sock,
        )
        with _SESSIONS_LOCK:
            if len(_SESSIONS) >= MAX_SESSIONS:
                session.close()
                raise ToolError(
                    f"at most {MAX_SESSIONS} concurrent DAP sessions are allowed; terminate one first",
                    "SESSION_LIMIT",
                )
            _SESSIONS[session_id] = session
        session.start_reader()
        return session
    except ToolError:
        if process is not None and process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        raise
    except OSError as exc:
        if process is not None and process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        raise ToolError(f"cannot start DAP adapter {spec['label']!r}: {exc}", "ADAPTER_START_FAILED") from exc


def _discard_session(session: _DAPSession) -> None:
    with _SESSIONS_LOCK:
        _SESSIONS.pop(session.session_id, None)
    try:
        session.close()
    except Exception:  # noqa: BLE001
        pass


@tool("exec", tags=("debug", "dap", "debugger"))
def dap_launch(
    adapter: str,
    program: str,
    args: list[str] | None = None,
    cwd: str = ".",
    env: dict[str, str] | None = None,
    stop_on_entry: bool = True,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Launch a workspace program under a managed DAP debug adapter session."""
    program_path = _validate_program(program)
    cwd_path = _validate_cwd(cwd)
    clean_args = validate_args(args)
    clean_env = _sanitize_env(env)
    session = _open_session(adapter, program_path, cwd_path, clean_env)
    start_cursor = session.event_cursor()
    try:
        capabilities = session.request(
            "initialize",
            {
                "clientID": "tim-mcp-bridge",
                "clientName": "tim-mcp-bridge",
                "adapterID": session.adapter_id,
                "linesStartAt1": True,
                "columnsStartAt1": True,
                "pathFormat": "path",
                "supportsRunInTerminalRequest": False,
                "supportsVariableType": True,
            },
            timeout=REQUEST_TIMEOUT_SEC,
        )
        session.capabilities = capabilities
        launch_args: dict[str, Any] = {
            "name": session.label,
            "type": session.adapter_id,
            "request": "launch",
            "program": str(program_path),
            "cwd": str(cwd_path),
            "args": clean_args,
            "env": clean_env,
            "stopOnEntry": bool(stop_on_entry),
            "console": "internalConsole",
        }
        session.request("launch", launch_args, timeout=LAUNCH_TIMEOUT_SEC)
        session.request("configurationDone", {}, timeout=REQUEST_TIMEOUT_SEC)
    except ToolError:
        _discard_session(session)
        raise

    stopped_event: dict[str, Any] | None = None
    if stop_on_entry:
        stopped_event = session.wait_event(
            {"stopped", "terminated", "exited"},
            timeout=min(5.0, EVENT_TIMEOUT_SEC),
            start_index=start_cursor,
        )
    else:
        stopped_event = session.wait_event(
            {"stopped", "terminated", "exited"},
            timeout=0.25,
            start_index=start_cursor,
        )
    stopped = bool(stopped_event and stopped_event.get("event") == "stopped")
    body = stopped_event.get("body") if stopped_event and isinstance(stopped_event.get("body"), dict) else {}
    thread_id = body.get("threadId")
    if isinstance(thread_id, int):
        session.last_thread_id = thread_id
    return ok(
        {
            "session_id": session.session_id,
            "adapter": session.label,
            "adapter_id": session.adapter_id,
            "program": relative_to_workspace(program_path),
            "program_absolute": str(program_path),
            "cwd": relative_to_workspace(cwd_path),
            "stopped": stopped,
            "stop_on_entry": bool(stop_on_entry),
            "event": stopped_event.get("event") if stopped_event else None,
            "reason": body.get("reason") if stopped else None,
            "thread_id": session.last_thread_id,
            "capabilities": capabilities,
        }
    )


@tool("exec", tags=("debug", "dap", "breakpoint"))
def dap_set_breakpoint(
    session_id: str,
    file_path: str,
    lines: list[int],
    condition: str | None = None,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Set line and optional conditional breakpoints in a workspace file."""
    session = _get_session(session_id)
    source_path = resolve_workspace_path(file_path, must_exist=True, allow_root=False)
    if not source_path.is_file():
        raise ToolError("file_path must be a file inside the workspace", "INVALID_PATH")
    if not isinstance(lines, list) or not lines or len(lines) > MAX_BREAKPOINTS:
        raise ToolError(
            f"lines must be a non-empty list of at most {MAX_BREAKPOINTS} line numbers",
            "INVALID_BREAKPOINTS",
        )
    clean_lines: list[int] = []
    for item in lines:
        if isinstance(item, bool) or not isinstance(item, int) or not 1 <= item <= 10_000_000:
            raise ToolError("each breakpoint line must be a positive integer", "INVALID_BREAKPOINTS")
        if item not in clean_lines:
            clean_lines.append(item)
    clean_condition: str | None = None
    if condition is not None:
        if not isinstance(condition, str) or not condition.strip() or "\x00" in condition:
            raise ToolError("condition must be a non-empty string", "INVALID_CONDITION")
        if len(condition) > 500:
            raise ToolError("condition is too long", "INVALID_CONDITION")
        clean_condition = condition.strip()
    breakpoints = []
    for line in clean_lines:
        entry: dict[str, Any] = {"line": line}
        if clean_condition:
            entry["condition"] = clean_condition
        breakpoints.append(entry)
    result = session.request(
        "setBreakpoints",
        {
            "source": {"path": str(source_path), "name": source_path.name},
            "breakpoints": breakpoints,
            "lines": clean_lines,
            "sourceModified": False,
        },
    )
    verified_raw = result.get("breakpoints", [])
    normalized: list[dict[str, Any]] = []
    if isinstance(verified_raw, list):
        for item in verified_raw:
            if isinstance(item, dict):
                normalized.append(
                    {
                        "id": item.get("id"),
                        "verified": bool(item.get("verified", False)),
                        "line": item.get("line"),
                        "source": (item.get("source") or {}).get("path") if isinstance(item.get("source"), dict) else None,
                        "message": item.get("message"),
                    }
                )
    return ok(
        {
            "session_id": session.session_id,
            "file_path": relative_to_workspace(source_path),
            "lines": clean_lines,
            "condition": clean_condition,
            "breakpoints": normalized,
            "verified_lines": [bp["line"] for bp in normalized if bp.get("verified") and bp.get("line") is not None],
        }
    )


def _source_line_snippet(raw_path: Any, line: Any) -> str | None:
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    if isinstance(line, bool) or not isinstance(line, int) or line <= 0:
        return None
    try:
        target = resolve_workspace_path(raw_path, must_exist=True, allow_root=False)
    except ToolError:
        return None
    if not target.is_file():
        return None
    try:
        if target.stat().st_size > 2_000_000:
            return None
        rows = target.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    if line > len(rows):
        return None
    snippet, _ = truncate_output(rows[line - 1].strip(), 500)
    return snippet


def _frame_payload(frame: Any) -> dict[str, Any] | None:
    if not isinstance(frame, dict):
        return None
    source = frame.get("source") if isinstance(frame.get("source"), dict) else {}
    raw_path = source.get("path")
    line = frame.get("line")
    return {
        "id": frame.get("id"),
        "name": frame.get("name"),
        "source": raw_path,
        "line": line,
        "column": frame.get("column"),
        "source_line": _source_line_snippet(raw_path, line),
    }


def _top_frame(session: _DAPSession, thread_id: int) -> dict[str, Any] | None:
    try:
        trace = session.request(
            "stackTrace",
            {"threadId": thread_id, "startFrame": 0, "levels": 1},
            timeout=REQUEST_TIMEOUT_SEC,
        )
    except ToolError:
        return None
    frames = trace.get("stackFrames", [])
    if not isinstance(frames, list) or not frames:
        return None
    return _frame_payload(frames[0])


@tool("exec", tags=("debug", "dap", "step"))
def dap_step(
    session_id: str,
    action: str = "continue",
    thread_id: int = 1,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Run continue, next, stepIn, stepOut or pause and return the stopped frame."""
    session = _get_session(session_id)
    if not isinstance(action, str) or action not in _VALID_STEP_ACTIONS:
        raise ToolError(
            "action must be continue, next, stepIn, stepOut or pause",
            "INVALID_ACTION",
        )
    if isinstance(thread_id, bool) or not isinstance(thread_id, int) or thread_id <= 0:
        raise ToolError("thread_id must be a positive integer", "INVALID_THREAD")
    session.last_thread_id = thread_id
    start_cursor = session.event_cursor()
    command = _VALID_STEP_ACTIONS[action]
    arguments: dict[str, Any] = {"threadId": thread_id}
    session.request(command, arguments, timeout=REQUEST_TIMEOUT_SEC)
    event = session.wait_event(
        {"stopped", "terminated", "exited"},
        timeout=EVENT_TIMEOUT_SEC,
        start_index=start_cursor,
    )
    event_name = event.get("event") if event else None
    body = event.get("body") if event and isinstance(event.get("body"), dict) else {}
    stopped = event_name == "stopped"
    terminated = event_name in {"terminated", "exited"}
    if stopped:
        event_thread = body.get("threadId")
        if isinstance(event_thread, int) and event_thread > 0:
            thread_id = event_thread
            session.last_thread_id = thread_id
    frame = _top_frame(session, thread_id) if stopped else None
    return ok(
        {
            "session_id": session.session_id,
            "action": action,
            "event": event_name,
            "stopped": stopped,
            "terminated": terminated,
            "timed_out": event is None,
            "reason": body.get("reason") if stopped else None,
            "text": body.get("text") if isinstance(body.get("text"), str) else None,
            "thread_id": thread_id,
            "frame": frame,
        }
    )


@tool("exec", tags=("debug", "dap", "evaluate"))
def dap_eval(
    session_id: str,
    expression: str,
    frame_id: int | None = None,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Evaluate an expression in a paused DAP frame or the REPL context."""
    session = _get_session(session_id)
    if not isinstance(expression, str) or not expression.strip() or "\x00" in expression:
        raise ToolError("expression must be a non-empty string", "INVALID_EXPRESSION")
    if len(expression) > 4000:
        raise ToolError("expression is too long", "INVALID_EXPRESSION")
    if frame_id is not None and (
        isinstance(frame_id, bool) or not isinstance(frame_id, int) or frame_id < 0
    ):
        raise ToolError("frame_id must be a non-negative integer", "INVALID_FRAME")
    arguments: dict[str, Any] = {"expression": expression, "context": "repl"}
    if frame_id is not None:
        arguments["frameId"] = frame_id
    result = session.request("evaluate", arguments, timeout=REQUEST_TIMEOUT_SEC)
    raw_value = result.get("result", "")
    value = raw_value if isinstance(raw_value, str) else str(raw_value)
    capped, truncated = truncate_output(value, MAX_EVAL_CHARS)
    return ok(
        {
            "session_id": session.session_id,
            "expression": expression,
            "result": capped,
            "type": result.get("type"),
            "variables_reference": result.get("variablesReference", 0),
            "truncated": truncated,
        },
        truncated=truncated,
    )


def _collect_variables(
    session: _DAPSession,
    reference: int,
    *,
    remaining_depth: int,
    budget: list[int],
    seen: set[int],
    truncated: list[bool],
) -> list[dict[str, Any]]:
    if reference <= 0 or remaining_depth < 0 or reference in seen or budget[0] <= 0:
        if budget[0] <= 0:
            truncated[0] = True
        return []
    seen.add(reference)
    result = session.request("variables", {"variablesReference": reference}, timeout=REQUEST_TIMEOUT_SEC)
    raw_items = result.get("variables", [])
    if not isinstance(raw_items, list):
        return []
    items: list[dict[str, Any]] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        if budget[0] <= 0:
            truncated[0] = True
            break
        budget[0] -= 1
        value = raw.get("value", "")
        text = value if isinstance(value, str) else str(value)
        capped, cut = truncate_output(text, MAX_VARIABLE_VALUE_CHARS)
        if cut:
            truncated[0] = True
        entry: dict[str, Any] = {
            "name": raw.get("name"),
            "value": capped,
            "type": raw.get("type"),
            "variables_reference": raw.get("variablesReference", 0),
        }
        child_ref = raw.get("variablesReference", 0)
        if isinstance(child_ref, int) and child_ref > 0 and remaining_depth > 0 and budget[0] > 0:
            children = _collect_variables(
                session,
                child_ref,
                remaining_depth=remaining_depth - 1,
                budget=budget,
                seen=seen,
                truncated=truncated,
            )
            if children:
                entry["variables"] = children
        items.append(entry)
    return items


@tool("read", tags=("debug", "dap", "variables"))
def dap_inspect_vars(
    session_id: str,
    frame_id: int | None = None,
    max_depth: int = 2,
    max_items: int = 100,
) -> dict[str, Any]:
    """Inspect stack frames, scopes and bounded local/global variable values."""
    session = _get_session(session_id)
    if frame_id is not None and (
        isinstance(frame_id, bool) or not isinstance(frame_id, int) or frame_id < 0
    ):
        raise ToolError("frame_id must be a non-negative integer", "INVALID_FRAME")
    if isinstance(max_depth, bool) or not isinstance(max_depth, int):
        raise ToolError("max_depth must be an integer", "INVALID_ARGUMENT")
    if isinstance(max_items, bool) or not isinstance(max_items, int):
        raise ToolError("max_items must be an integer", "INVALID_ARGUMENT")
    depth_limit = max(0, min(max_depth, 5))
    item_limit = max(1, min(max_items, 500))

    thread_id = session.last_thread_id or 1
    if frame_id is None:
        try:
            threads_result = session.request("threads", {}, timeout=REQUEST_TIMEOUT_SEC)
            raw_threads = threads_result.get("threads", [])
            if isinstance(raw_threads, list) and raw_threads:
                candidate = raw_threads[0].get("id") if isinstance(raw_threads[0], dict) else None
                if isinstance(candidate, int) and candidate > 0:
                    thread_id = candidate
        except ToolError:
            pass
    try:
        trace = session.request(
            "stackTrace",
            {"threadId": thread_id, "startFrame": 0, "levels": 20},
            timeout=REQUEST_TIMEOUT_SEC,
        )
    except ToolError:
        trace = {}
    raw_frames = trace.get("stackFrames", [])
    frames: list[dict[str, Any]] = []
    if isinstance(raw_frames, list):
        for raw in raw_frames[:20]:
            payload = _frame_payload(raw)
            if payload:
                frames.append(payload)
    selected_frame_id = frame_id
    if selected_frame_id is None:
        for item in frames:
            candidate = item.get("id")
            if isinstance(candidate, int):
                selected_frame_id = candidate
                break
    scopes_out: list[dict[str, Any]] = []
    truncated = False
    if selected_frame_id is not None:
        scopes_result = session.request(
            "scopes",
            {"frameId": selected_frame_id},
            timeout=REQUEST_TIMEOUT_SEC,
        )
        raw_scopes = scopes_result.get("scopes", [])
        budget = [item_limit]
        seen: set[int] = set()
        truncated_flag = [False]
        if isinstance(raw_scopes, list):
            for raw_scope in raw_scopes:
                if not isinstance(raw_scope, dict):
                    continue
                ref = raw_scope.get("variablesReference", 0)
                variables = []
                if isinstance(ref, int) and ref > 0:
                    variables = _collect_variables(
                        session,
                        ref,
                        remaining_depth=depth_limit,
                        budget=budget,
                        seen=seen,
                        truncated=truncated_flag,
                    )
                if budget[0] <= 0:
                    truncated_flag[0] = True
                scopes_out.append(
                    {
                        "name": raw_scope.get("name"),
                        "presentation_hint": raw_scope.get("presentationHint"),
                        "expensive": bool(raw_scope.get("expensive", False)),
                        "variables_reference": ref,
                        "variables": variables,
                    }
                )
            truncated = truncated_flag[0]
    return ok(
        {
            "session_id": session.session_id,
            "thread_id": thread_id,
            "frames": frames,
            "selected_frame_id": selected_frame_id,
            "scopes": scopes_out,
            "max_depth": depth_limit,
            "max_items": item_limit,
            "truncated": truncated,
        },
        truncated=truncated,
    )


@tool("exec", tags=("debug", "dap", "terminate"))
def dap_terminate(
    session_id: str,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Disconnect and terminate a managed DAP debug session and its debuggee."""
    clean_id = _raw_request(session_id)
    with _SESSIONS_LOCK:
        session = _SESSIONS.pop(clean_id, None)
    if session is None:
        raise ToolError(f"unknown DAP session: {clean_id}", "INVALID_SESSION")
    stderr_tail = session.stderr_tail(500)
    try:
        session.close(disconnect=True)
    except Exception:  # noqa: BLE001 - terminate must still succeed
        pass
    return ok(
        {
            "session_id": clean_id,
            "terminated": True,
            "stderr_tail": stderr_tail,
        }
    )
