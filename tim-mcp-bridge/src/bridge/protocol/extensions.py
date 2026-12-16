"""MCP protocol extension engines for tasks, apps (UI) and skills.

The helpers in this module are deliberately independent of the MCP SDK so they
can be unit tested and reused by both the stdio and HTTP surfaces. Workspace
policy and path helpers are imported lazily from ``bridge.tools._common`` to
avoid import cycles while the tool package is initialising.
"""

from __future__ import annotations

import html
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

TASKS_EXTENSION = "io.modelcontextprotocol/tasks"
UI_EXTENSION = "io.modelcontextprotocol/ui"
SKILLS_EXTENSION = "io.modelcontextprotocol/skills"
EXTENSION_VERSION = "1.0"

TASK_STATES = (
    "queued",
    "running",
    "input_required",
    "completed",
    "failed",
    "cancelled",
)
TERMINAL_TASK_STATES = frozenset({"completed", "failed", "cancelled"})

WIDGET_TYPES = ("diff_viewer", "telemetry_grid", "chart_series", "table", "form")
MAX_TASK_ARGUMENT_CHARS = 65_536
MAX_STORED_RESULT_CHARS = 1_000_000
MAX_RESULT_CHARS = 100_000
MAX_UI_STRING_CHARS = 8_000
MAX_UI_DEPTH = 12
MAX_UI_ITEMS = 500
MAX_SKILL_FILE_BYTES = 512 * 1024
MAX_SKILL_INSTRUCTIONS_CHARS = 200_000
MAX_SKILL_ASSETS = 50
MAX_SKILL_ASSET_BYTES = 256 * 1024
MAX_SKILL_ASSET_TOTAL_CHARS = 128_000
MAX_SKILL_ASSET_CHARS = 32_000

_SKILL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SKILL_ASSET_SUFFIXES = frozenset(
    {".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".csv", ".py", ".sh", ".js", ".ts"}
)
_PROTECTED_NAMES = frozenset({".env", "bridge-http.env", "bridge_oauth.json"})
_PROTECTED_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
_SKIP_DIRS = frozenset(
    {".git", ".secrets", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache"}
)


class ProtocolError(ValueError):
    """A controlled protocol-extension error with a stable error code."""

    def __init__(self, message: str, code: str = "PROTOCOL_ERROR") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


# -- capability descriptors ---------------------------------------------------
def tasks_capability() -> dict[str, Any]:
    return {
        "extension": TASKS_EXTENSION,
        "version": EXTENSION_VERSION,
        "states": list(TASK_STATES),
        "supports": ["submit", "status", "result", "cancel", "progress"],
    }


def ui_capability() -> dict[str, Any]:
    return {
        "extension": UI_EXTENSION,
        "version": EXTENSION_VERSION,
        "widgets": list(WIDGET_TYPES),
    }


def skills_capability() -> dict[str, Any]:
    return {
        "extension": SKILLS_EXTENSION,
        "version": EXTENSION_VERSION,
        "root": ".mcp_skills",
    }


def protocol_capabilities() -> dict[str, Any]:
    return {
        "extensions": [tasks_capability(), ui_capability(), skills_capability()],
        "tasks": TASKS_EXTENSION,
        "ui": UI_EXTENSION,
        "skills": SKILLS_EXTENSION,
    }


# -- MCP Apps UI descriptors --------------------------------------------------
_DANGEROUS_URI_RE = re.compile(r"(?i)(javascript|vbscript)\s*:|data\s*:\s*text/html")


def sanitize_ui_string(value: str, *, max_chars: int = MAX_UI_STRING_CHARS) -> str:
    """Escape markup and block script-capable URI schemes in one UI string."""
    text = str(value).replace("\x00", "")
    text = _DANGEROUS_URI_RE.sub("[blocked]", text)
    text = html.escape(text, quote=False)
    if len(text) > max_chars:
        text = text[:max_chars]
    return text


def sanitize_ui_value(value: Any, *, depth: int = 0) -> Any:
    """Recursively sanitize a JSON-like UI payload against HTML/script injection."""
    if depth > MAX_UI_DEPTH:
        return "[truncated]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return sanitize_ui_string(value)
    if isinstance(value, dict):
        clean: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= MAX_UI_ITEMS:
                break
            clean_key = sanitize_ui_string(str(key), max_chars=128)
            if clean_key.lower() in {"__proto__", "constructor", "prototype"}:
                continue
            clean[clean_key] = sanitize_ui_value(item, depth=depth + 1)
        return clean
    if isinstance(value, (list, tuple, set)):
        return [sanitize_ui_value(item, depth=depth + 1) for item in list(value)[:MAX_UI_ITEMS]]
    return sanitize_ui_string(str(value))


def build_ui_descriptor(widget_type: str, title: str, payload: Any) -> dict[str, Any]:
    """Validate and build one safe ``io.modelcontextprotocol/ui`` descriptor."""
    if not isinstance(widget_type, str) or widget_type.strip().lower() not in WIDGET_TYPES:
        raise ProtocolError(
            "widget_type must be one of: " + ", ".join(WIDGET_TYPES), "INVALID_WIDGET_TYPE"
        )
    if not isinstance(title, str) or not title.strip():
        raise ProtocolError("title must be a non-empty string", "INVALID_TITLE")
    if len(title) > 200:
        raise ProtocolError("title must be 200 characters or fewer", "INVALID_TITLE")
    if not isinstance(payload, (dict, list)):
        raise ProtocolError("payload must be a JSON object or array", "INVALID_PAYLOAD")
    try:
        encoded = json.dumps(payload, ensure_ascii=False, default=str)
    except (TypeError, ValueError) as exc:
        raise ProtocolError("payload must be JSON serializable", "INVALID_PAYLOAD") from exc
    if len(encoded) > 200_000:
        raise ProtocolError("payload is too large (max 200000 characters)", "PAYLOAD_TOO_LARGE")
    clean_payload = sanitize_ui_value(payload)
    descriptor = {
        "extension": UI_EXTENSION,
        "type": UI_EXTENSION,
        "version": EXTENSION_VERSION,
        "widget_type": widget_type.strip().lower(),
        "title": sanitize_ui_string(title.strip(), max_chars=200),
        "payload": clean_payload,
        "safe": True,
    }
    return descriptor


# -- durable MCP tasks --------------------------------------------------------
def _common_helpers() -> Any:
    from ..tools import _common

    return _common


def _workspace_root(root: Path | str | None = None) -> Path:
    if root is not None:
        return Path(root).expanduser().resolve()
    return _common_helpers().workspace_root().expanduser().resolve()


def task_db_path(root: Path | str | None = None) -> Path:
    """Return the workspace-contained task DB path, creating its directory."""
    base = _workspace_root(root)
    candidate = (base / ".mcp_state" / "tasks.db").resolve()
    if not candidate.is_relative_to(base):
        raise ProtocolError("task database escapes the workspace root", "PATH_DENIED")
    candidate.parent.mkdir(parents=True, exist_ok=True)
    # Re-check after mkdir in case a symlink was planted for .mcp_state.
    resolved = candidate.resolve()
    if not resolved.is_relative_to(base):
        raise ProtocolError("task database escapes the workspace root", "PATH_DENIED")
    return resolved


_TASK_DB_LOCK = threading.RLock()
_TASK_THREADS: dict[str, threading.Thread] = {}
_TASK_CANCEL_EVENTS: dict[str, threading.Event] = {}
_TASK_LOCK = threading.Lock()

_TASK_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS tasks ("
    " task_id TEXT PRIMARY KEY,"
    " tool_name TEXT NOT NULL,"
    " arguments_json TEXT NOT NULL,"
    " label TEXT,"
    " status TEXT NOT NULL CHECK(status IN"
    " ('queued','running','input_required','completed','failed','cancelled')),"
    " progress REAL NOT NULL DEFAULT 0.0,"
    " progress_message TEXT,"
    " result_json TEXT,"
    " result_truncated INTEGER NOT NULL DEFAULT 0,"
    " error TEXT,"
    " cancel_requested INTEGER NOT NULL DEFAULT 0,"
    " created_at TEXT NOT NULL,"
    " started_at TEXT,"
    " updated_at TEXT NOT NULL,"
    " finished_at TEXT"
    ");"
    "CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);"
    "CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created_at);"
)


def _connect_task_db(root: Path | str | None = None) -> sqlite3.Connection:
    path = task_db_path(root)
    conn = sqlite3.connect(str(path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 10000")
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
    except sqlite3.Error:
        pass
    conn.executescript(_TASK_SCHEMA)
    return conn


def _task_row_to_status(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "task_id": row["task_id"],
        "tool_name": row["tool_name"],
        "label": row["label"],
        "status": row["status"],
        "progress": float(row["progress"] or 0.0),
        "progress_message": row["progress_message"],
        "cancel_requested": bool(row["cancel_requested"]),
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "updated_at": row["updated_at"],
        "finished_at": row["finished_at"],
        "result_available": row["result_json"] is not None,
        "error": row["error"],
    }


def _policy_kwargs(snapshot: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(snapshot, dict):
        return {}
    write_allow = snapshot.get("write_allow")
    return {
        "root": snapshot.get("root"),
        "read_only": snapshot.get("read_only"),
        "kill_switch": snapshot.get("kill_switch"),
        "data_dir": snapshot.get("data_dir"),
        "write_allow": tuple(write_allow) if write_allow is not None else None,
    }


def _update_task(
    root: Path | str | None,
    task_id: str,
    *,
    status: str | None = None,
    progress: float | None = None,
    progress_message: str | None = None,
    result_json: str | None = None,
    result_truncated: bool | None = None,
    error: str | None = None,
    started_at: str | None = None,
    finished_at: str | None = None,
    cancel_requested: bool | None = None,
    only_if_not_cancelled: bool = False,
) -> bool:
    fields: list[str] = []
    params: list[Any] = []
    if status is not None:
        fields.append("status = ?")
        params.append(status)
    if progress is not None:
        fields.append("progress = ?")
        params.append(max(0.0, min(float(progress), 1.0)))
    if progress_message is not None:
        fields.append("progress_message = ?")
        params.append(str(progress_message)[:500])
    if result_json is not None:
        fields.append("result_json = ?")
        params.append(result_json)
    if result_truncated is not None:
        fields.append("result_truncated = ?")
        params.append(1 if result_truncated else 0)
    if error is not None:
        fields.append("error = ?")
        params.append(str(error)[:2000])
    if started_at is not None:
        fields.append("started_at = ?")
        params.append(started_at)
    if finished_at is not None:
        fields.append("finished_at = ?")
        params.append(finished_at)
    if cancel_requested is not None:
        fields.append("cancel_requested = ?")
        params.append(1 if cancel_requested else 0)
    fields.append("updated_at = ?")
    params.append(utc_now())
    params.append(task_id)
    clause = " WHERE task_id = ?"
    if only_if_not_cancelled:
        clause += " AND cancel_requested = 0 AND status = 'running'"
    with _TASK_DB_LOCK:
        with _connect_task_db(root) as conn:
            cursor = conn.execute("UPDATE tasks SET " + ", ".join(fields) + clause, params)
            return cursor.rowcount > 0


def _serialize_result(result: Any) -> tuple[str, bool]:
    try:
        text = json.dumps(result, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = json.dumps({"ok": False, "error": "result is not JSON serializable"})
    if len(text) > MAX_STORED_RESULT_CHARS:
        preview = {
            "ok": bool(result.get("ok")) if isinstance(result, dict) else False,
            "truncated": True,
            "preview": text[:MAX_STORED_RESULT_CHARS],
        }
        return json.dumps(preview, ensure_ascii=False), True
    return text, False


def _run_task(
    *,
    root: str,
    task_id: str,
    tool_name: str,
    arguments: dict[str, Any],
    policy_snapshot: dict[str, Any],
    cancel_event: threading.Event,
) -> None:
    try:
        if cancel_event.is_set():
            return
        started = utc_now()
        if not _update_task(root, task_id, status="running", progress=0.1, progress_message="running", started_at=started):
            return
        try:
            common = _common_helpers()
            registry = common.TOOL_REGISTRY
            spec = registry.get(tool_name)
            if not isinstance(spec, dict) or not callable(spec.get("func")):
                raise RuntimeError(f"tool {tool_name!r} is not registered")
            kwargs = _policy_kwargs(policy_snapshot)
            with common.tool_policy(**kwargs):
                result = spec["func"](**arguments)
        except Exception as exc:  # noqa: BLE001 - reported through task state
            if not cancel_event.is_set():
                _update_task(
                    root,
                    task_id,
                    status="failed",
                    progress=1.0,
                    progress_message="failed",
                    error=f"{exc.__class__.__name__}: {exc}",
                    finished_at=utc_now(),
                    only_if_not_cancelled=True,
                )
            return
        if cancel_event.is_set():
            return
        result_json, was_truncated = _serialize_result(result)
        failed = isinstance(result, dict) and result.get("ok") is False
        error = None
        if failed:
            error = str(result.get("error") or "tool returned ok=false")[:2000]
        _update_task(
            root,
            task_id,
            status="failed" if failed else "completed",
            progress=1.0,
            progress_message="failed" if failed else "completed",
            result_json=result_json,
            result_truncated=was_truncated,
            error=error,
            finished_at=utc_now(),
            only_if_not_cancelled=True,
        )
    finally:
        with _TASK_LOCK:
            _TASK_CANCEL_EVENTS.pop(task_id, None)
            _TASK_THREADS.pop(task_id, None)


def submit_task(
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    label: str | None = None,
    *,
    policy_snapshot: dict[str, Any] | None = None,
    root: Path | str | None = None,
) -> dict[str, Any]:
    """Persist a queued task and run it on a daemon worker thread."""
    if not isinstance(tool_name, str) or not tool_name.strip():
        raise ProtocolError("tool_name must be a non-empty string", "INVALID_TOOL_NAME")
    clean_tool = tool_name.strip()
    args = {} if arguments is None else arguments
    if not isinstance(args, dict):
        raise ProtocolError("arguments must be a JSON object", "INVALID_ARGUMENTS")
    try:
        args_json = json.dumps(args, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError) as exc:
        raise ProtocolError("arguments must be JSON serializable", "INVALID_ARGUMENTS") from exc
    if len(args_json) > MAX_TASK_ARGUMENT_CHARS:
        raise ProtocolError("arguments payload is too large", "ARGUMENTS_TOO_LARGE")
    if label is not None and not isinstance(label, str):
        raise ProtocolError("label must be a string", "INVALID_LABEL")
    clean_label = (label or "").strip()[:200] or None
    base = _workspace_root(root)
    snapshot = dict(policy_snapshot) if isinstance(policy_snapshot, dict) else {}
    snapshot.setdefault("root", str(base))
    task_id = "task-" + uuid.uuid4().hex[:16]
    now = utc_now()
    with _TASK_DB_LOCK:
        with _connect_task_db(base) as conn:
            conn.execute(
                "INSERT INTO tasks (task_id, tool_name, arguments_json, label, status,"
                " progress, progress_message, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, 'queued', 0.0, 'queued', ?, ?)",
                (task_id, clean_tool, args_json, clean_label, now, now),
            )
    event = threading.Event()
    with _TASK_LOCK:
        _TASK_CANCEL_EVENTS[task_id] = event
    thread = threading.Thread(
        target=_run_task,
        kwargs={
            "root": str(base),
            "task_id": task_id,
            "tool_name": clean_tool,
            "arguments": args,
            "policy_snapshot": snapshot,
            "cancel_event": event,
        },
        name=f"mcp-task-{task_id[-8:]}",
        daemon=True,
    )
    with _TASK_LOCK:
        _TASK_THREADS[task_id] = thread
    thread.start()
    return {
        "task_id": task_id,
        "tool_name": clean_tool,
        "label": clean_label,
        "status": "queued",
        "progress": 0.0,
        "created_at": now,
        "extension": TASKS_EXTENSION,
    }


def get_task(task_id: str, *, root: Path | str | None = None) -> dict[str, Any]:
    if not isinstance(task_id, str) or not task_id.strip():
        raise ProtocolError("task_id must be a non-empty string", "INVALID_TASK_ID")
    with _TASK_DB_LOCK:
        with _connect_task_db(root) as conn:
            row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id.strip(),)).fetchone()
    if row is None:
        raise ProtocolError(f"task not found: {task_id}", "TASK_NOT_FOUND")
    return _task_row_to_status(row)


def list_tasks(
    *, include_completed: bool = False, root: Path | str | None = None
) -> dict[str, Any]:
    sql = "SELECT * FROM tasks"
    params: list[Any] = []
    if not include_completed:
        sql += " WHERE status NOT IN ('completed','failed','cancelled')"
    sql += " ORDER BY created_at DESC, task_id DESC LIMIT 200"
    with _TASK_DB_LOCK:
        with _connect_task_db(root) as conn:
            rows = conn.execute(sql, params).fetchall()
    tasks = [_task_row_to_status(row) for row in rows]
    return {"tasks": tasks, "count": len(tasks), "extension": TASKS_EXTENSION}


def get_task_result(
    task_id: str, *, max_chars: int = 24_000, root: Path | str | None = None
) -> tuple[dict[str, Any], bool]:
    if isinstance(max_chars, bool):
        raise ProtocolError("max_chars must be an integer", "INVALID_ARGUMENT")
    try:
        cap = max(100, min(int(max_chars), MAX_RESULT_CHARS))
    except (TypeError, ValueError) as exc:
        raise ProtocolError("max_chars must be an integer", "INVALID_ARGUMENT") from exc
    if not isinstance(task_id, str) or not task_id.strip():
        raise ProtocolError("task_id must be a non-empty string", "INVALID_TASK_ID")
    with _TASK_DB_LOCK:
        with _connect_task_db(root) as conn:
            row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id.strip(),)).fetchone()
    if row is None:
        raise ProtocolError(f"task not found: {task_id}", "TASK_NOT_FOUND")
    status = str(row["status"])
    result: Any = None
    truncated = False
    if row["result_json"] is not None:
        try:
            result = json.loads(row["result_json"])
        except (TypeError, ValueError):
            result = row["result_json"]
        encoded = json.dumps(result, ensure_ascii=False, default=str)
        if len(encoded) > cap:
            result = encoded[:cap]
            truncated = True
    if bool(row["result_truncated"]):
        truncated = True
    error = row["error"]
    if error is not None and len(str(error)) > cap:
        error = str(error)[:cap]
        truncated = True
    data = {
        "task_id": row["task_id"],
        "tool_name": row["tool_name"],
        "label": row["label"],
        "status": status,
        "progress": float(row["progress"] or 0.0),
        "progress_message": row["progress_message"],
        "result": result,
        "error": error,
        "truncated": truncated,
        "result_chars": len(json.dumps(result, ensure_ascii=False, default=str)) if result is not None else 0,
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "extension": TASKS_EXTENSION,
    }
    return data, truncated


def cancel_task(task_id: str, *, root: Path | str | None = None) -> dict[str, Any]:
    if not isinstance(task_id, str) or not task_id.strip():
        raise ProtocolError("task_id must be a non-empty string", "INVALID_TASK_ID")
    clean_id = task_id.strip()
    with _TASK_DB_LOCK:
        with _connect_task_db(root) as conn:
            row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (clean_id,)).fetchone()
            if row is None:
                raise ProtocolError(f"task not found: {task_id}", "TASK_NOT_FOUND")
            if row["status"] in TERMINAL_TASK_STATES:
                return _task_row_to_status(row)
            now = utc_now()
            conn.execute(
                "UPDATE tasks SET status = 'cancelled', cancel_requested = 1,"
                " progress_message = 'cancelled', finished_at = ?, updated_at = ?"
                " WHERE task_id = ?",
                (now, now, clean_id),
            )
    with _TASK_LOCK:
        event = _TASK_CANCEL_EVENTS.get(clean_id)
        if event is not None:
            event.set()
    return get_task(clean_id, root=root)


def mark_input_required(
    task_id: str, message: str = "input required", *, root: Path | str | None = None
) -> dict[str, Any]:
    """Set a running task to the ``input_required`` state (protocol helper)."""
    if not _update_task(
        root, task_id, status="input_required", progress_message=str(message)[:500]
    ):
        raise ProtocolError(f"task not found or not running: {task_id}", "TASK_NOT_FOUND")
    return get_task(task_id, root=root)


def set_task_progress(
    task_id: str, progress: float, message: str | None = None, *, root: Path | str | None = None
) -> None:
    _update_task(root, task_id, progress=progress, progress_message=message)


def shutdown_tasks(timeout: float = 0.5) -> None:
    """Signal all tracked tasks to cancel and join workers briefly."""
    with _TASK_LOCK:
        events = list(_TASK_CANCEL_EVENTS.values())
        threads = list(_TASK_THREADS.values())
    for event in events:
        event.set()
    for thread in threads:
        try:
            thread.join(timeout=timeout)
        except RuntimeError:
            pass


class TaskManager:
    """Thin object facade over the module-level durable task functions."""

    def submit(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        label: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return submit_task(tool_name, arguments, label, **kwargs)

    def status(self, task_id: str, **kwargs: Any) -> dict[str, Any]:
        return get_task(task_id, **kwargs)

    def list(self, **kwargs: Any) -> dict[str, Any]:
        return list_tasks(**kwargs)

    def result(self, task_id: str, **kwargs: Any) -> tuple[dict[str, Any], bool]:
        return get_task_result(task_id, **kwargs)

    def cancel(self, task_id: str, **kwargs: Any) -> dict[str, Any]:
        return cancel_task(task_id, **kwargs)

    def shutdown(self) -> None:
        shutdown_tasks()


# -- Skills over MCP ----------------------------------------------------------
def _skills_root() -> Path:
    common = _common_helpers()
    base = common.workspace_root().expanduser().resolve()
    candidate = (base / ".mcp_skills").resolve()
    if not candidate.is_relative_to(base):
        raise ProtocolError("skills directory escapes the workspace root", "PATH_DENIED")
    return candidate


def _is_hidden_or_protected(relative_parts: tuple[str, ...]) -> bool:
    for part in relative_parts:
        lowered = part.lower()
        if lowered.startswith(".") or lowered in _SKIP_DIRS:
            return True
    if relative_parts:
        name = relative_parts[-1].lower()
        if name in _PROTECTED_NAMES or name.endswith(_PROTECTED_SUFFIXES):
            return True
    return False


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.startswith("---\n"):
        return {}, normalized.strip()
    lines = normalized.split("\n")
    end_index = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            end_index = index
            break
    if end_index is None:
        return {}, normalized.strip()
    meta: dict[str, Any] = {}
    current_key: str | None = None
    list_mode = False
    for raw in lines[1:end_index]:
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        stripped = line.strip()
        if list_mode and stripped.startswith("- ") and current_key is not None:
            item = stripped[2:].strip().strip("\"'")
            existing = meta.setdefault(current_key, [])
            if isinstance(existing, list):
                existing.append(item)
            continue
        list_mode = False
        if ":" not in stripped:
            continue
        key, value = stripped.split(":", 1)
        key = key.strip().lower().replace("-", "_")
        if not key:
            continue
        value = value.strip()
        if not value:
            meta[key] = []
            current_key = key
            list_mode = True
            continue
        if value.startswith("[") and value.endswith("]"):
            items = [part.strip().strip("\"'") for part in value[1:-1].split(",") if part.strip()]
            meta[key] = items
            current_key = key
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if value.lower() in {"true", "false"}:
            meta[key] = value.lower() == "true"
        else:
            meta[key] = value
        current_key = key
    body = "\n".join(lines[end_index + 1 :]).strip()
    return meta, body


def _skill_file_ok(path: Path, root: Path) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        return False
    if not resolved.is_relative_to(root):
        return False
    if not resolved.is_file():
        return False
    try:
        if resolved.stat().st_size > MAX_SKILL_FILE_BYTES:
            return False
    except OSError:
        return False
    return not _is_hidden_or_protected(path.relative_to(root).parts)


def _skill_name_for(meta: dict[str, Any], fallback: str) -> str:
    raw = meta.get("name")
    if isinstance(raw, str) and raw.strip() and _SKILL_NAME_RE.fullmatch(raw.strip()):
        return raw.strip()
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", fallback).strip(".-")
    return safe[:128] or "skill"


def _iter_discovered_skill_paths(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    found: list[Path] = []
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    for entry in entries:
        if not _skill_file_ok(entry, root) and not entry.is_dir():
            continue
        name = entry.name
        if name.startswith("."):
            continue
        if entry.is_file() and entry.suffix.lower() == ".md":
            found.append(entry)
        elif entry.is_dir():
            try:
                resolved_dir = entry.resolve()
            except OSError:
                continue
            if not resolved_dir.is_relative_to(root) or entry.name.lower() in _SKIP_DIRS:
                continue
            for candidate_name in ("SKILL.md", "skill.md"):
                candidate = entry / candidate_name
                if _skill_file_ok(candidate, root):
                    found.append(candidate.resolve())
                    break
    return found


def _read_skill_file(path: Path, root: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    text = raw.decode("utf-8", "replace")
    meta, body = _parse_frontmatter(text)
    if path.name.lower() in {"skill.md"}:
        fallback = path.parent.name
    else:
        fallback = path.stem
    name = _skill_name_for(meta, fallback)
    description = meta.get("description")
    if not isinstance(description, str) or not description.strip():
        first_line = next((line.strip() for line in body.splitlines() if line.strip()), "")
        description = first_line[:200]
    tags = meta.get("tags", [])
    if isinstance(tags, str):
        tags = [part.strip() for part in tags.split(",") if part.strip()]
    if not isinstance(tags, list):
        tags = []
    assets_dir: Path | None = None
    if path.name.lower() in {"skill.md"}:
        assets_dir = path.parent
    else:
        candidate = root / path.stem
        if candidate.is_dir():
            try:
                resolved = candidate.resolve()
            except OSError:
                resolved = None
            if resolved is not None and resolved.is_relative_to(root):
                assets_dir = resolved
    metadata = {
        key: value
        for key, value in meta.items()
        if key not in {"name", "description", "tags"}
        and isinstance(value, (str, int, float, bool, list))
    }
    try:
        rel_path = path.relative_to(root).as_posix()
    except ValueError:
        rel_path = path.name
    return {
        "name": name,
        "description": str(description).strip()[:500],
        "tags": [str(tag).strip()[:64] for tag in tags if str(tag).strip()][:30],
        "path": ".mcp_skills/" + rel_path,
        "metadata": metadata,
        "instructions": body,
        "_assets_dir": assets_dir,
    }


def skills_list() -> dict[str, Any]:
    """List safe Markdown skills available under the workspace .mcp_skills tree."""
    root = _skills_root()
    if not root.exists():
        return {"skills": [], "count": 0, "root": ".mcp_skills", "extension": SKILLS_EXTENSION}
    skills: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in _iter_discovered_skill_paths(root):
        try:
            entry = _read_skill_file(path, root)
        except (OSError, ProtocolError):
            continue
        if entry["name"] in seen:
            continue
        seen.add(entry["name"])
        instructions = entry.pop("instructions", "")
        entry.pop("_assets_dir", None)
        entry["instructions_chars"] = len(instructions)
        skills.append(entry)
    return {
        "skills": skills,
        "count": len(skills),
        "root": ".mcp_skills",
        "extension": SKILLS_EXTENSION,
    }


def _collect_skill_assets(assets_dir: Path | None, skills_root: Path) -> list[Path]:
    if assets_dir is None or not assets_dir.is_dir():
        return []
    found: list[Path] = []
    for current, dirs, files in os.walk(assets_dir, followlinks=False):
        dirs[:] = sorted(
            name
            for name in dirs
            if not name.startswith(".") and name.lower() not in _SKIP_DIRS
        )
        base = Path(current)
        for name in sorted(files):
            candidate = base / name
            try:
                resolved = candidate.resolve()
            except OSError:
                continue
            if not resolved.is_file() or not resolved.is_relative_to(skills_root):
                continue
            if not resolved.is_relative_to(assets_dir.resolve()):
                continue
            rel_parts = candidate.relative_to(assets_dir).parts
            if _is_hidden_or_protected(rel_parts):
                continue
            if resolved.suffix.lower() not in _SKILL_ASSET_SUFFIXES:
                continue
            if candidate.name.lower() == "skill.md":
                continue
            found.append(resolved)
            if len(found) >= MAX_SKILL_ASSETS:
                return found
    return found


def _bounded_asset_entry(path: Path, workspace: Path, assets_dir: Path) -> dict[str, Any]:
    rel_asset = path.relative_to(assets_dir.resolve()).as_posix()
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    entry: dict[str, Any] = {
        "name": path.name,
        "path": relative_skill_path(path, workspace),
        "bytes": size,
        "content": None,
        "truncated": False,
    }
    if size > MAX_SKILL_ASSET_BYTES:
        entry["truncated"] = True
        return entry
    try:
        raw = path.read_bytes()
    except OSError:
        return entry
    if b"\x00" in raw[:4096]:
        return entry
    text = raw.decode("utf-8", "replace")
    if len(text) > MAX_SKILL_ASSET_CHARS:
        text = text[:MAX_SKILL_ASSET_CHARS]
        entry["truncated"] = True
    entry["content"] = text
    return entry


def relative_skill_path(path: Path, workspace: Path) -> str:
    try:
        return path.relative_to(workspace).as_posix()
    except ValueError:
        return path.name


def skills_read(skill_name: str, include_assets: bool = False) -> dict[str, Any]:
    """Read one skill by name, with optional bounded safe helper assets."""
    if not isinstance(skill_name, str) or not _SKILL_NAME_RE.fullmatch(skill_name.strip()):
        raise ProtocolError(
            "skill_name must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$", "INVALID_SKILL_NAME"
        )
    clean_name = skill_name.strip()
    root = _skills_root()
    selected: dict[str, Any] | None = None
    assets_dir: Path | None = None
    if root.exists():
        for path in _iter_discovered_skill_paths(root):
            try:
                entry = _read_skill_file(path, root)
            except (OSError, ProtocolError):
                continue
            if entry["name"] == clean_name:
                selected = entry
                assets_dir = entry.get("_assets_dir")
                break
    if selected is None:
        raise ProtocolError(f"skill not found: {clean_name}", "SKILL_NOT_FOUND")
    instructions = str(selected.get("instructions") or "")
    truncated = len(instructions) > MAX_SKILL_INSTRUCTIONS_CHARS
    if truncated:
        instructions = instructions[:MAX_SKILL_INSTRUCTIONS_CHARS]
    workspace = _workspace_root()
    assets: list[dict[str, Any]] = []
    if include_assets:
        total_chars = 0
        for asset_path in _collect_skill_assets(assets_dir, root):
            entry = _bounded_asset_entry(asset_path, workspace, assets_dir)  # type: ignore[arg-type]
            content = entry.get("content")
            if isinstance(content, str):
                remaining = MAX_SKILL_ASSET_TOTAL_CHARS - total_chars
                if remaining <= 0:
                    entry["content"] = None
                    entry["truncated"] = True
                    truncated = True
                elif len(content) > remaining:
                    entry["content"] = content[:remaining]
                    entry["truncated"] = True
                    total_chars += remaining
                    truncated = True
                else:
                    total_chars += len(content)
            if entry.get("truncated"):
                truncated = True
            assets.append(entry)
    data = {
        "name": selected["name"],
        "description": selected["description"],
        "tags": selected["tags"],
        "path": selected["path"],
        "metadata": selected["metadata"],
        "instructions": instructions,
        "instructions_chars": len(instructions),
        "assets_included": bool(include_assets),
        "assets": assets,
        "extension": SKILLS_EXTENSION,
    }
    return {"data": data, "truncated": truncated}


__all__ = [
    "EXTENSION_VERSION",
    "MAX_RESULT_CHARS",
    "ProtocolError",
    "SKILLS_EXTENSION",
    "TASKS_EXTENSION",
    "TASK_STATES",
    "TaskManager",
    "TERMINAL_TASK_STATES",
    "UI_EXTENSION",
    "WIDGET_TYPES",
    "build_ui_descriptor",
    "cancel_task",
    "get_task",
    "get_task_result",
    "list_tasks",
    "mark_input_required",
    "protocol_capabilities",
    "sanitize_ui_string",
    "sanitize_ui_value",
    "set_task_progress",
    "shutdown_tasks",
    "skills_capability",
    "skills_list",
    "skills_read",
    "submit_task",
    "task_db_path",
    "tasks_capability",
    "ui_capability",
    "utc_now",
]


# -- SDK extension descriptors ------------------------------------------------


def server_extensions() -> list[Any]:
    """Return SDK extension objects that advertise Tasks, Apps and Skills."""
    try:
        from mcp.server.extension import Extension  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001 - optional older SDK lacks extensions
        return []

    class _TasksExtension(Extension):
        identifier = TASKS_EXTENSION

        def settings(self) -> dict[str, Any]:
            return tasks_capability()

    class _UiExtension(Extension):
        identifier = UI_EXTENSION

        def settings(self) -> dict[str, Any]:
            return ui_capability()

    class _SkillsExtension(Extension):
        identifier = SKILLS_EXTENSION

        def settings(self) -> dict[str, Any]:
            return skills_capability()

    return [_TasksExtension(), _UiExtension(), _SkillsExtension()]
