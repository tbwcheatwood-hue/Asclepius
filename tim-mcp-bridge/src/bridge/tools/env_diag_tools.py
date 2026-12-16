"""Environment, toolchain and dependency diagnostics for the Tim MCP bridge.

Both tools are read-only. ``env_and_toolchain_audit`` compares env key names
only and never reads, stores or returns secret values. External binaries are
optional and missing tools degrade to structured ``available = False`` entries.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from ._common import (
    ToolError,
    clamp_timeout,
    ok,
    relative_to_workspace,
    resolve_workspace_path,
    run_command,
    tool,
    workspace_root,
)

_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PACKAGE_RE = re.compile(r"^[A-Za-z0-9_.@/-]+$")
_ECOSYSTEMS = ("auto", "python", "node", "rust")


def _resolve_env_config_path(raw: str) -> Path:
    """Resolve an env/config path inside the workspace without rejecting .env.

    Unlike ``resolve_workspace_path`` this allows ``.env`` files (needed to read
    their key names) while still rejecting traversal and symlink escapes.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise ToolError("env file path must be a non-empty string", "INVALID_PATH")
    text = raw.strip()
    if "\x00" in text:
        raise ToolError("env file path contains a NUL byte", "PATH_DENIED")
    root = workspace_root().expanduser().resolve()
    candidate = Path(text).expanduser()
    if any(part == ".." for part in candidate.parts):
        raise ToolError("path traversal ('..') is not allowed", "PATH_DENIED")
    target = candidate if candidate.is_absolute() else root / candidate
    try:
        resolved = target.resolve()
    except OSError as exc:
        raise ToolError(f"cannot resolve env path: {exc}", "PATH_DENIED") from exc
    if not resolved.is_relative_to(root):
        raise ToolError("path escapes the workspace root", "PATH_DENIED")
    return resolved


def _read_env_keys(raw_path: str) -> tuple[set[str], bool]:
    """Return only KEY NAMES from a dotenv file; values are discarded."""
    path = _resolve_env_config_path(raw_path)
    if not path.is_file():
        return set(), False
    keys: set[str] = set()
    try:
        if path.stat().st_size > 1_048_576:
            return set(), False
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for raw_line in handle:
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[len("export ") :].strip()
                if "=" not in line:
                    continue
                key = line.split("=", 1)[0].strip()
                if _ENV_KEY_RE.fullmatch(key):
                    keys.add(key)
    except OSError:
        return set(), False
    return keys, True


def _command_version(
    executable: str,
    args: list[str] | None = None,
    *,
    timeout_sec: int = 5,
) -> dict[str, Any]:
    argv = [executable, *(args or ["--version"])]
    result = run_command(argv, timeout_sec=timeout_sec)
    base: dict[str, Any] = {
        "available": False,
        "version": None,
        "executable": executable,
    }
    if result.get("missing"):
        base["reason"] = f"{executable} not found"
        return base
    if result.get("timed_out"):
        base["reason"] = f"{executable} timed out"
        return base
    if result.get("exit_code") != 0:
        reason = (result.get("stderr") or result.get("stdout") or "").strip()[:200]
        base["reason"] = reason or f"{executable} exited {result.get('exit_code')}"
        return base
    lines = [line.strip() for line in (result.get("stdout") or "").splitlines() if line.strip()]
    version = lines[0][:200] if lines else None
    base["available"] = bool(version)
    base["version"] = version
    if not version:
        base["reason"] = f"{executable} produced no version output"
    return base


def _toolchain_report() -> dict[str, Any]:
    python_exe = Path(sys.executable)
    in_venv = sys.prefix != sys.base_prefix or bool(os.environ.get("VIRTUAL_ENV"))
    report: dict[str, Any] = {
        "python": {
            "available": True,
            "executable": str(python_exe),
            "version": sys.version.split()[0],
            "in_venv": in_venv,
            "venv": os.environ.get("VIRTUAL_ENV") or (sys.prefix if in_venv else None),
        },
        "node": _command_version("node"),
        "npm": _command_version("npm"),
        "cargo": _command_version("cargo"),
        "rustc": _command_version("rustc"),
        "gcc": _command_version("gcc"),
        "clang": _command_version("clang"),
        "cuda": {
            "nvcc": _command_version("nvcc"),
            "nvidia_smi": _command_version(
                "nvidia-smi",
                ["--query-gpu=name,driver_version", "--format=csv,noheader"],
            ),
        },
    }
    return report


@tool("read")
def env_and_toolchain_audit(
    env_file: str = ".env",
    example_file: str = ".env.example",
) -> dict[str, Any]:
    """Audit toolchain versions and compare .env key names against .env.example.

    Only key names are compared; values from .env files are never read into the
    result. Missing files or binaries degrade gracefully.
    """
    env_keys, env_exists = _read_env_keys(env_file)
    example_keys, example_exists = _read_env_keys(example_file)
    present_in_env = sorted(env_keys & example_keys)
    missing_from_env = sorted(example_keys - env_keys)
    extra_in_env = sorted(env_keys - example_keys)
    data = {
        "env_file": relative_to_workspace(_resolve_env_config_path(env_file)),
        "example_file": relative_to_workspace(_resolve_env_config_path(example_file)),
        "env_exists": env_exists,
        "example_exists": example_exists,
        "present_in_env": present_in_env,
        "missing_from_env": missing_from_env,
        "extra_in_env": extra_in_env,
        "counts": {
            "env_keys": len(env_keys),
            "example_keys": len(example_keys),
            "present_in_env": len(present_in_env),
            "missing_from_env": len(missing_from_env),
            "extra_in_env": len(extra_in_env),
        },
        "toolchain": _toolchain_report(),
    }
    return ok(data)


def _normalize_package(package: Any) -> str | None:
    if package is None or (isinstance(package, str) and not package.strip()):
        return None
    if not isinstance(package, str) or not _PACKAGE_RE.fullmatch(package.strip()):
        raise ToolError("package must be a valid package name", "INVALID_PACKAGE")
    clean = package.strip()
    if clean.startswith("-"):
        raise ToolError("package must be a valid package name", "INVALID_PACKAGE")
    return clean


def _detect_ecosystem(directory: Path) -> str | None:
    if (directory / "pyproject.toml").is_file() or any(directory.glob("requirements*.txt")):
        return "python"
    if (directory / "package.json").is_file():
        return "node"
    if (directory / "Cargo.toml").is_file():
        return "rust"
    try:
        if any(directory.glob("*.py")):
            return "python"
    except OSError:
        pass
    return None


def _parse_outdated_python(stdout: str, package: str | None) -> list[dict[str, Any]]:
    payload = json.loads(stdout or "[]")
    if not isinstance(payload, list):
        raise ValueError("pip outdated output was not a list")
    outdated: list[dict[str, Any]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("package") or "")
        if not name:
            continue
        if package and name.lower() != package.lower():
            continue
        current = item.get("version")
        latest = item.get("latest_version")
        outdated.append(
            {
                "name": name,
                "current": current,
                "version": current,
                "latest": latest,
                "latest_version": latest,
            }
        )
    return outdated


def _run_python_outdated(
    directory: Path, package: str | None, timeout: float
) -> tuple[dict[str, Any], bool]:
    argv = [sys.executable, "-m", "pip", "list", "--outdated", "--format=json"]
    result = run_command(argv, cwd=directory, timeout_sec=timeout)
    base: dict[str, Any] = {
        "ecosystem": "python",
        "available": False,
        "outdated": [],
        "conflicts": [],
        "command": argv,
    }
    if result.get("missing"):
        base["reason"] = "python/pip is not available"
        return base, False
    if result.get("timed_out"):
        base["reason"] = "pip list --outdated timed out"
        return base, False
    stdout = str(result.get("stdout") or "")
    if result.get("exit_code") not in (0, 1) and not stdout.strip():
        reason = (result.get("stderr") or "").strip()[:300]
        base["reason"] = reason or f"pip exited {result.get('exit_code')}"
        return base, bool(result.get("truncated"))
    try:
        outdated = _parse_outdated_python(stdout, package)
    except (ValueError, TypeError) as exc:
        base["reason"] = f"cannot parse pip outdated output: {exc}"
        return base, bool(result.get("truncated"))
    base["available"] = True
    base["outdated"] = outdated
    base["count"] = len(outdated)
    return base, bool(result.get("truncated"))


def _run_node_outdated(
    directory: Path, package: str | None, timeout: float
) -> tuple[dict[str, Any], bool]:
    argv = ["npm", "outdated", "--json"]
    result = run_command(argv, cwd=directory, timeout_sec=timeout)
    base: dict[str, Any] = {
        "ecosystem": "node",
        "available": False,
        "outdated": [],
        "conflicts": [],
        "command": argv,
    }
    if result.get("missing"):
        base["reason"] = "npm not found"
        return base, False
    if result.get("timed_out"):
        base["reason"] = "npm outdated timed out"
        return base, False
    stdout = str(result.get("stdout") or "").strip()
    if result.get("exit_code") not in (0, 1) and not stdout:
        reason = (result.get("stderr") or "").strip()[:300]
        base["reason"] = reason or f"npm exited {result.get('exit_code')}"
        return base, bool(result.get("truncated"))
    if not stdout:
        outdated: list[dict[str, Any]] = []
    else:
        try:
            payload = json.loads(stdout)
        except ValueError as exc:
            base["reason"] = f"cannot parse npm outdated output: {exc}"
            return base, bool(result.get("truncated"))
        if not isinstance(payload, dict):
            base["reason"] = "npm outdated output was not an object"
            return base, bool(result.get("truncated"))
        outdated = []
        for name, info in payload.items():
            if not isinstance(info, dict):
                continue
            if package and str(name).lower() != package.lower():
                continue
            current = info.get("current")
            latest = info.get("latest")
            outdated.append(
                {
                    "name": str(name),
                    "current": current,
                    "version": current,
                    "wanted": info.get("wanted"),
                    "latest": latest,
                    "latest_version": latest,
                    "location": info.get("location"),
                    "dependent": info.get("dependent"),
                }
            )
    base["available"] = True
    base["outdated"] = outdated
    base["count"] = len(outdated)
    return base, bool(result.get("truncated"))


def _run_rust_tree(
    directory: Path, package: str | None, timeout: float
) -> tuple[dict[str, Any], bool]:
    argv = ["cargo", "tree"]
    if package:
        argv.extend(["-i", package])
    else:
        argv.extend(["--depth", "1"])
    result = run_command(argv, cwd=directory, timeout_sec=timeout)
    base: dict[str, Any] = {
        "ecosystem": "rust",
        "available": False,
        "outdated": [],
        "conflicts": [],
        "tree": "",
        "entries": [],
        "command": argv,
    }
    if result.get("missing"):
        base["reason"] = "cargo not found"
        return base, False
    if result.get("timed_out"):
        base["reason"] = "cargo tree timed out"
        return base, False
    if result.get("exit_code") != 0:
        reason = (result.get("stderr") or result.get("stdout") or "").strip()[:300]
        base["reason"] = reason or f"cargo exited {result.get('exit_code')}"
        return base, bool(result.get("truncated"))
    tree = str(result.get("stdout") or "")
    lines = [line.rstrip() for line in tree.splitlines() if line.strip()]
    conflicts = [
        line.strip()
        for line in lines
        if re.search(r"\(\*\)|conflict|duplicate", line, flags=re.IGNORECASE)
    ]
    base["available"] = True
    base["tree"] = tree
    base["entries"] = [line.strip() for line in lines]
    base["conflicts"] = conflicts
    base["count"] = len(lines)
    return base, bool(result.get("truncated"))


@tool("read")
def dependency_tree_and_outdated(
    ecosystem: str = "auto",
    package: str | None = None,
    path: str = ".",
    timeout_sec: int = 45,
) -> dict[str, Any]:
    """Report outdated packages or dependency tree conflicts for a workspace project."""
    requested = (ecosystem or "auto").strip().lower()
    if requested not in _ECOSYSTEMS:
        raise ToolError(
            "ecosystem must be auto, python, node or rust", "INVALID_ECOSYSTEM"
        )
    directory = resolve_workspace_path(path, must_exist=True)
    if not directory.is_dir():
        raise ToolError(f"not a directory: {path}", "NOT_A_DIRECTORY")
    clean_package = _normalize_package(package)
    timeout = clamp_timeout(timeout_sec, 45, maximum=300)
    chosen = _detect_ecosystem(directory) if requested == "auto" else requested
    base: dict[str, Any] = {
        "ecosystem": chosen,
        "requested_ecosystem": requested,
        "path": relative_to_workspace(directory),
        "package": clean_package,
        "available": False,
        "outdated": [],
        "conflicts": [],
        "tree": "",
        "entries": [],
        "count": 0,
    }
    if chosen is None:
        base["reason"] = "no supported project manifest found"
        return ok(base)
    if chosen == "python":
        report, truncated = _run_python_outdated(directory, clean_package, timeout)
    elif chosen == "node":
        report, truncated = _run_node_outdated(directory, clean_package, timeout)
    else:
        report, truncated = _run_rust_tree(directory, clean_package, timeout)
    base.update(report)
    base["timeout_sec"] = timeout
    return ok(base, truncated=truncated)


__all__ = ["dependency_tree_and_outdated", "env_and_toolchain_audit"]
