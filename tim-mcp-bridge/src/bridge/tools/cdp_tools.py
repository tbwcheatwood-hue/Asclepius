"""Chrome DevTools Protocol (CDP) profiling and inspection tools.

Connections are restricted to loopback, RFC1918 private ranges and Tailscale
CGNAT endpoints. Target discovery refuses HTTP redirects, and the WebSocket
transport uses a small standard-library RFC 6455 client with bounded frames and
strict timeouts so no extra dependency is required.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import ssl
import struct
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ._common import (
    ToolError,
    clamp_timeout,
    ok,
    open_url_no_redirect,
    relative_to_workspace,
    require_write_scope,
    resolve_workspace_path,
    tool,
    truncate_output,
    validate_mesh_host,
    validate_mesh_url,
)

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_MAX_DISCOVERY_BYTES = 1_000_000
_MAX_WS_PAYLOAD = 8 * 1024 * 1024
_MAX_TRACE_EVENTS = 200_000
_MAX_SELECTOR_CHARS = 500

_STYLE_PROPERTIES = frozenset(
    {
        "display",
        "position",
        "top",
        "right",
        "bottom",
        "left",
        "width",
        "height",
        "min-width",
        "min-height",
        "max-width",
        "max-height",
        "margin",
        "margin-top",
        "margin-right",
        "margin-bottom",
        "margin-left",
        "padding",
        "padding-top",
        "padding-right",
        "padding-bottom",
        "padding-left",
        "border",
        "border-width",
        "border-style",
        "border-color",
        "box-sizing",
        "overflow",
        "overflow-x",
        "overflow-y",
        "color",
        "background-color",
        "font-family",
        "font-size",
        "font-weight",
        "line-height",
        "text-align",
        "z-index",
        "opacity",
        "visibility",
        "transform",
        "flex-direction",
        "justify-content",
        "align-items",
        "gap",
        "grid-template-columns",
        "grid-template-rows",
    }
)


def _validate_endpoint(endpoint: Any) -> str:
    if not isinstance(endpoint, str) or not endpoint.strip():
        raise ToolError("endpoint must be a non-empty http(s) URL", "INVALID_URL")
    clean = validate_mesh_url(endpoint.strip())
    return clean.rstrip("/")


def _validate_target_filter(target_url_substr: Any) -> str | None:
    if target_url_substr is None:
        return None
    if not isinstance(target_url_substr, str) or "\x00" in target_url_substr:
        raise ToolError("target_url_substr must be a string", "INVALID_ARGUMENT")
    text = target_url_substr.strip()
    if len(text) > 500:
        raise ToolError("target_url_substr is too long", "INVALID_ARGUMENT")
    return text or None


def _validate_selector(selector: Any) -> str:
    if not isinstance(selector, str) or not selector.strip():
        raise ToolError("selector must be a non-empty string", "INVALID_SELECTOR")
    text = selector.strip()
    if "\x00" in text or len(text) > _MAX_SELECTOR_CHARS:
        raise ToolError("selector is invalid or too long", "INVALID_SELECTOR")
    return text


def _validate_ws_url(ws_url: Any) -> tuple[str, str, int, str]:
    """Validate a ws(s) URL and return (url, host, port, pinned_ip)."""
    if not isinstance(ws_url, str) or not ws_url.strip() or "\x00" in ws_url:
        raise ToolError("invalid CDP WebSocket URL", "SSRF_REFUSED")
    candidate = ws_url.strip()
    parsed = urlparse(candidate)
    if parsed.scheme not in {"ws", "wss"}:
        raise ToolError("CDP WebSocket URL must use ws or wss", "SSRF_REFUSED")
    if parsed.username is not None or parsed.password is not None:
        raise ToolError("CDP WebSocket URL credentials are not allowed", "SSRF_REFUSED")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ToolError("CDP WebSocket URL has no host", "SSRF_REFUSED")
    port = parsed.port or (443 if parsed.scheme == "wss" else 80)
    _, addresses = validate_mesh_host(host)
    return candidate, host, int(port), addresses[0]


class _StdlibWebSocket:
    """Minimal synchronous RFC 6455 client over a validated, pinned socket."""

    def __init__(self, ws_url: str, timeout: float) -> None:
        self.ws_url, self.host, self.port, self.ip = _validate_ws_url(ws_url)
        parsed = urlparse(self.ws_url)
        self.secure = parsed.scheme == "wss"
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        self._path = path
        self._sock: socket.socket | None = None
        deadline = time.monotonic() + max(1.0, float(timeout))
        try:
            raw = socket.create_connection((self.ip, self.port), timeout=max(0.1, deadline - time.monotonic()))
        except OSError as exc:
            raise ToolError(f"CDP connection failed: {exc}", "CDP_UNAVAILABLE") from exc
        if self.secure:
            try:
                context = ssl.create_default_context()
                raw = context.wrap_socket(raw, server_hostname=self.host)
            except (OSError, ssl.SSLError) as exc:
                raw.close()
                raise ToolError(f"CDP TLS connection failed: {exc}", "CDP_UNAVAILABLE") from exc
        self._sock = raw
        try:
            self._handshake(deadline)
        except Exception:
            self.close()
            raise

    def _handshake(self, deadline: float) -> None:
        assert self._sock is not None
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_header = f"[{self.host}]" if ":" in self.host else self.host
        default_port = 443 if self.secure else 80
        if self.port != default_port:
            host_header = f"{host_header}:{self.port}"
        request = (
            f"GET {self._path} HTTP/1.1\r\n"
            f"Host: {host_header}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        ).encode("ascii")
        self._sock.settimeout(max(0.1, deadline - time.monotonic()))
        self._sock.sendall(request)
        buffer = bytearray()
        while b"\r\n\r\n" not in buffer:
            if len(buffer) > 64 * 1024:
                raise ToolError("CDP WebSocket handshake header too large", "CDP_UNAVAILABLE")
            if time.monotonic() >= deadline:
                raise TimeoutError("CDP WebSocket handshake timed out")
            chunk = self._sock.recv(4096)
            if not chunk:
                raise ToolError("CDP WebSocket closed during handshake", "CDP_UNAVAILABLE")
            buffer.extend(chunk)
        header_bytes = bytes(buffer).split(b"\r\n\r\n", 1)[0]
        self._extra = bytes(buffer)[len(header_bytes) + 4 :]
        lines = header_bytes.decode("iso-8859-1", "replace").split("\r\n")
        if len(lines) < 1 or " 101 " not in f" {lines[0]} ":
            raise ToolError(
                f"CDP WebSocket handshake failed: {lines[0] if lines else 'no response'}",
                "CDP_UNAVAILABLE",
            )
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                name, value = line.split(":", 1)
                headers[name.strip().lower()] = value.strip()
        expected = base64.b64encode(
            hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        if headers.get("sec-websocket-accept", "") != expected:
            raise ToolError("CDP WebSocket handshake accept mismatch", "CDP_UNAVAILABLE")

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        if self._sock is None:
            raise ToolError("CDP WebSocket is closed", "CDP_UNAVAILABLE")
        length = len(payload)
        header = bytearray([0x80 | (opcode & 0x0F)])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def send_json(self, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        if len(data) > _MAX_WS_PAYLOAD:
            raise ToolError("CDP request is too large", "CDP_FAILURE")
        self._send_frame(0x1, data)

    def _recv_exact(self, count: int, deadline: float) -> bytes:
        assert self._sock is not None
        out = bytearray()
        if self._extra:
            take = min(count, len(self._extra))
            out.extend(self._extra[:take])
            self._extra = self._extra[take:]
        while len(out) < count:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("CDP WebSocket read timed out")
            self._sock.settimeout(remaining)
            chunk = self._sock.recv(count - len(out))
            if not chunk:
                raise ToolError("CDP WebSocket closed", "CDP_UNAVAILABLE")
            out.extend(chunk)
        return bytes(out)

    def _recv_message(self, deadline: float) -> str:
        fragments: list[bytes] = []
        total = 0
        while True:
            first, second = self._recv_exact(2, deadline)
            fin = bool(first & 0x80)
            opcode = first & 0x0F
            masked = bool(second & 0x80)
            length = second & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2, deadline))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8, deadline))[0]
            if length > _MAX_WS_PAYLOAD:
                raise ToolError("CDP WebSocket frame is too large", "CDP_FAILURE")
            mask = self._recv_exact(4, deadline) if masked else b""
            payload = self._recv_exact(length, deadline) if length else b""
            if masked:
                payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
            if opcode == 0x9:  # ping
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:  # pong
                continue
            if opcode == 0x8:  # close
                self.close()
                raise ToolError("CDP WebSocket closed by peer", "CDP_UNAVAILABLE")
            if opcode in {0x1, 0x2}:
                fragments = [payload]
                total = len(payload)
            elif opcode == 0x0:
                fragments.append(payload)
                total += len(payload)
            else:
                continue
            if total > _MAX_WS_PAYLOAD:
                raise ToolError("CDP WebSocket message is too large", "CDP_FAILURE")
            if fin:
                return b"".join(fragments).decode("utf-8", "replace")

    def recv_json(self, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + max(0.05, float(timeout))
        text = self._recv_message(deadline)
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            raise ToolError("CDP returned invalid JSON", "CDP_FAILURE") from exc
        if not isinstance(parsed, dict):
            raise ToolError("CDP returned an unexpected message", "CDP_FAILURE")
        return parsed

    def close(self) -> None:
        sock = self._sock
        if sock is None:
            return
        try:
            sock.settimeout(0.5)
            self._send_frame(0x8, b"")
        except Exception:  # noqa: BLE001 - best effort close
            pass
        finally:
            self._sock = None
            try:
                sock.close()
            except OSError:
                pass


class _CDPClient:
    """Small CDP JSON-RPC client with event buffering."""

    def __init__(self, ws_url: str, timeout: float = 5.0) -> None:
        self.ws = _StdlibWebSocket(ws_url, timeout)
        self._next_id = 0
        self.events: list[dict[str, Any]] = []

    def close(self) -> None:
        self.ws.close()

    def __enter__(self) -> "_CDPClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def send_request(self, method: str, params: dict[str, Any] | None = None) -> int:
        self._next_id += 1
        request_id = self._next_id
        payload: dict[str, Any] = {"id": request_id, "method": method}
        if params:
            payload["params"] = params
        self.ws.send_json(payload)
        return request_id

    def recv_message(self, timeout: float) -> dict[str, Any]:
        message = self.ws.recv_json(timeout)
        if "method" in message and "id" not in message:
            self.events.append(message)
        return message

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        budget = max(0.1, float(timeout))
        deadline = time.monotonic() + budget
        request_id = self.send_request(method, params)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ToolError(f"CDP request timed out: {method}", "CDP_TIMEOUT")
            try:
                message = self.recv_message(remaining)
            except (TimeoutError, socket.timeout) as exc:
                raise ToolError(f"CDP request timed out: {method}", "CDP_TIMEOUT") from exc
            if message.get("id") == request_id:
                if "error" in message:
                    error = message.get("error") or {}
                    raise ToolError(
                        f"CDP error for {method}: {error.get('message', error)}",
                        "CDP_FAILURE",
                    )
                result = message.get("result")
                return result if isinstance(result, dict) else {}

    def drain_until(self, deadline: float, *, stop_method: str | None = None) -> bool:
        """Read events until deadline; return True when ``stop_method`` arrives."""
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            try:
                message = self.recv_message(remaining)
            except (TimeoutError, socket.timeout):
                return False
            if stop_method and message.get("method") == stop_method:
                return True


def _read_limited(response: Any, limit: int) -> bytes:
    data = response.read(limit + 1)
    if len(data) > limit:
        raise ToolError("CDP target discovery response is too large", "CDP_FAILURE")
    return data


def _discover_target(
    endpoint: str, target_url_substr: str | None, *, timeout: float = 5.0
) -> dict[str, Any]:
    clean_endpoint = _validate_endpoint(endpoint)
    request = urllib.request.Request(
        f"{clean_endpoint}/json/list",
        headers={"Accept": "application/json"},
        method="GET",
    )
    try:
        with open_url_no_redirect(request, timeout=max(1.0, timeout)) as response:
            raw = _read_limited(response, _MAX_DISCOVERY_BYTES)
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001 - report connection failures cleanly
        raise ToolError(f"CDP target discovery failed: {exc}", "CDP_UNAVAILABLE") from exc
    try:
        targets = json.loads(raw.decode("utf-8", "replace"))
    except ValueError as exc:
        raise ToolError("CDP target discovery returned invalid JSON", "CDP_FAILURE") from exc
    if not isinstance(targets, list):
        raise ToolError("CDP target discovery returned an unexpected payload", "CDP_FAILURE")
    candidates: list[dict[str, Any]] = []
    for item in targets:
        if not isinstance(item, dict):
            continue
        if item.get("type") != "page":
            continue
        ws_url = str(item.get("webSocketDebuggerUrl") or "")
        url = str(item.get("url") or "")
        if not ws_url:
            continue
        if target_url_substr and target_url_substr not in url:
            continue
        _validate_ws_url(ws_url)
        candidates.append(item)
    if not candidates:
        raise ToolError(
            "no matching CDP page target was found"
            + (f" for {target_url_substr!r}" if target_url_substr else ""),
            "CDP_TARGET_NOT_FOUND",
        )
    return candidates[0]


def _open_target(
    endpoint: str, target_url_substr: str | None, *, timeout: float = 5.0
) -> tuple[_CDPClient, dict[str, Any]]:
    target = _discover_target(endpoint, target_url_substr, timeout=timeout)
    ws_url = str(target.get("webSocketDebuggerUrl") or "")
    return _CDPClient(ws_url, timeout=timeout), target


def _collect_trace_events(client: _CDPClient) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for message in client.events:
        if message.get("method") != "Tracing.dataCollected":
            continue
        params = message.get("params") or {}
        values = params.get("value")
        if isinstance(values, list):
            for event in values:
                if isinstance(event, dict):
                    events.append(event)
                    if len(events) >= _MAX_TRACE_EVENTS:
                        return events
    return events


def _ms(microseconds: float | int | None) -> float:
    try:
        return round(float(microseconds or 0) / 1000.0, 3)
    except (TypeError, ValueError):
        return 0.0


def _summarize_trace(events: list[dict[str, Any]]) -> dict[str, Any]:
    main_tid: int | str | None = None
    for event in events:
        if event.get("name") == "thread_name":
            args = event.get("args") or {}
            if args.get("name") in {"CrRendererMain", "RendererMain"}:
                main_tid = event.get("tid")
                break
    if main_tid is None:
        counts: dict[Any, int] = {}
        for event in events:
            if event.get("ph") == "X" and event.get("dur") is not None:
                tid = event.get("tid")
                counts[tid] = counts.get(tid, 0) + 1
        if counts:
            main_tid = max(counts, key=lambda key: counts[key])

    def main_only(event: dict[str, Any]) -> bool:
        return main_tid is None or event.get("tid") == main_tid

    long_threshold_us = 50_000
    long_tasks: list[dict[str, Any]] = []
    for event in events:
        if event.get("ph") != "X" or not main_only(event):
            continue
        name = str(event.get("name") or "")
        if name not in {"RunTask", "Task", "ThreadControllerImpl::RunTask"}:
            continue
        dur = event.get("dur")
        if not isinstance(dur, (int, float)) or dur < long_threshold_us:
            continue
        long_tasks.append(
            {
                "name": name,
                "start_ms": _ms(event.get("ts")),
                "duration_ms": _ms(dur),
            }
        )
    long_tasks.sort(key=lambda item: item["duration_ms"], reverse=True)

    frame_names = {"DrawFrame", "BeginMainFrame", "BeginFrame", "PipelineReporter"}
    frame_durations: list[float] = []
    layout_paint: dict[str, dict[str, Any]] = {}
    for event in events:
        if event.get("ph") != "X" or not main_only(event):
            continue
        name = str(event.get("name") or "")
        dur = event.get("dur")
        if not isinstance(dur, (int, float)):
            continue
        if name in frame_names:
            frame_durations.append(_ms(dur))
        lowered = name.lower()
        if any(
            key in lowered
            for key in ("layout", "paint", "compositelayers", "prepaint")
        ):
            bucket = layout_paint.setdefault(name, {"count": 0, "total_ms": 0.0})
            bucket["count"] += 1
            bucket["total_ms"] = round(bucket["total_ms"] + _ms(dur), 3)

    frame_summary: dict[str, Any] = {"count": len(frame_durations)}
    if frame_durations:
        ordered = sorted(frame_durations)
        p95_index = min(len(ordered) - 1, int(len(ordered) * 0.95))
        frame_summary.update(
            {
                "average_ms": round(sum(ordered) / len(ordered), 3),
                "max_ms": round(ordered[-1], 3),
                "p95_ms": round(ordered[p95_index], 3),
                "total_ms": round(sum(ordered), 3),
            }
        )

    breakdown = sorted(
        (
            {"name": name, **values}
            for name, values in layout_paint.items()
        ),
        key=lambda item: item["total_ms"],
        reverse=True,
    )[:20]
    return {
        "event_count": len(events),
        "main_thread_tid": main_tid,
        "long_tasks": {
            "threshold_ms": long_threshold_us // 1000,
            "count": len(long_tasks),
            "top": long_tasks[:10],
        },
        "frame_timings": frame_summary,
        "layout_paint": {
            "total_ms": round(sum(item["total_ms"] for item in breakdown), 3),
            "breakdown": breakdown,
        },
    }


def _artifact_path(prefix: str) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    suffix = os.urandom(4).hex()
    target = resolve_workspace_path(
        f".mcp_artifacts/cdp/{prefix}-{stamp}-{suffix}.json",
        must_exist=False,
        allow_root=False,
    )
    require_write_scope(target, allow_artifacts=True)
    return target


@tool("exec")
def cdp_perf_trace(
    endpoint: str = "http://127.0.0.1:9222",
    target_url_substr: str | None = None,
    duration_sec: float = 5.0,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Record a bounded CDP performance trace and save the full trace JSON artifact."""
    clean_endpoint = _validate_endpoint(endpoint)
    filtr = _validate_target_filter(target_url_substr)
    if isinstance(duration_sec, bool):
        raise ToolError("duration_sec must be a number", "INVALID_ARGUMENT")
    try:
        duration = max(0.1, min(float(duration_sec), 15.0))
    except (TypeError, ValueError) as exc:
        raise ToolError("duration_sec must be a number", "INVALID_ARGUMENT") from exc
    target = _artifact_path("trace")
    timeout = min(10.0, max(3.0, duration + 3.0))
    client, target_info = _open_target(clean_endpoint, filtr, timeout=timeout)
    truncated = False
    try:
        client.call("Tracing.start", {"categories": "devtools.timeline,v8,blink.user_timing,loading", "transferMode": "ReportEvents"}, timeout=timeout)
        deadline = time.monotonic() + duration
        client.drain_until(deadline)
        try:
            client.call("Tracing.end", timeout=min(10.0, timeout))
        except ToolError:
            truncated = True
        complete_deadline = time.monotonic() + min(5.0, timeout)
        if not any(
            message.get("method") == "Tracing.tracingComplete"
            for message in client.events
        ):
            if not client.drain_until(complete_deadline, stop_method="Tracing.tracingComplete"):
                truncated = True
        events = _collect_trace_events(client)
        if len(events) >= _MAX_TRACE_EVENTS:
            truncated = True
    finally:
        client.close()

    summary = _summarize_trace(events)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "endpoint": clean_endpoint,
        "target": {
            "id": target_info.get("id"),
            "title": str(target_info.get("title") or "")[:200],
            "url": str(target_info.get("url") or "")[:500],
        },
        "traceEvents": events,
        "summary": summary,
        "truncated": truncated,
    }
    target.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    return ok(
        {
            "available": True,
            "endpoint": clean_endpoint,
            "target_url": str(target_info.get("url") or "")[:500],
            "duration_sec": round(duration, 3),
            "event_count": len(events),
            "summary": summary,
            "path": relative_to_workspace(target),
            "absolute_path": str(target),
            "bytes": target.stat().st_size,
            "truncated": truncated,
        },
        truncated=truncated,
    )


@tool("read")
def cdp_heap_snapshot(
    endpoint: str = "http://127.0.0.1:9222",
    target_url_substr: str | None = None,
) -> dict[str, Any]:
    """Summarize JS heap, DOM counters and memory metrics for a local CDP page."""
    clean_endpoint = _validate_endpoint(endpoint)
    filtr = _validate_target_filter(target_url_substr)
    timeout = 8.0
    client, target_info = _open_target(clean_endpoint, filtr, timeout=timeout)
    try:
        metrics_result = client.call("Performance.getMetrics", timeout=timeout)
        try:
            heap_usage = client.call("Runtime.getHeapUsage", timeout=timeout)
        except ToolError:
            heap_usage = {}
        try:
            dom_counters = client.call("Memory.getDOMCounters", timeout=timeout)
        except ToolError:
            dom_counters = {}
        try:
            client.call("HeapProfiler.enable", timeout=timeout)
        except ToolError:
            pass
    finally:
        client.close()

    raw_metrics = metrics_result.get("metrics")
    metrics: dict[str, float] = {}
    if isinstance(raw_metrics, list):
        for item in raw_metrics:
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                try:
                    metrics[item["name"]] = float(item.get("value") or 0)
                except (TypeError, ValueError):
                    continue
    selected_names = (
        "JSHeapUsedSize",
        "JSHeapTotalSize",
        "Documents",
        "Nodes",
        "JSEventListeners",
        "LayoutCount",
        "RecalcStyleCount",
        "LayoutDuration",
        "RecalcStyleDuration",
        "ScriptDuration",
        "TaskDuration",
    )
    selected = {name: metrics[name] for name in selected_names if name in metrics}

    used = heap_usage.get("usedSize")
    total = heap_usage.get("totalSize")
    if not isinstance(used, (int, float)):
        used = metrics.get("JSHeapUsedSize")
    if not isinstance(total, (int, float)):
        total = metrics.get("JSHeapTotalSize")

    top_metrics = sorted(
        (
            {"name": name, "value": round(value, 4)}
            for name, value in metrics.items()
            if name in selected_names or "Heap" in name or "Node" in name or "Listener" in name
        ),
        key=lambda item: item["value"],
        reverse=True,
    )[:12]
    return ok(
        {
            "available": True,
            "endpoint": clean_endpoint,
            "target_url": str(target_info.get("url") or "")[:500],
            "heap_used_bytes": int(used) if isinstance(used, (int, float)) else None,
            "heap_total_bytes": int(total) if isinstance(total, (int, float)) else None,
            "dom": {
                "documents": dom_counters.get("documents"),
                "nodes": dom_counters.get("nodes"),
                "js_event_listeners": dom_counters.get("jsEventListeners"),
            },
            "metrics": selected,
            "retained_summary": {
                "heap_usage": {
                    key: value
                    for key, value in heap_usage.items()
                    if isinstance(value, (int, float))
                },
                "top_metrics": top_metrics,
            },
        }
    )


def _quad_to_box(quad: Any) -> dict[str, Any] | None:
    if not isinstance(quad, list) or len(quad) != 8:
        return None
    try:
        xs = [float(quad[index]) for index in range(0, 8, 2)]
        ys = [float(quad[index]) for index in range(1, 8, 2)]
    except (TypeError, ValueError):
        return None
    return {
        "x": round(min(xs), 3),
        "y": round(min(ys), 3),
        "width": round(max(xs) - min(xs), 3),
        "height": round(max(ys) - min(ys), 3),
    }


@tool("read")
def cdp_css_inspect(
    selector: str,
    endpoint: str = "http://127.0.0.1:9222",
    target_url_substr: str | None = None,
) -> dict[str, Any]:
    """Return computed CSS, bounding box and box model for a selector on a local page."""
    clean_selector = _validate_selector(selector)
    clean_endpoint = _validate_endpoint(endpoint)
    filtr = _validate_target_filter(target_url_substr)
    timeout = 8.0
    client, target_info = _open_target(clean_endpoint, filtr, timeout=timeout)
    try:
        document = client.call("DOM.getDocument", {"depth": 0}, timeout=timeout)
        root = document.get("root") or {}
        root_id = root.get("nodeId")
        if not isinstance(root_id, int):
            raise ToolError("CDP did not return a document root", "CDP_FAILURE")
        queried = client.call(
            "DOM.querySelector",
            {"nodeId": root_id, "selector": clean_selector},
            timeout=timeout,
        )
        node_id = queried.get("nodeId")
        if not isinstance(node_id, int) or node_id <= 0:
            raise ToolError(f"selector not found: {clean_selector}", "SELECTOR_NOT_FOUND")
        try:
            client.call("CSS.enable", timeout=timeout)
        except ToolError:
            pass
        computed: dict[str, str] = {}
        style_result: dict[str, Any] = {}
        try:
            style_result = client.call(
                "CSS.getComputedStyleForNode", {"nodeId": node_id}, timeout=timeout
            )
        except ToolError:
            style_result = {}
        for entry in style_result.get("computedStyle") or []:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "")
            if name in _STYLE_PROPERTIES:
                computed[name] = str(entry.get("value") or "")
        box_result: dict[str, Any] = {}
        try:
            model = client.call("DOM.getBoxModel", {"nodeId": node_id}, timeout=timeout)
            box_result = model.get("model") or {}
        except ToolError:
            box_result = {}
    finally:
        client.close()

    def named_quad(key: str) -> dict[str, Any] | None:
        return _quad_to_box(box_result.get(key))

    bounding_box = named_quad("border") or named_quad("content")
    return ok(
        {
            "available": True,
            "endpoint": clean_endpoint,
            "target_url": str(target_info.get("url") or "")[:500],
            "selector": clean_selector,
            "bounding_box": bounding_box,
            "box_model": {
                "content": named_quad("content"),
                "padding": named_quad("padding"),
                "border": named_quad("border"),
                "margin": named_quad("margin"),
            },
            "computed_style_count": len(style_result.get("computedStyle") or []),
            "key_styles": computed,
            "truncated": False,
        }
    )


__all__ = [
    "cdp_css_inspect",
    "cdp_heap_snapshot",
    "cdp_perf_trace",
]
