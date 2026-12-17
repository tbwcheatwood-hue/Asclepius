"""Workspace access for the Tim MCP bridge.

Every path is resolved under one workspace root and refused if it escapes that
root, is a secret file, or lives in a VCS/build directory. Write and execute
tools are refused unless the bridge runs with ``BRIDGE_READ_ONLY=false`` *and*
the caller passes ``approve=true``; writes are additionally limited to the
projects named by ``BRIDGE_WRITE_ALLOW``. Nothing here fabricates a result: a
tool either observed the real thing or it reports why it could not.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

VERSION = "1.0.0"
BRIDGE_NAME = "tim-mcp-bridge"

SKIP_DIRS = frozenset(
    {
        ".git",
        ".secrets",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".cache",
        "release",
        "out",
        "build",
        "dist",
    }
)
PROTECTED_FILES = frozenset({".env", "bridge-http.env", "bridge_oauth.json"})
ENV_TEMPLATE_SUFFIXES = frozenset({"example", "sample", "template"})
PROTECTED_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
PROJECT_MARKERS = (
    ".git",
    "pyproject.toml",
    "package.json",
    "Cargo.toml",
    "go.mod",
    "Makefile",
    "requirements.txt",
    "index.html",
    ".sln",
    "CMakeLists.txt",
    "composer.json",
    "Gemfile",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "Package.swift",
    "pubspec.yaml",
    "mix.exs",
    "Project.toml",
    "stack.yaml",
)
LANGUAGE_SUFFIXES = {
    ".py": "Python", ".pyi": "Python", ".js": "JavaScript", ".jsx": "JavaScript",
    ".mjs": "JavaScript", ".cjs": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript",
    ".java": "Java", ".kt": "Kotlin", ".kts": "Kotlin", ".scala": "Scala",
    ".go": "Go", ".rs": "Rust", ".c": "C", ".h": "C/C++", ".cc": "C++",
    ".cpp": "C++", ".cxx": "C++", ".hpp": "C++", ".cs": "C#", ".fs": "F#",
    ".php": "PHP", ".rb": "Ruby", ".swift": "Swift", ".m": "Objective-C",
    ".mm": "Objective-C++", ".lua": "Lua", ".sh": "Shell", ".bash": "Shell",
    ".pl": "Perl", ".r": "R", ".jl": "Julia", ".dart": "Dart",
    ".ex": "Elixir", ".exs": "Elixir", ".erl": "Erlang", ".hs": "Haskell",
    ".ml": "OCaml", ".clj": "Clojure", ".sql": "SQL", ".html": "HTML",
    ".css": "CSS", ".scss": "SCSS", ".vue": "Vue", ".svelte": "Svelte",
}
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_READ_BYTES = 262_144
MAX_WRITE_BYTES = 1_048_576
MAX_TREE_ENTRIES = 300
MAX_TREE_DEPTH = 4
MAX_TASK_SECONDS = 300
MAX_OUTPUT_CHARS = 20_000
MAX_CONFIG_BYTES = 262_144

CHILD_ENV_KEYS = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "TZ",
    "USER",
    "LOGNAME",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
)


class _LoopbackOnlyRedirects(HTTPRedirectHandler):
    """Keep HTTP probes on loopback: a local service may not bounce us outward.

    ``service_status`` only accepts a loopback URL, but urllib follows redirects
    by default, so a local HTTP server could answer 302 pointing at a cloud
    metadata endpoint and the bridge would fetch that instead. Refuse the
    redirect instead of quietly widening the policy.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001 - stdlib signature
        host = (urlsplit(newurl).hostname or "").lower()
        if host not in LOOPBACK_HOSTS:
            raise URLError(
                f"refused redirect to non-loopback host: {host or newurl!r}"
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# One opener, so every probe shares the loopback-only redirect policy.
_LOOPBACK_OPENER = build_opener(_LoopbackOnlyRedirects())


class BridgeError(Exception):
    """A refusal or failure that is reported to the client, never hidden."""

    def __init__(self, message: str, code: str = "BRIDGE_ERROR") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _truthy(value: str | None, default: bool) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def is_protected(rel: tuple[str, ...]) -> bool:
    """True for secret files, VCS/build directories and key material."""
    lowered = tuple(part.lower() for part in rel)
    if not lowered:
        return False
    if any(part in SKIP_DIRS for part in lowered):
        return True
    name = lowered[-1]
    if name in PROTECTED_FILES:
        return True
    if name.startswith(".env."):
        return name.rsplit(".", 1)[-1] not in ENV_TEMPLATE_SUFFIXES
    return name.endswith(PROTECTED_SUFFIXES)


def _default_root() -> Path:
    configured = os.environ.get("BRIDGE_WORKSPACE")
    if configured and configured.strip():
        return Path(configured).expanduser()
    # tim-mcp-bridge/src/bridge/workspace.py -> workspace root
    return Path(__file__).resolve().parents[3]


class Workspace:
    """The only thing the bridge tools touch."""

    def __init__(
        self,
        root: Path | None = None,
        *,
        read_only: bool | None = None,
        kill_switch: bool | None = None,
        write_allow: tuple[str, ...] | None = None,
        ide_url: str | None = None,
    ) -> None:
        self.root = Path(root or _default_root()).expanduser().resolve()
        if not self.root.is_dir():
            raise BridgeError(f"workspace root is not a directory: {self.root}", "WORKSPACE_MISSING")
        self.scope_root = self.root
        self.project_root: Path | None = None
        self.config_path: Path | None = None
        self.configured_tasks: dict[str, dict[str, Any]] | None = None
        project_config = (os.environ.get("BRIDGE_PROJECT_CONFIG") or "").strip()
        if project_config:
            self._load_project_config(Path(project_config))
        self.read_only = (
            _truthy(os.environ.get("BRIDGE_READ_ONLY"), True) if read_only is None else read_only
        )
        self.kill_switch = (
            _truthy(os.environ.get("BRIDGE_KILL_SWITCH"), False)
            if kill_switch is None
            else kill_switch
        )
        if write_allow is None:
            if self.configured_tasks is not None:
                # An explicit project config authorizes the selected project root.
                write_allow = ()
            else:
                raw = os.environ.get("BRIDGE_WRITE_ALLOW", "mcp-integration-test")
                write_allow = tuple(part.strip() for part in raw.split(",") if part.strip())
        self.write_allow = tuple(write_allow)
        self.ide_url = (ide_url or os.environ.get("BRIDGE_IDE_URL") or "http://127.0.0.1:8787").rstrip("/")
        data_dir = os.environ.get("BRIDGE_DATA_DIR")
        self.data = Path(data_dir).expanduser().resolve() if data_dir else self.root / "data"
        self.data.mkdir(parents=True, exist_ok=True)
        self.audit_path = self.data / "bridge_audit.jsonl"
        self.runs_path = self.data / "bridge_runs.jsonl"
        self.servers_path = self.data / "bridge_servers.json"
        self.started_at = time.time()
        self.max_task_seconds = MAX_TASK_SECONDS

    # -- identity / policy ---------------------------------------------------
    def policy(self) -> dict[str, Any]:
        return {
            "read_only": self.read_only,
            "kill_switch": self.kill_switch,
            "write_allow": list(self.write_allow),
            "workspace_root": str(self.root),
            "project_root": str(self.scope_root),
            "project_config": str(self.config_path) if self.config_path else None,
            "ide_url": self.ide_url,
        }

    def _load_project_config(self, path: Path) -> None:
        """Load the operator-owned project root and approved task list."""
        config_path = path.expanduser().resolve()
        if not config_path.is_file():
            raise BridgeError(
                f"project config is not a file: {config_path}", "PROJECT_CONFIG_MISSING"
            )
        try:
            if config_path.stat().st_size > MAX_CONFIG_BYTES:
                raise BridgeError(
                    f"project config exceeds {MAX_CONFIG_BYTES} bytes",
                    "PROJECT_CONFIG_INVALID",
                )
            data = json.loads(config_path.read_text(encoding="utf-8"))
        except BridgeError:
            raise
        except (OSError, ValueError) as exc:
            raise BridgeError(
                f"cannot read project config: {exc}", "PROJECT_CONFIG_INVALID"
            ) from exc
        if not isinstance(data, dict):
            raise BridgeError("project config must be a JSON object", "PROJECT_CONFIG_INVALID")
        unknown = set(data) - {"project_root", "tasks"}
        if unknown:
            raise BridgeError(
                "unsupported project config keys: " + ", ".join(sorted(unknown)),
                "PROJECT_CONFIG_INVALID",
            )
        raw_root = data.get("project_root")
        if not isinstance(raw_root, str) or not raw_root.strip():
            raise BridgeError(
                "project config needs a non-empty project_root string",
                "PROJECT_CONFIG_INVALID",
            )
        root_path = Path(raw_root).expanduser()
        if not root_path.is_absolute():
            root_path = config_path.parent / root_path
        project_root = root_path.resolve()
        if not project_root.is_dir():
            raise BridgeError(
                f"project_root is not a directory: {project_root}", "PROJECT_CONFIG_INVALID"
            )
        if not project_root.is_relative_to(self.root):
            raise BridgeError(
                "project_root must resolve inside BRIDGE_WORKSPACE",
                "PROJECT_CONFIG_INVALID",
            )

        tasks_raw = data.get("tasks", {})
        if not isinstance(tasks_raw, dict):
            raise BridgeError("project config tasks must be an object", "PROJECT_CONFIG_INVALID")
        configured: dict[str, dict[str, Any]] = {}
        allowed_task_keys = {"argv", "cwd", "timeout_seconds", "kind", "description"}
        for name, spec in tasks_raw.items():
            if not isinstance(name, str) or not name.strip() or name != name.strip():
                raise BridgeError(
                    "task names must be non-empty strings without outer whitespace",
                    "PROJECT_CONFIG_INVALID",
                )
            if not isinstance(spec, dict):
                raise BridgeError(
                    f"task {name!r} must be an object", "PROJECT_CONFIG_INVALID"
                )
            bad_keys = set(spec) - allowed_task_keys
            if bad_keys:
                raise BridgeError(
                    f"task {name!r} has unsupported keys: " + ", ".join(sorted(bad_keys)),
                    "PROJECT_CONFIG_INVALID",
                )
            argv = spec.get("argv")
            if (
                not isinstance(argv, list)
                or not argv
                or not all(isinstance(arg, str) and arg for arg in argv)
            ):
                raise BridgeError(
                    f"task {name!r} needs a non-empty argv list of strings",
                    "PROJECT_CONFIG_INVALID",
                )
            raw_cwd = spec.get("cwd", ".")
            if not isinstance(raw_cwd, str) or not raw_cwd.strip():
                raise BridgeError(
                    f"task {name!r} cwd must be a non-empty string",
                    "PROJECT_CONFIG_INVALID",
                )
            cwd_path = Path(raw_cwd).expanduser()
            if not cwd_path.is_absolute():
                cwd_path = project_root / cwd_path
            cwd = cwd_path.resolve()
            if not cwd.is_relative_to(project_root):
                raise BridgeError(
                    f"task {name!r} cwd escapes project_root", "PROJECT_CONFIG_INVALID"
                )
            if not cwd.is_dir():
                raise BridgeError(
                    f"task {name!r} cwd is not a directory: {cwd}",
                    "PROJECT_CONFIG_INVALID",
                )
            timeout = spec.get("timeout_seconds", 120)
            if (
                isinstance(timeout, bool)
                or not isinstance(timeout, (int, float))
                or timeout <= 0
            ):
                raise BridgeError(
                    f"task {name!r} timeout_seconds must be a positive number",
                    "PROJECT_CONFIG_INVALID",
                )
            timeout = max(1, min(int(timeout), MAX_TASK_SECONDS))
            kind = spec.get("kind", "configured")
            if not isinstance(kind, str) or not kind.strip():
                raise BridgeError(
                    f"task {name!r} kind must be a non-empty string",
                    "PROJECT_CONFIG_INVALID",
                )
            description = spec.get("description", "")
            if not isinstance(description, str):
                raise BridgeError(
                    f"task {name!r} description must be a string",
                    "PROJECT_CONFIG_INVALID",
                )
            configured[name] = {
                "kind": kind,
                "argv": list(argv),
                "cwd": cwd,
                "timeout_seconds": timeout,
                "description": description,
            }
        self.project_root = project_root
        self.scope_root = project_root
        self.config_path = config_path
        self.configured_tasks = configured

    def _audit(self, tool: str, verdict: str, details: dict[str, Any] | None = None) -> None:
        record = {
            "at": utc_now(),
            "tool": tool,
            "verdict": verdict,
            "details": details or {},
            "pid": os.getpid(),
        }
        try:
            with self.audit_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, sort_keys=True) + "\n")
        except OSError:
            pass

    def _require_live(self, tool: str, *, write: bool) -> None:
        if self.kill_switch:
            self._audit(tool, "DENY", {"code": "KILL_SWITCH"})
            raise BridgeError("bridge kill switch is engaged; nothing was run", "KILL_SWITCH")
        if write and self.read_only:
            self._audit(tool, "DENY", {"code": "READ_ONLY"})
            raise BridgeError(
                "the bridge is in read-only mode; start it with BRIDGE_READ_ONLY=false to write",
                "READ_ONLY",
            )

    def _require_approval(self, tool: str, approve: bool, target: str) -> None:
        if not approve:
            self._audit(tool, "DENY", {"code": "APPROVAL_REQUIRED", "target": target})
            raise BridgeError(
                f"{tool} changes the machine; repeat the call with approve=true to allow {target}",
                "APPROVAL_REQUIRED",
            )
        self._audit(tool, "ALLOW", {"target": target})

    # -- path scoping --------------------------------------------------------
    def resolve(self, raw: str | None) -> Path:
        """Resolve ``raw`` inside the workspace root, or refuse."""
        if raw is None or not str(raw).strip():
            return self.scope_root
        text = str(raw)
        if "\x00" in text:
            raise BridgeError("path contains a NUL byte", "PATH_DENIED")
        candidate = Path(text).expanduser()
        target = candidate if candidate.is_absolute() else self.scope_root / candidate
        resolved = target.resolve()
        if not resolved.is_relative_to(self.scope_root):
            raise BridgeError("path escapes the authorized project root", "PATH_DENIED")
        if self.config_path is not None and resolved == self.config_path:
            raise BridgeError("path is protected (operator project config)", "PATH_DENIED")
        rel = resolved.relative_to(self.scope_root).parts
        if is_protected(rel):
            raise BridgeError("path is protected (secret or VCS/build directory)", "PATH_DENIED")
        return resolved

    def relative(self, path: Path) -> str:
        rel = path.relative_to(self.scope_root)
        return "." if str(rel) == "." else rel.as_posix()

    def _require_write_scope(self, tool: str, path: Path, approve: bool) -> None:
        self._require_live(tool, write=True)
        rel = path.relative_to(self.scope_root).parts
        if not rel:
            raise BridgeError("refusing to write the workspace root", "PATH_DENIED")
        if self.write_allow and rel[0] not in self.write_allow:
            self._audit(tool, "DENY", {"code": "WRITE_SCOPE", "path": str(rel[0])})
            raise BridgeError(
                "writes are limited to: " + ", ".join(self.write_allow),
                "WRITE_SCOPE",
            )
        self._require_approval(tool, approve, self.relative(path))

    # -- read-only tools -----------------------------------------------------
    def read_file(self, path: str) -> dict[str, Any]:
        self._require_live("ide_read_file", write=False)
        target = self.resolve(path)
        if not target.is_file():
            raise BridgeError(f"not a file: {self.relative(target)}", "NOT_A_FILE")
        size = target.stat().st_size
        # Hash the whole file in one streamed pass, but hand the client only the
        # capped prefix. Hashing just the prefix made sha256 wrong for any file
        # larger than MAX_READ_BYTES while still reporting the full byte count.
        digest = hashlib.sha256()
        prefix = b""
        with target.open("rb") as handle:
            for chunk in iter(lambda: handle.read(MAX_READ_BYTES), b""):
                digest.update(chunk)
                if len(prefix) < MAX_READ_BYTES:
                    prefix += chunk
        blob = prefix[:MAX_READ_BYTES]
        truncated = size > MAX_READ_BYTES
        try:
            text = blob.decode("utf-8")
        except UnicodeDecodeError:
            raise BridgeError(
                f"{self.relative(target)} is not UTF-8 text (binary file, {size} bytes)",
                "BINARY_FILE",
            ) from None
        result = {
            "path": self.relative(target),
            "absolute_path": str(target),
            "bytes": size,
            "lines": text.count("\n") + (0 if text.endswith("\n") else 1 if text else 0),
            "sha256": digest.hexdigest(),
            "truncated": truncated,
            "content": text,
            "read_at": utc_now(),
        }
        self._audit("ide_read_file", "ALLOW", {"path": result["path"], "bytes": size})
        return result

    def list_files(self, directory: str | None = None, depth: int = 1) -> dict[str, Any]:
        self._require_live("ide_list_files", write=False)
        base = self.resolve(directory)
        if not base.is_dir():
            raise BridgeError(f"not a directory: {self.relative(base)}", "NOT_A_DIRECTORY")
        limit = max(0, min(int(depth), MAX_TREE_DEPTH))
        entries: list[dict[str, Any]] = []
        queue: list[tuple[Path, int]] = [(base, 0)]
        while queue and len(entries) < MAX_TREE_ENTRIES:
            current, level = queue.pop(0)
            try:
                children = sorted(current.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
            except OSError as exc:
                entries.append({"path": self.relative(current), "error": str(exc)[:200]})
                continue
            for child in children:
                if child.is_symlink():
                    entries.append({"path": self.relative(child), "type": "link", "skipped": True})
                    continue
                rel_parts = child.relative_to(self.scope_root).parts
                if child.is_dir() and child.name.lower() in SKIP_DIRS:
                    entries.append({"path": self.relative(child), "type": "dir", "skipped": True})
                    continue
                if child.is_file() and is_protected(rel_parts):
                    entries.append({"path": self.relative(child), "type": "file", "skipped": True})
                    continue
                if child.is_dir():
                    entries.append({"path": self.relative(child), "type": "dir"})
                    if level < limit:
                        queue.append((child, level + 1))
                else:
                    try:
                        size = child.stat().st_size
                    except OSError:
                        size = None
                    entries.append({"path": self.relative(child), "type": "file", "bytes": size})
        return {
            "directory": self.relative(base),
            "depth": limit,
            "count": len(entries),
            "truncated": len(entries) >= MAX_TREE_ENTRIES,
            "entries": entries,
        }

    def list_projects(self) -> dict[str, Any]:
        self._require_live("ide_list_projects", write=False)
        projects: list[dict[str, Any]] = []
        for child in sorted(self.scope_root.iterdir(), key=lambda p: p.name.lower()):
            if not child.is_dir() or child.name.startswith(".") or child.name.lower() in SKIP_DIRS:
                continue
            markers = [marker for marker in PROJECT_MARKERS if (child / marker).exists()]
            markers.extend(path.name for pattern in ("*.cabal", "*.csproj", "*.fsproj") for path in child.glob(pattern))
            if not markers:
                continue
            kind = "unknown"
            if "package.json" in markers and "electron.vite.config.ts" in _names(child):
                kind = "electron"
            elif "package.json" in markers:
                kind = "node"
            elif "pyproject.toml" in markers:
                kind = "python"
            elif "Cargo.toml" in markers:
                kind = "rust"
            elif "go.mod" in markers:
                kind = "go"
            elif "index.html" in markers:
                kind = "static-web"
            projects.append(
                {
                    "name": child.name,
                    "path": child.name,
                    "kind": kind,
                    "markers": markers,
                    "git": (child / ".git").exists(),
                    "last_modified": datetime.fromtimestamp(
                        child.stat().st_mtime, UTC
                    ).isoformat(timespec="seconds"),
                }
            )
        return {
            "workspace": str(self.root),
            "project_root": str(self.scope_root),
            "count": len(projects),
            "projects": projects,
        }

    def detect_languages(self, project: str | None = None) -> dict[str, Any]:
        self._require_live("ide_detect_languages", write=False)
        base = self.resolve(project)
        if not base.is_dir():
            raise BridgeError(f"not a directory: {self.relative(base)}", "NOT_A_DIRECTORY")
        counts: dict[str, int] = {}
        seen = 0
        for current, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS and not d.startswith(".")]
            for name in files:
                path = Path(current) / name
                if is_protected(path.relative_to(self.scope_root).parts):
                    continue
                seen += 1
                language = LANGUAGE_SUFFIXES.get(path.suffix.lower())
                if language:
                    counts[language] = counts.get(language, 0) + 1
        markers = [name for name in ("pyproject.toml", "package.json", "Cargo.toml", "go.mod", "CMakeLists.txt", "Makefile", "composer.json", "Gemfile", "pom.xml", "build.gradle", "build.gradle.kts", ".sln") if (base / name).exists()]
        markers.extend(name for name in ("Package.swift", "pubspec.yaml", "mix.exs", "Project.toml", "stack.yaml") if (base / name).exists())
        markers.extend(path.name for pattern in ("*.cabal", "*.csproj", "*.fsproj") for path in base.glob(pattern))
        runtimes = {name: shutil.which(binary) for name, binary in (("Python", "python3"), ("Node.js", "node"), ("Deno", "deno"), ("Bun", "bun"), ("Go", "go"), ("Rust", "cargo"), ("C/C++", "gcc"), ("Java", "java"), (".NET", "dotnet"), ("PHP", "php"), ("Ruby", "ruby"), ("Swift", "swift"), ("Kotlin", "kotlinc"), ("Dart", "dart"))}
        return {"project": self.relative(base), "files_scanned": seen, "languages": [{"name": key, "files": counts[key]} for key in sorted(counts)], "project_markers": markers, "runtimes": runtimes, "observed_at": utc_now()}

    def search(self, query: str, directory: str | None = None, limit: int = 100) -> dict[str, Any]:
        self._require_live("ide_search", write=False)
        if not query:
            raise BridgeError("query must not be empty", "INVALID_QUERY")
        base = self.resolve(directory)
        if not base.is_dir():
            raise BridgeError(f"not a directory: {self.relative(base)}", "NOT_A_DIRECTORY")
        cap = max(1, min(int(limit), 500))
        matches: list[dict[str, Any]] = []
        scanned = 0
        for current, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS and not d.startswith(".")]
            for name in sorted(files):
                path = Path(current) / name
                if is_protected(path.relative_to(self.scope_root).parts):
                    continue
                # os.walk does not follow directory symlinks, but a file symlink
                # is read: resolve it so search cannot read outside the root.
                if path.is_symlink():
                    try:
                        if not path.resolve().is_relative_to(self.scope_root):
                            continue
                    except OSError:
                        continue
                scanned += 1
                try:
                    if path.stat().st_size > MAX_READ_BYTES:
                        continue
                    lines = path.read_text(encoding="utf-8").splitlines()
                except (OSError, UnicodeError):
                    continue
                for number, line in enumerate(lines, 1):
                    if query.casefold() in line.casefold():
                        matches.append({"path": self.relative(path), "line": number, "text": line[:500]})
                        if len(matches) >= cap:
                            return {"query": query, "directory": self.relative(base), "files_scanned": scanned, "truncated": True, "matches": matches}
        return {"query": query, "directory": self.relative(base), "files_scanned": scanned, "truncated": False, "matches": matches}

    def system_status(self) -> dict[str, Any]:
        self._require_live("system_status", write=False)
        load = os.getloadavg() if hasattr(os, "getloadavg") else (None, None, None)
        usage = shutil.disk_usage(self.scope_root)
        memory: dict[str, Any] = {}
        try:
            info: dict[str, int] = {}
            for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                key, _, rest = line.partition(":")
                value = rest.strip().split(" ")[0]
                if value.isdigit():
                    info[key] = int(value)
            total, available = info.get("MemTotal"), info.get("MemAvailable")
            if total and available:
                memory = {
                    "total_mb": round(total / 1024),
                    "available_mb": round(available / 1024),
                    "used_percent": round(100 * (total - available) / total, 1),
                }
        except OSError:
            memory = {}
        return {
            "os": platform.platform(),
            "distribution": _distribution(),
            "kernel": platform.release(),
            "machine": platform.machine(),
            "hostname": platform.node(),
            "user": os.environ.get("USER") or os.environ.get("LOGNAME"),
            "python": platform.python_version(),
            "python_executable": sys.executable,
            "node": _first_line(["node", "--version"]),
            "git": _first_line(["git", "--version"]),
            "workspace_root": str(self.root),
            "project_root": str(self.scope_root),
            "disk": {
                "total_gb": round(usage.total / 1024**3, 1),
                "free_gb": round(usage.free / 1024**3, 1),
                "used_percent": round(100 * usage.used / usage.total, 1),
            },
            "memory": memory,
            "load": {"1m": load[0], "5m": load[1], "15m": load[2]},
            "uptime_seconds": round(time.time() - self.started_at, 1),
            "policy": self.policy(),
            "observed_at": utc_now(),
        }

    def ide_status(self) -> dict[str, Any]:
        self._require_live("ide_status", write=False)
        result: dict[str, Any] = {"url": self.ide_url, "reachable": False}
        payload, error = self._http_json(f"{self.ide_url}/api/health", timeout=2.5)
        if payload is None:
            result["error"] = error
            result["hint"] = "start it with ./scripts/run_ide.sh (127.0.0.1:8787)"
            return result
        result.update(
            {
                "reachable": True,
                "version": payload.get("version"),
                "mode": payload.get("mode"),
                "simulated": payload.get("simulated"),
                "policy": payload.get("policy"),
                "bridge": payload.get("bridge"),
                "features": payload.get("features"),
                "repo_root": payload.get("repo_root"),
            }
        )
        return result

    def service_status(self, service_id: str) -> dict[str, Any]:
        """Probe a loopback service; refuse anything that is not loopback."""
        self._require_live("service_status", write=False)
        raw = str(service_id or "").strip()
        parsed = urlsplit(raw)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in {"http", "https"}:
            return {
                "service_id": raw,
                "status": "rejected",
                "source": "policy",
                "reason": "only http(s) loopback services can be probed",
            }
        if host not in LOOPBACK_HOSTS:
            self._audit("service_status", "DENY", {"code": "NON_LOOPBACK", "host": host})
            return {
                "service_id": raw,
                "status": "rejected",
                "source": "policy",
                "reason": "only loopback hosts are allowed",
            }
        result: dict[str, Any] = {"service_id": raw}
        result.update(self._http_probe(raw, timeout=2.5))
        result["observed_at"] = utc_now()
        return result

    def lm_studio_models(self) -> dict[str, Any]:
        self._require_live("lm_studio_models", write=False)
        base = os.environ.get("BRIDGE_LM_STUDIO_URL", "http://127.0.0.1:1234/v1").rstrip("/")
        payload, error = self._http_json(f"{base}/models", timeout=2.5)
        if payload is None:
            return {"base_url": base, "status": "unavailable", "error": error}
        models = [
            item.get("id")
            for item in payload.get("data", [])
            if isinstance(item, dict) and item.get("id")
        ]
        return {"base_url": base, "status": "ok", "count": len(models), "models": models}

    def git_status(self, project: str | None = None) -> dict[str, Any]:
        self._require_live("ide_git_status", write=False)
        cwd = self.resolve(project)
        if not (cwd / ".git").exists():
            raise BridgeError(f"{self.relative(cwd)} is not a git repository", "NOT_A_REPO")
        status = self._git(["status", "--porcelain=v1", "--branch"], cwd)
        files = [line for line in status.splitlines() if line.strip()]
        head = files[0] if files and files[0].startswith("##") else None
        return {
            "project": self.relative(cwd),
            "branch": head[3:] if head else None,
            "clean": len(files) - (1 if head else 0) == 0,
            "changed": len(files) - (1 if head else 0),
            "entries": files[1:] if head else files,
            "observed_at": utc_now(),
        }

    def git_diff(self, project: str | None = None, path: str | None = None) -> dict[str, Any]:
        self._require_live("ide_git_diff", write=False)
        cwd = self.resolve(project)
        if not (cwd / ".git").exists():
            raise BridgeError(f"{self.relative(cwd)} is not a git repository", "NOT_A_REPO")
        args = ["diff", "--no-color", "--stat", "--patch"]
        if path:
            # git runs inside the project directory, so the pathspec has to be
            # relative to that directory, not to the workspace root.
            target = self.resolve(Path(project or ".") / path)
            if not target.is_relative_to(cwd):
                raise BridgeError("diff path must stay inside the project", "PATH_DENIED")
            args += ["--", target.relative_to(cwd).as_posix()]
        diff = self._git(args, cwd)
        truncated = len(diff) > MAX_OUTPUT_CHARS
        return {
            "project": self.relative(cwd),
            "bytes": len(diff),
            "truncated": truncated,
            "diff": diff[:MAX_OUTPUT_CHARS],
            "observed_at": utc_now(),
        }

    def list_tasks(self, project: str | None = None) -> dict[str, Any]:
        self._require_live("ide_list_tasks", write=False)
        base = self.resolve(project)
        if not base.is_dir():
            raise BridgeError(f"not a directory: {self.relative(base)}", "NOT_A_DIRECTORY")
        tasks = self._discover(base)
        return {
            "project": self.relative(base),
            "count": len(tasks),
            "tasks": [
                {
                    "name": name,
                    "kind": spec["kind"],
                    "command": " ".join(shlex.quote(a) for a in spec["argv"]),
                    "cwd": self.relative(Path(spec.get("cwd", base))),
                    "timeout_seconds": spec.get("timeout_seconds"),
                }
                for name, spec in sorted(tasks.items())
            ],
        }

    def read_output(self, run_id: str) -> dict[str, Any]:
        self._require_live("ide_read_output", write=False)
        wanted = str(run_id or "").strip()
        if not wanted:
            raise BridgeError("run_id is required", "INVALID_ARGUMENT")
        for line in reversed(self._read_lines(self.runs_path)):
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if record.get("run_id") != wanted:
                continue
            if record.get("kind") == "server":
                log_path = self.data / "servers" / f"{wanted}.log"
                tail = ""
                if log_path.is_file():
                    with log_path.open("r", encoding="utf-8", errors="replace") as handle:
                        tail = handle.read()[-MAX_OUTPUT_CHARS:]
                record = dict(record)
                record["log"] = tail
            return record
        raise BridgeError(f"unknown run_id: {wanted}", "RUN_NOT_FOUND")

    # -- write / execute tools ----------------------------------------------
    def _ensure_parent_dirs(self, target: Path) -> None:
        """Create missing parents one at a time and re-check every created path."""
        missing: list[Path] = []
        current = target.parent
        while not current.exists():
            if current.is_symlink():
                raise BridgeError("parent path contains a broken symlink", "PATH_DENIED")
            missing.append(current)
            if current == self.scope_root or current.parent == current:
                break
            current = current.parent
        if not current.is_dir():
            raise BridgeError(
                f"parent is not a directory: {self.relative(current)}", "NOT_A_DIRECTORY"
            )
        resolved_current = current.resolve()
        if not resolved_current.is_relative_to(self.scope_root):
            raise BridgeError(
                "parent directory escapes the authorized project root", "PATH_DENIED"
            )
        for directory in reversed(missing):
            try:
                directory.mkdir()
            except FileExistsError:
                pass
            except OSError as exc:
                raise BridgeError(f"cannot create parent directory: {exc}", "WRITE_FAILED") from exc
            resolved = directory.resolve()
            if not resolved.is_relative_to(self.scope_root):
                raise BridgeError(
                    "parent directory escapes the authorized project root", "PATH_DENIED"
                )
            if not resolved.is_dir():
                raise BridgeError(
                    f"parent is not a directory: {self.relative(resolved)}", "NOT_A_DIRECTORY"
                )
            if is_protected(resolved.relative_to(self.scope_root).parts):
                raise BridgeError(
                    "path is protected (secret or VCS/build directory)", "PATH_DENIED"
                )

    def write_file(self, path: str, content: str, *, approve: bool) -> dict[str, Any]:
        target = self.resolve(path)
        self._require_write_scope("ide_write_file", target, approve)
        blob = str(content).encode("utf-8")
        if len(blob) > MAX_WRITE_BYTES:
            raise BridgeError(f"content exceeds {MAX_WRITE_BYTES} bytes", "TOO_LARGE")
        if target.exists() and target.is_dir():
            raise BridgeError(f"{self.relative(target)} is a directory", "IS_A_DIRECTORY")
        self._ensure_parent_dirs(target)
        target = self.resolve(self.relative(target))
        if target.exists() and target.is_dir():
            raise BridgeError(f"{self.relative(target)} is a directory", "IS_A_DIRECTORY")
        created = not target.exists()
        before = target.read_text(encoding="utf-8", errors="replace") if not created else ""
        tmp_name: str | None = None
        try:
            fd, tmp_name = tempfile.mkstemp(
                dir=str(target.parent), prefix=".bridge-", suffix=".tmp"
            )
            with os.fdopen(fd, "wb") as handle:
                handle.write(blob)
                handle.flush()
                os.fsync(handle.fileno())
            if not created:
                try:
                    os.chmod(tmp_name, stat.S_IMODE(target.stat().st_mode))
                except OSError:
                    pass
            os.replace(tmp_name, target)
            tmp_name = None
        except OSError as exc:
            raise BridgeError(f"write failed: {exc}", "WRITE_FAILED") from exc
        finally:
            if tmp_name is not None:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
        self._audit(
            "ide_write_file",
            "ALLOW",
            {"path": self.relative(target), "bytes": len(blob), "created": created},
        )
        return {
            "status": "written",
            "success": True,
            "path": self.relative(target),
            "project_root": str(self.scope_root),
            "absolute_path": str(target),
            "bytes": len(blob),
            "created": created,
            "sha256": hashlib.sha256(blob).hexdigest(),
            "lines_before": before.count("\n"),
            "lines_after": str(content).count("\n"),
            "written_at": utc_now(),
        }

    def run_task(
        self,
        *,
        project: str | None,
        task: str,
        approve: bool,
        timeout_seconds: int = 120,
    ) -> dict[str, Any]:
        cwd = self.resolve(project)
        if not cwd.is_dir():
            raise BridgeError(f"not a directory: {self.relative(cwd)}", "NOT_A_DIRECTORY")
        self._require_live("ide_run_task", write=True)
        tasks = self._discover(cwd)
        if task not in tasks:
            raise BridgeError(
                f"unknown task {task!r}; available: " + (", ".join(sorted(tasks)) or "none"),
                "TASK_NOT_FOUND",
            )
        spec = tasks[task]
        task_cwd = Path(spec.get("cwd", cwd)).resolve()
        if not task_cwd.is_relative_to(self.scope_root):
            raise BridgeError(
                "task working directory escapes the authorized project root", "PATH_DENIED"
            )
        if not task_cwd.is_dir():
            raise BridgeError(
                f"task working directory is not a directory: {self.relative(task_cwd)}",
                "NOT_A_DIRECTORY",
            )
        self._require_write_scope("ide_run_task", task_cwd / "placeholder", approve)
        budget = max(1, min(int(timeout_seconds or 120), self.max_task_seconds))
        configured_timeout = spec.get("timeout_seconds")
        if configured_timeout:
            budget = min(budget, int(configured_timeout))
        record = self._execute(
            spec["argv"],
            cwd=task_cwd,
            timeout=budget,
            label=f"{self.relative(task_cwd)}:{task}",
            tool="ide_run_task",
            kind="task",
            task=task,
        )
        record["ok"] = record["status"] == "completed" and record["exit_code"] == 0
        return record

    def start_server(
        self,
        *,
        project: str | None,
        task: str,
        approve: bool,
        port: int | None = None,
    ) -> dict[str, Any]:
        cwd = self.resolve(project)
        if not cwd.is_dir():
            raise BridgeError(f"not a directory: {self.relative(cwd)}", "NOT_A_DIRECTORY")
        self._require_live("ide_start_server", write=True)
        self._require_write_scope("ide_start_server", cwd / "placeholder", approve)
        tasks = self._discover(cwd)
        if task not in tasks:
            raise BridgeError(
                f"unknown task {task!r}; available: " + (", ".join(sorted(tasks)) or "none"),
                "TASK_NOT_FOUND",
            )
        spec = tasks[task]
        task_cwd = Path(spec.get("cwd", cwd)).resolve()
        if not task_cwd.is_relative_to(self.scope_root) or not task_cwd.is_dir():
            raise BridgeError(
                "task working directory escapes the authorized project root", "PATH_DENIED"
            )
        run_id = f"run-{int(time.time())}-{os.urandom(3).hex()}"
        logs = self.data / "servers"
        logs.mkdir(parents=True, exist_ok=True)
        log_path = logs / f"{run_id}.log"
        handle = log_path.open("wb")
        try:
            process = subprocess.Popen(  # noqa: S603 - argv comes from operator config or task discovery
                spec["argv"],
                cwd=str(task_cwd),
                env=self._child_env(),
                stdin=subprocess.DEVNULL,
                stdout=handle,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        finally:
            handle.close()
        record = {
            "run_id": run_id,
            "kind": "server",
            "task": task,
            "label": f"{self.relative(task_cwd)}:{task}",
            "command": spec["argv"],
            "cwd": self.relative(task_cwd),
            "pid": process.pid,
            "port": int(port) if port else None,
            "log_path": str(log_path),
            "started_at": utc_now(),
        }
        self._append(self.runs_path, record)
        servers = self._read_servers()
        servers.append(record)
        self._write_servers(servers)
        self._audit("ide_start_server", "ALLOW", {"run_id": run_id, "pid": process.pid})
        time.sleep(0.4)
        alive = process.poll() is None
        return {
            **record,
            "status": "started" if alive else "exited",
            "exit_code": None if alive else process.returncode,
        }

    def stop_server(self, *, pid: int, approve: bool) -> dict[str, Any]:
        self._require_live("ide_stop_server", write=True)
        self._require_approval("ide_stop_server", approve, f"pid {pid}")
        if pid in {os.getpid(), os.getppid()}:
            raise BridgeError("refusing to stop the bridge itself", "PID_DENIED")
        servers = self._read_servers()
        match = next((item for item in servers if int(item.get("pid", -1)) == int(pid)), None)
        if match is None:
            raise BridgeError(
                f"pid {pid} was not started by this bridge; refusing to signal it",
                "PID_NOT_TRACKED",
            )
        try:
            process_group = os.getpgid(int(pid))
        except ProcessLookupError:
            return {"pid": pid, "status": "already_stopped", "observed_at": utc_now()}
        if process_group != int(pid):
            raise BridgeError("refusing to signal a process group it does not own", "PID_DENIED")
        os.killpg(process_group, signal.SIGTERM)
        for _ in range(50):
            try:
                os.kill(int(pid), 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            os.killpg(process_group, signal.SIGKILL)
        self._write_servers([item for item in servers if int(item.get("pid", -1)) != int(pid)])
        self._audit("ide_stop_server", "ALLOW", {"pid": pid})
        return {"pid": pid, "status": "stopped", "observed_at": utc_now()}

    # -- internals -----------------------------------------------------------
    def _child_env(self) -> dict[str, str]:
        env = {key: os.environ[key] for key in CHILD_ENV_KEYS if key in os.environ}
        env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
        env["BRIDGE_MODE"] = "live"
        return env

    def _discover(self, base: Path) -> dict[str, dict[str, Any]]:
        if self.configured_tasks is not None:
            return {name: dict(spec) for name, spec in self.configured_tasks.items()}
        tasks: dict[str, dict[str, Any]] = {}
        package = base / "package.json"
        if package.is_file():
            try:
                manifest = json.loads(package.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                manifest = {}
            for name, body in sorted((manifest.get("scripts") or {}).items()):
                if isinstance(body, str) and name:
                    tasks[f"npm:{name}"] = {
                        "kind": "npm",
                        "argv": ["npm", "run", name],
                        "description": body[:200],
                    }
        makefile = base / "Makefile"
        if makefile.is_file():
            try:
                text = makefile.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            for line in text.splitlines():
                match = re.match(r"^([A-Za-z0-9][A-Za-z0-9_.-]*):(?!=)", line)
                if match:
                    target = match.group(1)
                    tasks[f"make:{target}"] = {"kind": "make", "argv": ["make", target]}
        if any((base / name).is_dir() for name in ("tests", "test")) or (
            base / "pyproject.toml"
        ).is_file():
            tasks["pytest"] = {"kind": "python", "argv": [*self._python(base), "-m", "pytest", "-q"]}
        if (base / "pyproject.toml").is_file():
            tasks["compile"] = {
                "kind": "python",
                "argv": [*self._python(base), "-m", "compileall", "-q", "."],
            }
        if (base / "Cargo.toml").is_file():
            tasks.update({"cargo:test": {"kind": "rust", "argv": ["cargo", "test"]}, "cargo:check": {"kind": "rust", "argv": ["cargo", "check"]}, "cargo:build": {"kind": "rust", "argv": ["cargo", "build"]}})
        if (base / "go.mod").is_file():
            tasks.update({"go:test": {"kind": "go", "argv": ["go", "test", "./..."]}, "go:build": {"kind": "go", "argv": ["go", "build", "./..."]}, "go:vet": {"kind": "go", "argv": ["go", "vet", "./..."]}})
        if (base / "CMakeLists.txt").is_file():
            tasks["cmake:configure"] = {"kind": "cmake", "argv": ["cmake", "-S", ".", "-B", "build"]}
        if (base / "composer.json").is_file():
            tasks["composer:test"] = {"kind": "php", "argv": ["composer", "test"]}
        if (base / "Gemfile").is_file():
            tasks["ruby:test"] = {"kind": "ruby", "argv": ["bundle", "exec", "rake", "test"]}
        if (base / "pom.xml").is_file():
            tasks.update({"maven:test": {"kind": "java", "argv": ["mvn", "test"]}, "maven:package": {"kind": "java", "argv": ["mvn", "package"]}})
        if (base / "build.gradle").is_file() or (base / "build.gradle.kts").is_file():
            gradle = "./gradlew" if (base / "gradlew").is_file() else "gradle"
            tasks.update({"gradle:test": {"kind": "jvm", "argv": [gradle, "test"]}, "gradle:build": {"kind": "jvm", "argv": [gradle, "build"]}})
        if any(base.glob("*.sln")) or any(base.glob("*.csproj")):
            tasks.update({"dotnet:test": {"kind": "dotnet", "argv": ["dotnet", "test"]}, "dotnet:build": {"kind": "dotnet", "argv": ["dotnet", "build"]}})
        if (base / "Package.swift").is_file():
            tasks.update({"swift:test": {"kind": "swift", "argv": ["swift", "test"]}, "swift:build": {"kind": "swift", "argv": ["swift", "build"]}})
        if (base / "pubspec.yaml").is_file():
            tasks.update({"dart:analyze": {"kind": "dart", "argv": ["dart", "analyze"]}, "dart:test": {"kind": "dart", "argv": ["dart", "test"]}})
        if (base / "mix.exs").is_file():
            tasks.update({"mix:test": {"kind": "elixir", "argv": ["mix", "test"]}, "mix:compile": {"kind": "elixir", "argv": ["mix", "compile"]}})
        if (base / "Project.toml").is_file():
            tasks["julia:test"] = {"kind": "julia", "argv": ["julia", "--project", "-e", "using Pkg; Pkg.test()"]}
        if any(base.glob("*.cabal")):
            tasks["cabal:test"] = {"kind": "haskell", "argv": ["cabal", "test"]}
        if (base / "stack.yaml").is_file():
            tasks["stack:test"] = {"kind": "haskell", "argv": ["stack", "test"]}
        if (base / "artisan").is_file():
            tasks["laravel:test"] = {"kind": "php", "argv": ["php", "artisan", "test"]}
        scripts_dir = base / "scripts"
        if scripts_dir.is_dir():
            for script in sorted(scripts_dir.glob("*.sh"))[:20]:
                tasks[f"script:{script.stem}"] = {"kind": "script", "argv": ["bash", script.name]}
        return tasks

    def _python(self, base: Path) -> list[str]:
        for candidate in (
            base / ".venv" / "bin" / "python",
            self.scope_root / ".venv" / "bin" / "python",
            self.root / ".venv" / "bin" / "python",
        ):
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return [str(candidate)]
        return [sys.executable or "python3"]

    def _execute(
        self,
        argv: list[str],
        *,
        cwd: Path,
        timeout: int,
        label: str,
        tool: str,
        kind: str,
        task: str | None = None,
    ) -> dict[str, Any]:
        run_id = f"run-{int(time.time())}-{os.urandom(3).hex()}"
        started = time.perf_counter()
        status = "completed"
        exit_code: int | None = None
        stdout_text = ""
        stderr_text = ""
        stdout_size = 0
        stderr_size = 0
        stdout_truncated = False
        stderr_truncated = False
        with tempfile.TemporaryFile() as out_file, tempfile.TemporaryFile() as err_file:
            try:
                process = subprocess.Popen(  # noqa: S603 - argv comes from operator config or fixed discovery
                    argv,
                    cwd=str(cwd),
                    env=self._child_env(),
                    stdin=subprocess.DEVNULL,
                    stdout=out_file,
                    stderr=err_file,
                    start_new_session=True,
                )
            except FileNotFoundError as exc:
                status = "command_missing"
                stderr_text = str(exc)
                process = None
            except OSError as exc:
                status = "command_failed"
                stderr_text = str(exc)
                process = None
            if process is not None:
                try:
                    exit_code = process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    status = "timed_out"
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
                    exit_code = None
                out_file.seek(0, os.SEEK_END)
                stdout_size = out_file.tell()
                out_file.seek(max(0, stdout_size - MAX_OUTPUT_CHARS * 4))
                decoded = out_file.read().decode("utf-8", "replace")
                stdout_truncated = stdout_size > MAX_OUTPUT_CHARS or len(decoded) > MAX_OUTPUT_CHARS
                stdout_text = decoded[-MAX_OUTPUT_CHARS:]
                err_file.seek(0, os.SEEK_END)
                stderr_size = err_file.tell()
                err_file.seek(max(0, stderr_size - MAX_OUTPUT_CHARS * 4))
                decoded_err = err_file.read().decode("utf-8", "replace")
                stderr_truncated = stderr_size > MAX_OUTPUT_CHARS or len(decoded_err) > MAX_OUTPUT_CHARS
                stderr_text = decoded_err[-MAX_OUTPUT_CHARS:]
            else:
                stdout_size = 0
                stderr_size = len(stderr_text.encode("utf-8"))
        duration_ms = round((time.perf_counter() - started) * 1000, 1)
        record = {
            "run_id": run_id,
            "kind": kind,
            "label": label,
            "task": task,
            "command": argv,
            "cwd": self.relative(cwd),
            "status": status,
            "exit_code": exit_code,
            "timed_out": status == "timed_out",
            "truncated": bool(stdout_truncated or stderr_truncated),
            "stdout_truncated": stdout_truncated,
            "stderr_truncated": stderr_truncated,
            "duration_ms": duration_ms,
            "stdout": stdout_text,
            "stderr": stderr_text,
            "stdout_bytes": stdout_size,
            "stderr_bytes": stderr_size,
            "finished_at": utc_now(),
        }
        self._append(self.runs_path, record)
        self._audit(
            tool,
            "ALLOW",
            {"run_id": run_id, "status": status, "exit_code": exit_code, "label": label},
        )
        return record

    def _git(self, args: list[str], cwd: Path) -> str:
        try:
            completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
                ["git", *args],
                cwd=str(cwd),
                env=self._child_env(),
                capture_output=True,
                text=True,
                timeout=25,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise BridgeError(f"git failed: {exc}", "GIT_FAILED") from exc
        if completed.returncode != 0:
            raise BridgeError(
                f"git {' '.join(args)} failed: {completed.stderr.strip()[:300]}",
                "GIT_FAILED",
            )
        return completed.stdout

    def _http_probe(self, url: str, *, timeout: float) -> dict[str, Any]:
        """Check that a loopback HTTP endpoint answers; the body need not be JSON.

        A response of any status means the service is up, so an HTML page, plain
        text or a 404 is reported as reachable. Only connection-level failures
        (refused, timeout, DNS) count as unreachable.
        """
        host = (urlsplit(url).hostname or "").lower()
        if host not in LOOPBACK_HOSTS:
            return {"status": "rejected", "source": "policy", "reason": "only loopback hosts are allowed"}
        request = Request(
            url,
            headers={"Accept": "application/json, text/html;q=0.9, */*;q=0.8"},
            method="GET",
        )
        try:
            with _LOOPBACK_OPENER.open(request, timeout=timeout) as response:  # noqa: S310 - loopback only
                body = response.read(MAX_READ_BYTES)
                code = int(getattr(response, "status", 200))
                content_type = (response.headers.get("content-type") or "").split(";")[0].strip()
        except HTTPError as exc:
            # The server answered with an error status: it is up, not unreachable.
            body = exc.read(MAX_READ_BYTES) if exc.fp is not None else b""
            code = int(exc.code)
            headers = exc.headers
            content_type = ((headers.get("content-type") if headers else "") or "").split(";")[0].strip()
        except Exception as exc:  # noqa: BLE001 - connection failures are the unreachable case
            return {
                "status": "unreachable",
                "source": "network",
                "error": f"{exc.__class__.__name__}: {exc}"[:300],
            }
        result: dict[str, Any] = {
            "status": "ok" if code < 400 else "error",
            "reachable": True,
            "source": "network",
            "http_status": code,
            "body_bytes": len(body),
        }
        if content_type:
            result["content_type"] = content_type
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            result["payload"] = parsed
        else:
            result["response_format"] = "non-json"
        return result

    def _http_json(self, url: str, *, timeout: float) -> tuple[dict[str, Any] | None, str | None]:
        host = (urlsplit(url).hostname or "").lower()
        if host not in LOOPBACK_HOSTS:
            return None, "refused: only loopback hosts are probed"
        try:
            request = Request(url, headers={"Accept": "application/json"}, method="GET")
            with _LOOPBACK_OPENER.open(request, timeout=timeout) as response:  # noqa: S310 - loopback only
                body = response.read(MAX_READ_BYTES)
            parsed = json.loads(body.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - any failure is reported, not hidden
            return None, f"{exc.__class__.__name__}: {exc}"[:300]
        if not isinstance(parsed, dict):
            return None, "service returned non-object JSON"
        return parsed, None

    def _read_lines(self, path: Path) -> list[str]:
        if not path.is_file():
            return []
        try:
            return path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []

    def _append(self, path: Path, record: dict[str, Any]) -> None:
        try:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, sort_keys=True) + "\n")
        except OSError:
            pass

    def _read_servers(self) -> list[dict[str, Any]]:
        if not self.servers_path.is_file():
            return []
        try:
            parsed = json.loads(self.servers_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [item for item in parsed if isinstance(item, dict)] if isinstance(parsed, list) else []

    def _write_servers(self, servers: list[dict[str, Any]]) -> None:
        try:
            self.servers_path.write_text(json.dumps(servers, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        except OSError:
            pass


def _names(directory: Path) -> set[str]:
    try:
        return {child.name for child in directory.iterdir()}
    except OSError:
        return set()


def _first_line(argv: list[str]) -> str | None:
    try:
        completed = subprocess.run(  # noqa: S603 - fixed argv
            argv,
            capture_output=True,
            text=True,
            timeout=7,
            check=False,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", "/tmp")},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    line = (completed.stdout or completed.stderr or "").strip().splitlines()
    return line[0] if line else None


def _distribution() -> str | None:
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        return None
    return None


__all__ = [
    "BRIDGE_NAME",
    "BridgeError",
    "VERSION",
    "Workspace",
    "is_protected",
    "utc_now",
]
