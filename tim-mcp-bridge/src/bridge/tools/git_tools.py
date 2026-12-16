"""Git repository tools for the Tim MCP bridge.

Read tools inspect status, diffs, history and blame. Write tools create
branches/worktrees and stage explicit paths before committing. Every path is
resolved inside the workspace root and every git call uses ``shell=False``.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ._common import (
    ToolError,
    ok,
    relative_to_workspace,
    require_write_scope,
    resolve_workspace_path,
    run_command,
    tool,
    workspace_root,
)

GIT_TIMEOUT_SEC = 25

_BAD_REF_CHARS = re.compile(r"[\s~^:?*\[\\]")
_COMMIT_HEADER = re.compile(r"^(\^?[0-9a-fA-F]{40}) (\d+) (\d+)(?: \d+)?$")
_SAFE_REV_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._/@{}^~:-]*$")


def _resolve_repo(repo_path: str) -> Path:
    repo = resolve_workspace_path(repo_path or ".", must_exist=True)
    if not repo.is_dir():
        raise ToolError(f"not a directory: {relative_to_workspace(repo)}", "NOT_A_DIRECTORY")
    return repo


def _run_git(repo: Path, args: list[str], *, timeout_sec: int = GIT_TIMEOUT_SEC) -> dict[str, Any]:
    result = run_command(["git", *args], cwd=repo, timeout_sec=timeout_sec)
    if result.get("missing"):
        raise ToolError("git executable was not found", "GIT_MISSING")
    if result.get("timed_out"):
        raise ToolError(f"git {' '.join(args[:2])} timed out after {timeout_sec}s", "GIT_TIMEOUT")
    if result.get("exit_code") != 0:
        detail = (result.get("stderr") or result.get("stdout") or "").strip()
        detail = " ".join(detail.splitlines())[-300:] or f"exit {result.get('exit_code')}"
        raise ToolError(f"git {' '.join(args[:2])} failed: {detail}", "GIT_FAILED")
    return result


def _git_text(repo: Path, args: list[str], *, timeout_sec: int = GIT_TIMEOUT_SEC) -> str:
    return str(_run_git(repo, args, timeout_sec=timeout_sec).get("stdout") or "")


def _resolve_in_repo(repo: Path, raw: str | None, *, must_exist: bool = False) -> Path:
    if raw is None or not str(raw).strip():
        raise ToolError("path is required", "INVALID_PATH")
    candidate = Path(str(raw).strip()).expanduser()
    target = candidate if candidate.is_absolute() else repo / candidate
    resolved = resolve_workspace_path(str(target), must_exist=must_exist)
    if not resolved.is_relative_to(repo):
        raise ToolError("path must stay inside the repository", "PATH_DENIED")
    return resolved


def _rel_in_repo(repo: Path, target: Path) -> str:
    return target.relative_to(repo).as_posix()


def _validate_rev(rev: Any) -> str:
    value = (rev or "").strip() if isinstance(rev, str) else ""
    if not value:
        raise ToolError("rev is required", "INVALID_REV")
    if value.startswith("-") or not _SAFE_REV_RE.match(value):
        raise ToolError(f"invalid revision: {value!r}", "INVALID_REV")
    return value


def _validate_branch_name(repo: Path, branch_name: str) -> str:
    name = (branch_name or "").strip()
    if not name:
        raise ToolError("branch_name is required", "INVALID_BRANCH")
    if name.startswith("-") or name in {".", ".."} or name.startswith("/") or name.endswith("/"):
        raise ToolError(f"invalid branch name: {name!r}", "INVALID_BRANCH")
    if ".." in name or "@{" in name or name.endswith(".") or name.endswith(".lock"):
        raise ToolError(f"invalid branch name: {name!r}", "INVALID_BRANCH")
    if _BAD_REF_CHARS.search(name) or any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise ToolError(f"invalid branch name: {name!r}", "INVALID_BRANCH")
    result = run_command(
        ["git", "check-ref-format", "--branch", name], cwd=repo, timeout_sec=GIT_TIMEOUT_SEC
    )
    if result.get("missing"):
        raise ToolError("git executable was not found", "GIT_MISSING")
    if result.get("exit_code") != 0:
        raise ToolError(f"invalid branch name: {name!r}", "INVALID_BRANCH")
    return name


def _parse_status_header(header: str) -> tuple[str | None, str | None, int, int]:
    body = header[3:].strip() if header.startswith("## ") else header.strip()
    branch: str | None = body
    upstream: str | None = None
    if body.startswith("No commits yet on "):
        branch = body[len("No commits yet on ") :].strip()
    elif "..." in body:
        left, right = body.split("...", 1)
        branch = left.strip() or None
        upstream = right.split(" ", 1)[0].strip() or None
    elif " " in body:
        branch = body.split(" ", 1)[0].strip() or None
    ahead_match = re.search(r"ahead (\d+)", body)
    behind_match = re.search(r"behind (\d+)", body)
    ahead = int(ahead_match.group(1)) if ahead_match else 0
    behind = int(behind_match.group(1)) if behind_match else 0
    return branch, upstream, ahead, behind


@tool("read")
def git_status(repo_path: str = ".") -> dict[str, Any]:
    """Return branch, ahead/behind counts and staged, unstaged and untracked files."""
    repo = _resolve_repo(repo_path)
    text = _git_text(repo, ["status", "--porcelain=v1", "--branch"])
    lines = [line for line in text.splitlines() if line.strip()]
    branch: str | None = None
    upstream: str | None = None
    ahead = 0
    behind = 0
    staged: list[str] = []
    unstaged: list[str] = []
    untracked: list[str] = []
    entries: list[dict[str, str]] = []

    start = 0
    if lines and lines[0].startswith("##"):
        branch, upstream, ahead, behind = _parse_status_header(lines[0])
        start = 1
    for line in lines[start:]:
        if len(line) < 4:
            continue
        code = line[:2]
        raw_path = line[3:]
        if " -> " in raw_path:
            old_path, new_path = raw_path.split(" -> ", 1)
            display = new_path
        else:
            old_path = None
            new_path = raw_path
            display = raw_path
        entries.append({"status": code, "path": display, "original_path": old_path or ""})
        if code == "??":
            untracked.append(display)
            continue
        if code[0] not in {" ", "?"}:
            staged.append(display)
        if len(code) > 1 and code[1] not in {" ", "?"}:
            unstaged.append(display)

    return ok(
        {
            "repo": relative_to_workspace(repo),
            "branch": branch,
            "upstream": upstream,
            "ahead": ahead,
            "behind": behind,
            "staged": staged,
            "unstaged": unstaged,
            "untracked": untracked,
            "clean": not (staged or unstaged or untracked),
            "entries": entries,
        }
    )


@tool("read")
def git_diff(
    repo_path: str = ".",
    staged: bool = False,
    path: str | None = None,
    max_lines: int = 400,
) -> dict[str, Any]:
    """Return a unified git diff, optionally cached/staged and limited to one path."""
    repo = _resolve_repo(repo_path)
    cap = max(1, min(int(max_lines or 400), 5000))
    args = ["diff", "--no-color"]
    if staged:
        args.append("--cached")
    rel_path: str | None = None
    if path is not None and str(path).strip():
        target = _resolve_in_repo(repo, path)
        rel_path = _rel_in_repo(repo, target)
        args.extend(["--", rel_path])
    text = _git_text(repo, args)
    lines = text.splitlines()
    truncated = len(lines) > cap
    kept = lines[:cap]
    diff = "\n".join(kept)
    if text.endswith("\n") and not truncated and diff:
        diff += "\n"
    return ok(
        {
            "repo": relative_to_workspace(repo),
            "staged": bool(staged),
            "path": rel_path,
            "diff": diff,
            "lines": len(kept),
            "total_lines": len(lines),
            "max_lines": cap,
        },
        truncated=truncated,
    )


@tool("read")
def git_log(
    repo_path: str = ".",
    limit: int = 20,
    path: str | None = None,
) -> dict[str, Any]:
    """Return compact recent commits with hash, author, date and subject."""
    repo = _resolve_repo(repo_path)
    cap = max(1, min(int(limit or 20), 500))
    args = ["log", f"-n{cap}", "--pretty=format:%h%x1f%an%x1f%aI%x1f%s"]
    rel_path: str | None = None
    if path is not None and str(path).strip():
        target = _resolve_in_repo(repo, path)
        rel_path = _rel_in_repo(repo, target)
        args.extend(["--", rel_path])
    result = run_command(["git", *args], cwd=repo, timeout_sec=GIT_TIMEOUT_SEC)
    if result.get("missing"):
        raise ToolError("git executable was not found", "GIT_MISSING")
    if result.get("timed_out"):
        raise ToolError(f"git log timed out after {GIT_TIMEOUT_SEC}s", "GIT_TIMEOUT")
    if result.get("exit_code") != 0:
        stderr = str(result.get("stderr") or "").strip()
        if "does not have any commits" in stderr or "unknown revision" in stderr:
            entries: list[dict[str, str]] = []
        else:
            detail = " ".join(stderr.splitlines())[-300:] or f"exit {result.get('exit_code')}"
            raise ToolError(f"git log failed: {detail}", "GIT_FAILED")
    else:
        entries = []
        for line in str(result.get("stdout") or "").splitlines():
            if not line.strip():
                continue
            parts = line.split("\x1f")
            if len(parts) < 4:
                continue
            entries.append(
                {
                    "hash": parts[0],
                    "author": parts[1],
                    "date": parts[2],
                    "subject": parts[3],
                }
            )
    return ok(
        {
            "repo": relative_to_workspace(repo),
            "limit": cap,
            "path": rel_path,
            "count": len(entries),
            "entries": entries,
        },
        truncated=bool(result.get("truncated")),
    )


def _parse_blame_output(text: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        header = lines[index]
        match = _COMMIT_HEADER.match(header)
        if not match:
            index += 1
            continue
        commit = match.group(1).lstrip("^")
        final_line = int(match.group(3))
        index += 1
        author = ""
        author_time: int | None = None
        summary = ""
        while index < len(lines) and not lines[index].startswith("\t"):
            meta = lines[index]
            key, _, value = meta.partition(" ")
            if key == "author":
                author = value
            elif key == "author-time":
                try:
                    author_time = int(value)
                except ValueError:
                    author_time = None
            elif key == "summary":
                summary = value
            index += 1
        content = lines[index][1:] if index < len(lines) and lines[index].startswith("\t") else ""
        if index < len(lines) and lines[index].startswith("\t"):
            index += 1
        date = (
            datetime.fromtimestamp(author_time, UTC).isoformat(timespec="seconds")
            if author_time is not None
            else None
        )
        entries.append(
            {
                "line": final_line,
                "commit": commit,
                "author": author,
                "date": date,
                "summary": summary,
                "content": content,
            }
        )
    return entries


@tool("read")
def git_blame(
    repo_path: str = ".",
    file_path: str = "",
    start_line: int = 1,
    end_line: int = 100,
) -> dict[str, Any]:
    """Return line-scoped blame entries for a file inside a git repository."""
    repo = _resolve_repo(repo_path)
    if not str(file_path or "").strip():
        raise ToolError("file_path is required", "INVALID_PATH")
    target = _resolve_in_repo(repo, file_path, must_exist=True)
    if not target.is_file():
        raise ToolError(f"not a file: {relative_to_workspace(target)}", "NOT_A_FILE")
    try:
        file_lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        raise ToolError(f"cannot read file: {exc}", "READ_FAILED") from exc
    total = len(file_lines)
    if total == 0:
        raise ToolError("file is empty; no lines to blame", "INVALID_RANGE")
    try:
        start = int(start_line)
        end = int(end_line)
    except (TypeError, ValueError) as exc:
        raise ToolError("start_line and end_line must be integers", "INVALID_RANGE") from exc
    if start < 1 or end < start:
        raise ToolError("line range must satisfy 1 <= start_line <= end_line", "INVALID_RANGE")
    if start > total:
        raise ToolError(f"start_line {start} exceeds file length {total}", "INVALID_RANGE")
    effective_end = min(end, total)
    if effective_end - start > 2000:
        raise ToolError("blame range is limited to 2000 lines per call", "RANGE_TOO_LARGE")
    rel_path = _rel_in_repo(repo, target)
    text = _git_text(
        repo,
        [
            "blame",
            "--line-porcelain",
            "-L",
            f"{start},{effective_end}",
            "--",
            rel_path,
        ],
    )
    entries = _parse_blame_output(text)
    return ok(
        {
            "repo": relative_to_workspace(repo),
            "file_path": relative_to_workspace(target),
            "start_line": start,
            "end_line": effective_end,
            "requested_end_line": end,
            "count": len(entries),
            "entries": entries,
        }
    )


@tool("write")
def git_branch_create(
    repo_path: str = ".",
    branch_name: str = "",
    checkout: bool = True,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Create a git branch, optionally checking it out immediately."""
    repo = _resolve_repo(repo_path)
    if repo.resolve() != workspace_root().expanduser().resolve():
        require_write_scope(repo)
    name = _validate_branch_name(repo, branch_name)
    if checkout:
        _run_git(repo, ["checkout", "-b", name])
    else:
        _run_git(repo, ["branch", name])
    return ok(
        {
            "repo": relative_to_workspace(repo),
            "branch": name,
            "created": True,
            "checked_out": bool(checkout),
        }
    )


@tool("write")
def git_worktree_add(
    repo_path: str = ".",
    worktree_path: str = "",
    branch_name: str = "",
    create_branch: bool = True,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Add a git worktree at a path inside the workspace, optionally on a new branch."""
    repo = _resolve_repo(repo_path)
    if not str(worktree_path or "").strip():
        raise ToolError("worktree_path is required", "INVALID_PATH")
    name = _validate_branch_name(repo, branch_name)
    target = resolve_workspace_path(worktree_path, must_exist=False, allow_root=False)
    require_write_scope(target)
    if target.exists():
        raise ToolError(
            f"worktree path already exists: {relative_to_workspace(target)}", "ALREADY_EXISTS"
        )
    if create_branch:
        _run_git(repo, ["worktree", "add", "-b", name, str(target)])
    else:
        _run_git(repo, ["worktree", "add", str(target), name])
    return ok(
        {
            "repo": relative_to_workspace(repo),
            "worktree_path": relative_to_workspace(target),
            "branch": name,
            "created_branch": bool(create_branch),
        }
    )


@tool("write")
def git_worktree_remove(
    repo_path: str = ".",
    worktree_path: str = "",
    force: bool = False,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Remove a registered git worktree whose path stays inside the workspace."""
    repo = _resolve_repo(repo_path)
    if not str(worktree_path or "").strip():
        raise ToolError("worktree_path is required", "INVALID_PATH")
    target = resolve_workspace_path(worktree_path, must_exist=False, allow_root=False)
    require_write_scope(target)
    args = ["worktree", "remove"]
    if force:
        args.append("--force")
    args.append(str(target))
    _run_git(repo, args)
    return ok(
        {
            "repo": relative_to_workspace(repo),
            "worktree_path": relative_to_workspace(target),
            "removed": True,
            "forced": bool(force),
        }
    )


@tool("write")
def git_stage_and_commit(
    repo_path: str = ".",
    paths: list[str] | None = None,
    message: str = "",
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Stage explicit paths only (never ``add -A``) and create a commit."""
    repo = _resolve_repo(repo_path)
    if not isinstance(paths, list) or not paths:
        raise ToolError("paths must be a non-empty list of explicit paths", "INVALID_PATH")
    clean_message = (message or "").strip()
    if not clean_message:
        raise ToolError("commit message is required", "INVALID_MESSAGE")
    rel_paths: list[str] = []
    for raw in paths:
        if not isinstance(raw, str) or not raw.strip():
            raise ToolError("every path must be a non-empty string", "INVALID_PATH")
        target = _resolve_in_repo(repo, raw)
        if target == repo:
            raise ToolError(
                "refusing to stage the repository root; name explicit paths", "INVALID_PATH"
            )
        require_write_scope(target)
        rel = _rel_in_repo(repo, target)
        if rel not in rel_paths:
            rel_paths.append(rel)
    _run_git(repo, ["add", "--", *rel_paths])
    commit_result = _run_git(repo, ["commit", "-m", clean_message], timeout_sec=GIT_TIMEOUT_SEC)
    commit_hash = _git_text(repo, ["rev-parse", "HEAD"]).strip()
    return ok(
        {
            "repo": relative_to_workspace(repo),
            "paths": rel_paths,
            "staged": len(rel_paths),
            "commit": commit_hash,
            "message": clean_message,
            "summary": " ".join(str(commit_result.get("stdout") or "").splitlines())[:300],
        }
    )


@tool("read")
def git_show(
    repo_path: str = ".",
    rev: str = "HEAD",
    max_lines: int = 400,
) -> dict[str, Any]:
    """Return commit metadata and a line-capped patch for one git revision."""
    repo = _resolve_repo(repo_path)
    revision = _validate_rev(rev)
    try:
        cap = max(1, min(int(max_lines or 400), 2000))
    except (TypeError, ValueError) as exc:
        raise ToolError("max_lines must be an integer", "INVALID_ARGUMENT") from exc

    meta_text = _git_text(
        repo,
        ["show", "-s", "--no-color", "--format=%H%x1f%an%x1f%aI%x1f%s", revision, "--"],
    )
    parts = meta_text.strip().split("\x1f")
    hash_value = parts[0] if len(parts) > 0 else ""
    author = parts[1] if len(parts) > 1 else ""
    date = parts[2] if len(parts) > 2 else ""
    subject = parts[3] if len(parts) > 3 else ""

    patch_text = _git_text(
        repo, ["show", "--no-color", "--stat", "--patch", revision, "--"]
    )
    lines = patch_text.splitlines()
    truncated = len(lines) > cap
    kept = lines[:cap]
    diff = "\n".join(kept)
    if patch_text.endswith("\n") and not truncated and diff:
        diff += "\n"
    return ok(
        {
            "repo": relative_to_workspace(repo),
            "rev": revision,
            "commit": {
                "hash": hash_value,
                "author": author,
                "date": date,
                "subject": subject,
            },
            "hash": hash_value,
            "author": author,
            "date": date,
            "subject": subject,
            "diff": diff,
            "lines": len(kept),
            "total_lines": len(lines),
            "max_lines": cap,
        },
        truncated=truncated,
    )


@tool("write")
def git_stash_or_restore(
    repo_path: str = ".",
    action: str = "stash",
    paths: list[str] | None = None,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Stash changes, pop a stash, or restore explicit paths to HEAD."""
    repo = _resolve_repo(repo_path)
    if repo.resolve() != workspace_root().expanduser().resolve():
        require_write_scope(repo)
    kind = (action or "").strip().lower()
    if kind not in {"stash", "pop", "restore"}:
        raise ToolError("action must be stash, pop or restore", "INVALID_ACTION")

    rel_paths: list[str] = []
    if paths is not None:
        if not isinstance(paths, list) or not all(isinstance(p, str) and p.strip() for p in paths):
            raise ToolError("paths must be a list of non-empty strings", "INVALID_PATH")
        for raw in paths:
            target = _resolve_in_repo(repo, raw)
            if target == repo:
                raise ToolError("paths must name explicit files", "INVALID_PATH")
            require_write_scope(target)
            rel = _rel_in_repo(repo, target)
            if rel not in rel_paths:
                rel_paths.append(rel)

    if kind == "stash":
        args = ["stash", "push", "-m", "bridge-stash"]
        if rel_paths:
            args.extend(["--", *rel_paths])
    elif kind == "pop":
        if rel_paths:
            raise ToolError("paths are not supported for pop", "INVALID_PATH")
        args = ["stash", "pop"]
    else:
        if not rel_paths:
            raise ToolError("restore requires explicit paths", "INVALID_PATH")
        args = ["restore", "--", *rel_paths]

    result = _run_git(repo, args)
    summary = " ".join(str(result.get("stdout") or "").splitlines())[:300]
    return ok(
        {
            "repo": relative_to_workspace(repo),
            "action": kind,
            "paths": rel_paths,
            "summary": summary,
            "stderr": str(result.get("stderr") or "").strip()[:300],
        }
    )


__all__ = [
    "git_blame",
    "git_branch_create",
    "git_diff",
    "git_log",
    "git_show",
    "git_stage_and_commit",
    "git_stash_or_restore",
    "git_status",
    "git_worktree_add",
    "git_worktree_remove",
]
