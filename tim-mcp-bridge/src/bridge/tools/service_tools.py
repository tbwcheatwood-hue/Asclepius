"""Local service lifecycle tools: systemd, Windows services and Docker.

Read tools inspect a service and its recent logs. The exec tool restarts a
service only when its name is explicitly allowlisted through
``MCP_ALLOWED_SERVICES`` or the workspace ``mcp_services.json`` file. Every
command runs with ``shell=False`` and a bounded timeout. Missing optional
binaries degrade to a structured ``available = False`` result.
"""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from typing import Any

from ._common import (
    ToolError,
    clamp_timeout,
    ok,
    resolve_workspace_path,
    run_command,
    tool,
)

SERVICE_NAME_RE = re.compile(r"^[a-zA-Z0-9._@-]+$")
SOURCES = ("auto", "systemd", "windows", "docker")
CONFIG_FILE = "mcp_services.json"
PROBE_TIMEOUT_SEC = 10
MAX_LOG_LINES = 2000


def _observed_at() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _validate_service_name(service_name: Any) -> str:
    if not isinstance(service_name, str):
        raise ToolError("service_name must be a string", "INVALID_SERVICE_NAME")
    name = service_name.strip()
    if not name or len(name) > 200:
        raise ToolError("service_name must be 1..200 characters", "INVALID_SERVICE_NAME")
    if name.startswith("-"):
        raise ToolError("service_name must not start with '-'", "INVALID_SERVICE_NAME")
    if not SERVICE_NAME_RE.fullmatch(name):
        raise ToolError(
            "service_name must match ^[a-zA-Z0-9._@-]+$", "INVALID_SERVICE_NAME"
        )
    return name


def _validate_source(source: Any) -> str:
    if not isinstance(source, str):
        raise ToolError("source must be a string", "INVALID_SOURCE")
    value = source.strip().lower()
    if value not in SOURCES:
        raise ToolError(
            "source must be auto, systemd, windows or docker", "INVALID_SOURCE"
        )
    return value


def _validate_tail_lines(tail_lines: Any) -> int:
    if isinstance(tail_lines, bool):
        raise ToolError("tail_lines must be an integer", "INVALID_ARGUMENT")
    try:
        value = int(tail_lines)
    except (TypeError, ValueError) as exc:
        raise ToolError("tail_lines must be an integer", "INVALID_ARGUMENT") from exc
    return max(1, min(value, MAX_LOG_LINES))


def _reason(result: dict[str, Any], fallback: str) -> str:
    detail = (result.get("stderr") or result.get("stdout") or "").strip()
    first = " ".join(detail.splitlines())[:300]
    return first or fallback


def _detect_source(service_name: str) -> str | None:
    """Pick a backend for source='auto', returning None when none is usable."""
    if os.name == "nt":
        probe = run_command(["sc", "query", service_name], timeout_sec=PROBE_TIMEOUT_SEC)
        return None if probe.get("missing") else "windows"

    systemd_probe = run_command(
        ["systemctl", "--user", "show", service_name, "--property=LoadState"],
        timeout_sec=PROBE_TIMEOUT_SEC,
    )
    systemd_usable = not systemd_probe.get("missing") and not systemd_probe.get(
        "timed_out"
    )
    if systemd_usable and systemd_probe.get("exit_code") == 0:
        output = str(systemd_probe.get("stdout") or "")
        if "LoadState=not-found" not in output:
            return "systemd"

    docker_probe = run_command(
        ["docker", "inspect", "--format", "{{.Name}}", service_name],
        timeout_sec=PROBE_TIMEOUT_SEC,
    )
    if (
        not docker_probe.get("missing")
        and not docker_probe.get("timed_out")
        and docker_probe.get("exit_code") == 0
    ):
        return "docker"

    if systemd_usable:
        return "systemd"
    if not docker_probe.get("missing") and not docker_probe.get("timed_out"):
        return "docker"
    return None


def _parse_systemd_properties(text: str) -> dict[str, str]:
    properties: dict[str, str] = {}
    for line in text.splitlines():
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key:
            properties[key] = value.strip().strip('"')
    return properties


def _parse_int(value: Any) -> int | None:
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _uptime_seconds(started_at: Any) -> int | None:
    if not isinstance(started_at, str) or not started_at.strip():
        return None
    text = started_at.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    seconds = int((datetime.now(UTC) - parsed.astimezone(UTC)).total_seconds())
    return max(0, seconds)


def _read_systemctl_logs(service_name: str, tail_lines: int) -> dict[str, Any]:
    logs_result = run_command(
        [
            "journalctl",
            "--user",
            "-u",
            service_name,
            "-n",
            str(tail_lines),
            "--no-pager",
            "-o",
            "short-iso",
        ],
        timeout_sec=PROBE_TIMEOUT_SEC,
    )
    if logs_result.get("missing") or logs_result.get("timed_out"):
        return {"logs": "", "truncated": False}
    if logs_result.get("exit_code") not in (0, None):
        return {"logs": "", "truncated": False}
    lines = str(logs_result.get("stdout") or "").splitlines()
    kept = lines[-tail_lines:]
    return {
        "logs": "\n".join(kept),
        "truncated": bool(logs_result.get("truncated")) or len(lines) > tail_lines,
    }


def _status_systemd(service_name: str, tail_lines: int) -> dict[str, Any]:
    result = run_command(
        [
            "systemctl",
            "--user",
            "show",
            service_name,
            "--property=LoadState,ActiveState,SubState,ExecMainStartTimestamp,MainPID,FragmentPath",
        ],
        timeout_sec=PROBE_TIMEOUT_SEC,
    )
    base: dict[str, Any] = {
        "available": False,
        "service": service_name,
        "source": "systemd",
        "found": False,
        "status": "unavailable",
        "state": None,
        "active": False,
        "pid": None,
        "started_at": None,
        "uptime_seconds": None,
        "logs": "",
        "observed_at": _observed_at(),
    }
    if result.get("missing"):
        base["reason"] = "systemctl not found"
        return base
    if result.get("timed_out"):
        base["reason"] = "systemctl timed out"
        return base
    base["available"] = True
    if result.get("exit_code") != 0:
        base["reason"] = _reason(result, f"systemctl exited {result.get('exit_code')}")
        return base

    props = _parse_systemd_properties(str(result.get("stdout") or ""))
    load_state = props.get("LoadState", "")
    found = bool(props) and load_state not in {"not-found", ""}
    base["found"] = found
    if not found:
        base["status"] = "not-found"
        base["reason"] = f"systemd user unit {service_name!r} was not found"
        return base

    active_state = props.get("ActiveState") or ""
    sub_state = props.get("SubState") or ""
    base.update(
        {
            "state": sub_state or active_state or None,
            "active_state": active_state or None,
            "sub_state": sub_state or None,
            "status": (
                f"{active_state} ({sub_state})" if active_state and sub_state else active_state
            ),
            "active": active_state == "active",
            "pid": _parse_int(props.get("MainPID")),
            "started_at": props.get("ExecMainStartTimestamp") or None,
            "unit_file": props.get("FragmentPath") or None,
        }
    )
    base["uptime_seconds"] = _uptime_seconds(base["started_at"])
    log_data = _read_systemctl_logs(service_name, tail_lines)
    base.update(log_data)
    return base


def _status_docker(service_name: str, tail_lines: int) -> dict[str, Any]:
    inspect = run_command(["docker", "inspect", service_name], timeout_sec=PROBE_TIMEOUT_SEC)
    base: dict[str, Any] = {
        "available": False,
        "service": service_name,
        "source": "docker",
        "found": False,
        "status": "unavailable",
        "state": None,
        "active": False,
        "pid": None,
        "started_at": None,
        "uptime_seconds": None,
        "logs": "",
        "observed_at": _observed_at(),
    }
    if inspect.get("missing"):
        base["reason"] = "docker not found"
        return base
    if inspect.get("timed_out"):
        base["reason"] = "docker inspect timed out"
        return base
    base["available"] = True
    if inspect.get("exit_code") != 0:
        base["status"] = "not-found"
        base["reason"] = _reason(
            inspect, f"docker inspect exited {inspect.get('exit_code')}"
        )
        return base
    try:
        payload = json.loads(str(inspect.get("stdout") or ""))
    except ValueError as exc:
        base["reason"] = f"docker inspect returned invalid JSON: {exc}"
        return base
    if not isinstance(payload, list) or not payload or not isinstance(payload[0], dict):
        base["status"] = "not-found"
        base["reason"] = f"docker container {service_name!r} was not found"
        return base

    entry = payload[0]
    state_data = entry.get("State") if isinstance(entry.get("State"), dict) else {}
    config = entry.get("Config") if isinstance(entry.get("Config"), dict) else {}
    status = str(state_data.get("Status") or "unknown")
    active = bool(state_data.get("Running")) or status == "running"
    started_at = state_data.get("StartedAt") or None
    base.update(
        {
            "found": True,
            "status": status,
            "state": status,
            "active": active,
            "pid": _parse_int(state_data.get("Pid")),
            "started_at": started_at,
            "uptime_seconds": _uptime_seconds(started_at),
            "container_name": str(entry.get("Name") or "").lstrip("/") or None,
            "image": config.get("Image"),
            "exit_code": state_data.get("ExitCode"),
        }
    )

    logs_result = run_command(
        ["docker", "logs", "--tail", str(tail_lines), service_name],
        timeout_sec=PROBE_TIMEOUT_SEC,
    )
    if logs_result.get("missing") or logs_result.get("timed_out"):
        return base
    if logs_result.get("exit_code") not in (0, None):
        return base
    stdout = str(logs_result.get("stdout") or "")
    stderr = str(logs_result.get("stderr") or "")
    combined = "\n".join(part for part in (stdout.rstrip("\n"), stderr.rstrip("\n")) if part)
    lines = combined.splitlines()
    kept = lines[-tail_lines:]
    base.update(
        {
            "logs": "\n".join(kept),
            "truncated": bool(logs_result.get("truncated")) or len(lines) > tail_lines,
        }
    )
    return base


def _status_windows(service_name: str, tail_lines: int) -> dict[str, Any]:
    result = run_command(["sc", "query", service_name], timeout_sec=PROBE_TIMEOUT_SEC)
    base: dict[str, Any] = {
        "available": False,
        "service": service_name,
        "source": "windows",
        "found": False,
        "status": "unavailable",
        "state": None,
        "active": False,
        "pid": None,
        "started_at": None,
        "uptime_seconds": None,
        "logs": "",
        "observed_at": _observed_at(),
    }
    if result.get("missing"):
        base["reason"] = "sc not found"
        return base
    if result.get("timed_out"):
        base["reason"] = "sc query timed out"
        return base
    base["available"] = True
    output = str(result.get("stdout") or "")
    if result.get("exit_code") != 0:
        base["status"] = "not-found"
        base["reason"] = _reason(result, f"sc query exited {result.get('exit_code')}")
        return base
    match = re.search(r"STATE\s*:\s*\d+\s+([A-Za-z_]+)", output)
    state = match.group(1).upper() if match else "UNKNOWN"
    base.update(
        {
            "found": True,
            "status": state,
            "state": state,
            "active": state == "RUNNING",
        }
    )
    if tail_lines > 0:
        base["logs"] = ""
    return base


@tool("read")
def service_status_and_logs(
    service_name: str,
    source: str = "auto",
    tail_lines: int = 100,
) -> dict[str, Any]:
    """Inspect a systemd, Windows or Docker service and return recent logs."""
    name = _validate_service_name(service_name)
    requested_source = _validate_source(source)
    tail = _validate_tail_lines(tail_lines)
    chosen = _detect_source(name) if requested_source == "auto" else requested_source

    if chosen is None:
        return ok(
            {
                "available": False,
                "service": name,
                "source": None,
                "found": False,
                "status": "unavailable",
                "state": None,
                "active": False,
                "pid": None,
                "started_at": None,
                "uptime_seconds": None,
                "logs": "",
                "reason": "no supported service backend found (systemctl, sc or docker)",
                "observed_at": _observed_at(),
            }
        )

    if chosen == "systemd":
        data = _status_systemd(name, tail)
    elif chosen == "docker":
        data = _status_docker(name, tail)
    else:
        data = _status_windows(name, tail)
    data["tail_lines"] = tail
    return ok(data, truncated=bool(data.get("truncated", False)))


def _service_allowlist() -> set[str]:
    allowed: set[str] = set()
    raw = os.environ.get("MCP_ALLOWED_SERVICES", "")
    for part in raw.split(","):
        name = part.strip()
        if name:
            allowed.add(name)

    config_path = resolve_workspace_path(CONFIG_FILE, must_exist=False, allow_root=False)
    if config_path.is_file():
        try:
            payload = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise ToolError(
                f"{CONFIG_FILE} is not valid JSON: {exc}", "CONFIG_INVALID"
            ) from exc
        entries: Any = []
        if isinstance(payload, list):
            entries = payload
        elif isinstance(payload, dict):
            entries = payload.get("allowed_services", [])
        if not isinstance(entries, list) or not all(
            isinstance(item, str) for item in entries
        ):
            raise ToolError(
                f"{CONFIG_FILE} must contain a list of service names",
                "CONFIG_INVALID",
            )
        for item in entries:
            name = item.strip()
            if name:
                allowed.add(name)
    return allowed


@tool("exec")
def service_restart_allowlisted(
    service_name: str,
    source: str = "auto",
    timeout_sec: int = 60,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Restart an explicitly allowlisted systemd, Windows or Docker service."""
    name = _validate_service_name(service_name)
    requested_source = _validate_source(source)
    timeout = clamp_timeout(timeout_sec, 60)
    allowlist = _service_allowlist()
    if name not in allowlist:
        raise ToolError(
            f"service {name!r} is not explicitly allowlisted in MCP_ALLOWED_SERVICES "
            f"or {CONFIG_FILE}",
            "SERVICE_NOT_ALLOWED",
        )

    chosen = _detect_source(name) if requested_source == "auto" else requested_source
    base: dict[str, Any] = {
        "available": False,
        "service": name,
        "source": chosen,
        "restarted": False,
        "command": None,
        "exit_code": None,
        "stdout": "",
        "stderr": "",
        "truncated": False,
        "timed_out": False,
        "observed_at": _observed_at(),
    }
    if chosen is None:
        base["reason"] = "no supported service backend found (systemctl, sc or docker)"
        return ok(base)

    if chosen == "systemd":
        command = ["systemctl", "--user", "restart", name]
        commands = [command]
    elif chosen == "docker":
        command = ["docker", "restart", name]
        commands = [command]
    else:
        commands = [["sc", "stop", name], ["sc", "start", name]]
        command = commands[0]

    results: list[dict[str, Any]] = []
    for argv in commands:
        result = run_command(argv, timeout_sec=timeout)
        results.append(result)
        if result.get("missing"):
            base["command"] = argv
            base["reason"] = f"{argv[0]} not found"
            return ok(base)
        if result.get("timed_out"):
            break
        if result.get("exit_code") != 0:
            break

    last = results[-1]
    stdout_parts = [str(item.get("stdout") or "") for item in results]
    stderr_parts = [str(item.get("stderr") or "") for item in results]
    exit_codes = [item.get("exit_code") for item in results]
    failed = any(
        code not in (0, None) or item.get("timed_out") for code, item in zip(exit_codes, results)
    )
    exit_code = next((code for code in exit_codes if code not in (0, None)), 0)
    base.update(
        {
            "available": True,
            "restarted": not failed,
            "command": command,
            "commands": commands,
            "exit_code": exit_code,
            "stdout": "\n".join(part for part in stdout_parts if part),
            "stderr": "\n".join(part for part in stderr_parts if part),
            "truncated": any(bool(item.get("truncated")) for item in results),
            "timed_out": any(bool(item.get("timed_out")) for item in results),
        }
    )
    if failed and not base["timed_out"]:
        base["reason"] = _reason(last, f"{command[0]} exited {last.get('exit_code')}")
    return ok(base, truncated=bool(base["truncated"]))


__all__ = [
    "service_restart_allowlisted",
    "service_status_and_logs",
]
