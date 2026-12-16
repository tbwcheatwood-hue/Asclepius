"""Execution tools for the Tim MCP bridge.

Every command runs with ``shell=False``, a bounded timeout and capped output.
All tools are tagged with the ``exec`` permission tier, so they fail closed
while the bridge is read-only or the kill switch is engaged.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any

from ._common import (
    ToolError,
    ok,
    relative_to_workspace,
    resolve_workspace_path,
    run_command,
    tool,
    workspace_root,
)

DEFAULT_ALLOWLIST = frozenset(
    {"git", "python", "python3", "pytest", "ruff", "npm", "node", "cargo"}
)
MAX_TRACEBACK_CHARS = 2000


def _clamp_timeout(value: int | float, default: int = 60) -> float:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        seconds = float(default)
    return max(1.0, min(seconds, 600.0))


def _validate_args(args: list[str] | None, *, label: str = "args") -> list[str]:
    if args is None:
        return []
    if not isinstance(args, list) or not all(isinstance(item, str) for item in args):
        raise ToolError(f"{label} must be a list of strings", "INVALID_ARGUMENTS")
    if any("\x00" in item for item in args):
        raise ToolError(f"{label} must not contain NUL bytes", "INVALID_ARGUMENTS")
    return list(args)


def _parse_pytest_counts(text: str) -> dict[str, int]:
    counts = {"passed": 0, "failed": 0, "skipped": 0, "errors": 0}
    patterns = {
        "passed": r"(\d+)\s+passed\b",
        "failed": r"(\d+)\s+failed\b",
        "skipped": r"(\d+)\s+skipped\b",
        "errors": r"(\d+)\s+errors?\b",
    }
    for key, pattern in patterns.items():
        matches = re.findall(pattern, text, flags=re.IGNORECASE)
        if matches:
            counts[key] = sum(int(value) for value in matches)
    return counts


def _compact_tracebacks(text: str) -> list[str]:
    """Collect compact failure lines from pytest output, capped in size."""
    collected: list[str] = []
    total = 0
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        if not line:
            continue
        if (
            re.match(r"^(FAILED|ERROR)\s+", line)
            or re.match(r"^E\s{3}", line)
            or re.match(r"^_{3,}\s+.+\s+_{3,}$", line)
        ):
            if total + len(line) + 1 > MAX_TRACEBACK_CHARS:
                remaining = MAX_TRACEBACK_CHARS - total
                if remaining > 0:
                    collected.append(line[:remaining])
                break
            collected.append(line[:500])
            total += len(line) + 1
    return collected


@tool("exec")
def run_pytest(
    target: str = ".",
    args: list[str] | None = None,
    timeout_sec: int = 120,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Run pytest on a workspace target and return parsed counts and compact tracebacks."""
    root = workspace_root()
    resolved = resolve_workspace_path(target, must_exist=True)
    if not (resolved.is_file() or resolved.is_dir()):
        raise ToolError("pytest target must be a file or directory", "INVALID_TARGET")
    extra = _validate_args(args)
    rel_target = relative_to_workspace(resolved)
    argv = [sys.executable, "-m", "pytest", rel_target, *extra]
    timeout = _clamp_timeout(timeout_sec, 120)
    result = run_command(argv, cwd=root, timeout_sec=timeout)
    combined = f"{result['stdout']}\n{result['stderr']}"
    counts = _parse_pytest_counts(combined)
    tracebacks = _compact_tracebacks(combined)
    data: dict[str, Any] = {
        "command": argv,
        "target": rel_target,
        "exit_code": result["exit_code"],
        "passed": counts["passed"],
        "failed": counts["failed"],
        "skipped": counts["skipped"],
        "errors": counts["errors"],
        "summary": {
            "passed": counts["passed"],
            "failed": counts["failed"],
            "skipped": counts["skipped"],
            "errors": counts["errors"],
            "exit_code": result["exit_code"],
        },
        "tracebacks": tracebacks,
        "stdout": result["stdout"],
        "stderr": result["stderr"],
        "timed_out": result["timed_out"],
        "truncated": result["truncated"],
    }
    if result.get("missing"):
        data["missing"] = True
    return ok(data, truncated=bool(result["truncated"]))


def _severity_from_code(code: str) -> str:
    upper = (code or "").upper()
    if upper.startswith("E") or upper.startswith("F"):
        return "error"
    if upper.startswith("W"):
        return "warning"
    return "info"


def _parse_ruff(payload: str) -> list[dict[str, Any]]:
    parsed = json.loads(payload)
    diagnostics: list[dict[str, Any]] = []
    if not isinstance(parsed, list):
        return diagnostics
    for item in parsed:
        if not isinstance(item, dict):
            continue
        location = item.get("location") if isinstance(item.get("location"), dict) else {}
        end_location = item.get("end_location") if isinstance(item.get("end_location"), dict) else {}
        filename = str(item.get("filename") or item.get("file") or "")
        try:
            filename = relative_to_workspace(Path(filename)) if filename else filename
        except (OSError, ValueError):
            pass
        code = str(item.get("code") or item.get("rule") or "")
        diagnostics.append(
            {
                "path": filename,
                "line": location.get("row"),
                "column": location.get("column"),
                "end_line": end_location.get("row"),
                "end_column": end_location.get("column"),
                "code": code,
                "message": str(item.get("message") or ""),
                "severity": _severity_from_code(code),
            }
        )
    return diagnostics


_FLAKE8_RE = re.compile(r"^(.*?):(\d+):(\d+):\s+([A-Z]+\d+)\s+(.*)$")


def _parse_flake8(payload: str) -> list[dict[str, Any]]:
    diagnostics: list[dict[str, Any]] = []
    for line in payload.splitlines():
        match = _FLAKE8_RE.match(line.strip())
        if not match:
            continue
        filename, row, col, code, message = match.groups()
        diagnostics.append(
            {
                "path": filename,
                "line": int(row),
                "column": int(col),
                "code": code,
                "message": message,
                "severity": _severity_from_code(code),
            }
        )
    return diagnostics


def _parse_eslint(payload: str) -> list[dict[str, Any]]:
    parsed = json.loads(payload)
    diagnostics: list[dict[str, Any]] = []
    if not isinstance(parsed, list):
        return diagnostics
    for result in parsed:
        if not isinstance(result, dict):
            continue
        file_path = str(result.get("filePath") or result.get("path") or "")
        try:
            file_path = relative_to_workspace(Path(file_path)) if file_path else file_path
        except (OSError, ValueError):
            pass
        messages = result.get("messages") if isinstance(result.get("messages"), list) else []
        for message in messages:
            if not isinstance(message, dict):
                continue
            severity = message.get("severity")
            diagnostics.append(
                {
                    "path": file_path,
                    "line": message.get("line"),
                    "column": message.get("column"),
                    "code": message.get("ruleId") or message.get("messageId") or "",
                    "message": str(message.get("message") or ""),
                    "severity": "error" if severity == 2 else "warning" if severity == 1 else "info",
                }
            )
    return diagnostics


@tool("exec")
def run_linter(
    path: str = ".", tool: str = "auto", *, approve: bool = False
) -> dict[str, Any]:
    """Run ruff, flake8 or eslint on a workspace path and return structured diagnostics."""
    resolved = resolve_workspace_path(path, must_exist=True)
    rel_path = relative_to_workspace(resolved)
    requested = (tool or "auto").strip().lower()
    supported = ("ruff", "flake8", "eslint")
    if requested != "auto" and requested not in supported:
        raise ToolError(
            "tool must be auto, ruff, flake8 or eslint", "INVALID_TOOL"
        )

    chosen: str | None = None
    executable: str | None = None
    candidates = supported if requested == "auto" else (requested,)
    for name in candidates:
        found = shutil.which(name)
        if found:
            chosen, executable = name, found
            break
    if chosen is None or executable is None:
        return ok(
            {
                "available": False,
                "tool": None,
                "path": rel_path,
                "diagnostics": [],
                "count": 0,
                "reason": "no supported linter found on PATH",
            }
        )

    if chosen == "ruff":
        argv = [executable, "check", rel_path, "--output-format", "json"]
    elif chosen == "flake8":
        argv = [
            executable,
            "--format=%(path)s:%(row)d:%(col)d: %(code)s %(text)s",
            rel_path,
        ]
    else:
        argv = [executable, "--format", "json", rel_path]

    result = run_command(argv, cwd=workspace_root(), timeout_sec=120)
    if result.get("missing"):
        return ok(
            {
                "available": False,
                "tool": chosen,
                "path": rel_path,
                "diagnostics": [],
                "count": 0,
                "reason": f"{chosen} executable is not available",
            }
        )

    stdout = result["stdout"]
    stderr = result["stderr"]
    parser = {"ruff": _parse_ruff, "flake8": _parse_flake8, "eslint": _parse_eslint}[chosen]
    diagnostics: list[dict[str, Any]] = []
    parse_error: str | None = None
    if stdout.strip():
        try:
            diagnostics = parser(stdout)
        except (ValueError, TypeError, KeyError) as exc:
            parse_error = f"{exc.__class__.__name__}: {exc}"[:300]
    elif chosen == "flake8":
        diagnostics = []

    data: dict[str, Any] = {
        "available": True,
        "tool": chosen,
        "path": rel_path,
        "command": argv,
        "exit_code": result["exit_code"],
        "diagnostics": diagnostics,
        "count": len(diagnostics),
        "timed_out": result["timed_out"],
        "truncated": result["truncated"],
    }
    if parse_error:
        data["parse_error"] = parse_error
        data["stdout"] = stdout
        data["stderr"] = stderr
    elif result["exit_code"] not in (0, 1, None):
        data["stdout"] = stdout
        data["stderr"] = stderr
    return ok(data, truncated=bool(result["truncated"]))


def _allowlist() -> set[str]:
    raw = os.environ.get("BRIDGE_EXEC_ALLOWLIST")
    if raw is None or not raw.strip():
        return set(DEFAULT_ALLOWLIST)
    parsed = {part.strip() for part in raw.split(",") if part.strip()}
    return parsed or set(DEFAULT_ALLOWLIST)


@tool("exec")
def run_allowlisted_cmd(
    cmd: str,
    args: list[str] | None = None,
    cwd: str = ".",
    timeout_sec: int = 60,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Run an allowlisted binary with shell=False, a timeout and capped output."""
    if not isinstance(cmd, str) or not cmd.strip():
        raise ToolError("cmd must be a non-empty string", "INVALID_COMMAND")
    if any(ch in cmd for ch in ("/", "\\", "\x00")) or cmd in {".", ".."}:
        raise ToolError("cmd must be a bare executable name, not a path", "INVALID_COMMAND")
    if cmd not in _allowlist():
        raise ToolError(
            f"command {cmd!r} is not in the allowlist: " + ", ".join(sorted(_allowlist())),
            "COMMAND_NOT_ALLOWED",
        )
    clean_args = _validate_args(args)
    directory = resolve_workspace_path(cwd, must_exist=True)
    if not directory.is_dir():
        raise ToolError("cwd must be a directory inside the workspace", "NOT_A_DIRECTORY")
    timeout = _clamp_timeout(timeout_sec, 60)
    argv = [cmd, *clean_args]
    result = run_command(argv, cwd=directory, timeout_sec=timeout)
    data: dict[str, Any] = {
        "command": argv,
        "cwd": relative_to_workspace(directory),
        "exit_code": result["exit_code"],
        "stdout": result["stdout"],
        "stderr": result["stderr"],
        "truncated": result["truncated"],
        "timed_out": result["timed_out"],
    }
    if result.get("missing"):
        data["missing"] = True
    return ok(data, truncated=bool(result["truncated"]))


__all__ = ["run_allowlisted_cmd", "run_linter", "run_pytest"]
