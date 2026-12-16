"""MCP meta-proxy tools for configured upstream (child) MCP servers.

The read tool reports the configured servers from a workspace-contained
``mcp_servers.json`` without exposing environment or header values. The exec
tool performs a bounded MCP JSON-RPC handshake with one allowlisted child
server over stdio or HTTP, enforcing per-server tool filters.
"""

from __future__ import annotations

import fnmatch
import json
import os
import queue
import shutil
import signal
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from ._common import (
    MAX_OUTPUT_CHARS,
    ToolError,
    child_env,
    clamp_timeout,
    ok,
    open_url_no_redirect,
    relative_to_workspace,
    resolve_workspace_path,
    tool,
    validate_args,
    validate_local_mesh_url,
)

DEFAULT_CONFIG_PATH = "mcp_servers.json"
MAX_CONFIG_BYTES = 1_048_576
MAX_STDOUT_LINE_CHARS = 2_000_000
MAX_STDERR_LINE_CHARS = 2_000
PROTOCOL_VERSION = "2024-11-05"
_SECRET_ARG_MARKERS = (
    "token",
    "secret",
    "key",
    "password",
    "passwd",
    "auth",
    "bearer",
    "credential",
)
CLIENT_INFO = {"name": "tim-mcp-bridge", "version": "1.0.0"}


def _resolve_config_path(config_path: str) -> Path:
    if not isinstance(config_path, str) or not config_path.strip():
        raise ToolError("config_path must be a non-empty string", "INVALID_CONFIG_PATH")
    return resolve_workspace_path(config_path.strip(), must_exist=False, allow_root=False)


def _load_config(config_path: str) -> tuple[Path, dict[str, dict[str, Any]], bool]:
    """Return (path, servers mapping, exists)."""
    path = _resolve_config_path(config_path)
    if not path.exists():
        return path, {}, False
    if not path.is_file():
        raise ToolError("config_path must name a JSON file", "INVALID_CONFIG_PATH")
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ToolError(f"cannot inspect config file: {exc}", "CONFIG_UNREADABLE") from exc
    if size > MAX_CONFIG_BYTES:
        raise ToolError("config file is too large", "CONFIG_TOO_LARGE")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ToolError(f"invalid JSON config: {exc}", "INVALID_CONFIG") from exc
    if not isinstance(payload, dict):
        raise ToolError("config must be a JSON object", "INVALID_CONFIG")

    raw_servers: Any = None
    for key in ("servers", "mcpServers"):
        if isinstance(payload.get(key), dict):
            raw_servers = payload[key]
            break
    if raw_servers is None:
        raw_servers = payload

    servers: dict[str, dict[str, Any]] = {}
    if isinstance(raw_servers, dict):
        for name, entry in raw_servers.items():
            if not isinstance(name, str) or not name.strip() or not isinstance(entry, dict):
                continue
            servers[name.strip()] = entry
    return path, servers, True


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item).strip() for item in value if isinstance(item, str) and item.strip()]


def _transport_for(entry: dict[str, Any]) -> str:
    declared = str(entry.get("transport") or "").strip().lower()
    if declared in {"stdio", "http"}:
        return declared
    if entry.get("url") and not entry.get("command"):
        return "http"
    return "stdio"


def _safe_url(raw: Any) -> str | None:
    """Strip credentials, query parameters and fragments from a configured URL."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = urllib.parse.urlsplit(raw.strip())
        host = parsed.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        netloc = f"{host}:{parsed.port}" if parsed.port else host
        return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))
    except ValueError:
        return "[invalid URL]"


def _server_summary(name: str, entry: dict[str, Any]) -> dict[str, Any]:
    transport = str(entry.get("transport") or "").strip().lower()
    if transport not in {"stdio", "http"}:
        transport = _transport_for(entry)
    env = entry.get("env") if isinstance(entry.get("env"), dict) else {}
    headers = entry.get("headers") if isinstance(entry.get("headers"), dict) else {}
    summary: dict[str, Any] = {
        "name": name,
        "transport": transport,
        "enabled": bool(entry.get("enabled", True)),
        "allowed_tools": _string_list(entry.get("allowed_tools")),
        "blocked_tools": _string_list(entry.get("blocked_tools")),
        "env_keys": sorted(str(key) for key in env.keys()),
        "header_names": sorted(str(key) for key in headers.keys()),
    }
    if transport == "http":
        summary["url"] = _safe_url(entry.get("url"))
        summary["command"] = None
        summary["args_count"] = 0
    else:
        command = entry.get("command")
        summary["command"] = str(command) if isinstance(command, str) and command else None
        summary["args_count"] = len(_string_list(entry.get("args")))
        summary["url"] = None
    return summary


@tool("read")
def mcp_list_upstream_servers(config_path: str = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    """List configured upstream MCP servers, transports, filters and env key names."""
    path, servers, exists = _load_config(config_path)
    if not exists:
        return ok(
            {
                "available": False,
                "config_path": relative_to_workspace(path),
                "servers": [],
                "count": 0,
                "reason": "config file not found",
            }
        )
    summaries = [_server_summary(name, entry) for name, entry in sorted(servers.items())]
    return ok(
        {
            "available": True,
            "config_path": relative_to_workspace(path),
            "servers": summaries,
            "count": len(summaries),
        }
    )


def _matches_any(name: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def _enforce_tool_policy(name: str, tool_name: str, entry: dict[str, Any]) -> None:
    blocked = _string_list(entry.get("blocked_tools"))
    if _matches_any(tool_name, blocked):
        raise ToolError(f"tool {tool_name!r} is blocked for server {name!r}", "TOOL_BLOCKED")
    allowed = _string_list(entry.get("allowed_tools"))
    if allowed and not _matches_any(tool_name, allowed):
        raise ToolError(
            f"tool {tool_name!r} is not in allowed_tools for server {name!r}", "TOOL_BLOCKED"
        )


def _secret_values(entry: dict[str, Any]) -> list[str]:
    """Collect configured secret values so they never leak in output or error text."""
    values: list[str] = []
    for section in ("env", "headers"):
        mapping = entry.get(section)
        if isinstance(mapping, dict):
            for value in mapping.values():
                if isinstance(value, str) and len(value) >= 4:
                    values.append(value)
    raw_args = entry.get("args")
    if isinstance(raw_args, list):
        args = _string_list(raw_args)
        for index, item in enumerate(args):
            lowered = item.lower()
            if "=" in item:
                name, value = item.split("=", 1)
                if any(marker in name.lower() for marker in _SECRET_ARG_MARKERS) and len(value) >= 4:
                    values.append(value)
            elif item.startswith("-") and any(marker in lowered for marker in _SECRET_ARG_MARKERS):
                if index + 1 < len(args) and len(args[index + 1]) >= 4:
                    if not args[index + 1].startswith("-"):
                        values.append(args[index + 1])
    raw_url = entry.get("url")
    if isinstance(raw_url, str) and raw_url:
        try:
            parsed = urllib.parse.urlsplit(raw_url)
        except ValueError:
            parsed = None
        if parsed is not None:
            if parsed.password and len(parsed.password) >= 4:
                values.append(parsed.password)
            for _, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False):
                if len(value) >= 4:
                    values.append(value)
    return values


def _redact(text: str, secrets: list[str]) -> str:
    result = text
    for secret in secrets:
        result = result.replace(secret, "[REDACTED]")
    return result


def _child_env_for(entry: dict[str, Any]) -> tuple[dict[str, str], list[str]]:
    secrets = _secret_values(entry)
    extra: dict[str, str] = {}
    raw_env = entry.get("env")
    if isinstance(raw_env, dict):
        for key, value in raw_env.items():
            if isinstance(key, str) and isinstance(value, str):
                extra[key] = value
    return child_env(extra), secrets


def _child_headers(entry: dict[str, Any]) -> dict[str, str]:
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    raw = entry.get("headers")
    if isinstance(raw, dict):
        for key, value in raw.items():
            if isinstance(key, str) and isinstance(value, str):
                headers[key] = value
    return headers


def _bounded_result(value: Any) -> tuple[Any, bool]:
    try:
        encoded = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        encoded = str(value)
    if len(encoded) <= MAX_OUTPUT_CHARS * 2:
        return value, False
    return {"truncated_json": encoded[: MAX_OUTPUT_CHARS * 2]}, True


def _readline_capped(stream: Any, limit: int) -> tuple[str | None, bool]:
    """Read one line up to ``limit`` chars, draining any overflow."""
    line = stream.readline(limit)
    if line == "":
        return None, False
    overflow = False
    if len(line) >= limit and not line.endswith("\n"):
        overflow = True
        while True:
            chunk = stream.readline(65_536)
            if not chunk or chunk.endswith("\n"):
                break
    return line, overflow


def _signal_process_group(process: subprocess.Popen[str], *, force: bool) -> None:
    """Signal the child's process group, falling back to the direct child."""
    sig = signal.SIGKILL if force else signal.SIGTERM
    if hasattr(os, "killpg") and hasattr(os, "getpgid"):
        try:
            os.killpg(os.getpgid(process.pid), sig)
            return
        except (OSError, ProcessLookupError):
            pass
    try:
        if force:
            process.kill()
        else:
            process.terminate()
    except OSError:
        pass


class _StdioSession:
    """Newline-delimited JSON-RPC client over a child process's stdio."""

    def __init__(self, argv: list[str], cwd: Path, env: dict[str, str], secrets: list[str]) -> None:
        self.argv = argv
        self.cwd = cwd
        self.env = env
        self.secrets = secrets
        self.process: subprocess.Popen[str] | None = None
        self.responses: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self.stderr_lines: list[str] = []
        self._stderr_lock = threading.Lock()
        self._next_id = 1

    def start(self) -> None:
        try:
            self.process = subprocess.Popen(  # noqa: S603 - shell=False and validated argv
                self.argv,
                cwd=str(self.cwd),
                env=self.env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                shell=False,
                start_new_session=True,
            )
        except FileNotFoundError as exc:
            raise FileNotFoundError(f"command not found: {self.argv[0]}") from exc
        except OSError as exc:
            raise ToolError(f"cannot start child server: {exc}", "CHILD_START_FAILED") from exc
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def _read_stdout(self) -> None:
        assert self.process is not None and self.process.stdout is not None
        try:
            while True:
                raw, overflow = _readline_capped(
                    self.process.stdout, MAX_STDOUT_LINE_CHARS
                )
                if raw is None:
                    break
                if overflow:
                    continue
                line = raw.strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if isinstance(message, dict):
                    self.responses.put(message)
        except (OSError, ValueError):
            pass
        finally:
            self.responses.put(None)

    def _read_stderr(self) -> None:
        assert self.process is not None and self.process.stderr is not None
        try:
            while True:
                raw, overflow = _readline_capped(
                    self.process.stderr, MAX_STDERR_LINE_CHARS
                )
                if raw is None:
                    break
                line = raw.rstrip("\r\n")
                if overflow:
                    line = line[: MAX_STDERR_LINE_CHARS - 3] + "..."
                with self._stderr_lock:
                    if len(self.stderr_lines) < 200:
                        self.stderr_lines.append(line)
        except (OSError, ValueError):
            pass

    def stderr_text(self) -> str:
        with self._stderr_lock:
            return _redact("\n".join(self.stderr_lines)[-1000:], self.secrets)

    def send(self, message: dict[str, Any]) -> None:
        assert self.process is not None and self.process.stdin is not None
        try:
            self.process.stdin.write(json.dumps(message, separators=(",", ":")) + "\n")
            self.process.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            raise ToolError(
                f"child server closed its input: {self.stderr_text() or exc}",
                "CHILD_CLOSED",
            ) from exc

    def request(self, method: str, params: dict[str, Any], deadline: float) -> Any:
        request_id = self._next_id
        self._next_id += 1
        self.send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ToolError(f"child server timed out during {method}", "CHILD_TIMEOUT")
            try:
                message = self.responses.get(timeout=remaining)
            except queue.Empty as exc:
                raise ToolError(f"child server timed out during {method}", "CHILD_TIMEOUT") from exc
            if message is None:
                detail = self.stderr_text()
                raise ToolError(
                    f"child server exited before replying to {method}"
                    + (f": {detail}" if detail else ""),
                    "CHILD_EXITED",
                )
            if message.get("id") != request_id:
                continue
            if "error" in message:
                error = message.get("error")
                text = json.dumps(error, ensure_ascii=False, default=str)[:500]
                raise ToolError(
                    f"child server error during {method}: {_redact(text, self.secrets)}",
                    "CHILD_RPC_ERROR",
                )
            return message.get("result")

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        try:
            self.send(message)
        except ToolError:
            # Some minimal servers exit after replying; notifications are best effort.
            pass

    def close(self) -> None:
        process = self.process
        if process is None:
            return
        for stream in (process.stdin,):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass
        if process.poll() is None:
            _signal_process_group(process, force=False)
            try:
                process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                _signal_process_group(process, force=True)
                try:
                    process.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
        for stream in (process.stdout, process.stderr):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass


def _parse_sse_or_json(body: str) -> Any:
    text = body.strip()
    if not text:
        return {}
    try:
        return json.loads(text)
    except ValueError:
        pass
    # Streamable HTTP responses can be SSE frames; take the last JSON data frame.
    last: Any = None
    for line in text.splitlines():
        if line.startswith("data:"):
            candidate = line[5:].strip()
            if not candidate:
                continue
            try:
                last = json.loads(candidate)
            except ValueError:
                continue
    if last is not None:
        return last
    raise ToolError("child HTTP server returned invalid JSON", "CHILD_INVALID_RESPONSE")


def _http_rpc(
    url: str,
    headers: dict[str, str],
    method: str,
    params: dict[str, Any],
    *,
    notification: bool = False,
    timeout: float = 30.0,
    secrets: list[str] | None = None,
) -> Any:
    payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        payload["params"] = params
    if not notification:
        payload["id"] = 1
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with open_url_no_redirect(request, timeout) as response:
            raw = response.read(2_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", "replace")[:300]
        except Exception:  # noqa: BLE001 - error response body is optional
            body = ""
        message = _redact(f"HTTP {exc.code}: {body}", secrets or [])
        raise ToolError(f"child HTTP server error: {message}", "CHILD_HTTP_ERROR") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ConnectionError(_redact(str(exc), secrets or [])) from exc
    if notification:
        return None
    message = _parse_sse_or_json(raw)
    if not isinstance(message, dict):
        raise ToolError("child HTTP server returned a non-object response", "CHILD_INVALID_RESPONSE")
    if "error" in message:
        text = json.dumps(message.get("error"), ensure_ascii=False, default=str)[:500]
        raise ToolError(
            f"child HTTP server error during {method}: {_redact(text, secrets or [])}",
            "CHILD_RPC_ERROR",
        )
    return message.get("result")


@tool("exec")
def mcp_search_and_call(
    server_name: str,
    tool_name: str | None = None,
    arguments: dict[str, Any] | None = None,
    query: str | None = None,
    config_path: str = DEFAULT_CONFIG_PATH,
    timeout_sec: int = 30,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """List tools or call one tool on a configured child MCP server."""
    if not isinstance(server_name, str) or not server_name.strip():
        raise ToolError("server_name must be a non-empty string", "INVALID_SERVER")
    clean_server = server_name.strip()
    path, servers, exists = _load_config(config_path)
    if not exists:
        raise ToolError(
            f"config file not found: {relative_to_workspace(path)}", "CONFIG_NOT_FOUND"
        )
    entry = servers.get(clean_server)
    if entry is None:
        raise ToolError(
            f"upstream MCP server {clean_server!r} is not configured", "SERVER_NOT_FOUND"
        )
    if not bool(entry.get("enabled", True)):
        raise ToolError(
            f"upstream MCP server {clean_server!r} is disabled", "SERVER_DISABLED"
        )
    transport = _transport_for(entry)
    budget = clamp_timeout(timeout_sec, 30, 600)
    clean_tool = tool_name.strip() if isinstance(tool_name, str) and tool_name.strip() else None
    clean_query = query.strip().lower() if isinstance(query, str) and query.strip() else None
    if arguments is None:
        clean_args: dict[str, Any] = {}
    elif isinstance(arguments, dict):
        clean_args = arguments
    else:
        raise ToolError("arguments must be an object or null", "INVALID_ARGUMENTS")
    if clean_tool is not None:
        _enforce_tool_policy(clean_server, clean_tool, entry)

    secrets = _secret_values(entry)
    deadline = time.monotonic() + budget
    result: Any = None
    session: _StdioSession | None = None

    if transport == "stdio":
        command = entry.get("command")
        if not isinstance(command, str) or not command.strip() or "\x00" in command:
            raise ToolError("stdio server needs a non-empty command", "INVALID_CONFIG")
        if any(ch in command for ch in ("\n", "\r")):
            raise ToolError("stdio server command contains control characters", "INVALID_CONFIG")
        raw_args = entry.get("args")
        try:
            args_list = validate_args(raw_args if raw_args is not None else [], label="argv")
        except ToolError:
            raise
        cwd_raw = entry.get("cwd") or "."
        if not isinstance(cwd_raw, str):
            raise ToolError("server cwd must be a string", "INVALID_CONFIG")
        cwd = resolve_workspace_path(cwd_raw, must_exist=True)
        if not cwd.is_dir():
            raise ToolError("server cwd must be a directory", "INVALID_CONFIG")
        env, secrets = _child_env_for(entry)
        if "/" in command or "\\" in command:
            candidate = Path(command)
            if not candidate.is_absolute():
                candidate = cwd / candidate
            command_available = candidate.is_file()
        else:
            command_available = shutil.which(command, path=env.get("PATH")) is not None
        if not command_available:
            return ok(
                {
                    "available": False,
                    "server": clean_server,
                    "transport": transport,
                    "command": command,
                    "reason": f"command {command!r} was not found",
                }
            )
        session = _StdioSession([command, *args_list], cwd, env, secrets)
        try:
            session.start()
        except FileNotFoundError as exc:
            return ok(
                {
                    "available": False,
                    "server": clean_server,
                    "transport": transport,
                    "command": command,
                    "reason": str(exc),
                }
            )
        try:
            session.request(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": CLIENT_INFO,
                },
                deadline,
            )
            session.notify("notifications/initialized", {})
            if clean_tool is None:
                result = session.request("tools/list", {}, deadline)
            else:
                result = session.request(
                    "tools/call",
                    {"name": clean_tool, "arguments": clean_args},
                    deadline,
                )
        finally:
            session.close()
    else:
        raw_url = entry.get("url")
        if not isinstance(raw_url, str) or not raw_url.strip():
            raise ToolError("http server needs a url", "INVALID_CONFIG")
        url = validate_local_mesh_url(raw_url)
        headers = _child_headers(entry)
        try:
            _http_rpc(
                url,
                headers,
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": CLIENT_INFO,
                },
                timeout=max(0.1, deadline - time.monotonic()),
                secrets=secrets,
            )
            try:
                _http_rpc(
                    url,
                    headers,
                    "notifications/initialized",
                    {},
                    notification=True,
                    timeout=max(0.1, deadline - time.monotonic()),
                    secrets=secrets,
                )
            except ToolError:
                pass
            if clean_tool is None:
                result = _http_rpc(
                    url,
                    headers,
                    "tools/list",
                    {},
                    timeout=max(0.1, deadline - time.monotonic()),
                    secrets=secrets,
                )
            else:
                result = _http_rpc(
                    url,
                    headers,
                    "tools/call",
                    {"name": clean_tool, "arguments": clean_args},
                    timeout=max(0.1, deadline - time.monotonic()),
                    secrets=secrets,
                )
        except ConnectionError as exc:
            return ok(
                {
                    "available": False,
                    "server": clean_server,
                    "transport": transport,
                    "url": url,
                    "reason": str(exc)[:300],
                }
            )

    bounded, truncated = _bounded_result(result)
    if clean_tool is None:
        raw_tools = []
        if isinstance(bounded, dict):
            candidate = bounded.get("tools")
            if isinstance(candidate, list):
                raw_tools = candidate
        tools_out: list[dict[str, Any]] = []
        for item in raw_tools:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "")
            if not name:
                continue
            blocked = _string_list(entry.get("blocked_tools"))
            allowed = _string_list(entry.get("allowed_tools"))
            if _matches_any(name, blocked):
                continue
            if allowed and not _matches_any(name, allowed):
                continue
            description = str(item.get("description") or "")
            if clean_query and clean_query not in name.lower() and clean_query not in description.lower():
                continue
            tools_out.append(
                {
                    "name": name,
                    "description": description,
                    "input_schema": item.get("inputSchema")
                    or item.get("input_schema")
                    or item.get("parameters")
                    or {},
                }
            )
        return ok(
            {
                "available": True,
                "server": clean_server,
                "transport": transport,
                "tool": None,
                "query": clean_query,
                "tools": tools_out,
                "count": len(tools_out),
                "total_tools": len(raw_tools),
            },
            truncated=truncated,
        )

    return ok(
        {
            "available": True,
            "server": clean_server,
            "transport": transport,
            "tool": clean_tool,
            "arguments": clean_args,
            "result": bounded,
        },
        truncated=truncated,
    )


__all__ = ["mcp_list_upstream_servers", "mcp_search_and_call"]
