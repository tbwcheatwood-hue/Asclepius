"""Cross-node Tailscale/LAN health probing and artifact sync tools.

Both tools strictly limit targets to loopback, RFC1918 private ranges and
Tailscale CGNAT addresses. Subprocesses use ``shell=False`` with bounded
timeouts and capped output.
"""

from __future__ import annotations

import json
import re
import shutil
import urllib.request
from typing import Any

from ._common import (
    MAX_OUTPUT_CHARS,
    ToolError,
    clamp_timeout,
    ok,
    open_url_no_redirect,
    relative_to_workspace,
    require_write_scope,
    resolve_workspace_path,
    run_command,
    tool,
    truncate_output,
    validate_mesh_host,
    workspace_root,
)

MAX_HTTP_BYTES = 65_536
_REMOTE_PATH_META_RE = re.compile(r"[\s\x00-\x1f\x7f;&|`$<>(){}\[\]*?~\\'\"!]")


def _validate_port(port: Any) -> int:
    if isinstance(port, bool):
        raise ToolError("health_port must be an integer between 1 and 65535", "INVALID_PORT")
    if isinstance(port, int):
        value = port
    elif isinstance(port, str) and port.strip().isdigit():
        value = int(port.strip())
    else:
        raise ToolError("health_port must be an integer between 1 and 65535", "INVALID_PORT")
    if not 1 <= value <= 65535:
        raise ToolError("health_port must be between 1 and 65535", "INVALID_PORT")
    return value


def _format_host_for_url(host: str) -> str:
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def _fetch_json(url: str, timeout_sec: float) -> tuple[dict[str, Any] | None, str | None, bool]:
    """GET a JSON object from ``url`` with a bounded read; never raises."""
    try:
        request = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": "tim-mcp-bridge"},
            method="GET",
        )
        with open_url_no_redirect(request, timeout_sec) as response:
            raw = response.read(MAX_HTTP_BYTES + 1)
        truncated = len(raw) > MAX_HTTP_BYTES
        if truncated:
            raw = raw[:MAX_HTTP_BYTES]
        parsed = json.loads(raw.decode("utf-8", "replace"))
        if not isinstance(parsed, dict):
            return None, "endpoint returned non-object JSON", truncated
        return parsed, None, truncated
    except Exception as exc:  # noqa: BLE001 - reported as unreachable, not hidden
        return None, f"{exc.__class__.__name__}: {exc}"[:300], False


def _extract_payload_fields(payload: dict[str, Any]) -> tuple[Any, Any, Any]:
    load = payload.get("load")
    if load is None:
        load = payload.get("loadavg", payload.get("load_average", payload.get("loads")))
    disk = payload.get("disk")
    if disk is None:
        disk = payload.get("disks", payload.get("disk_usage", payload.get("storage")))
    gpu = payload.get("gpu")
    if gpu is None:
        gpu = payload.get("gpus", payload.get("gpu_stats"))
    system = payload.get("system")
    if isinstance(system, dict):
        load = load if load is not None else system.get("load")
        disk = disk if disk is not None else system.get("disk")
        gpu = gpu if gpu is not None else system.get("gpu")
    return load, disk, gpu


def _bounded_payload(payload: dict[str, Any]) -> tuple[Any, bool]:
    try:
        text = json.dumps(payload, sort_keys=True, default=str)
    except (TypeError, ValueError):
        text = str(payload)
    if len(text) <= MAX_OUTPUT_CHARS:
        return payload, False
    return text[:MAX_OUTPUT_CHARS], True


def _parse_load(uptime_text: str) -> Any:
    match = re.search(r"load averages?:\s*([0-9.,\s]+)", uptime_text)
    if match:
        values: list[float] = []
        for part in match.group(1).replace(",", " ").split():
            try:
                values.append(float(part))
            except ValueError:
                continue
        if values:
            return {"load_average": values, "raw": uptime_text.strip()[:300]}
    cleaned = uptime_text.strip()
    return cleaned[:300] if cleaned else None


def _parse_disk(df_text: str) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    for line in df_text.splitlines():
        parts = line.split()
        if len(parts) < 6 or parts[0] == "Filesystem":
            continue
        entries.append(
            {
                "filesystem": parts[0],
                "size": parts[1],
                "used": parts[2],
                "available": parts[3],
                "use_percent": parts[4],
                "mount": parts[5],
            }
        )
    return entries


def _parse_gpus(gpu_text: str) -> list[dict[str, Any]]:
    fields = ("name", "utilization_gpu", "memory_used", "memory_total", "temperature_c")
    gpus: list[dict[str, Any]] = []
    for line in gpu_text.splitlines():
        text = line.strip()
        if not text:
            continue
        cells = [cell.strip() for cell in text.split(",")]
        if len(cells) == 1:
            gpus.append({"name": cells[0]})
            continue
        entry: dict[str, Any] = {}
        for index, key in enumerate(fields):
            entry[key] = cells[index] if index < len(cells) else None
        gpus.append(entry)
    return gpus


@tool("read")
def remote_peer_probe(
    peer_host: str,
    health_port: int = 8765,
    timeout_sec: int = 10,
) -> dict[str, Any]:
    """Probe a loopback, LAN or Tailscale peer for health, load, disk and GPU stats."""
    host, addresses = validate_mesh_host(peer_host)
    port = _validate_port(health_port)
    timeout = clamp_timeout(timeout_sec, 10, 120)
    # Pin the validated address so DNS cannot change between check and request.
    url_host = _format_host_for_url(addresses[0])
    errors: list[str] = []
    any_truncated = False

    for endpoint in ("/health", "/telemetry"):
        url = f"http://{url_host}:{port}{endpoint}"
        payload, error, truncated = _fetch_json(url, timeout)
        if payload is None:
            if error:
                errors.append(f"http {endpoint}: {error}")
            continue
        any_truncated = any_truncated or truncated
        load, disk, gpu = _extract_payload_fields(payload)
        bounded, payload_truncated = _bounded_payload(payload)
        any_truncated = any_truncated or payload_truncated
        return ok(
            {
                "peer_host": host,
                "addresses": addresses,
                "port": port,
                "reachable": True,
                "source": "http",
                "endpoint": endpoint,
                "url": url,
                "load": load,
                "disk": disk,
                "gpu": gpu,
                "payload": bounded,
            },
            truncated=any_truncated,
        )

    ssh = shutil.which("ssh")
    ssh_results: list[dict[str, Any]] = []
    if ssh:
        connect_timeout = max(1, min(int(timeout), 10))
        ssh_base = [
            ssh,
            "-o",
            "BatchMode=yes",
            "-o",
            f"ConnectTimeout={connect_timeout}",
            host,
        ]
        commands = (
            ("uptime", ssh_base + ["uptime"]),
            ("disk", ssh_base + ["df", "-h", "-P"]),
            (
                "gpu",
                ssh_base
                + [
                    "nvidia-smi",
                    "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                    "--format=csv,noheader,nounits",
                ],
            ),
        )
        load: Any = None
        disk: Any = None
        gpu: Any = None
        for name, argv in commands:
            result = run_command(argv, timeout_sec=timeout)
            missing = bool(result.get("missing"))
            exit_code = result.get("exit_code")
            succeeded = not missing and not result.get("timed_out") and exit_code == 0
            any_truncated = any_truncated or bool(result.get("truncated"))
            stdout = str(result.get("stdout") or "")
            ssh_results.append(
                {
                    "command": name,
                    "exit_code": exit_code,
                    "timed_out": bool(result.get("timed_out")),
                    "missing": missing,
                    "succeeded": succeeded,
                    "stderr": str(result.get("stderr") or "")[:300],
                }
            )
            if missing:
                errors.append(f"ssh {name}: executable not found")
                continue
            if result.get("timed_out"):
                errors.append(f"ssh {name}: timed out")
                continue
            if not succeeded:
                errors.append(
                    f"ssh {name}: exit {exit_code}: "
                    + str(result.get("stderr") or "").strip().replace("\n", " ")[:200]
                )
                continue
            if name == "uptime":
                load = _parse_load(stdout)
            elif name == "disk":
                disk = _parse_disk(stdout)
            else:
                gpu = _parse_gpus(stdout)
        if any(item["succeeded"] for item in ssh_results):
            return ok(
                {
                    "peer_host": host,
                    "addresses": addresses,
                    "port": port,
                    "reachable": True,
                    "source": "ssh",
                    "load": load,
                    "disk": disk,
                    "gpu": gpu,
                    "commands": ssh_results,
                    "errors": errors,
                },
                truncated=any_truncated,
            )
    else:
        errors.append("ssh is not available")

    return ok(
        {
            "peer_host": host,
            "addresses": addresses,
            "port": port,
            "reachable": False,
            "source": "none",
            "load": None,
            "disk": None,
            "gpu": None,
            "commands": ssh_results,
            "reason": "peer did not answer HTTP health checks or SSH probes",
            "errors": errors,
        },
        truncated=any_truncated,
    )


def _validate_direction(direction: Any) -> str:
    kind = str(direction or "").strip().lower()
    if kind not in {"push", "pull"}:
        raise ToolError("direction must be push or pull", "INVALID_DIRECTION")
    return kind


def _validate_remote_path(remote_path: Any) -> str:
    if not isinstance(remote_path, str) or not remote_path.strip():
        raise ToolError("remote_path must be a non-empty string", "INVALID_REMOTE_PATH")
    text = remote_path.strip()
    if "\x00" in text or _REMOTE_PATH_META_RE.search(text):
        raise ToolError(
            "remote_path must not contain shell metacharacters or whitespace",
            "INVALID_REMOTE_PATH",
        )
    if not text.startswith("/"):
        raise ToolError("remote_path must be an absolute path", "INVALID_REMOTE_PATH")
    if text == "/":
        raise ToolError("remote_path must not be the remote root", "INVALID_REMOTE_PATH")
    segments = [part for part in text.split("/") if part]
    if not segments:
        raise ToolError("remote_path must not be the remote root", "INVALID_REMOTE_PATH")
    for part in segments:
        if part == "..":
            raise ToolError("remote_path must not contain '..'", "INVALID_REMOTE_PATH")
        if part.startswith("-"):
            raise ToolError("remote_path segments must not start with '-'", "INVALID_REMOTE_PATH")
    return text


@tool("write")
def remote_workspace_sync(
    local_path: str,
    peer_host: str,
    remote_path: str,
    direction: str = "push",
    dry_run: bool = False,
    timeout_sec: int = 120,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Synchronize a workspace path with a private/Tailscale peer using rsync or scp."""
    if not isinstance(dry_run, bool):
        raise ToolError("dry_run must be a boolean", "INVALID_ARGUMENT")
    kind = _validate_direction(direction)
    local = resolve_workspace_path(
        local_path, must_exist=(kind == "push"), allow_root=False
    )
    require_write_scope(local)
    host, addresses = validate_mesh_host(peer_host)
    clean_remote = _validate_remote_path(remote_path)
    timeout = clamp_timeout(timeout_sec, 120, 600)
    remote_spec = f"{host}:{clean_remote}"
    local_text = str(local)
    if kind == "push":
        source, destination = local_text, remote_spec
    else:
        source, destination = remote_spec, local_text

    rsync = shutil.which("rsync")
    scp = shutil.which("scp")
    if not rsync and not scp:
        return ok(
            {
                "available": False,
                "executed": False,
                "direction": kind,
                "dry_run": dry_run,
                "peer_host": host,
                "addresses": addresses,
                "remote_path": clean_remote,
                "local_path": relative_to_workspace(local),
                "reason": "rsync and scp are not available",
            }
        )

    if rsync:
        copy_tool = "rsync"
        argv = [rsync, "-az"]
        if dry_run:
            argv.append("--dry-run")
        argv.extend(
            [
                "-e",
                "ssh -o BatchMode=yes -o ConnectTimeout=10",
                source,
                destination,
            ]
        )
    else:
        copy_tool = "scp"
        assert scp is not None
        argv = [
            scp,
            "-r",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=10",
            source,
            destination,
        ]

    if dry_run and copy_tool == "scp":
        return ok(
            {
                "available": True,
                "executed": False,
                "direction": kind,
                "dry_run": True,
                "copy_tool": "scp",
                "peer_host": host,
                "addresses": addresses,
                "remote_path": clean_remote,
                "local_path": relative_to_workspace(local),
                "command": argv,
                "reason": "dry-run: scp has no dry-run mode; nothing was copied",
            }
        )

    result = run_command(argv, cwd=workspace_root(), timeout_sec=timeout)
    if result.get("missing"):
        return ok(
            {
                "available": False,
                "executed": False,
                "direction": kind,
                "dry_run": dry_run,
                "copy_tool": copy_tool,
                "peer_host": host,
                "addresses": addresses,
                "remote_path": clean_remote,
                "local_path": relative_to_workspace(local),
                "command": argv,
                "reason": f"{copy_tool} executable is not available",
            }
        )
    stdout, cut_out = truncate_output(str(result.get("stdout") or ""), MAX_OUTPUT_CHARS)
    stderr, cut_err = truncate_output(str(result.get("stderr") or ""), MAX_OUTPUT_CHARS)
    truncated = bool(result.get("truncated") or cut_out or cut_err)
    return ok(
        {
            "available": True,
            "executed": True,
            "direction": kind,
            "dry_run": dry_run,
            "copy_tool": copy_tool,
            "peer_host": host,
            "addresses": addresses,
            "remote_path": clean_remote,
            "local_path": relative_to_workspace(local),
            "command": argv,
            "exit_code": result.get("exit_code"),
            "stdout": stdout,
            "stderr": stderr,
            "timed_out": bool(result.get("timed_out")),
            "truncated": truncated,
        },
        truncated=truncated,
    )


__all__ = ["remote_peer_probe", "remote_workspace_sync"]
