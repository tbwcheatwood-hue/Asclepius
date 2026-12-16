"""Workspace scratchpad and read-only SQLite inspection tools.

The scratchpad persists engineering notes and decisions through the trusted
``ide_server.memory`` approval queue. ``sqlite_inspect`` opens workspace SQLite
files strictly read-only and permits only single SELECT/EXPLAIN statements.
"""

from __future__ import annotations

import re
import sqlite3
import urllib.parse
from pathlib import Path
from typing import Any

from ._common import (
    ToolError,
    ok,
    relative_to_workspace,
    resolve_workspace_path,
    tool,
)
from .data_web_tools import (
    _DANGEROUS_SQL_RE,
    _json_safe,
    _load_memory_api,
    _memory_db_path,
    _read_tags,
    _sanitize_sql,
    _strip_leading_sql_comments,
    _write_tags,
)

_SCRATCHPAD_NAMESPACE = "scratchpad"
_INSPECT_KEYWORDS = frozenset({"select", "explain"})


def _validate_inspect_sql(sql: str) -> str:
    """Allow one read-only SELECT or EXPLAIN statement, nothing else."""
    if not isinstance(sql, str) or not sql.strip():
        raise ToolError("sql must not be empty", "SQL_DENIED")
    if "\x00" in sql:
        raise ToolError("sql contains a NUL byte", "SQL_DENIED")
    text = _strip_leading_sql_comments(sql)
    if not text:
        raise ToolError("sql must not be empty", "SQL_DENIED")
    check = _sanitize_sql(text).strip()
    if check.endswith(";"):
        check = check[:-1].rstrip()
    if ";" in check:
        raise ToolError("only one SQL statement is allowed", "SQL_DENIED")
    match = re.match(r"^([A-Za-z]+)\b", check)
    if match is None:
        raise ToolError("sql must start with SELECT or EXPLAIN", "SQL_DENIED")
    keyword = match.group(1).lower()
    if keyword not in _INSPECT_KEYWORDS:
        raise ToolError("only SELECT and EXPLAIN statements are allowed", "SQL_DENIED")
    if _DANGEROUS_SQL_RE.search(check) or "writable_schema" in check.lower():
        raise ToolError("SQL contains a forbidden write statement", "SQL_DENIED")
    if keyword == "explain":
        inner = check[len(match.group(0)) :].lstrip()
        inner_match = re.match(r"^([A-Za-z]+)\b", inner)
        if inner_match is not None and inner_match.group(1).lower() not in {
            "select",
            "query",
            "plan",
            "explain",
        }:
            raise ToolError("EXPLAIN is limited to SELECT statements", "SQL_DENIED")
        if inner_match is not None and inner_match.group(1).lower() == "explain":
            deeper = inner[len(inner_match.group(0)) :].lstrip()
            deeper_match = re.match(r"^([A-Za-z]+)\b", deeper)
            if deeper_match is None or deeper_match.group(1).lower() not in {
                "select",
                "query",
                "plan",
            }:
                raise ToolError("EXPLAIN is limited to SELECT statements", "SQL_DENIED")
    if keyword == "select":
        first = check[len(match.group(0)) :].lstrip()
        if not first:
            raise ToolError("incomplete SELECT statement", "SQL_DENIED")
    return text


@tool("read")
def scratchpad_search(query: str = "", limit: int = 10) -> dict[str, Any]:
    """Search persistent workspace scratchpad notes and decisions."""
    try:
        bounded = max(1, min(int(limit), 100))
    except (TypeError, ValueError) as exc:
        raise ToolError("limit must be an integer", "INVALID_ARGUMENT") from exc
    text = "" if query is None else str(query)
    db_path = _memory_db_path()
    if not db_path.is_file():
        return ok(
            {
                "query": text,
                "key": None,
                "namespace": _SCRATCHPAD_NAMESPACE,
                "count": 0,
                "records": [],
                "available": False,
                "limit": bounded,
                "reason": "memory database not found",
                "db_path": str(db_path),
            }
        )
    Database, MemoryStore, _, _ = _load_memory_api()
    try:
        store = MemoryStore(Database(db_path))
        records = store.search(
            query=text, namespace=_SCRATCHPAD_NAMESPACE, limit=bounded
        )
        tags_map = _read_tags(db_path, records)
        for record in records:
            marker = (record.get("namespace"), record.get("key"))
            record["tags"] = tags_map.get(marker, [])
    except Exception as exc:  # noqa: BLE001 - reported, not hidden
        raise ToolError(
            f"scratchpad search failed: {exc.__class__.__name__}: {exc}",
            "MEMORY_ERROR",
        ) from exc
    return ok(
        {
            "query": text,
            "key": None,
            "namespace": _SCRATCHPAD_NAMESPACE,
            "count": len(records),
            "records": records,
            "available": True,
            "limit": bounded,
            "db_path": str(db_path),
        }
    )


@tool("write")
def scratchpad_upsert(
    key: str,
    value: str,
    tags: list[str] | None = None,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Create or update a persistent scratchpad note with optional tags."""
    Database, MemoryStore, validate_key, validate_value = _load_memory_api()
    try:
        clean_key = validate_key(key)
        clean_value = validate_value(value)
    except Exception as exc:  # noqa: BLE001 - validation refusal is reported
        raise ToolError(str(exc), "INVALID_MEMORY_INPUT") from exc
    if tags is None:
        clean_tags: list[str] = []
    elif isinstance(tags, (list, tuple)):
        clean_tags = [str(tag).strip() for tag in tags if str(tag).strip()][:20]
    else:
        raise ToolError("tags must be a list of strings", "INVALID_ARGUMENT")

    db_path = _memory_db_path()
    reason = "bridge scratchpad_upsert"
    if clean_tags:
        reason += " tags=" + ",".join(clean_tags)
    try:
        store = MemoryStore(Database(db_path))
        matches = store.search(query=clean_key, namespace=_SCRATCHPAD_NAMESPACE, limit=200)
        existing = next(
            (record for record in matches if record.get("key") == clean_key), None
        )
        if existing is not None:
            proposal = store.propose(
                operation="update",
                namespace=_SCRATCHPAD_NAMESPACE,
                key=clean_key,
                value=clean_value,
                target_id=str(existing["id"]),
                source="bridge-tool",
                reason=reason,
            )
            _, record = store.approve(proposal_id=proposal["id"], actor="bridge-tool")
            created, updated = False, True
        else:
            proposal = store.propose(
                operation="create",
                namespace=_SCRATCHPAD_NAMESPACE,
                key=clean_key,
                value=clean_value,
                source="bridge-tool",
                reason=reason,
            )
            _, record = store.approve(proposal_id=proposal["id"], actor="bridge-tool")
            created, updated = True, False
        _write_tags(db_path, _SCRATCHPAD_NAMESPACE, clean_key, clean_tags)
    except Exception as exc:  # noqa: BLE001 - reported, not hidden
        raise ToolError(
            f"scratchpad upsert failed: {exc.__class__.__name__}: {exc}",
            "MEMORY_ERROR",
        ) from exc
    return ok(
        {
            "key": clean_key,
            "namespace": _SCRATCHPAD_NAMESPACE,
            "value": clean_value,
            "tags": clean_tags,
            "created": created,
            "updated": updated,
            "proposal_id": proposal["id"],
            "record": record,
            "db_path": str(db_path),
        }
    )


@tool("read")
def sqlite_inspect(
    db_path: str,
    sql: str,
    params: list[Any] | tuple[Any, ...] | dict[str, Any] | None = None,
    max_rows: int = 200,
) -> dict[str, Any]:
    """Run one read-only SELECT or EXPLAIN query against a workspace SQLite file."""
    path = resolve_workspace_path(db_path, must_exist=True, allow_root=False)
    if not path.is_file():
        raise ToolError(f"not a SQLite file: {db_path}", "NOT_A_FILE")
    if isinstance(max_rows, bool):
        raise ToolError("max_rows must be an integer", "INVALID_ARGUMENT")
    try:
        row_cap = max(1, min(int(max_rows), 1000))
    except (TypeError, ValueError) as exc:
        raise ToolError("max_rows must be an integer", "INVALID_ARGUMENT") from exc
    if params is not None and not isinstance(params, (list, tuple, dict)):
        raise ToolError("params must be a list, tuple, object or null", "INVALID_PARAMS")
    statement = _validate_inspect_sql(sql)
    encoded_path = urllib.parse.quote(str(path), safe="/")
    uri = f"file:{encoded_path}?mode=ro"
    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=5.0)
        connection.execute("PRAGMA query_only = ON")
        cursor = connection.cursor()
        if params is None:
            cursor.execute(statement)
        else:
            cursor.execute(statement, params)
        columns = [item[0] for item in (cursor.description or [])]
        raw_rows = cursor.fetchmany(row_cap + 1) if columns else []
        truncated_rows = len(raw_rows) > row_cap
        rows = [
            {column: _json_safe(value) for column, value in zip(columns, row)}
            for row in raw_rows[:row_cap]
        ]
    except sqlite3.Error as exc:
        raise ToolError(f"sqlite inspect failed: {exc}", "SQLITE_ERROR") from exc
    finally:
        if connection is not None:
            connection.close()
    return ok(
        {
            "db_path": relative_to_workspace(path),
            "sql": statement.strip(),
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "max_rows": row_cap,
            "truncated": truncated_rows,
            "mode": "ro",
        },
        truncated=truncated_rows,
    )


__all__ = ["scratchpad_search", "scratchpad_upsert", "sqlite_inspect"]
