"""Swarm worker tools: local model discovery and bounded worker delegation.

Network targets are restricted to loopback, RFC1918 private networks and the
Tailscale CGNAT range (100.64.0.0/10) by default. Public and link-local
addresses, including cloud metadata endpoints, are refused before any socket is
opened. Redirects are not followed, and connections use the validated IP to
prevent DNS rebinding.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import socket
from typing import Any
from urllib.parse import urlsplit

from ._common import ToolError, ok, tool

_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_RFC1918 = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
_ULA_V6 = ipaddress.ip_network("fc00::/7")
_MAX_BODY_BYTES = 2_000_000


def _ip_allowed(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if (
        ip.is_unspecified
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
    ):
        return False
    if ip.is_loopback:
        return True
    if isinstance(ip, ipaddress.IPv4Address):
        return ip in _CGNAT or any(ip in net for net in _RFC1918)
    return ip in _ULA_V6


def _normalize_endpoint(url: str) -> str:
    """Validate URL shape and normalize it without network access."""
    if not isinstance(url, str) or not url.strip():
        raise ToolError("endpoint must be a non-empty URL", "INVALID_URL")
    text = url.strip()
    parsed = urlsplit(text)
    if parsed.scheme not in {"http", "https"}:
        raise ToolError("SSRF refusal: only http(s) endpoints are allowed", "INVALID_URL")
    if parsed.username or parsed.password:
        raise ToolError("SSRF refusal: credentials in endpoint URLs are not allowed", "INVALID_URL")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ToolError("endpoint URL has no host", "INVALID_URL")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ToolError(f"invalid port in endpoint: {exc}", "INVALID_URL") from exc
    if port is not None and not 1 <= port <= 65535:
        raise ToolError("endpoint port is out of range", "INVALID_URL")
    return text


def _resolve_endpoint(url: str) -> tuple[str, str]:
    """Validate an endpoint and return it with one validated IP for pinning."""
    text = _normalize_endpoint(url)
    parsed = urlsplit(text)
    host = (parsed.hostname or "").strip().lower()
    port = parsed.port
    addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    try:
        addresses.append(ipaddress.ip_address(host))
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, port or 80, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise ToolError(
                f"cannot resolve endpoint host {host!r}: {exc}", "SSRF_REFUSED"
            ) from exc
        for info in infos:
            raw = str(info[4][0]).split("%", 1)[0]
            try:
                addresses.append(ipaddress.ip_address(raw))
            except ValueError:
                continue
    unique = list(dict.fromkeys(addresses))
    if not unique:
        raise ToolError(
            f"endpoint host {host!r} did not resolve to an IP address", "SSRF_REFUSED"
        )
    for address in unique:
        if not _ip_allowed(address):
            raise ToolError(
                f"SSRF refusal: host {host!r} resolves to disallowed address {address}",
                "SSRF_REFUSED",
            )
    return text, str(unique[0])


def _validate_endpoint(url: str) -> str:
    """Validate and normalize an http(s) worker endpoint; refuse SSRF targets."""
    return _resolve_endpoint(url)[0]


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(
        self, host: str, connect_ip: str, port: int | None = None, *, timeout: float
    ) -> None:
        super().__init__(host, port=port, timeout=timeout)
        self._connect_ip = connect_ip

    def connect(self) -> None:
        self.sock = socket.create_connection((self._connect_ip, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(
        self, host: str, connect_ip: str, port: int | None = None, *, timeout: float
    ) -> None:
        super().__init__(host, port=port, timeout=timeout)
        self._connect_ip = connect_ip

    def connect(self) -> None:
        sock = socket.create_connection((self._connect_ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _open_pinned(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 3.0,
) -> tuple[int, bytes, str]:
    """Open one request to the validated IP; never follow redirects."""
    clean, ip = _resolve_endpoint(url)
    parsed = urlsplit(clean)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    host = (parsed.hostname or "").strip().lower()
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    connection_type = (
        _PinnedHTTPSConnection if parsed.scheme == "https" else _PinnedHTTPConnection
    )
    connection = connection_type(host, ip, port, timeout=timeout)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        raw = response.read(_MAX_BODY_BYTES)
        status = int(response.status)
    finally:
        connection.close()
    return status, raw, clean


@tool("read")
def list_local_models(endpoint: str = "http://127.0.0.1:1234/v1") -> dict[str, Any]:
    """List loaded model IDs from an OpenAI-compatible local/LAN/Tailscale server."""
    clean = _normalize_endpoint(endpoint)
    base = clean.rstrip("/")
    models_url = f"{base}/models"
    try:
        status, body, _ = _open_pinned(
            models_url,
            method="GET",
            headers={"Accept": "application/json"},
            timeout=3.0,
        )
        if status < 200 or status >= 300:
            return ok(
                {
                    "endpoint": clean,
                    "available": False,
                    "models": [],
                    "count": 0,
                    "reason": f"HTTP {status}",
                }
            )
        payload = json.loads(body.decode("utf-8", "replace"))
    except ToolError:
        raise
    except (OSError, TimeoutError, ValueError, http.client.HTTPException) as exc:
        return ok(
            {
                "endpoint": clean,
                "available": False,
                "models": [],
                "count": 0,
                "reason": f"{exc.__class__.__name__}: {exc}"[:300],
            }
        )
    models: list[str] = []
    if isinstance(payload, dict):
        for item in payload.get("data") or []:
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]:
                models.append(item["id"])
    return ok(
        {
            "endpoint": clean,
            "available": True,
            "models": models,
            "count": len(models),
        }
    )


def _completions_url(node_url: str) -> str:
    clean = node_url.rstrip("/")
    path = urlsplit(clean).path.rstrip("/")
    if path.endswith("/chat/completions"):
        return clean
    if path.endswith("/v1"):
        return f"{clean}/chat/completions"
    return f"{clean}/v1/chat/completions"


@tool("exec")
def delegate_to_worker(
    node_url: str,
    prompt: str,
    model: str,
    system_prompt: str | None = None,
    max_tokens: int = 1024,
    timeout_sec: int = 60,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Send a bounded chat completion request to a local/LAN/Tailscale worker."""
    clean_url = _normalize_endpoint(node_url)
    request_url = _completions_url(clean_url)

    clean_prompt = str(prompt or "").strip()
    clean_model = str(model or "").strip()
    if not clean_prompt:
        raise ToolError("prompt must not be empty", "INVALID_ARGUMENT")
    if not clean_model:
        raise ToolError("model must not be empty", "INVALID_ARGUMENT")
    tokens = max(1, min(int(max_tokens), 8192))
    timeout = max(1, min(int(timeout_sec), 300))

    messages: list[dict[str, str]] = []
    if system_prompt is not None and str(system_prompt).strip():
        messages.append({"role": "system", "content": str(system_prompt)})
    messages.append({"role": "user", "content": clean_prompt})
    body = json.dumps(
        {
            "model": clean_model,
            "messages": messages,
            "max_tokens": tokens,
            "stream": False,
        }
    ).encode("utf-8")
    try:
        status, raw, _ = _open_pinned(
            request_url,
            method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            body=body,
            timeout=float(timeout),
        )
    except ToolError:
        raise
    except (OSError, TimeoutError, http.client.HTTPException) as exc:
        return {
            "ok": False,
            "data": None,
            "error": f"{exc.__class__.__name__}: {exc}"[:300],
            "truncated": False,
            "duration_ms": 0,
        }
    if status < 200 or status >= 300:
        return {
            "ok": False,
            "data": None,
            "error": f"worker returned HTTP {status}",
            "truncated": False,
            "duration_ms": 0,
        }
    try:
        payload = json.loads(raw.decode("utf-8", "replace"))
    except ValueError as exc:
        return {
            "ok": False,
            "data": None,
            "error": f"worker returned invalid JSON: {exc}",
            "truncated": False,
            "duration_ms": 0,
        }
    if not isinstance(payload, dict):
        return {
            "ok": False,
            "data": None,
            "error": "worker returned non-object JSON",
            "truncated": False,
            "duration_ms": 0,
        }
    choices = payload.get("choices")
    content = ""
    finish_reason = None
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        first = choices[0]
        finish_reason = first.get("finish_reason")
        message = first.get("message")
        if isinstance(message, dict) and isinstance(message.get("content"), str):
            content = message["content"]
        elif isinstance(first.get("text"), str):
            content = first["text"]
    return ok(
        {
            "node_url": clean_url,
            "request_url": request_url,
            "model": clean_model,
            "content": content,
            "finish_reason": finish_reason,
            "usage": payload.get("usage") if isinstance(payload.get("usage"), dict) else {},
        }
    )


__all__ = ["delegate_to_worker", "list_local_models"]
