"""Shared helpers for modular bridge tool suites.

Every tool in :mod:`bridge.tools` returns the same JSON-serializable envelope::

    {"ok": bool, "data": ..., "error": str | None,
     "truncated": bool, "duration_ms": int}

Tools are tagged with a permission tier (``read``, ``write`` or ``exec``).
Callers can override the active policy with :func:`tool_policy`; by default the
policy is read from the same ``BRIDGE_*`` environment variables as the rest of
the bridge. Write and execute tools fail closed unless ``BRIDGE_READ_ONLY`` is
false and the kill switch is off.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import inspect
import ipaddress
import json
import os
import socket
import types
import typing
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Iterator

PERMISSION_TIERS = ("read", "write", "exec")
MAX_OUTPUT_CHARS = 20_000
DEFAULT_TIMEOUT_SEC = 60
DEFAULT_EXEC_ALLOWLIST = frozenset(
    {
        "git",
        "python",
        "python3",
        "pytest",
        "ruff",
        "mypy",
        "npm",
        "npx",
        "node",
        "cargo",
        "rustc",
        "make",
        "cmake",
    }
)

_PROTECTED_FILES = frozenset({".env", "bridge-http.env", "bridge_oauth.json"})
_PROTECTED_DIRS = frozenset(
    {
        ".git",
        ".secrets",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
    }
)
_PROTECTED_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
_CHILD_ENV_KEYS = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "TZ",
    "USER",
    "LOGNAME",
    "VIRTUAL_ENV",
    "PYTHONPATH",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "SYSTEMROOT",
)


class ToolError(Exception):
    """A controlled refusal or failure returned to the MCP client."""

    def __init__(self, message: str, code: str = "TOOL_ERROR") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


@dataclass(frozen=True)
class ToolPolicy:
    root: Path
    read_only: bool = True
    kill_switch: bool = False
    data_dir: Path | None = None
    write_allow: tuple[str, ...] | None = None

    @property
    def audit_path(self) -> Path:
        base = self.data_dir if self.data_dir is not None else self.root / "data"
        return base / "bridge_audit.jsonl"


_ACTIVE_POLICY: contextvars.ContextVar[ToolPolicy | None] = contextvars.ContextVar(
    "bridge_tool_policy", default=None
)

# Central metadata registry populated by @tool and consumed by tool_search,
# tool_describe and run_code_mode. Values are plain dicts for JSON schemas.
TOOL_REGISTRY: dict[str, dict[str, Any]] = {}

# Persistent child processes (LSP, DAP, Wayland, tasks) register teardown here.
SHUTDOWN_HOOKS: list[Callable[[], Any]] = []


def register_shutdown_hook(hook: Callable[[], Any]) -> Callable[[], Any]:
    """Register a best-effort teardown hook for managed child processes."""
    if callable(hook) and hook not in SHUTDOWN_HOOKS:
        SHUTDOWN_HOOKS.append(hook)
    return hook


def run_shutdown_hooks() -> None:
    """Run every registered teardown hook in reverse order, ignoring failures."""
    hooks = list(reversed(SHUTDOWN_HOOKS))
    SHUTDOWN_HOOKS.clear()
    for hook in hooks:
        try:
            hook()
        except Exception:  # noqa: BLE001 - shutdown must continue
            pass


def _truthy(value: str | None, default: bool) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _default_root() -> Path:
    configured = os.environ.get("BRIDGE_WORKSPACE")
    if configured and configured.strip():
        return Path(configured).expanduser().resolve()
    # tim-mcp-bridge/src/bridge/tools/_common.py -> workspace root
    return Path(__file__).resolve().parents[4]


def policy_from_env() -> ToolPolicy:
    root = _default_root()
    data_dir = os.environ.get("BRIDGE_DATA_DIR")
    raw_allow = os.environ.get("BRIDGE_WRITE_ALLOW")
    write_allow = None
    if raw_allow is not None and raw_allow.strip():
        write_allow = tuple(part.strip() for part in raw_allow.split(",") if part.strip())
    return ToolPolicy(
        root=root,
        read_only=_truthy(os.environ.get("BRIDGE_READ_ONLY"), True),
        kill_switch=_truthy(os.environ.get("BRIDGE_KILL_SWITCH"), False),
        data_dir=Path(data_dir).expanduser().resolve() if data_dir else root / "data",
        write_allow=write_allow,
    )


def current_policy() -> ToolPolicy:
    active = _ACTIVE_POLICY.get()
    return active if active is not None else policy_from_env()


@contextlib.contextmanager
def tool_policy(
    *,
    root: Path | str | None = None,
    read_only: bool | None = None,
    kill_switch: bool | None = None,
    data_dir: Path | str | None = None,
    write_allow: tuple[str, ...] | None = None,
) -> Iterator[ToolPolicy]:
    """Temporarily bind the policy used by tools (used by server registration)."""
    base = current_policy()
    policy = ToolPolicy(
        root=Path(root).expanduser().resolve() if root is not None else base.root,
        read_only=base.read_only if read_only is None else bool(read_only),
        kill_switch=base.kill_switch if kill_switch is None else bool(kill_switch),
        data_dir=Path(data_dir).expanduser().resolve() if data_dir is not None else base.data_dir,
        write_allow=base.write_allow if write_allow is None else tuple(write_allow),
    )
    token = _ACTIVE_POLICY.set(policy)
    try:
        yield policy
    finally:
        _ACTIVE_POLICY.reset(token)


# -- structured responses ----------------------------------------------------
def make_result(
    data: Any = None,
    *,
    ok: bool = True,
    error: str | None = None,
    truncated: bool = False,
    duration_ms: int = 0,
) -> dict[str, Any]:
    """Build the shared structured response envelope from arbitrary values."""
    return {
        "ok": bool(ok),
        "data": data,
        "error": str(error)[:1000] if error is not None else None,
        "truncated": bool(truncated),
        "duration_ms": int(duration_ms),
    }


def ok(data: Any, *, truncated: bool = False, duration_ms: int = 0) -> dict[str, Any]:
    return {
        "ok": True,
        "data": data,
        "error": None,
        "truncated": bool(truncated),
        "duration_ms": int(duration_ms),
    }


def fail(error: str, *, duration_ms: int = 0, truncated: bool = False) -> dict[str, Any]:
    return {
        "ok": False,
        "data": None,
        "error": str(error)[:1000],
        "truncated": bool(truncated),
        "duration_ms": int(duration_ms),
    }


def elapsed_ms(started: float) -> int:
    return int(round((time.perf_counter() - started) * 1000))


def _redact(text: str) -> str:
    # Keep audit lines free of obvious credentials without importing the IDE.
    import re

    text = re.sub(r"\bAIza[0-9A-Za-z_\-]{20,}\b", "[REDACTED_GOOGLE_API_KEY]", text)
    text = re.sub(r"\bsk-[A-Za-z0-9_\-]{16,}\b", "[REDACTED_API_KEY]", text)
    return text


def record_audit(tool: str, tier: str, verdict: str, details: dict[str, Any] | None = None) -> None:
    """Append one audit line; audit failures never break a tool call."""
    policy = current_policy()
    record = {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "tool": tool,
        "tier": tier,
        "verdict": verdict,
        "details": details or {},
        "pid": os.getpid(),
    }
    try:
        policy.audit_path.parent.mkdir(parents=True, exist_ok=True)
        with policy.audit_path.open("a", encoding="utf-8") as handle:
            handle.write(_redact(json.dumps(record, sort_keys=True, default=str)) + "\n")
    except OSError:
        pass


# -- permission guard / decorator -------------------------------------------
def guard_tool(tier: str, tool: str) -> None:
    if tier not in PERMISSION_TIERS:
        raise ToolError(f"unknown permission tier: {tier}", "INVALID_TIER")
    policy = current_policy()
    if policy.kill_switch:
        raise ToolError("bridge kill switch is engaged; nothing was run", "KILL_SWITCH")
    if tier in {"write", "exec"} and policy.read_only:
        raise ToolError(
            "the bridge is in read-only mode; start it with BRIDGE_READ_ONLY=false to write or execute",
            "READ_ONLY",
        )


def require_write_scope(path: Path, *, allow_artifacts: bool = False) -> None:
    """Enforce BRIDGE_WRITE_ALLOW on a write target when a scope is configured."""
    policy = current_policy()
    if not policy.write_allow:
        return
    root = policy.root.expanduser().resolve()
    try:
        rel = path.resolve().relative_to(root)
    except (OSError, ValueError) as exc:
        raise ToolError("path escapes the workspace root", "PATH_DENIED") from exc
    if not rel.parts:
        raise ToolError("refusing to write the workspace root", "WRITE_SCOPE")
    if allow_artifacts and rel.parts[0] == ".mcp_artifacts":
        return
    if rel.parts[0] not in policy.write_allow:
        raise ToolError(
            "writes are limited to: " + ", ".join(policy.write_allow),
            "WRITE_SCOPE",
        )


def _schema_type(annotation: Any) -> dict[str, Any]:
    if annotation is inspect.Signature.empty or annotation is Any:
        return {}
    origin = typing.get_origin(annotation)
    if origin in {typing.Union, types.UnionType}:
        args = [arg for arg in typing.get_args(annotation) if arg is not type(None)]
        if len(args) == 1:
            return _schema_type(args[0])
        return {}
    if origin in {list, tuple, set}:
        item = _schema_type(typing.get_args(annotation)[0]) if typing.get_args(annotation) else {}
        return {"type": "array", "items": item} if item else {"type": "array"}
    if origin is dict:
        return {"type": "object"}
    mapping = {str: "string", int: "integer", float: "number", bool: "boolean", list: "array", dict: "object"}
    if annotation in mapping:
        return {"type": mapping[annotation]}
    return {}


def _schema_for(fn: Callable[..., Any]) -> dict[str, Any]:
    properties: dict[str, Any] = {}
    required: list[str] = []
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        return {"type": "object", "properties": {}}
    for name, param in signature.parameters.items():
        if param.kind in {inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD}:
            continue
        entry = _schema_type(param.annotation)
        if param.default is not inspect.Parameter.empty:
            entry["default"] = param.default
        properties[name] = entry
        if param.default is inspect.Parameter.empty:
            required.append(name)
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


def _register_tool_metadata(
    wrapped: Callable[..., Any],
    fn: Callable[..., Any],
    *,
    tier: str,
    tags: tuple[str, ...] | list[str] = (),
    summary: str | None = None,
) -> None:
    doc = inspect.getdoc(fn) or ""
    first_line = summary or (doc.splitlines()[0].strip() if doc else fn.__name__)
    module_name = fn.__module__.rsplit(".", 1)[-1]
    inferred = [part for part in fn.__name__.split("_") if part]
    clean_tags = sorted(
        {str(tag).strip().lower() for tag in (*tags, module_name, *inferred) if str(tag).strip()}
    )
    TOOL_REGISTRY[fn.__name__] = {
        "name": fn.__name__,
        "func": wrapped,
        "tier": tier,
        "module": module_name,
        "tags": clean_tags,
        "summary": first_line,
        "docstring": doc,
        "input_schema": _schema_for(fn),
    }


def tool(
    tier: str,
    *,
    tags: tuple[str, ...] | list[str] = (),
    summary: str | None = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Tag a tool with its permission tier, register metadata and return an envelope."""
    if tier not in PERMISSION_TIERS:
        raise ValueError(f"unknown permission tier: {tier}")

    def decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        def wrapped(*args: Any, **kwargs: Any) -> dict[str, Any]:
            started = time.perf_counter()
            try:
                guard_tool(tier, fn.__name__)
                if tier in {"write", "exec"} and kwargs.get("approve") is not True:
                    raise ToolError(
                        f"{fn.__name__} changes state; repeat with approve=true",
                        "APPROVAL_REQUIRED",
                    )
                result = fn(*args, **kwargs)
                if not isinstance(result, dict):
                    result = ok(result)
                else:
                    result = {
                        "ok": bool(result.get("ok", True)),
                        "data": result.get("data"),
                        "error": result.get("error"),
                        "truncated": bool(result.get("truncated", False)),
                        "duration_ms": int(result.get("duration_ms", 0)),
                    }
                result["duration_ms"] = elapsed_ms(started)
                record_audit(
                    fn.__name__,
                    tier,
                    "ALLOW" if result["ok"] else "ERROR",
                    {"ok": result["ok"], "truncated": result["truncated"]},
                )
                return result
            except ToolError as exc:
                record_audit(fn.__name__, tier, "DENY", {"code": exc.code})
                return fail(exc.message, duration_ms=elapsed_ms(started))
            except Exception as exc:  # noqa: BLE001 - reported, never swallowed silently
                record_audit(
                    fn.__name__,
                    tier,
                    "ERROR",
                    {"error": f"{exc.__class__.__name__}: {exc}"[:300]},
                )
                return fail(f"{exc.__class__.__name__}: {exc}", duration_ms=elapsed_ms(started))

        wrapped.__bridge_tier__ = tier
        wrapped.__bridge_tool__ = True
        _register_tool_metadata(wrapped, fn, tier=tier, tags=tags, summary=summary)
        return wrapped

    return decorate


def tool_tier(fn: Callable[..., Any]) -> str | None:
    return getattr(fn, "__bridge_tier__", None)


# -- workspace path containment ---------------------------------------------
def workspace_root() -> Path:
    return current_policy().root


def resolve_workspace_path(
    raw: str | None,
    *,
    must_exist: bool = False,
    allow_root: bool = True,
) -> Path:
    """Resolve ``raw`` under the workspace root, rejecting traversal/symlink escape."""
    policy = current_policy()
    root = policy.root.expanduser().resolve()
    text = "." if raw is None or not str(raw).strip() else str(raw)
    if "\x00" in text:
        raise ToolError("path contains a NUL byte", "PATH_DENIED")
    candidate = Path(text).expanduser()
    target = candidate if candidate.is_absolute() else root / candidate
    try:
        resolved = target.resolve()
    except OSError as exc:
        raise ToolError(f"cannot resolve path: {exc}", "PATH_DENIED") from exc
    if not resolved.is_relative_to(root):
        raise ToolError("path escapes the workspace root", "PATH_DENIED")
    rel = resolved.relative_to(root).parts
    if rel:
        if any(part.lower() in _PROTECTED_DIRS for part in rel):
            raise ToolError(
                "path is protected (VCS, dependency or build directory)", "PATH_DENIED"
            )
        name = rel[-1].lower()
        if name in _PROTECTED_FILES or name.endswith(_PROTECTED_SUFFIXES):
            raise ToolError("path is protected (secret or key material)", "PATH_DENIED")
        if ".." in rel:
            raise ToolError("path traversal is not allowed", "PATH_DENIED")
    if not allow_root and resolved == root:
        raise ToolError("a path inside the workspace is required", "PATH_DENIED")
    if must_exist and not resolved.exists():
        raise ToolError(f"path does not exist: {relative_to_workspace(resolved)}", "NOT_FOUND")
    return resolved


def relative_to_workspace(path: Path) -> str:
    root = workspace_root().expanduser().resolve()
    try:
        rel = path.resolve().relative_to(root)
    except (OSError, ValueError):
        return str(path)
    return "." if str(rel) == "." else rel.as_posix()


# -- command validation ------------------------------------------------------
def exec_allowlist() -> set[str]:
    """Return the active executable allowlist (BRIDGE_EXEC_ALLOWLIST overrides)."""
    raw = os.environ.get("BRIDGE_EXEC_ALLOWLIST")
    if raw is None or not raw.strip():
        return set(DEFAULT_EXEC_ALLOWLIST)
    parsed = {part.strip() for part in raw.split(",") if part.strip()}
    return parsed or set(DEFAULT_EXEC_ALLOWLIST)


def validate_allowlisted_binary(cmd: Any) -> str:
    """Accept only a bare executable name present in the allowlist."""
    if not isinstance(cmd, str) or not cmd.strip():
        raise ToolError("cmd must be a non-empty string", "INVALID_COMMAND")
    if any(ch in cmd for ch in ("/", "\\", "\x00")) or cmd in {".", ".."}:
        raise ToolError("cmd must be a bare executable name, not a path", "INVALID_COMMAND")
    allowed = exec_allowlist()
    if cmd not in allowed:
        raise ToolError(
            f"command {cmd!r} is not in the allowlist: " + ", ".join(sorted(allowed)),
            "COMMAND_NOT_ALLOWED",
        )
    return cmd


def validate_args(args: Any, *, label: str = "args") -> list[str]:
    if args is None:
        return []
    if not isinstance(args, list) or not all(isinstance(item, str) for item in args):
        raise ToolError(f"{label} must be a list of strings", "INVALID_ARGUMENTS")
    if any("\x00" in item for item in args):
        raise ToolError(f"{label} must not contain NUL bytes", "INVALID_ARGUMENTS")
    return list(args)


def clamp_timeout(value: Any, default: int = 60, maximum: int = 600) -> float:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        seconds = float(default)
    return max(1.0, min(seconds, float(maximum)))


# -- local/mesh SSRF validation ----------------------------------------------
_LOCAL_MESH_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
)
_TAILSCALE_V6_NETWORK = ipaddress.ip_network("fd7a:115c:a1e0::/48")


def is_allowed_local_mesh_ip(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    """Allow loopback, RFC1918 private ranges and Tailscale CGNAT only."""
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if (
        address.is_unspecified
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
    ):
        return False
    if address.is_loopback:
        return True
    if isinstance(address, ipaddress.IPv4Address):
        return any(address in network for network in _LOCAL_MESH_NETWORKS)
    return address in _TAILSCALE_V6_NETWORK


def ssrf_allowlist() -> set[str]:
    """Return explicitly allowlisted hostnames (MCP_ALLOWED_HOSTS)."""
    raw = os.environ.get("MCP_ALLOWED_HOSTS", "")
    return {part.strip().strip("[]").lower() for part in raw.split(",") if part.strip()}


def resolve_host_addresses(host: str) -> list[str]:
    """Resolve a hostname to IP strings; raise SSRF_REFUSED on failure."""
    text = (host or "").strip().strip("[]").lower()
    if not text or "/" in text or "@" in text or "\\" in text or "\x00" in text:
        raise ToolError(f"SSRF refusal: invalid host {host!r}", "SSRF_REFUSED")
    try:
        literal = ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        literal = None
    if literal is not None:
        return [str(literal)]
    try:
        infos = socket.getaddrinfo(text, None, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ToolError(
            f"SSRF refusal: cannot resolve host {text!r}: {exc}", "SSRF_REFUSED"
        ) from exc
    addresses: list[str] = []
    for info in infos:
        raw = str(info[4][0]).split("%", 1)[0]
        try:
            address = ipaddress.ip_address(raw)
        except ValueError:
            continue
        if str(address) not in addresses:
            addresses.append(str(address))
    if not addresses:
        raise ToolError(f"SSRF refusal: host {text!r} did not resolve", "SSRF_REFUSED")
    return addresses


def validate_mesh_host(host: str) -> tuple[str, list[str]]:
    """Validate that a host resolves only to loopback, RFC1918 or Tailscale IPs."""
    text = (host or "").strip().strip("[]").lower()
    if not text:
        raise ToolError("host is required", "INVALID_HOST")
    addresses = resolve_host_addresses(text)
    for raw in addresses:
        address = ipaddress.ip_address(raw)
        if not is_allowed_local_mesh_ip(address):
            raise ToolError(
                f"SSRF refusal: host {text!r} resolves to a non-private/non-Tailscale address",
                "SSRF_REFUSED",
            )
    return text, addresses


def validate_mesh_url(url: str) -> str:
    """Require an http(s) URL whose host is loopback, RFC1918 or Tailscale."""
    return validate_local_mesh_url(url, allowed_hosts=(), use_env_allowlist=False)


def validate_local_mesh_url(
    url: str,
    *,
    allowed_hosts: tuple[str, ...] | list[str] | None = None,
    use_env_allowlist: bool = True,
) -> str:
    """Validate an http(s) URL; explicit allowlist may permit public origins."""
    if not isinstance(url, str) or not url.strip() or "\x00" in url:
        raise ToolError("url must be a non-empty string", "INVALID_URL")
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in {"http", "https"}:
        raise ToolError("url must use http or https", "INVALID_URL")
    if parsed.username is not None or parsed.password is not None:
        raise ToolError("url credentials are not allowed", "INVALID_URL")
    if not parsed.hostname:
        raise ToolError("url has no host", "INVALID_URL")
    allowed = {str(item).strip().strip("[]").lower() for item in (allowed_hosts or ())}
    if use_env_allowlist:
        allowed |= ssrf_allowlist()
    host = parsed.hostname.lower()
    if host in allowed:
        return url.strip()
    validate_mesh_host(host)
    return url.strip()


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        raise ToolError("SSRF refusal: HTTP redirects are not followed", "SSRF_REFUSED")


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def open_url_no_redirect(request: urllib.request.Request, timeout: float) -> Any:
    """Open a validated URL and refuse HTTP redirects to block SSRF pivots."""
    return _NO_REDIRECT_OPENER.open(request, timeout=timeout)


# -- safe subprocess runner --------------------------------------------------
def child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {key: os.environ[key] for key in _CHILD_ENV_KEYS if key in os.environ}
    # Git identity/config and XDG paths are commonly set per-command or in tests.
    for key, value in os.environ.items():
        if key.startswith("GIT_") or key in {"XDG_CONFIG_HOME", "XDG_CACHE_HOME"}:
            env[key] = value
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    if extra:
        env.update(extra)
    return env


def truncate_output(text: str | bytes | None, max_chars: int = MAX_OUTPUT_CHARS) -> tuple[str, bool]:
    if text is None:
        return "", False
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    if len(text) > max_chars:
        return text[:max_chars], True
    return text, False


def run_command(
    argv: list[str],
    *,
    cwd: Path | str | None = None,
    timeout_sec: int | float = DEFAULT_TIMEOUT_SEC,
    max_output_chars: int = MAX_OUTPUT_CHARS,
    extra_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run a command with ``shell=False``, a timeout and capped output."""
    if not isinstance(argv, (list, tuple)) or not argv or not all(isinstance(a, str) for a in argv):
        raise ToolError("command must be a non-empty list of strings", "INVALID_COMMAND")
    timeout = max(0.1, float(timeout_sec))
    started = time.perf_counter()
    result: dict[str, Any] = {
        "argv": list(argv),
        "cwd": str(cwd) if cwd is not None else None,
        "exit_code": None,
        "stdout": "",
        "stderr": "",
        "truncated": False,
        "timed_out": False,
        "missing": False,
    }
    try:
        with tempfile.TemporaryFile() as out_f, tempfile.TemporaryFile() as err_f:
            completed = subprocess.run(  # noqa: S603 - shell=False and validated argv
                list(argv),
                cwd=str(cwd) if cwd is not None else None,
                env=child_env(extra_env),
                stdout=out_f,
                stderr=err_f,
                timeout=timeout,
                check=False,
                shell=False,
            )
            limit = max_output_chars * 4 + 1
            out_f.seek(0)
            err_f.seek(0)
            stdout, cut_out = truncate_output(
                out_f.read(limit).decode("utf-8", "replace"), max_output_chars
            )
            stderr, cut_err = truncate_output(
                err_f.read(limit).decode("utf-8", "replace"), max_output_chars
            )
        result["exit_code"] = completed.returncode
        result["stdout"] = stdout
        result["stderr"] = stderr
        result["truncated"] = bool(cut_out or cut_err)
    except subprocess.TimeoutExpired as exc:
        result["timed_out"] = True
        stdout, cut_out = truncate_output(exc.stdout, max_output_chars)
        stderr, cut_err = truncate_output(exc.stderr, max_output_chars)
        result["stdout"] = stdout
        result["stderr"] = stderr
        result["truncated"] = bool(cut_out or cut_err)
    except FileNotFoundError as exc:
        result["missing"] = True
        result["stderr"] = str(exc)
    except OSError as exc:
        result["stderr"] = str(exc)
    result["duration_ms"] = elapsed_ms(started)
    return result


__all__ = [
    "DEFAULT_EXEC_ALLOWLIST",
    "DEFAULT_TIMEOUT_SEC",
    "MAX_OUTPUT_CHARS",
    "PERMISSION_TIERS",
    "SHUTDOWN_HOOKS",
    "TOOL_REGISTRY",
    "ToolError",
    "ToolPolicy",
    "child_env",
    "clamp_timeout",
    "current_policy",
    "elapsed_ms",
    "exec_allowlist",
    "fail",
    "guard_tool",
    "is_allowed_local_mesh_ip",
    "make_result",
    "open_url_no_redirect",
    "ok",
    "policy_from_env",
    "record_audit",
    "register_shutdown_hook",
    "relative_to_workspace",
    "require_write_scope",
    "run_shutdown_hooks",
    "resolve_host_addresses",
    "resolve_workspace_path",
    "run_command",
    "ssrf_allowlist",
    "tool",
    "tool_policy",
    "tool_tier",
    "truncate_output",
    "validate_allowlisted_binary",
    "validate_args",
    "validate_local_mesh_url",
    "validate_mesh_host",
    "validate_mesh_url",
    "workspace_root",
]
