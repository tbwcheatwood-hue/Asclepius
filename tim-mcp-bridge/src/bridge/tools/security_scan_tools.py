"""Local SAST, secret scanning and dependency CVE auditing tools.

All three tools are read-only and use local scanners when they are installed.
Every scanner is optional: missing binaries return a structured ``available``
flag instead of raising. Secret values are always redacted before they enter a
result payload, so raw credentials never reach model context or audit output.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from ._common import (
    ToolError,
    ok,
    resolve_workspace_path,
    run_command,
    tool,
    workspace_root,
)

_SEVERITY_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
_SEVERITY_ALIASES = {
    "critical": "critical",
    "error": "high",
    "high": "high",
    "medium": "medium",
    "moderate": "medium",
    "warning": "medium",
    "low": "low",
    "note": "info",
    "info": "info",
    "informational": "info",
}
_SAST_SCANNERS = ("auto", "semgrep", "bandit")
_ECOSYSTEMS = ("auto", "python", "node", "rust")
_SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".secrets",
        ".mcp_state",
        ".mcp_artifacts",
        "target",
        "dist",
        "build",
    }
)
_SKIP_FILE_NAMES = frozenset({".env", "bridge-http.env", "bridge_oauth.json"})
_SKIP_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".pyc", ".png", ".jpg", ".jpeg", ".gif", ".zip")
_MAX_FILE_BYTES = 1_048_576
_MAX_SCAN_FILES = 2_000
_MAX_SCANNER_CHARS = 4_000_000


def _workspace_rel(raw: Any, root: Path) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if text.startswith("file://"):
        text = unquote(urlparse(text).path)
    candidate = Path(text)
    if candidate.is_absolute():
        try:
            return candidate.resolve().relative_to(root).as_posix()
        except (OSError, ValueError):
            return candidate.name
    return candidate.as_posix().lstrip("./")


def _resolve_target(raw: str) -> tuple[Path, Path]:
    root = workspace_root().expanduser().resolve()
    target = resolve_workspace_path(raw, must_exist=True)
    return root, target


def _clamp_limit(value: Any, *, default: int = 100, maximum: int = 1000) -> int:
    if isinstance(value, bool):
        raise ToolError("max_findings must be an integer", "INVALID_ARGUMENT")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ToolError("max_findings must be an integer", "INVALID_ARGUMENT") from exc
    return max(1, min(parsed, maximum))


def _normalize_severity(value: Any, default: str = "medium") -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        score = float(value)
        if score >= 9.0:
            return "critical"
        if score >= 7.0:
            return "high"
        if score >= 4.0:
            return "medium"
        if score > 0:
            return "low"
        return "info"
    text = str(value or "").strip().lower()
    if text in _SEVERITY_ALIASES:
        return _SEVERITY_ALIASES[text]
    try:
        return _normalize_severity(float(text), default)
    except ValueError:
        return default


def _severity_min(value: Any) -> str:
    if not isinstance(value, str):
        raise ToolError("severity_min must be a string", "INVALID_ARGUMENT")
    text = value.strip().lower()
    if text not in _SEVERITY_RANK:
        raise ToolError(
            "severity_min must be one of: " + ", ".join(_SEVERITY_RANK),
            "INVALID_ARGUMENT",
        )
    return text


def _sort_findings(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        findings,
        key=lambda item: (
            -_SEVERITY_RANK.get(str(item.get("severity", "medium")), 2),
            str(item.get("file", "")),
            int(item.get("line") or 0),
            str(item.get("rule_id", "")),
        ),
    )


def _command_error(result: dict[str, Any], executable: str) -> str | None:
    if result.get("missing"):
        return f"{executable} not found"
    if result.get("timed_out"):
        return f"{executable} timed out"
    return None


def _sarif_severity(result: dict[str, Any], rule: dict[str, Any]) -> str:
    properties = rule.get("properties") if isinstance(rule.get("properties"), dict) else {}
    security = properties.get("security-severity")
    if security is not None:
        try:
            return _normalize_severity(float(security))
        except (TypeError, ValueError):
            pass
    level = result.get("level")
    if level is not None:
        return _normalize_severity(level)
    default_cfg = rule.get("defaultConfiguration")
    if isinstance(default_cfg, dict) and default_cfg.get("level") is not None:
        return _normalize_severity(default_cfg.get("level"))
    return "medium"


def _sarif_cwe(result: dict[str, Any], rule: dict[str, Any]) -> str | None:
    candidates: list[Any] = []
    for holder in (rule, result):
        properties = holder.get("properties")
        if isinstance(properties, dict):
            tags = properties.get("tags")
            if isinstance(tags, list):
                candidates.extend(tags)
            if properties.get("cwe") is not None:
                candidates.append(properties.get("cwe"))
    for value in candidates:
        match = re.search(r"cwe[-:/ ]?(\d+)", str(value), re.IGNORECASE)
        if match:
            return f"CWE-{match.group(1)}"
    return None


def _parse_semgrep_sarif(stdout: str, root: Path) -> list[dict[str, Any]]:
    try:
        payload = json.loads(stdout or "{}")
    except json.JSONDecodeError:
        return []
    findings: list[dict[str, Any]] = []
    for run in payload.get("runs", []) if isinstance(payload, dict) else []:
        if not isinstance(run, dict):
            continue
        rules = {
            str(rule.get("id")): rule
            for rule in (run.get("tool", {}).get("driver", {}).get("rules", []) or [])
            if isinstance(rule, dict) and rule.get("id")
        }
        for result in run.get("results", []) or []:
            if not isinstance(result, dict):
                continue
            rule_id = str(result.get("ruleId") or "semgrep-rule")
            rule = rules.get(rule_id, {})
            locations = result.get("locations") or []
            phys = {}
            if locations and isinstance(locations[0], dict):
                phys = locations[0].get("physicalLocation", {}) or {}
            artifact = phys.get("artifactLocation", {}) if isinstance(phys, dict) else {}
            region = phys.get("region", {}) if isinstance(phys, dict) else {}
            message = result.get("message", {})
            text = message.get("text") if isinstance(message, dict) else str(message or "")
            findings.append(
                {
                    "rule_id": rule_id,
                    "severity": _sarif_severity(result, rule),
                    "file": _workspace_rel(artifact.get("uri"), root),
                    "line": int(region.get("startLine") or 0),
                    "message": str(text or "")[:1000],
                    "cwe": _sarif_cwe(result, rule),
                    "scanner": "semgrep",
                }
            )
    return findings


def _parse_bandit_json(stdout: str, root: Path) -> list[dict[str, Any]]:
    try:
        payload = json.loads(stdout or "{}")
    except json.JSONDecodeError:
        return []
    findings: list[dict[str, Any]] = []
    results = payload.get("results", []) if isinstance(payload, dict) else []
    for item in results:
        if not isinstance(item, dict):
            continue
        cwe = None
        raw_cwe = item.get("issue_cwe")
        if isinstance(raw_cwe, dict) and raw_cwe.get("id") is not None:
            cwe = f"CWE-{raw_cwe.get('id')}"
        findings.append(
            {
                "rule_id": str(item.get("test_id") or item.get("test_name") or "bandit-rule"),
                "severity": _normalize_severity(item.get("issue_severity")),
                "file": _workspace_rel(item.get("filename"), root),
                "line": int(item.get("line_number") or 0),
                "message": str(item.get("issue_text") or item.get("test_name") or "")[:1000],
                "cwe": cwe,
                "scanner": "bandit",
            }
        )
    return findings


def _run_sast_scanner(
    scanner: str,
    *,
    target: Path,
    root: Path,
    timeout_sec: int,
) -> dict[str, Any]:
    rel = _workspace_rel(target, root) or "."
    executable = shutil.which(scanner)
    status: dict[str, Any] = {"scanner": scanner, "available": bool(executable), "ran": False}
    if not executable:
        status["reason"] = f"{scanner} is not installed"
        return {"status": status, "findings": [], "truncated": False}

    if scanner == "semgrep":
        argv = ["semgrep", "--sarif", "--quiet", "--config", "auto", rel]
        result = run_command(
            argv,
            cwd=root,
            timeout_sec=timeout_sec,
            max_output_chars=_MAX_SCANNER_CHARS,
        )
        status["exit_code"] = result.get("exit_code")
        status["timed_out"] = bool(result.get("timed_out"))
        status["truncated"] = bool(result.get("truncated"))
        if result.get("missing"):
            status["available"] = False
            status["reason"] = "semgrep not found"
            return {"status": status, "findings": [], "truncated": False}
        status["ran"] = result.get("exit_code") in (0, 1)
        if not status["ran"] and not status["timed_out"]:
            status["reason"] = (result.get("stderr") or "semgrep failed").strip()[:300]
        return {
            "status": status,
            "findings": _parse_semgrep_sarif(result.get("stdout") or "", root),
            "truncated": bool(result.get("truncated")),
        }

    argv = ["bandit", "-q", "-f", "json"]
    argv.append("-r" if target.is_dir() else "")
    if argv[-1] == "":
        argv.pop()
    argv.append(rel)
    result = run_command(
        argv,
        cwd=root,
        timeout_sec=timeout_sec,
        max_output_chars=_MAX_SCANNER_CHARS,
    )
    status["exit_code"] = result.get("exit_code")
    status["timed_out"] = bool(result.get("timed_out"))
    status["truncated"] = bool(result.get("truncated"))
    if result.get("missing"):
        status["available"] = False
        status["reason"] = "bandit not found"
        return {"status": status, "findings": [], "truncated": False}
    status["ran"] = result.get("exit_code") in (0, 1)
    if not status["ran"] and not status["timed_out"]:
        status["reason"] = (result.get("stderr") or "bandit failed").strip()[:300]
    return {
        "status": status,
        "findings": _parse_bandit_json(result.get("stdout") or "", root),
        "truncated": bool(result.get("truncated")),
    }


def _dedupe_findings(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[Any, ...]] = set()
    unique: list[dict[str, Any]] = []
    for item in findings:
        key = (
            item.get("rule_id"),
            item.get("file"),
            item.get("line"),
            item.get("message"),
            item.get("cve"),
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


@tool("read")
def sast_scan(
    path: str = ".",
    scanner: str = "auto",
    severity_min: str = "medium",
    max_findings: int = 100,
) -> dict[str, Any]:
    """Run local semgrep/bandit SAST and return normalized SARIF 2.1.0 findings."""
    if not isinstance(scanner, str) or scanner.strip().lower() not in _SAST_SCANNERS:
        raise ToolError(
            "scanner must be one of: " + ", ".join(_SAST_SCANNERS),
            "INVALID_ARGUMENT",
        )
    scanner_name = scanner.strip().lower()
    minimum = _severity_min(severity_min)
    limit = _clamp_limit(max_findings)
    root, target = _resolve_target(path)
    timeout_sec = 120
    requested = (
        ["semgrep", "bandit"] if scanner_name == "auto" else [scanner_name]
    )
    statuses: list[dict[str, Any]] = []
    all_findings: list[dict[str, Any]] = []
    output_truncated = False
    for name in requested:
        outcome = _run_sast_scanner(
            name, target=target, root=root, timeout_sec=timeout_sec
        )
        statuses.append(outcome["status"])
        all_findings.extend(outcome["findings"])
        output_truncated = output_truncated or bool(outcome["truncated"])

    available = any(item.get("available") for item in statuses)
    ran = any(item.get("ran") for item in statuses)
    minimum_rank = _SEVERITY_RANK[minimum]
    filtered = [
        item
        for item in _dedupe_findings(all_findings)
        if _SEVERITY_RANK.get(str(item.get("severity", "medium")), 2) >= minimum_rank
    ]
    filtered = _sort_findings(filtered)
    total = len(filtered)
    capped = filtered[:limit]
    truncated = output_truncated or total > limit
    reason = None
    if not available:
        missing = ", ".join(item["scanner"] for item in statuses)
        reason = f"no SAST scanner is installed ({missing})"
    return ok(
        {
            "available": available,
            "scanner": scanner_name,
            "scanners": statuses,
            "severity_min": minimum,
            "sarif_version": "2.1.0",
            "findings": capped,
            "total_findings": total,
            "count": len(capped),
            "truncated": truncated,
            "reason": reason,
        },
        truncated=truncated,
    )


# -- secret scanning ---------------------------------------------------------
_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "aws-access-key",
        re.compile(r"(?P<secret>(?:AKIA|ASIA|AIDA|AROA)[A-Z0-9]{16})\b"),
        "high",
    ),
    (
        "github-pat",
        re.compile(r"(?P<secret>(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
        "high",
    ),
    (
        "gitlab-pat",
        re.compile(r"(?P<secret>glpat-[A-Za-z0-9_-]{16,})\b"),
        "high",
    ),
    (
        "openai-api-key",
        re.compile(r"(?P<secret>sk-(?:proj-)?[A-Za-z0-9_-]{20,})\b"),
        "high",
    ),
    (
        "anthropic-api-key",
        re.compile(r"(?P<secret>sk-ant-[A-Za-z0-9_-]{20,})\b"),
        "high",
    ),
    (
        "google-api-key",
        re.compile(r"(?P<secret>AIza[0-9A-Za-z_\-]{20,})\b"),
        "high",
    ),
    (
        "private-key",
        re.compile(
            r"(?P<secret>-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----)"
        ),
        "high",
    ),
)
_GENERIC_RE = re.compile(
    r"(?i)(?:api[_-]?key|secret|token|password|passwd|credential|auth[_-]?key)"
    r"\s*[:=]\s*[\"']?(?P<secret>[A-Za-z0-9_./+=\-]{16,})[\"']?"
)
_PLACEHOLDER_RE = re.compile(
    r"(?i)(example|your[_-]|changeme|change[_-]?me|dummy|placeholder|redacted|"
    r"sample|test[_-]?key|xxx{2,}|<[^>]+>)"
)


def _shannon_entropy(text: str) -> float:
    if not text:
        return 0.0
    counts: dict[str, int] = {}
    for char in text:
        counts[char] = counts.get(char, 0) + 1
    length = len(text)
    return -sum((count / length) * math.log2(count / length) for count in counts.values())


def _redact_secret(value: str) -> str:
    text = str(value or "")
    if len(text) <= 2:
        return f"[REDACTED len={len(text)}]"
    if len(text) <= 6:
        return f"[REDACTED len={len(text)}]"
    return f"{text[:2]}...{text[-2:]} (len={len(text)})"


def _is_text_file(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            sample = handle.read(2048)
    except OSError:
        return False
    if b"\x00" in sample:
        return False
    return True


def _iter_scan_files(target: Path, root: Path) -> list[Path]:
    if target.is_file():
        return [target]
    files: list[Path] = []
    for current, dirs, names in os.walk(target, followlinks=False):
        dirs[:] = sorted(
            name
            for name in dirs
            if name not in _SKIP_DIRS
            and not (Path(current) / name).is_symlink()
        )
        for name in sorted(names):
            if len(files) >= _MAX_SCAN_FILES:
                return files
            lower = name.lower()
            if lower in _SKIP_FILE_NAMES or lower.startswith(".env."):
                continue
            if lower.endswith(_SKIP_SUFFIXES):
                continue
            candidate = Path(current) / name
            try:
                resolved = candidate.resolve()
                if not resolved.is_relative_to(root) or not resolved.is_file():
                    continue
                if resolved.stat().st_size > _MAX_FILE_BYTES:
                    continue
            except OSError:
                continue
            files.append(resolved)
    return files


def _builtin_secret_findings(
    files: list[Path], root: Path
) -> tuple[list[dict[str, Any]], int]:
    findings: list[dict[str, Any]] = []
    seen: set[str] = set()
    scanned = 0
    for path in files:
        if not _is_text_file(path):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        scanned += 1
        rel = _workspace_rel(path, root)
        for line_no, line in enumerate(text.splitlines(), start=1):
            occupied: list[tuple[int, int]] = []
            for rule_id, pattern, severity in _PATTERNS:
                for match in pattern.finditer(line):
                    secret = match.group("secret")
                    start, end = match.span("secret")
                    occupied.append((start, end))
                    digest = hashlib.sha256(
                        f"{rel}:{line_no}:{secret}".encode("utf-8", "replace")
                    ).hexdigest()
                    if digest in seen:
                        continue
                    seen.add(digest)
                    findings.append(
                        {
                            "rule_id": rule_id,
                            "severity": severity,
                            "file": rel,
                            "line": line_no,
                            "redacted_secret": _redact_secret(secret),
                            "entropy": round(_shannon_entropy(secret), 2),
                            "scanner": "builtin",
                        }
                    )
            for match in _GENERIC_RE.finditer(line):
                secret = match.group("secret")
                start, end = match.span("secret")
                if any(start < known_end and end > known_start for known_start, known_end in occupied):
                    continue
                if _PLACEHOLDER_RE.search(secret) or _PLACEHOLDER_RE.search(line[:start]):
                    continue
                entropy = _shannon_entropy(secret)
                if entropy < 3.5:
                    continue
                digest = hashlib.sha256(
                    f"{rel}:{line_no}:{secret}".encode("utf-8", "replace")
                ).hexdigest()
                if digest in seen:
                    continue
                seen.add(digest)
                findings.append(
                    {
                        "rule_id": "generic-high-entropy",
                        "severity": "medium",
                        "file": rel,
                        "line": line_no,
                        "redacted_secret": _redact_secret(secret),
                        "entropy": round(entropy, 2),
                        "scanner": "builtin",
                    }
                )
    return findings, scanned


def _gitleaks_findings(
    *,
    target: Path,
    root: Path,
    include_git_history: bool,
    timeout_sec: int,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    status: dict[str, Any] = {
        "scanner": "gitleaks",
        "available": bool(shutil.which("gitleaks")),
        "ran": False,
        "include_git_history": include_git_history,
    }
    if not status["available"]:
        status["reason"] = "gitleaks is not installed"
        return status, []
    findings: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="bridge-gitleaks-") as temp_dir:
        report_path = Path(temp_dir) / "report.json"
        argv = [
            "gitleaks",
            "detect",
            "--source",
            str(target),
            "--report-format",
            "json",
            "--report-path",
            str(report_path),
            "--redact",
        ]
        if not include_git_history:
            argv.insert(2, "--no-git")
        result = run_command(
            argv,
            cwd=root,
            timeout_sec=timeout_sec,
            max_output_chars=200_000,
        )
        status["exit_code"] = result.get("exit_code")
        status["timed_out"] = bool(result.get("timed_out"))
        if result.get("missing"):
            status["available"] = False
            status["reason"] = "gitleaks not found"
            return status, []
        status["ran"] = result.get("exit_code") in (0, 1)
        if not status["ran"] and not status["timed_out"]:
            status["reason"] = (result.get("stderr") or "gitleaks failed").strip()[:300]
        try:
            raw_report = report_path.read_text(encoding="utf-8", errors="replace")
            report = json.loads(raw_report or "[]")
        except (OSError, ValueError):
            report = []
        for item in report if isinstance(report, list) else []:
            if not isinstance(item, dict):
                continue
            secret = str(item.get("Secret") or item.get("Match") or "")
            description = str(item.get("Description") or "detected secret")
            if secret:
                description = description.replace(secret, _redact_secret(secret))
            findings.append(
                {
                    "rule_id": str(item.get("RuleID") or "gitleaks"),
                    "severity": "high",
                    "file": _workspace_rel(item.get("File"), root),
                    "line": int(item.get("StartLine") or 0),
                    "redacted_secret": _redact_secret(secret) if secret else "[REDACTED]",
                    "message": description[:500],
                    "scanner": "gitleaks",
                    "commit": str(item.get("Commit") or "") or None,
                }
            )
    return status, findings


@tool("read")
def secret_scan(
    path: str = ".",
    include_git_history: bool = False,
    max_findings: int = 100,
) -> dict[str, Any]:
    """Scan for secrets with gitleaks and a pure-Python entropy detector; values are redacted."""
    if not isinstance(include_git_history, bool):
        raise ToolError("include_git_history must be a boolean", "INVALID_ARGUMENT")
    limit = _clamp_limit(max_findings)
    root, target = _resolve_target(path)
    timeout_sec = 120
    files = _iter_scan_files(target, root)
    builtin, scanned_files = _builtin_secret_findings(files, root)
    status, gitleaks = _gitleaks_findings(
        target=target,
        root=root,
        include_git_history=include_git_history,
        timeout_sec=timeout_sec,
    )
    combined = _dedupe_findings(
        [
            *builtin,
            *gitleaks,
        ]
    )
    combined = _sort_findings(combined)
    total = len(combined)
    capped = combined[:limit]
    truncated = total > limit or len(files) >= _MAX_SCAN_FILES
    return ok(
        {
            "available": True,
            "path": _workspace_rel(target, root) or ".",
            "files_scanned": scanned_files,
            "scanners": {
                "builtin": {"available": True, "ran": True},
                "gitleaks": status,
            },
            "findings": capped,
            "total_findings": total,
            "count": len(capped),
            "truncated": truncated,
            "redaction": "secret values are shown only as a short prefix/suffix and length",
        },
        truncated=truncated,
    )


# -- dependency CVE scanning -------------------------------------------------
def _detect_ecosystems(target: Path) -> list[str]:
    base = target if target.is_dir() else target.parent
    names = {entry.name for entry in base.iterdir()} if base.exists() and base.is_dir() else set()
    found: list[str] = []
    if any(
        name == "pyproject.toml" or name.startswith("requirements") and name.endswith(".txt")
        for name in names
    ):
        found.append("python")
    if "package.json" in names or "package-lock.json" in names:
        found.append("node")
    if "Cargo.toml" in names or "Cargo.lock" in names:
        found.append("rust")
    return found


def _parse_pip_audit(stdout: str) -> list[dict[str, Any]]:
    try:
        payload = json.loads(stdout or "{}")
    except json.JSONDecodeError:
        return []
    entries = payload if isinstance(payload, list) else payload.get("dependencies", []) if isinstance(payload, dict) else []
    findings: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        package = str(entry.get("name") or "")
        installed = str(entry.get("version") or "") or None
        for vuln in entry.get("vulns", []) or []:
            if not isinstance(vuln, dict):
                continue
            fix_versions = vuln.get("fix_versions") or []
            if isinstance(fix_versions, str):
                fix_versions = [fix_versions]
            findings.append(
                {
                    "cve": str(vuln.get("id") or "UNKNOWN"),
                    "package": package,
                    "installed_version": installed,
                    "fixed_version": ", ".join(str(item) for item in fix_versions) or None,
                    "severity": _normalize_severity(vuln.get("severity")),
                    "description": str(vuln.get("description") or vuln.get("details") or "")[:500],
                    "scanner": "pip-audit",
                }
            )
    return findings


def _npm_advisory_cve(advisory: dict[str, Any]) -> str:
    cves = advisory.get("cves") or []
    if isinstance(cves, list) and cves:
        return str(cves[0])
    if advisory.get("cve"):
        return str(advisory.get("cve"))
    if advisory.get("id"):
        return f"NPM-{advisory.get('id')}"
    return "NPM-ADVISORY"


def _parse_npm_audit(stdout: str) -> list[dict[str, Any]]:
    try:
        payload = json.loads(stdout or "{}")
    except json.JSONDecodeError:
        return []
    if not isinstance(payload, dict):
        return []
    findings: list[dict[str, Any]] = []
    vulnerabilities = payload.get("vulnerabilities")
    if isinstance(vulnerabilities, dict):
        for name, item in vulnerabilities.items():
            if not isinstance(item, dict):
                continue
            via_items = item.get("via") if isinstance(item.get("via"), list) else []
            advisories = [via for via in via_items if isinstance(via, dict)]
            fix = item.get("fixAvailable")
            fixed = fix.get("version") if isinstance(fix, dict) else None
            if advisories:
                for advisory in advisories:
                    findings.append(
                        {
                            "cve": _npm_advisory_cve(advisory),
                            "package": str(name),
                            "installed_version": None,
                            "fixed_version": str(fixed) if fixed else None,
                            "severity": _normalize_severity(advisory.get("severity") or item.get("severity")),
                            "description": str(advisory.get("title") or advisory.get("name") or "")[:500],
                            "scanner": "npm-audit",
                        }
                    )
            else:
                findings.append(
                    {
                        "cve": "NPM-ADVISORY",
                        "package": str(name),
                        "installed_version": None,
                        "fixed_version": str(fixed) if fixed else None,
                        "severity": _normalize_severity(item.get("severity")),
                        "description": "; ".join(str(v) for v in via_items)[:500],
                        "scanner": "npm-audit",
                    }
                )
    advisories = payload.get("advisories")
    if isinstance(advisories, dict):
        for advisory in advisories.values():
            if not isinstance(advisory, dict):
                continue
            findings.append(
                {
                    "cve": _npm_advisory_cve(advisory),
                    "package": str(advisory.get("module_name") or ""),
                    "installed_version": None,
                    "fixed_version": str(advisory.get("patched_versions") or "") or None,
                    "severity": _normalize_severity(advisory.get("severity")),
                    "description": str(advisory.get("title") or "")[:500],
                    "scanner": "npm-audit",
                }
            )
    return findings


def _parse_cargo_audit(stdout: str) -> list[dict[str, Any]]:
    try:
        payload = json.loads(stdout or "{}")
    except json.JSONDecodeError:
        return []
    findings: list[dict[str, Any]] = []
    vulnerabilities = payload.get("vulnerabilities", {}) if isinstance(payload, dict) else {}
    entries = vulnerabilities.get("list", []) if isinstance(vulnerabilities, dict) else []
    for item in entries:
        if not isinstance(item, dict):
            continue
        advisory = item.get("advisory", {}) if isinstance(item.get("advisory"), dict) else {}
        versions = item.get("versions", {}) if isinstance(item.get("versions"), dict) else {}
        package = item.get("package", {}) if isinstance(item.get("package"), dict) else {}
        fixed = versions.get("patched") or []
        if isinstance(fixed, list):
            fixed = ", ".join(str(value) for value in fixed) or None
        aliases = advisory.get("aliases") or []
        cve = next((str(alias) for alias in aliases if str(alias).startswith("CVE-")), None)
        findings.append(
            {
                "cve": cve or str(advisory.get("id") or "UNKNOWN"),
                "package": str(package.get("name") or advisory.get("package") or ""),
                "installed_version": str(package.get("version") or "") or None,
                "fixed_version": str(fixed) if fixed else None,
                "severity": _normalize_severity(advisory.get("severity") or advisory.get("cvss")),
                "description": str(advisory.get("title") or advisory.get("description") or "")[:500],
                "scanner": "cargo-audit",
            }
        )
    return findings


def _parse_trivy(stdout: str, root: Path) -> list[dict[str, Any]]:
    try:
        payload = json.loads(stdout or "{}")
    except json.JSONDecodeError:
        return []
    findings: list[dict[str, Any]] = []
    for result in payload.get("Results", []) if isinstance(payload, dict) else []:
        if not isinstance(result, dict):
            continue
        target = _workspace_rel(result.get("Target"), root)
        for vuln in result.get("Vulnerabilities", []) or []:
            if not isinstance(vuln, dict):
                continue
            findings.append(
                {
                    "cve": str(vuln.get("VulnerabilityID") or "UNKNOWN"),
                    "package": str(vuln.get("PkgName") or ""),
                    "installed_version": str(vuln.get("InstalledVersion") or "") or None,
                    "fixed_version": str(vuln.get("FixedVersion") or "") or None,
                    "severity": _normalize_severity(vuln.get("Severity")),
                    "description": str(vuln.get("Title") or vuln.get("Description") or "")[:500],
                    "file": target,
                    "scanner": "trivy",
                }
            )
    return findings


def _run_dependency_scanner(
    scanner: str,
    *,
    target: Path,
    root: Path,
    ecosystem: str,
    timeout_sec: int,
) -> dict[str, Any]:
    status: dict[str, Any] = {"scanner": scanner, "ecosystem": ecosystem, "available": bool(shutil.which(scanner)), "ran": False}
    if not status["available"]:
        status["reason"] = f"{scanner} is not installed"
        return {"status": status, "findings": []}
    base = target if target.is_dir() else target.parent
    rel = _workspace_rel(target, root) or "."
    if scanner == "trivy":
        argv = ["trivy", "fs", "--quiet", "--format", "json", "--scanners", "vuln", rel]
        parser = lambda out: _parse_trivy(out, root)
    elif scanner == "pip-audit":
        argv = ["pip-audit", "--format", "json"]
        parser = _parse_pip_audit
    elif scanner == "npm":
        argv = ["npm", "audit", "--json"]
        parser = _parse_npm_audit
    else:
        argv = ["cargo", "audit", "--json"]
        parser = _parse_cargo_audit
    result = run_command(
        argv,
        cwd=base,
        timeout_sec=timeout_sec,
        max_output_chars=_MAX_SCANNER_CHARS,
    )
    status["exit_code"] = result.get("exit_code")
    status["timed_out"] = bool(result.get("timed_out"))
    status["truncated"] = bool(result.get("truncated"))
    if result.get("missing"):
        status["available"] = False
        status["reason"] = f"{scanner} not found"
        return {"status": status, "findings": []}
    # fail-on-vulnerability scanners return non-zero when findings exist
    status["ran"] = result.get("exit_code") in (0, 1)
    if not status["ran"] and not status["timed_out"]:
        status["reason"] = (result.get("stderr") or f"{scanner} exited {result.get('exit_code')}").strip()[:300]
    findings = parser(result.get("stdout") or "")
    return {"status": status, "findings": findings}


def _scanner_for_ecosystem(ecosystem: str) -> str:
    return {"python": "pip-audit", "node": "npm", "rust": "cargo"}[ecosystem]


@tool("read")
def dependency_cve_scan(
    path: str = ".",
    ecosystem: str = "auto",
    max_findings: int = 100,
) -> dict[str, Any]:
    """Run available local dependency vulnerability scanners and normalize CVE findings."""
    if not isinstance(ecosystem, str) or ecosystem.strip().lower() not in _ECOSYSTEMS:
        raise ToolError(
            "ecosystem must be one of: " + ", ".join(_ECOSYSTEMS),
            "INVALID_ARGUMENT",
        )
    eco = ecosystem.strip().lower()
    limit = _clamp_limit(max_findings)
    root, target = _resolve_target(path)
    detected = _detect_ecosystems(target)
    selected_ecosystems = detected if eco == "auto" else [eco]
    if eco == "auto" and not selected_ecosystems:
        return ok(
            {
                "available": False,
                "ecosystem": eco,
                "detected_ecosystems": [],
                "scanners": [],
                "findings": [],
                "total_findings": 0,
                "count": 0,
                "truncated": False,
                "reason": "no supported dependency manifest found",
            }
        )

    timeout_sec = 120
    jobs: list[tuple[str, str]] = []
    trivy_available = bool(shutil.which("trivy"))
    if trivy_available and eco == "auto":
        jobs.append(("trivy", "auto"))
    else:
        for item in selected_ecosystems:
            scanner = _scanner_for_ecosystem(item)
            if shutil.which(scanner):
                jobs.append((scanner, item))
            elif trivy_available and ("trivy", "auto") not in jobs:
                jobs.append(("trivy", "auto"))

    statuses: list[dict[str, Any]] = []
    all_findings: list[dict[str, Any]] = []
    output_truncated = False
    for scanner, item_eco in jobs:
        outcome = _run_dependency_scanner(
            scanner,
            target=target,
            root=root,
            ecosystem=item_eco,
            timeout_sec=timeout_sec,
        )
        statuses.append(outcome["status"])
        all_findings.extend(outcome["findings"])
        output_truncated = output_truncated or bool(outcome["status"].get("truncated"))
    available = any(item.get("available") for item in statuses)
    if not jobs:
        available = False
    filtered = _sort_findings(_dedupe_findings(all_findings))
    total = len(filtered)
    capped = filtered[:limit]
    truncated = output_truncated or total > limit
    reason = None
    if not available:
        if not statuses:
            reason = "no dependency vulnerability scanner is installed"
        else:
            reason = "; ".join(
                str(item.get("reason") or f"{item['scanner']} unavailable") for item in statuses
            )
    return ok(
        {
            "available": available,
            "ecosystem": eco,
            "detected_ecosystems": detected,
            "scanners": statuses,
            "findings": capped,
            "total_findings": total,
            "count": len(capped),
            "truncated": truncated,
            "reason": reason,
        },
        truncated=truncated,
    )


__all__ = ["dependency_cve_scan", "sast_scan", "secret_scan"]
