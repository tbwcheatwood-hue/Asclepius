"""Build, test, lint and allowlisted command tools for the Tim MCP bridge.

Every tool runs subprocesses with ``shell=False``, a bounded timeout and capped
output. All tools are tagged with the ``exec`` permission tier and require an
explicit ``approve=True`` argument through the shared tool decorator.
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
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
    validate_allowlisted_binary,
    validate_args,
    workspace_root,
)

MAX_TRACEBACK_CHARS = 2000
LINTER_TIMEOUT_SEC = 120
BUILD_TIMEOUT_SEC = 180

_FRAMEWORKS = ("pytest", "npm", "vitest", "jest", "cargo")
_LINTERS = (
    "ruff",
    "flake8",
    "mypy",
    "pyright",
    "eslint",
    "tsc",
    "cargo-check",
    "cargo-clippy",
)
_BUILD_TOOLS = ("npm", "cargo", "python", "make")


def _resolve_existing(raw: str, *, label: str = "target") -> Path:
    resolved = resolve_workspace_path(raw, must_exist=True)
    if not (resolved.is_file() or resolved.is_dir()):
        raise ToolError(f"{label} must be a file or directory", "INVALID_TARGET")
    return resolved


def _find_up(start: Path, filename: str, root: Path) -> Path | None:
    """Find ``filename`` in ``start`` or its parents, stopping at ``root``."""
    current = start if start.is_dir() else start.parent
    root_resolved = root.expanduser().resolve()
    try:
        current = current.resolve()
    except OSError:
        return None
    while True:
        candidate = current / filename
        if candidate.exists():
            return candidate
        if current == root_resolved or not current.is_relative_to(root_resolved):
            return None
        parent = current.parent
        if parent == current:
            return None
        current = parent


def _has_python_project(directory: Path) -> bool:
    markers = ("pyproject.toml", "setup.cfg", "setup.py", "pytest.ini", "tox.ini")
    if any((directory / marker).exists() for marker in markers):
        return True
    try:
        return any(directory.glob("*.py"))
    except OSError:
        return False


def _has_js_project(directory: Path) -> bool:
    if (directory / "package.json").exists():
        return True
    suffixes = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}
    try:
        return any(
            child.is_file() and child.suffix.lower() in suffixes
            for child in directory.iterdir()
        )
    except OSError:
        return False


def _parse_counts(text: str) -> dict[str, int]:
    counts = {"passed": 0, "failed": 0, "skipped": 0, "errors": 0}
    patterns = {
        "passed": r"(\d+)\s+passed\b",
        "failed": r"(\d+)\s+failed\b",
        "skipped": r"(\d+)\s+(?:skipped|ignored)\b",
        "errors": r"(\d+)\s+errors?\b",
    }
    for key, pattern in patterns.items():
        matches = re.findall(pattern, text, flags=re.IGNORECASE)
        if matches:
            counts[key] = sum(int(value) for value in matches)
    return counts


def _compact_failures(text: str) -> list[str]:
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
            or re.match(r"^\s*(?:✕|×|FAIL)\s+", line)
            or re.match(r"^test\s+.+\s+FAILED$", line)
        ):
            if total + len(line) + 1 > MAX_TRACEBACK_CHARS:
                remaining = MAX_TRACEBACK_CHARS - total
                if remaining > 0:
                    collected.append(line[:remaining])
                break
            collected.append(line[:500])
            total += len(line) + 1
    return collected


def _pytest_available() -> bool:
    if shutil.which("pytest"):
        return True
    try:
        return importlib.util.find_spec("pytest") is not None
    except (ImportError, ValueError):
        return False


def _package_json(directory: Path) -> dict[str, Any] | None:
    path = directory / "package.json"
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _package_has_dependency(package: dict[str, Any], name: str) -> bool:
    for key in ("dependencies", "devDependencies", "peerDependencies"):
        deps = package.get(key)
        if isinstance(deps, dict) and name in deps:
            return True
    return False


def _local_node_binary(package_dir: Path | None, name: str) -> str | None:
    if package_dir is None:
        return None
    candidate = package_dir / "node_modules" / ".bin" / name
    if candidate.is_file():
        return str(candidate)
    return None


def _detect_framework(target: Path, root: Path) -> tuple[str | None, Path]:
    target_dir = target if target.is_dir() else target.parent
    cargo_root = _find_up(target_dir, "Cargo.toml", root)
    if cargo_root is not None:
        return "cargo", cargo_root.parent
    package_path = _find_up(target_dir, "package.json", root)
    if package_path is not None:
        package_dir = package_path.parent
        package = _package_json(package_dir) or {}
        scripts = package.get("scripts") if isinstance(package.get("scripts"), dict) else {}
        if isinstance(scripts, dict) and scripts.get("test"):
            return "npm", package_dir
        if _package_has_dependency(package, "vitest"):
            return "vitest", package_dir
        if _package_has_dependency(package, "jest"):
            return "jest", package_dir
        return "npm", package_dir
    if target.suffix.lower() == ".py" or _has_python_project(target_dir):
        return "pytest", root
    if _pytest_available():
        return "pytest", root
    if shutil.which("npm"):
        return "npm", target_dir
    if shutil.which("cargo"):
        return "cargo", target_dir
    return None, target_dir


@tool("exec")
def run_tests(
    framework: str = "auto",
    target: str = ".",
    args: list[str] | None = None,
    timeout_sec: int = 120,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Run project tests (pytest, npm, vitest, jest or cargo) and return structured counts."""
    requested = (framework or "auto").strip().lower()
    aliases = {
        "npm test": "npm",
        "cargo test": "cargo",
    }
    requested = aliases.get(requested, requested)
    if requested != "auto" and requested not in _FRAMEWORKS:
        raise ToolError(
            "framework must be auto, pytest, npm, vitest, jest or cargo",
            "INVALID_FRAMEWORK",
        )
    resolved = _resolve_existing(target, label="test target")
    root = workspace_root()
    rel_target = relative_to_workspace(resolved)
    extra = validate_args(args)
    timeout = clamp_timeout(timeout_sec, 120)

    if requested == "auto":
        chosen, cwd = _detect_framework(resolved, root)
    else:
        chosen = requested
        cwd = root
        if chosen == "cargo":
            cargo_root = _find_up(resolved, "Cargo.toml", root)
            if cargo_root is not None:
                cwd = cargo_root.parent
        elif chosen in {"npm", "vitest", "jest"}:
            package_path = _find_up(resolved, "package.json", root)
            if package_path is not None:
                cwd = package_path.parent
        elif chosen == "pytest":
            cwd = root

    if chosen is None:
        return ok(
            {
                "available": False,
                "framework": None,
                "requested_framework": requested,
                "target": rel_target,
                "passed": 0,
                "failed": 0,
                "skipped": 0,
                "errors": 0,
                "summary": {
                    "passed": 0,
                    "failed": 0,
                    "skipped": 0,
                    "errors": 0,
                    "exit_code": None,
                },
                "tracebacks": [],
                "reason": "no supported test framework detected",
            }
        )

    argv: list[str]
    if chosen == "pytest":
        if not _pytest_available():
            return ok(
                {
                    "available": False,
                    "framework": "pytest",
                    "requested_framework": requested,
                    "target": rel_target,
                    "passed": 0,
                    "failed": 0,
                    "skipped": 0,
                    "errors": 0,
                    "summary": {
                        "passed": 0,
                        "failed": 0,
                        "skipped": 0,
                        "errors": 0,
                        "exit_code": None,
                    },
                    "tracebacks": [],
                    "reason": "pytest is not available",
                }
            )
        argv = [sys.executable, "-m", "pytest", rel_target, *extra]
    elif chosen == "npm":
        npm = shutil.which("npm")
        if not npm:
            return ok(
                {
                    "available": False,
                    "framework": "npm",
                    "requested_framework": requested,
                    "target": rel_target,
                    "passed": 0,
                    "failed": 0,
                    "skipped": 0,
                    "errors": 0,
                    "summary": {
                        "passed": 0,
                        "failed": 0,
                        "skipped": 0,
                        "errors": 0,
                        "exit_code": None,
                    },
                    "tracebacks": [],
                    "reason": "npm is not available",
                }
            )
        argv = [npm, "test"]
        if extra:
            argv.extend(["--", *extra])
    elif chosen in {"vitest", "jest"}:
        package_dir = cwd if cwd != root else None
        executable = shutil.which(chosen) or _local_node_binary(package_dir, chosen)
        if not executable:
            return ok(
                {
                    "available": False,
                    "framework": chosen,
                    "requested_framework": requested,
                    "target": rel_target,
                    "passed": 0,
                    "failed": 0,
                    "skipped": 0,
                    "errors": 0,
                    "summary": {
                        "passed": 0,
                        "failed": 0,
                        "skipped": 0,
                        "errors": 0,
                        "exit_code": None,
                    },
                    "tracebacks": [],
                    "reason": f"{chosen} is not available",
                }
            )
        if chosen == "vitest":
            argv = [executable, "run"]
            if rel_target != ".":
                argv.append(rel_target)
            argv.extend(extra)
        else:
            argv = [executable]
            if rel_target != ".":
                argv.append(rel_target)
            argv.extend(extra)
    else:  # cargo
        cargo = shutil.which("cargo")
        if not cargo:
            return ok(
                {
                    "available": False,
                    "framework": "cargo",
                    "requested_framework": requested,
                    "target": rel_target,
                    "passed": 0,
                    "failed": 0,
                    "skipped": 0,
                    "errors": 0,
                    "summary": {
                        "passed": 0,
                        "failed": 0,
                        "skipped": 0,
                        "errors": 0,
                        "exit_code": None,
                    },
                    "tracebacks": [],
                    "reason": "cargo is not available",
                }
            )
        argv = [cargo, "test", *extra]

    result = run_command(argv, cwd=cwd, timeout_sec=timeout)
    if result.get("missing"):
        return ok(
            {
                "available": False,
                "framework": chosen,
                "requested_framework": requested,
                "target": rel_target,
                "command": argv,
                "reason": f"{argv[0]} executable is not available",
            }
        )
    combined = f"{result.get('stdout', '')}\n{result.get('stderr', '')}"
    counts = _parse_counts(combined)
    tracebacks = _compact_failures(combined)
    data: dict[str, Any] = {
        "available": True,
        "framework": chosen,
        "requested_framework": requested,
        "target": rel_target,
        "command": argv,
        "cwd": relative_to_workspace(cwd),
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
    return ok(data, truncated=bool(result["truncated"]))


# -- lint / typecheck --------------------------------------------------------

_FLAKE8_RE = re.compile(r"^(.*?):(\d+):(\d+):\s+([A-Z]+[0-9]+)\s+(.*)$")
_TEXT_DIAG_RE = re.compile(
    r"^(?P<path>[^:\n]+):(?P<line>\d+):(?P<col>\d+):\s*"
    r"(?P<sev>error|warning|note|info|help)(?:\[(?P<code>[^\]]+)\])?:\s*(?P<msg>.*)$"
)
_TEXT_DIAG_NOCOL_RE = re.compile(
    r"^(?P<path>[^:\n]+):(?P<line>\d+):\s*"
    r"(?P<sev>error|warning|note|info|help)(?:\[(?P<code>[^\]]+)\])?:\s*(?P<msg>.*)$"
)
_TSC_DIAG_RE = re.compile(
    r"^(?P<path>[^(\n]+)\((?P<line>\d+),(?P<col>\d+)\):\s*"
    r"(?P<sev>error|warning)\s+(?P<code>TS\d+):\s*(?P<msg>.*)$"
)
_TRAILING_CODE_RE = re.compile(r"\s+\[([A-Za-z0-9_.-]+)\]\s*$")


def _severity(value: str) -> str:
    lowered = (value or "").strip().lower()
    if lowered in {"error", "err", "fatal"}:
        return "error"
    if lowered in {"warning", "warn"}:
        return "warning"
    return "info"


def _normalize_path(raw: str, root: Path) -> str:
    text = (raw or "").strip()
    if not text:
        return text
    try:
        candidate = Path(text)
        if candidate.is_absolute():
            return relative_to_workspace(candidate)
    except (OSError, ValueError):
        pass
    while text.startswith("./"):
        text = text[2:]
    return text


def _normalize_diag(item: dict[str, Any], tool_name: str, root: Path) -> dict[str, Any]:
    line = item.get("line")
    column = item.get("column")
    try:
        line = int(line) if line is not None else None
    except (TypeError, ValueError):
        line = None
    try:
        column = int(column) if column is not None else None
    except (TypeError, ValueError):
        column = None
    return {
        "path": _normalize_path(str(item.get("path") or ""), root),
        "line": line,
        "column": column,
        "code": str(item.get("code") or ""),
        "message": str(item.get("message") or ""),
        "severity": _severity(str(item.get("severity") or "")),
        "tool": tool_name,
    }


def _parse_ruff(payload: str) -> list[dict[str, Any]]:
    parsed = json.loads(payload)
    diagnostics: list[dict[str, Any]] = []
    if not isinstance(parsed, list):
        return diagnostics
    for item in parsed:
        if not isinstance(item, dict):
            continue
        location = item.get("location") if isinstance(item.get("location"), dict) else {}
        code = str(item.get("code") or item.get("rule") or "")
        diagnostics.append(
            {
                "path": str(item.get("filename") or item.get("file") or ""),
                "line": location.get("row"),
                "column": location.get("column"),
                "code": code,
                "message": str(item.get("message") or ""),
                "severity": "error" if code.upper().startswith(("E", "F")) else "warning",
            }
        )
    return diagnostics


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
                "severity": "error" if code.upper().startswith(("E", "F")) else "warning",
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
                    "code": str(message.get("ruleId") or message.get("messageId") or ""),
                    "message": str(message.get("message") or ""),
                    "severity": "error" if severity == 2 else "warning" if severity == 1 else "info",
                }
            )
    return diagnostics


def _parse_pyright(payload: str) -> list[dict[str, Any]]:
    parsed = json.loads(payload)
    diagnostics: list[dict[str, Any]] = []
    if not isinstance(parsed, dict):
        return diagnostics
    entries = parsed.get("generalDiagnostics")
    if not isinstance(entries, list):
        return diagnostics
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        start = entry.get("range", {}).get("start", {}) if isinstance(entry.get("range"), dict) else {}
        line = start.get("line")
        character = start.get("character")
        diagnostics.append(
            {
                "path": str(entry.get("file") or ""),
                "line": int(line) + 1 if isinstance(line, int) else None,
                "column": int(character) + 1 if isinstance(character, int) else None,
                "code": str(entry.get("rule") or ""),
                "message": str(entry.get("message") or ""),
                "severity": _severity(str(entry.get("severity") or "")),
            }
        )
    return diagnostics


def _parse_text_diagnostics(payload: str) -> list[dict[str, Any]]:
    diagnostics: list[dict[str, Any]] = []
    for raw_line in payload.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _TSC_DIAG_RE.match(line)
        if match:
            groups = match.groupdict()
            diagnostics.append(
                {
                    "path": groups["path"],
                    "line": int(groups["line"]),
                    "column": int(groups["col"]),
                    "code": groups["code"],
                    "message": groups["msg"],
                    "severity": _severity(groups["sev"]),
                }
            )
            continue
        match = _TEXT_DIAG_RE.match(line) or _TEXT_DIAG_NOCOL_RE.match(line)
        if not match:
            continue
        groups = match.groupdict()
        message = groups["msg"]
        code = groups.get("code") or ""
        if not code:
            trailing = _TRAILING_CODE_RE.search(message)
            if trailing:
                code = trailing.group(1)
                message = message[: trailing.start()].rstrip()
        diagnostics.append(
            {
                "path": groups["path"],
                "line": int(groups["line"]),
                "column": int(groups["col"]) if groups.get("col") else None,
                "code": code,
                "message": message,
                "severity": _severity(groups["sev"]),
            }
        )
    return diagnostics


def _linter_command(
    name: str,
    resolved: Path,
    rel_path: str,
    root: Path,
    package_dir: Path | None,
    cargo_root: Path | None,
) -> tuple[list[str], Path, str] | None:
    """Return (argv, cwd, parser_kind) or None when the tool is unavailable."""
    if name == "ruff":
        exe = shutil.which("ruff")
        if not exe:
            return None
        return [exe, "check", rel_path, "--output-format", "json"], root, "ruff"
    if name == "flake8":
        exe = shutil.which("flake8")
        if not exe:
            return None
        return (
            [exe, "--format=%(path)s:%(row)d:%(col)d: %(code)s %(text)s", rel_path],
            root,
            "flake8",
        )
    if name == "mypy":
        exe = shutil.which("mypy")
        if not exe:
            return None
        return [exe, "--show-column-numbers", "--no-error-summary", rel_path], root, "text"
    if name == "pyright":
        exe = shutil.which("pyright")
        if not exe:
            return None
        return [exe, "--outputjson", rel_path], root, "pyright"
    if name == "eslint":
        exe = shutil.which("eslint") or _local_node_binary(package_dir, "eslint")
        if not exe:
            return None
        return [exe, "--format", "json", rel_path], package_dir or root, "eslint"
    if name == "tsc":
        exe = shutil.which("tsc") or _local_node_binary(package_dir, "tsc")
        if not exe:
            return None
        cwd = package_dir or (resolved if resolved.is_dir() else resolved.parent)
        if (cwd / "tsconfig.json").exists():
            return [exe, "--noEmit", "--pretty", "false"], cwd, "text"
        return [exe, "--noEmit", "--pretty", "false", rel_path], cwd, "text"
    if name in {"cargo-check", "cargo-clippy"}:
        exe = shutil.which("cargo")
        if not exe or cargo_root is None:
            return None
        subcommand = "check" if name == "cargo-check" else "clippy"
        return [exe, subcommand, "--message-format=short"], cargo_root, "text"
    return None


def _parse_linter_output(kind: str, stdout: str, stderr: str) -> list[dict[str, Any]]:
    payload = stdout.strip()
    if kind == "ruff":
        try:
            return _parse_ruff(payload)
        except (ValueError, TypeError):
            return _parse_text_diagnostics(f"{stdout}\n{stderr}")
    if kind == "flake8":
        parsed = _parse_flake8(stdout)
        return parsed or _parse_text_diagnostics(f"{stdout}\n{stderr}")
    if kind == "eslint":
        try:
            return _parse_eslint(payload)
        except (ValueError, TypeError):
            return _parse_text_diagnostics(f"{stdout}\n{stderr}")
    if kind == "pyright":
        try:
            return _parse_pyright(payload)
        except (ValueError, TypeError):
            return _parse_text_diagnostics(f"{stdout}\n{stderr}")
    return _parse_text_diagnostics(f"{stdout}\n{stderr}")


@tool("exec")
def run_linter_and_typecheck(
    path: str = ".",
    tool: str = "auto",
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Run available linters and typecheckers and return normalized diagnostics."""
    resolved = _resolve_existing(path, label="lint path")
    root = workspace_root()
    rel_path = relative_to_workspace(resolved)
    requested = (tool or "auto").strip().lower().replace("_", "-")
    aliases = {
        "cargo_check": "cargo-check",
        "cargo_clippy": "cargo-clippy",
        "cargo check": "cargo-check",
        "cargo clippy": "cargo-clippy",
        "tsc --noemit": "tsc",
    }
    requested = aliases.get(requested, requested)
    if requested != "auto" and requested not in _LINTERS:
        raise ToolError(
            "tool must be auto, " + ", ".join(_LINTERS),
            "INVALID_TOOL",
        )

    base_dir = resolved if resolved.is_dir() else resolved.parent
    package_path = _find_up(base_dir, "package.json", root)
    package_dir = package_path.parent if package_path is not None else None
    cargo_path = _find_up(base_dir, "Cargo.toml", root)
    cargo_root = cargo_path.parent if cargo_path is not None else None
    python_relevant = (
        resolved.suffix.lower() == ".py"
        or _has_python_project(base_dir)
        or _find_up(base_dir, "pyproject.toml", root) is not None
    )
    js_relevant = _has_js_project(base_dir) or package_dir is not None
    cargo_relevant = cargo_root is not None

    candidates = _LINTERS if requested == "auto" else (requested,)
    tools_run: list[str] = []
    diagnostics: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    any_truncated = False
    any_timed_out = False
    missing_tools: list[str] = []

    for name in candidates:
        if requested == "auto":
            if name in {"ruff", "flake8", "mypy", "pyright"} and not python_relevant:
                continue
            if name in {"eslint", "tsc"} and not js_relevant:
                continue
            if name in {"cargo-check", "cargo-clippy"} and not cargo_relevant:
                continue
        prepared = _linter_command(name, resolved, rel_path, root, package_dir, cargo_root)
        if prepared is None:
            missing_tools.append(name)
            continue
        argv, cwd, kind = prepared
        result = run_command(argv, cwd=cwd, timeout_sec=LINTER_TIMEOUT_SEC)
        if result.get("missing"):
            missing_tools.append(name)
            continue
        tools_run.append(name)
        parsed = _parse_linter_output(kind, result.get("stdout", ""), result.get("stderr", ""))
        normalized = [_normalize_diag(item, name, root) for item in parsed]
        diagnostics.extend(normalized)
        any_truncated = any_truncated or bool(result.get("truncated"))
        any_timed_out = any_timed_out or bool(result.get("timed_out"))
        results.append(
            {
                "tool": name,
                "command": argv,
                "cwd": relative_to_workspace(cwd),
                "exit_code": result.get("exit_code"),
                "count": len(normalized),
                "timed_out": bool(result.get("timed_out")),
                "truncated": bool(result.get("truncated")),
            }
        )

    if not tools_run:
        reason = (
            f"{requested} is not available"
            if requested != "auto"
            else "no supported linter or typechecker found on PATH"
        )
        return ok(
            {
                "available": False,
                "path": rel_path,
                "requested_tool": requested,
                "tools_run": [],
                "diagnostics": [],
                "count": 0,
                "results": [],
                "reason": reason,
            }
        )

    data: dict[str, Any] = {
        "available": True,
        "path": rel_path,
        "requested_tool": requested,
        "tools_run": tools_run,
        "diagnostics": diagnostics,
        "count": len(diagnostics),
        "results": results,
        "exit_codes": {item["tool"]: item["exit_code"] for item in results},
        "timed_out": any_timed_out,
        "truncated": any_truncated,
    }
    if missing_tools and requested != "auto":
        data["reason"] = f"{requested} is not available"
    return ok(data, truncated=any_truncated)


# -- build -------------------------------------------------------------------


def _build_available(name: str, root: Path) -> tuple[bool, str | None]:
    if name == "npm":
        package = _package_json(root)
        if package is None:
            return False, "package.json not found"
        scripts = package.get("scripts") if isinstance(package.get("scripts"), dict) else {}
        if not isinstance(scripts, dict) or not scripts.get("build"):
            return False, "package.json has no build script"
        if not shutil.which("npm"):
            return False, "npm is not available"
        return True, None
    if name == "cargo":
        if not (root / "Cargo.toml").exists():
            return False, "Cargo.toml not found"
        if not shutil.which("cargo"):
            return False, "cargo is not available"
        return True, None
    if name == "python":
        if not ((root / "pyproject.toml").exists() or (root / "setup.py").exists()):
            return False, "pyproject.toml or setup.py not found"
        try:
            has_build = importlib.util.find_spec("build") is not None
        except (ImportError, ValueError):
            has_build = False
        if not has_build:
            return False, "python build module is not available"
        return True, None
    if name == "make":
        if not any((root / marker).exists() for marker in ("Makefile", "makefile", "GNUmakefile")):
            return False, "Makefile not found"
        if not shutil.which("make"):
            return False, "make is not available"
        return True, None
    return False, f"unsupported build tool: {name}"


@tool("exec")
def run_build(
    target: str = "auto",
    args: list[str] | None = None,
    timeout_sec: int = 180,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Auto-detect and run a project build (npm, cargo, python build or make)."""
    requested = (target or "auto").strip().lower()
    if requested != "auto" and requested not in _BUILD_TOOLS:
        raise ToolError(
            "target must be auto, npm, cargo, python or make",
            "INVALID_TARGET",
        )
    root = workspace_root()
    extra = validate_args(args)
    timeout = clamp_timeout(timeout_sec, BUILD_TIMEOUT_SEC)

    chosen: str | None = None
    reason: str | None = None
    if requested == "auto":
        reasons: list[str] = []
        for candidate in _BUILD_TOOLS:
            available, why = _build_available(candidate, root)
            if available:
                chosen = candidate
                break
            if why:
                reasons.append(f"{candidate}: {why}")
        if chosen is None:
            reason = "no supported build tool detected (" + "; ".join(reasons) + ")"
    else:
        available, why = _build_available(requested, root)
        if available:
            chosen = requested
        else:
            reason = why or f"{requested} is not available"

    if chosen is None:
        return ok(
            {
                "available": False,
                "build_tool": None,
                "requested_target": requested,
                "command": None,
                "cwd": ".",
                "reason": reason,
            }
        )

    if chosen == "npm":
        argv = [shutil.which("npm") or "npm", "run", "build", *extra]
    elif chosen == "cargo":
        argv = [shutil.which("cargo") or "cargo", "build", *extra]
    elif chosen == "python":
        argv = [sys.executable, "-m", "build", *extra]
    else:
        argv = [shutil.which("make") or "make", *extra]

    result = run_command(argv, cwd=root, timeout_sec=timeout)
    if result.get("missing"):
        return ok(
            {
                "available": False,
                "build_tool": chosen,
                "requested_target": requested,
                "command": argv,
                "cwd": ".",
                "reason": f"{argv[0]} executable is not available",
            }
        )
    data: dict[str, Any] = {
        "available": True,
        "build_tool": chosen,
        "requested_target": requested,
        "command": argv,
        "cwd": ".",
        "exit_code": result["exit_code"],
        "stdout": result["stdout"],
        "stderr": result["stderr"],
        "truncated": result["truncated"],
        "timed_out": result["timed_out"],
    }
    if result.get("missing"):
        data["missing"] = True
    return ok(data, truncated=bool(result["truncated"]))


# -- allowlisted command -----------------------------------------------------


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
    binary = validate_allowlisted_binary(cmd)
    clean_args = validate_args(args)
    directory = resolve_workspace_path(cwd, must_exist=True)
    if not directory.is_dir():
        raise ToolError("cwd must be a directory inside the workspace", "NOT_A_DIRECTORY")
    timeout = clamp_timeout(timeout_sec, 60)
    argv = [binary, *clean_args]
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


__all__ = [
    "run_allowlisted_cmd",
    "run_build",
    "run_linter_and_typecheck",
    "run_tests",
]
