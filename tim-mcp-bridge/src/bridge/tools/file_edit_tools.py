"""Surgical file editing tools for the Tim MCP bridge.

Read tools return line-numbered windows. Write tools validate every path inside
the workspace root, honour the configured write scope, preserve file modes and
commit changes atomically. All write tools require ``approve=true`` through the
shared :func:`bridge.tools._common.tool` wrapper.
"""

from __future__ import annotations

import difflib
import hashlib
import os
import re
import shutil
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

from ._common import (
    ToolError,
    ok,
    relative_to_workspace,
    require_write_scope,
    resolve_workspace_path,
    tool,
)

MAX_READ_LINES = 2000
MAX_DIFF_CHARS = 4000
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _is_bool(value: Any) -> bool:
    return isinstance(value, bool)


def _require_file_path(file_path: Any) -> Path:
    if not isinstance(file_path, str) or not file_path.strip():
        raise ToolError("file_path must be a non-empty string", "INVALID_PATH")
    target = resolve_workspace_path(file_path, must_exist=True)
    if not target.is_file():
        raise ToolError(f"not a file: {relative_to_workspace(target)}", "NOT_A_FILE")
    return target


def _read_utf8(target: Path) -> str:
    rel = relative_to_workspace(target)
    try:
        raw = target.read_bytes()
    except OSError as exc:
        raise ToolError(f"cannot read {rel}: {exc}", "READ_FAILED") from exc
    if b"\x00" in raw[:4096]:
        raise ToolError(f"{rel} appears to be a binary file", "BINARY_FILE")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ToolError(f"{rel} is not UTF-8 text", "BINARY_FILE") from exc


def _atomic_write(target: Path, new_text: str, *, default_mode: int = 0o644) -> None:
    rel = relative_to_workspace(target)
    tmp_path: Path | None = None
    try:
        if target.exists():
            mode = target.stat().st_mode & 0o7777
        else:
            mode = default_mode
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            dir=str(target.parent),
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(new_text)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp_path, mode)
        except OSError:
            pass
        os.replace(tmp_path, target)
        tmp_path = None
    except OSError as exc:
        raise ToolError(f"cannot write {rel}: {exc}", "WRITE_FAILED") from exc
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def _unified_diff(old_text: str, new_text: str, rel: str) -> tuple[str, bool]:
    if old_text == new_text:
        return "", False
    lines = list(
        difflib.unified_diff(
            old_text.splitlines(),
            new_text.splitlines(),
            fromfile=f"a/{rel}",
            tofile=f"b/{rel}",
            lineterm="",
        )
    )
    diff_text = "\n".join(lines)
    if len(diff_text) > MAX_DIFF_CHARS:
        return diff_text[:MAX_DIFF_CHARS] + "\n... (truncated)", True
    return diff_text, False


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@tool("read")
def read_file_lines(
    file_path: str,
    start_line: int = 1,
    end_line: int = 250,
) -> dict[str, Any]:
    """Return a 1-indexed window of a UTF-8 workspace file with line numbers."""
    target = _require_file_path(file_path)
    if _is_bool(start_line) or _is_bool(end_line):
        raise ToolError("line numbers must be integers", "INVALID_ARGUMENT")
    try:
        start = int(start_line)
        stop = int(end_line)
    except (TypeError, ValueError) as exc:
        raise ToolError("line numbers must be integers", "INVALID_ARGUMENT") from exc
    if start < 1:
        raise ToolError("start_line must be >= 1", "OUT_OF_RANGE")
    if stop < start:
        raise ToolError("end_line must be >= start_line", "OUT_OF_RANGE")

    text = _read_utf8(target)
    lines = text.splitlines()
    total = len(lines)
    effective_end = min(stop, total)
    truncated = stop > total
    if effective_end - start + 1 > MAX_READ_LINES:
        effective_end = start + MAX_READ_LINES - 1
        truncated = True
    if start > total:
        window: list[dict[str, Any]] = []
        numbered = ""
        effective_end = start - 1
    else:
        window = [
            {"line": number, "text": lines[number - 1]}
            for number in range(start, effective_end + 1)
        ]
        width = max(4, len(str(effective_end)))
        numbered = "\n".join(
            f"{item['line']:>{width}} | {item['text']}" for item in window
        )
    rel = relative_to_workspace(target)
    data = {
        "path": rel,
        "start_line": start,
        "end_line": effective_end,
        "total_lines": total,
        "line_count": len(window),
        "lines": window,
        "numbered": numbered,
        "truncated": truncated,
    }
    return ok(data, truncated=truncated)


@tool("write")
def replace_exact_block(
    file_path: str,
    target_block: str,
    replacement_block: str,
    expected_count: int = 1,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Replace an exact text block when it matches the expected number of times."""
    if not isinstance(target_block, str) or target_block == "":
        raise ToolError("target_block must be a non-empty string", "INVALID_ARGUMENT")
    if not isinstance(replacement_block, str):
        raise ToolError("replacement_block must be a string", "INVALID_ARGUMENT")
    if "\x00" in target_block or "\x00" in replacement_block:
        raise ToolError("text blocks must not contain NUL bytes", "INVALID_ARGUMENT")
    if _is_bool(expected_count):
        raise ToolError("expected_count must be a positive integer", "INVALID_ARGUMENT")
    try:
        count_expected = int(expected_count)
    except (TypeError, ValueError) as exc:
        raise ToolError("expected_count must be a positive integer", "INVALID_ARGUMENT") from exc
    if count_expected < 1:
        raise ToolError("expected_count must be >= 1", "INVALID_ARGUMENT")

    target = _require_file_path(file_path)
    require_write_scope(target)
    old_text = _read_utf8(target)
    matches = old_text.count(target_block)
    if matches == 0:
        raise ToolError("target_block was not found in the file", "NO_MATCH")
    if matches != count_expected:
        raise ToolError(
            f"target_block matched {matches} time(s); expected {count_expected}",
            "MATCH_COUNT_MISMATCH",
        )
    new_text = old_text.replace(target_block, replacement_block, count_expected)
    rel = relative_to_workspace(target)
    diff, diff_truncated = _unified_diff(old_text, new_text, rel)
    changed = old_text != new_text
    if changed:
        _atomic_write(target, new_text)
    data = {
        "path": rel,
        "matches": matches,
        "replaced": count_expected if changed else 0,
        "changed": changed,
        "lines_before": len(old_text.splitlines()),
        "lines_after": len(new_text.splitlines()),
        "sha256": _sha256(new_text),
        "diff": diff,
    }
    return ok(data, truncated=diff_truncated)


@tool("write")
def patch_line_range(
    file_path: str,
    start_line: int,
    end_line: int,
    replacement: str,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Atomically replace an inclusive 1-indexed line range in a workspace file."""
    if not isinstance(replacement, str):
        raise ToolError("replacement must be a string", "INVALID_ARGUMENT")
    if "\x00" in replacement:
        raise ToolError("replacement must not contain NUL bytes", "INVALID_ARGUMENT")
    if _is_bool(start_line) or _is_bool(end_line):
        raise ToolError("line numbers must be integers", "INVALID_ARGUMENT")
    try:
        start = int(start_line)
        stop = int(end_line)
    except (TypeError, ValueError) as exc:
        raise ToolError("line numbers must be integers", "INVALID_ARGUMENT") from exc

    target = _require_file_path(file_path)
    require_write_scope(target)
    old_text = _read_utf8(target)
    lines = old_text.splitlines(keepends=True)
    if not lines:
        raise ToolError("file is empty; no line range can be replaced", "OUT_OF_RANGE")
    if not (1 <= start <= stop <= len(lines)):
        raise ToolError(
            f"line range must satisfy 1 <= start_line <= end_line <= {len(lines)}",
            "OUT_OF_RANGE",
        )
    had_trailing_newline = old_text.endswith(("\n", "\r"))
    if replacement == "":
        new_block: list[str] = []
    else:
        new_block = replacement.splitlines(keepends=True)
        if new_block and not new_block[-1].endswith(("\n", "\r")):
            if stop < len(lines) or had_trailing_newline:
                new_block[-1] += "\n"
        if (
            new_block
            and stop == len(lines)
            and not had_trailing_newline
            and new_block[-1].endswith(("\n", "\r"))
        ):
            new_block[-1] = new_block[-1].rstrip("\r\n")
    new_lines = lines[: start - 1] + new_block + lines[stop:]
    new_text = "".join(new_lines)
    rel = relative_to_workspace(target)
    diff, diff_truncated = _unified_diff(old_text, new_text, rel)
    changed = old_text != new_text
    if changed:
        _atomic_write(target, new_text)
    data = {
        "path": rel,
        "start_line": start,
        "end_line": stop,
        "lines_before": len(lines),
        "lines_after": len(new_lines),
        "lines_replaced": stop - start + 1,
        "changed": changed,
        "sha256": _sha256(new_text),
        "diff": diff,
    }
    return ok(data, truncated=diff_truncated)


def _parse_diff_path(raw: str) -> str | None:
    text = raw.split("\t", 1)[0].strip()
    if text == "/dev/null":
        return None
    if text.startswith(("a/", "b/")):
        text = text[2:]
    if not text:
        raise ToolError("diff header contains an empty path", "INVALID_DIFF")
    if "\x00" in text:
        raise ToolError("diff path contains a NUL byte", "PATH_DENIED")
    text = text.replace("\\", "/")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        raise ToolError("absolute paths are not allowed in diffs", "PATH_DENIED")
    parts = PurePosixPath(text).parts
    if not parts or any(part == ".." for part in parts):
        raise ToolError("path traversal in diff is not allowed", "PATH_DENIED")
    if parts == (".",) or text in {"", "."}:
        raise ToolError("diff path must name a file", "INVALID_DIFF")
    return text


def _parse_unified_diff(diff_text: str) -> list[dict[str, Any]]:
    if not isinstance(diff_text, str) or not diff_text.strip():
        raise ToolError("diff_text must be a non-empty string", "INVALID_DIFF")
    if "\x00" in diff_text:
        raise ToolError("diff_text contains a NUL byte", "INVALID_DIFF")
    lines = diff_text.splitlines()
    sections: list[dict[str, Any]] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.strip() == "" or line.startswith(("diff ", "index ")):
            index += 1
            continue
        if not line.startswith("--- "):
            raise ToolError(
                f"malformed unified diff: expected '---' header, got {line[:80]!r}",
                "INVALID_DIFF",
            )
        old_raw = line[4:]
        if index + 1 >= len(lines) or not lines[index + 1].startswith("+++ "):
            raise ToolError(
                "malformed unified diff: '---' header must be followed by '+++'",
                "INVALID_DIFF",
            )
        new_raw = lines[index + 1][4:]
        index += 2
        old_path = _parse_diff_path(old_raw)
        new_path = _parse_diff_path(new_raw)
        hunks: list[dict[str, Any]] = []
        while index < len(lines):
            current = lines[index]
            if current.startswith("--- ") and index + 1 < len(lines) and lines[index + 1].startswith("+++ "):
                break
            match = _HUNK_RE.match(current)
            if match is None:
                if current.startswith(("diff ", "index ")) or current.strip() == "":
                    index += 1
                    continue
                raise ToolError(
                    f"malformed unified diff: expected hunk header, got {current[:80]!r}",
                    "INVALID_DIFF",
                )
            old_start = int(match.group(1))
            old_count = int(match.group(2) or "1")
            new_start = int(match.group(3))
            new_count = int(match.group(4) or "1")
            index += 1
            hunk_lines: list[tuple[str, str]] = []
            seen_old = 0
            seen_new = 0
            while index < len(lines) and (seen_old < old_count or seen_new < new_count):
                raw = lines[index]
                if raw.startswith("\\"):
                    index += 1
                    continue
                if raw.startswith(" "):
                    tag, content = " ", raw[1:]
                    seen_old += 1
                    seen_new += 1
                elif raw.startswith("-"):
                    tag, content = "-", raw[1:]
                    seen_old += 1
                elif raw.startswith("+"):
                    tag, content = "+", raw[1:]
                    seen_new += 1
                elif raw == "":
                    tag, content = " ", ""
                    seen_old += 1
                    seen_new += 1
                else:
                    raise ToolError(
                        f"malformed unified diff hunk line: {raw[:80]!r}",
                        "INVALID_DIFF",
                    )
                hunk_lines.append((tag, content))
                index += 1
            if seen_old != old_count or seen_new != new_count:
                raise ToolError(
                    "malformed unified diff: hunk line counts do not match header",
                    "INVALID_DIFF",
                )
            while index < len(lines) and lines[index].startswith("\\"):
                index += 1
            hunks.append(
                {
                    "old_start": old_start,
                    "old_count": old_count,
                    "new_start": new_start,
                    "new_count": new_count,
                    "lines": hunk_lines,
                }
            )
        if not hunks:
            raise ToolError("malformed unified diff: file section has no hunks", "INVALID_DIFF")
        sections.append({"old_path": old_path, "new_path": new_path, "hunks": hunks})
    if not sections:
        raise ToolError("diff_text contains no file sections", "INVALID_DIFF")
    return sections


def _apply_hunks(original_text: str, hunks: list[dict[str, Any]], *, is_new: bool = False) -> str:
    original_lines = original_text.splitlines()
    had_trailing_newline = original_text.endswith("\n")
    output: list[str] = []
    position = 0
    for hunk in hunks:
        old_start = int(hunk["old_start"])
        old_count = int(hunk["old_count"])
        if old_count == 0:
            target_index = old_start
        else:
            target_index = old_start - 1
        if target_index < position or target_index > len(original_lines):
            raise ToolError(
                "unified diff hunk does not apply at the expected line position",
                "HUNK_MISMATCH",
            )
        output.extend(original_lines[position:target_index])
        position = target_index
        for tag, content in hunk["lines"]:
            if tag == " ":
                if position >= len(original_lines) or original_lines[position] != content:
                    raise ToolError(
                        f"unified diff context mismatch at line {position + 1}",
                        "HUNK_MISMATCH",
                    )
                output.append(content)
                position += 1
            elif tag == "-":
                if position >= len(original_lines) or original_lines[position] != content:
                    raise ToolError(
                        f"unified diff deletion mismatch at line {position + 1}",
                        "HUNK_MISMATCH",
                    )
                position += 1
            elif tag == "+":
                output.append(content)
    output.extend(original_lines[position:])
    result = "\n".join(output)
    if output and (had_trailing_newline or is_new):
        result += "\n"
    return result


@tool("write")
def apply_unified_diff(
    diff_text: str,
    dry_run: bool = False,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Atomically apply a multi-file unified diff with path checks and rollback."""
    if not _is_bool(dry_run):
        raise ToolError("dry_run must be a boolean", "INVALID_ARGUMENT")
    sections = _parse_unified_diff(diff_text)
    plans: list[dict[str, Any]] = []
    seen_paths: set[Path] = set()
    for section in sections:
        old_rel = section["old_path"]
        new_rel = section["new_path"]
        is_new = old_rel is None
        is_delete = new_rel is None
        if is_new and is_delete:
            raise ToolError("diff section has /dev/null on both sides", "INVALID_DIFF")
        if is_new:
            assert new_rel is not None
            rel_path = new_rel
        elif is_delete:
            assert old_rel is not None
            rel_path = old_rel
        else:
            if old_rel != new_rel:
                raise ToolError(
                    f"renames are not supported by apply_unified_diff: {old_rel} -> {new_rel}",
                    "INVALID_DIFF",
                )
            rel_path = new_rel
        target = resolve_workspace_path(rel_path, must_exist=not is_new, allow_root=False)
        if target in seen_paths:
            raise ToolError(
                f"diff modifies the same file more than once: {rel_path}",
                "INVALID_DIFF",
            )
        seen_paths.add(target)
        require_write_scope(target)
        if is_new:
            if target.exists():
                raise ToolError(
                    f"cannot create {rel_path}: file already exists", "ALREADY_EXISTS"
                )
            if not target.parent.exists() or not target.parent.is_dir():
                raise ToolError(
                    f"cannot create {rel_path}: parent directory does not exist",
                    "PARENT_MISSING",
                )
            old_text = ""
        else:
            if not target.is_file():
                raise ToolError(f"not a file: {rel_path}", "NOT_A_FILE")
            old_text = _read_utf8(target)
        new_text = _apply_hunks(old_text, section["hunks"], is_new=is_new)
        if is_delete and new_text.strip("\r\n") != "":
            raise ToolError(
                "deletion hunk did not remove all file content", "HUNK_MISMATCH"
            )
        action = "create" if is_new else "delete" if is_delete else "modify"
        plans.append(
            {
                "target": target,
                "path": relative_to_workspace(target),
                "action": action,
                "old_text": old_text,
                "new_text": new_text,
                "changed": old_text != new_text or is_new or is_delete,
            }
        )

    changed_plans = [plan for plan in plans if plan["changed"]]
    if not dry_run:
        backups: list[dict[str, Any]] = []
        applied: list[dict[str, Any]] = []
        try:
            for plan in changed_plans:
                target = plan["target"]
                if plan["action"] == "delete":
                    prior_mode = target.stat().st_mode & 0o7777
                    target.unlink()
                    backups.append(
                        {
                            "target": target,
                            "existed": True,
                            "text": plan["old_text"],
                            "mode": prior_mode,
                        }
                    )
                    applied.append(plan)
                else:
                    existed = target.exists()
                    prior_mode = target.stat().st_mode & 0o7777 if existed else None
                    if existed:
                        backups.append(
                            {
                                "target": target,
                                "existed": True,
                                "text": plan["old_text"],
                                "mode": prior_mode,
                            }
                        )
                    else:
                        backups.append({"target": target, "existed": False})
                    _atomic_write(target, plan["new_text"])
                    applied.append(plan)
        except Exception as exc:  # noqa: BLE001 - rollback then report
            for backup in reversed(backups):
                target = backup["target"]
                try:
                    if backup["existed"]:
                        mode = backup.get("mode")
                        if mode is not None:
                            try:
                                os.chmod(target, mode)
                            except OSError:
                                pass
                        for candidate in (target,):
                            tmp = candidate.parent / f".{candidate.name}.rollback.tmp"
                            tmp.write_text(backup["text"], encoding="utf-8", newline="")
                            if mode is not None:
                                try:
                                    os.chmod(tmp, mode)
                                except OSError:
                                    pass
                            os.replace(tmp, candidate)
                    else:
                        target.unlink(missing_ok=True)
                except OSError:
                    continue
            if isinstance(exc, ToolError):
                raise
            raise ToolError(f"apply_unified_diff failed and was rolled back: {exc}", "WRITE_FAILED") from exc

    files = [
        {
            "path": plan["path"],
            "action": plan["action"],
            "changed": plan["changed"],
            "lines_before": len(plan["old_text"].splitlines()),
            "lines_after": len(plan["new_text"].splitlines()),
            "sha256": _sha256(plan["new_text"]) if plan["action"] != "delete" else None,
        }
        for plan in plans
    ]
    data = {
        "dry_run": dry_run,
        "changed": bool(changed_plans),
        "changed_count": len(changed_plans),
        "file_count": len(files),
        "files": files,
    }
    return ok(data)


@tool("write")
def create_or_overwrite_file(
    file_path: str,
    content: str,
    create_dirs: bool = True,
    overwrite: bool = True,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Create a workspace file, creating parent directories when asked."""
    if not isinstance(file_path, str) or not file_path.strip():
        raise ToolError("file_path must be a non-empty string", "INVALID_PATH")
    if not isinstance(content, str):
        raise ToolError("content must be a string", "INVALID_ARGUMENT")
    if "\x00" in content:
        raise ToolError("content must not contain NUL bytes", "INVALID_ARGUMENT")
    if not _is_bool(create_dirs) or not _is_bool(overwrite):
        raise ToolError("create_dirs and overwrite must be booleans", "INVALID_ARGUMENT")
    target = resolve_workspace_path(file_path, must_exist=False, allow_root=False)
    require_write_scope(target)
    existed = target.exists()
    if existed and not target.is_file():
        raise ToolError(
            f"not a file: {relative_to_workspace(target)}", "NOT_A_FILE"
        )
    if existed and not overwrite:
        raise ToolError(
            f"file already exists: {relative_to_workspace(target)}", "ALREADY_EXISTS"
        )
    parent = target.parent
    if not parent.exists():
        if not create_dirs:
            raise ToolError(
                f"parent directory does not exist: {relative_to_workspace(parent)}",
                "PARENT_MISSING",
            )
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ToolError(f"cannot create parent directory: {exc}", "WRITE_FAILED") from exc
    elif not parent.is_dir():
        raise ToolError(
            f"parent path is not a directory: {relative_to_workspace(parent)}",
            "NOT_A_DIRECTORY",
        )
    _atomic_write(target, content)
    rel = relative_to_workspace(target)
    data = {
        "path": rel,
        "created": not existed,
        "overwritten": existed,
        "bytes_written": len(content.encode("utf-8")),
        "lines": len(content.splitlines()),
        "sha256": _sha256(content),
    }
    return ok(data)


@tool("write")
def move_or_delete_file(
    file_path: str,
    dest_path: str | None = None,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Move a workspace file to dest_path, or delete it when dest_path is None."""
    target = _require_file_path(file_path)
    require_write_scope(target)
    rel = relative_to_workspace(target)
    if dest_path is None:
        try:
            target.unlink()
        except OSError as exc:
            raise ToolError(f"cannot delete {rel}: {exc}", "DELETE_FAILED") from exc
        return ok({"action": "delete", "path": rel, "deleted": True})

    if not isinstance(dest_path, str) or not dest_path.strip():
        raise ToolError("dest_path must be a non-empty string or None", "INVALID_PATH")
    destination = resolve_workspace_path(dest_path, must_exist=False, allow_root=False)
    require_write_scope(destination)
    if destination == target:
        raise ToolError("source and destination are the same file", "SAME_PATH")
    if destination.exists():
        if destination.is_dir():
            raise ToolError(
                f"destination is a directory: {relative_to_workspace(destination)}",
                "NOT_A_FILE",
            )
        raise ToolError(
            f"destination already exists: {relative_to_workspace(destination)}",
            "ALREADY_EXISTS",
        )
    if not destination.parent.exists() or not destination.parent.is_dir():
        raise ToolError(
            f"destination parent directory does not exist: {relative_to_workspace(destination.parent)}",
            "PARENT_MISSING",
        )
    try:
        os.rename(target, destination)
    except OSError as exc:
        if getattr(exc, "errno", None) == getattr(os, "EXDEV", -1):
            try:
                shutil.move(str(target), str(destination))
            except OSError as inner:
                raise ToolError(
                    f"cannot move {rel}: {inner}", "MOVE_FAILED"
                ) from inner
        else:
            raise ToolError(f"cannot move {rel}: {exc}", "MOVE_FAILED") from exc
    return ok(
        {
            "action": "move",
            "path": rel,
            "dest_path": relative_to_workspace(destination),
            "moved": True,
        }
    )


__all__ = [
    "apply_unified_diff",
    "create_or_overwrite_file",
    "move_or_delete_file",
    "patch_line_range",
    "read_file_lines",
    "replace_exact_block",
]
