"""System telemetry tools: GPU, Tailscale and local TCP port inspection.

All three tools are read-only. External binaries are optional: when a binary is
missing, exits non-zero or times out, the tool returns a structured result with
``available = False`` and a reason instead of raising.
"""

from __future__ import annotations

import json
import os
import re
import socket
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ._common import ToolError, ok, run_command, tool


def _observed_at() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _opt_int(value: str | None) -> int | None:
    if value is None:
        return None
    text = value.strip()
    if not text or text.upper() in {"N/A", "[N/A]", "NA"}:
        return None
    try:
        return int(round(float(text)))
    except ValueError:
        return None


def _opt_float(value: str | None) -> float | None:
    if value is None:
        return None
    text = value.strip()
    if not text or text.upper() in {"N/A", "[N/A]", "NA"}:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    return round(number, 1)


@tool("read")
def gpu_telemetry() -> dict[str, Any]:
    """Read GPU name, VRAM use, utilization, temperature and compute PIDs via nvidia-smi."""
    base: dict[str, Any] = {
        "available": False,
        "gpus": [],
        "count": 0,
        "observed_at": _observed_at(),
    }
    query = [
        "nvidia-smi",
        "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu",
        "--format=csv,noheader,nounits",
    ]
    result = run_command(query, timeout_sec=8)
    if result.get("missing"):
        base["reason"] = "nvidia-smi not found"
        return ok(base)
    if result.get("timed_out"):
        base["reason"] = "nvidia-smi timed out"
        return ok(base)
    if result.get("exit_code") != 0:
        reason = (result.get("stderr") or result.get("stdout") or "").strip()[:300]
        base["reason"] = reason or f"nvidia-smi exited {result.get('exit_code')}"
        return ok(base)

    gpus: list[dict[str, Any]] = []
    for line in (result.get("stdout") or "").splitlines():
        if not line.strip():
            continue
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 5:
            continue
        used = _opt_int(parts[1])
        total = _opt_int(parts[2])
        gpus.append(
            {
                "index": len(gpus),
                "name": parts[0],
                "gpu_name": parts[0],
                "vram_used_mb": used,
                "memory_used_mb": used,
                "vram_total_mb": total,
                "memory_total_mb": total,
                "utilization_percent": _opt_float(parts[3]),
                "utilization": _opt_float(parts[3]),
                "temperature_c": _opt_float(parts[4]),
                "temperature": _opt_float(parts[4]),
                "compute_processes": [],
                "pids": [],
            }
        )
    if not gpus:
        base["reason"] = "nvidia-smi returned no GPUs"
        return ok(base)

    apps_query = [
        "nvidia-smi",
        "--query-compute-apps=pid,process_name,used_memory",
        "--format=csv,noheader,nounits",
    ]
    apps = run_command(apps_query, timeout_sec=8)
    processes: list[dict[str, Any]] = []
    if apps.get("exit_code") == 0 and not apps.get("timed_out") and not apps.get("missing"):
        for line in (apps.get("stdout") or "").splitlines():
            if not line.strip():
                continue
            parts = [part.strip() for part in line.split(",", 2)]
            if len(parts) < 3:
                continue
            pid = _opt_int(parts[0])
            if pid is None:
                continue
            processes.append(
                {
                    "pid": pid,
                    "process_name": parts[1],
                    "used_memory_mb": _opt_int(parts[2]),
                }
            )
    # The compute-apps query is not tied to GPU index on older drivers; attach
    # all reported processes to the first GPU so callers see active workers.
    gpus[0]["compute_processes"] = processes
    gpus[0]["processes"] = processes
    gpus[0]["pids"] = [item["pid"] for item in processes]
    base.update(
        {
            "available": True,
            "gpus": gpus,
            "count": len(gpus),
            "compute_pids": processes,
            "processes": processes,
            "pids": [item["pid"] for item in processes],
        }
    )
    base.pop("reason", None)
    return ok(base, truncated=bool(result.get("truncated") or apps.get("truncated")))


@tool("read")
def tailscale_status() -> dict[str, Any]:
    """Read the local Tailscale node and peer list from `tailscale status --json`."""
    base: dict[str, Any] = {
        "available": False,
        "self": None,
        "peers": [],
        "peer_count": 0,
        "observed_at": _observed_at(),
    }
    result = run_command(["tailscale", "status", "--json"], timeout_sec=5)
    if result.get("missing"):
        base["reason"] = "tailscale not found"
        return ok(base)
    if result.get("timed_out"):
        base["reason"] = "tailscale status timed out"
        return ok(base)
    if result.get("exit_code") != 0:
        reason = (result.get("stderr") or result.get("stdout") or "").strip()[:300]
        base["reason"] = reason or f"tailscale exited {result.get('exit_code')}"
        return ok(base)
    try:
        payload = json.loads(result.get("stdout") or "{}")
    except ValueError as exc:
        base["reason"] = f"tailscale returned invalid JSON: {exc}"
        return ok(base)
    if not isinstance(payload, dict):
        base["reason"] = "tailscale returned a non-object JSON document"
        return ok(base)

    def node(raw: Any) -> dict[str, Any] | None:
        if not isinstance(raw, dict):
            return None
        ips = [str(ip) for ip in (raw.get("TailscaleIPs") or []) if ip]
        hostname = raw.get("HostName") or raw.get("DNSName") or raw.get("Hostname")
        return {
            "hostname": str(hostname).rstrip(".") if hostname else None,
            "tailscale_ip": ips[0] if ips else None,
            "ip": ips[0] if ips else None,
            "tailscale_ips": ips,
            "os": raw.get("OS"),
            "online": bool(raw.get("Online")),
            "dns_name": raw.get("DNSName"),
            "active": bool(raw.get("Active", raw.get("Online", False))),
        }

    me = node(payload.get("Self"))
    peers: list[dict[str, Any]] = []
    raw_peers = payload.get("Peer")
    if isinstance(raw_peers, dict):
        for peer in raw_peers.values():
            parsed = node(peer)
            if parsed is not None:
                peers.append(parsed)
    peers.sort(key=lambda item: (item.get("hostname") or "").lower())
    base.update(
        {
            "available": True,
            "self": me,
            "peers": peers,
            "peer_count": len(peers),
            "backend_state": payload.get("BackendState"),
        }
    )
    base.pop("reason", None)
    return ok(base, truncated=bool(result.get("truncated")))


def _validate_port(port: Any) -> int:
    if isinstance(port, bool):
        raise ToolError("port must be an integer between 1 and 65535", "INVALID_PORT")
    if isinstance(port, str):
        text = port.strip()
        if not text.isdigit():
            raise ToolError("port must be an integer between 1 and 65535", "INVALID_PORT")
        value = int(text)
    elif isinstance(port, int):
        value = port
    else:
        raise ToolError("port must be an integer between 1 and 65535", "INVALID_PORT")
    if not 1 <= value <= 65535:
        raise ToolError("port must be an integer between 1 and 65535", "INVALID_PORT")
    return value


def _port_is_bound(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def _proc_name(pid: int) -> str | None:
    try:
        comm = Path(f"/proc/{pid}/comm").read_text(encoding="utf-8", errors="replace").strip()
        if comm:
            return comm
    except OSError:
        pass
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        args = [part.decode("utf-8", "replace") for part in raw.split(b"\x00") if part]
        if args:
            return os.path.basename(args[0])[:120]
    except OSError:
        pass
    return None


def _linux_listening_inodes(port: int) -> set[str]:
    inodes: set[str] = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            lines = Path(table).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines[1:]:
            fields = line.split()
            if len(fields) < 10:
                continue
            local, state, inode = fields[1], fields[3], fields[9]
            if state.upper() != "0A":
                continue
            _, _, hex_port = local.rpartition(":")
            try:
                if int(hex_port, 16) == port:
                    inodes.add(inode)
            except ValueError:
                continue
    return inodes


def _linux_port_owner(port: int) -> tuple[int | None, str | None, str]:
    inodes = _linux_listening_inodes(port)
    if inodes:
        targets = {f"socket:[{inode}]" for inode in inodes}
        proc = Path("/proc")
        try:
            entries = list(proc.iterdir())
        except OSError:
            entries = []
        for entry in entries:
            if not entry.name.isdigit():
                continue
            fd_dir = entry / "fd"
            try:
                fds = list(fd_dir.iterdir())
            except OSError:
                continue
            for fd in fds:
                try:
                    if os.readlink(fd) in targets:
                        pid = int(entry.name)
                        return pid, _proc_name(pid), "procfs"
                except OSError:
                    continue

    ss = run_command(["ss", "-ltnp"], timeout_sec=3)
    if ss.get("exit_code") == 0:
        for line in (ss.get("stdout") or "").splitlines():
            if not re.search(rf":{port}\s", line):
                continue
            match = re.search(r'users:\(\("([^"]+)",pid=(\d+)', line)
            if match:
                return int(match.group(2)), match.group(1), "ss"
    return None, None, "procfs" if inodes else "socket"


def _windows_port_owner(port: int) -> tuple[int | None, str | None, str]:
    netstat = run_command(["netstat", "-ano", "-p", "TCP"], timeout_sec=5)
    if netstat.get("exit_code") != 0:
        return None, None, "netstat"
    pid: int | None = None
    for line in (netstat.get("stdout") or "").splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        local = parts[1]
        state = parts[3].upper()
        if state != "LISTENING" or not local.endswith(f":{port}"):
            continue
        try:
            pid = int(parts[4])
            break
        except ValueError:
            continue
    if pid is None:
        return None, None, "netstat"
    task = run_command(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], timeout_sec=5)
    process: str | None = None
    if task.get("exit_code") == 0:
        first = (task.get("stdout") or "").strip().splitlines()
        if first:
            cells = [cell.strip().strip('"') for cell in first[0].split(",")]
            if cells and cells[0]:
                process = cells[0]
    return pid, process, "netstat"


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


__all__ = ["gpu_telemetry", "port_and_process_check", "tailscale_status"]
