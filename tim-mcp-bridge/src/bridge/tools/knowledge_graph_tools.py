"""Persistent entity-relation knowledge graph tools.

Entities, timestamped observations and directed relations are stored in a
workspace-local SQLite database at ``.mcp_state/knowledge_graph.db``. An FTS5
index accelerates text lookup when SQLite was built with FTS5; a LIKE fallback
keeps the graph usable on minimal SQLite builds.
"""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator

from ._common import (
    ToolError,
    ok,
    relative_to_workspace,
    resolve_workspace_path,
    tool,
)

_MAX_NAME = 240
_MAX_TYPE = 120
_MAX_OBSERVATION = 4000
_MAX_OBSERVATIONS_PER_CALL = 100
_MAX_METADATA_CHARS = 32_768
_MAX_DEPTH = 5
_MAX_LIMIT = 500


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _db_path() -> Path:
    target = resolve_workspace_path(".mcp_state/knowledge_graph.db", must_exist=False)
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def _fts_available(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='entity_fts'"
    ).fetchone()
    return row is not None


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS entities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            entity_type TEXT NOT NULL,
            metadata TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS observations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_id INTEGER NOT NULL,
            observation TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(entity_id, observation),
            FOREIGN KEY(entity_id) REFERENCES entities(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS relations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id INTEGER NOT NULL,
            target_id INTEGER NOT NULL,
            relation TEXT NOT NULL,
            weight REAL NOT NULL DEFAULT 1.0,
            metadata TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(source_id, relation, target_id),
            FOREIGN KEY(source_id) REFERENCES entities(id) ON DELETE CASCADE,
            FOREIGN KEY(target_id) REFERENCES entities(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_relations_source ON relations(source_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_relations_target ON relations(target_id)"
    )
    try:
        conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS entity_fts USING fts5(
                entity_id UNINDEXED,
                name,
                entity_type,
                observations_text
            )
            """
        )
    except sqlite3.Error:
        # FTS5 is optional; queries fall back to LIKE search.
        pass


@contextlib.contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    path = _db_path()
    conn = sqlite3.connect(str(path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.Error:
            pass
        _ensure_schema(conn)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _validate_name(value: Any, label: str = "name") -> str:
    if not isinstance(value, str):
        raise ToolError(f"{label} must be a string", "INVALID_ARGUMENT")
    text = value.strip()
    if not text or "\x00" in text or len(text) > _MAX_NAME:
        raise ToolError(
            f"{label} must be 1..{_MAX_NAME} characters without NUL bytes",
            "INVALID_ARGUMENT",
        )
    return text


def _validate_type(value: Any) -> str:
    if value is None:
        return "unknown"
    if not isinstance(value, str):
        raise ToolError("entity_type must be a string", "INVALID_ARGUMENT")
    text = value.strip()
    if not text or "\x00" in text or len(text) > _MAX_TYPE:
        raise ToolError(
            f"entity_type must be 1..{_MAX_TYPE} characters", "INVALID_ARGUMENT"
        )
    return text


def _validate_relation(value: Any) -> str:
    if not isinstance(value, str):
        raise ToolError("relation must be a string", "INVALID_ARGUMENT")
    text = value.strip().lower()
    if not text or "\x00" in text or len(text) > 120:
        raise ToolError("relation must be 1..120 characters", "INVALID_ARGUMENT")
    return text


def _normalize_observations(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        items: list[Any] = [value]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise ToolError("observations must be a string or list of strings", "INVALID_ARGUMENT")
    if len(items) > _MAX_OBSERVATIONS_PER_CALL:
        raise ToolError(
            f"at most {_MAX_OBSERVATIONS_PER_CALL} observations are allowed per call",
            "INVALID_ARGUMENT",
        )
    clean: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            raise ToolError("every observation must be a string", "INVALID_ARGUMENT")
        text = item.strip()
        if not text:
            continue
        if "\x00" in text or len(text) > _MAX_OBSERVATION:
            raise ToolError(
                f"observations must be at most {_MAX_OBSERVATION} characters",
                "INVALID_ARGUMENT",
            )
        if text not in seen:
            seen.add(text)
            clean.append(text)
    return clean


def _normalize_metadata(value: Any, *, label: str = "metadata") -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ToolError(f"{label} must be an object", "INVALID_ARGUMENT")
    try:
        encoded = json.dumps(value, default=str, sort_keys=True)
    except (TypeError, ValueError) as exc:
        raise ToolError(f"{label} is not JSON-serializable", "INVALID_ARGUMENT") from exc
    if len(encoded) > _MAX_METADATA_CHARS:
        raise ToolError(f"{label} is too large", "INVALID_ARGUMENT")
    # Normalize through JSON so stored data is guaranteed serializable.
    return json.loads(encoded)


def _load_metadata(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _entity_observations(conn: sqlite3.Connection, entity_id: int) -> list[str]:
    rows = conn.execute(
        "SELECT observation FROM observations WHERE entity_id = ? ORDER BY id",
        (entity_id,),
    ).fetchall()
    return [str(row["observation"]) for row in rows]


def _sync_fts(
    conn: sqlite3.Connection, entity_id: int, name: str, entity_type: str
) -> None:
    if not _fts_available(conn):
        return
    observations = "\n".join(_entity_observations(conn, entity_id))
    try:
        conn.execute("DELETE FROM entity_fts WHERE entity_id = ?", (entity_id,))
        conn.execute(
            "INSERT INTO entity_fts(entity_id, name, entity_type, observations_text)"
            " VALUES (?, ?, ?, ?)",
            (entity_id, name, entity_type, observations),
        )
    except sqlite3.Error:
        pass


def _entity_payload(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "name": str(row["name"]),
        "entity_type": str(row["entity_type"]),
        "observations": _entity_observations(conn, int(row["id"])),
        "metadata": _load_metadata(row["metadata"]),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def _get_or_create_entity(
    conn: sqlite3.Connection, name: str, entity_type: str, now: str
) -> tuple[sqlite3.Row, bool]:
    row = conn.execute(
        "SELECT * FROM entities WHERE name = ? COLLATE NOCASE ORDER BY id LIMIT 1",
        (name,),
    ).fetchone()
    if row is not None:
        return row, False
    cursor = conn.execute(
        "INSERT INTO entities(name, entity_type, metadata, created_at, updated_at)"
        " VALUES (?, ?, '{}', ?, ?)",
        (name, entity_type, now, now),
    )
    entity_id = int(cursor.lastrowid)
    row = conn.execute("SELECT * FROM entities WHERE id = ?", (entity_id,)).fetchone()
    assert row is not None
    return row, True


@tool("write")
def graph_add_entity(
    name: str,
    entity_type: str,
    observations: list[str] | str | None = None,
    metadata: dict[str, Any] | None = None,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Create or merge a knowledge-graph entity and append deduplicated observations."""
    clean_name = _validate_name(name)
    clean_type = _validate_type(entity_type)
    clean_observations = _normalize_observations(observations)
    clean_metadata = _normalize_metadata(metadata)
    now = _now()
    added_observations = 0

    with _connect() as conn:
        row, created = _get_or_create_entity(conn, clean_name, clean_type, now)
        entity_id = int(row["id"])
        if not created:
            old_metadata = _load_metadata(row["metadata"])
            merged_metadata = {**old_metadata, **clean_metadata}
            new_type = clean_type if clean_type != "unknown" else str(row["entity_type"])
            conn.execute(
                "UPDATE entities SET entity_type = ?, metadata = ?, updated_at = ?"
                " WHERE id = ?",
                (new_type, json.dumps(merged_metadata, default=str, sort_keys=True), now, entity_id),
            )
        else:
            conn.execute(
                "UPDATE entities SET metadata = ?, updated_at = ? WHERE id = ?",
                (json.dumps(clean_metadata, default=str, sort_keys=True), now, entity_id),
            )
        for observation in clean_observations:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO observations(entity_id, observation, created_at)"
                " VALUES (?, ?, ?)",
                (entity_id, observation, now),
            )
            if cursor.rowcount:
                added_observations += 1
        if added_observations:
            conn.execute("UPDATE entities SET updated_at = ? WHERE id = ?", (now, entity_id))
        fresh = conn.execute("SELECT * FROM entities WHERE id = ?", (entity_id,)).fetchone()
        assert fresh is not None
        _sync_fts(conn, entity_id, str(fresh["name"]), str(fresh["entity_type"]))
        entity = _entity_payload(conn, fresh)
        db_path = relative_to_workspace(_db_path())

    return ok(
        {
            "id": entity["id"],
            "name": entity["name"],
            "entity_type": entity["entity_type"],
            "created": created,
            "added_observations": added_observations,
            "observation_count": len(entity["observations"]),
            "observations": entity["observations"],
            "metadata": entity["metadata"],
            "entity": entity,
            "db_path": db_path,
        }
    )


@tool("write")
def graph_link(
    source_name: str,
    relation: str,
    target_name: str,
    weight: float = 1.0,
    metadata: dict[str, Any] | None = None,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Create or update a directed relation between two knowledge-graph entities."""
    source = _validate_name(source_name, "source_name")
    target = _validate_name(target_name, "target_name")
    clean_relation = _validate_relation(relation)
    if isinstance(weight, bool):
        raise ToolError("weight must be a number", "INVALID_ARGUMENT")
    try:
        clean_weight = float(weight)
    except (TypeError, ValueError) as exc:
        raise ToolError("weight must be a number", "INVALID_ARGUMENT") from exc
    if clean_weight != clean_weight or clean_weight in {float("inf"), float("-inf")}:
        raise ToolError("weight must be finite", "INVALID_ARGUMENT")
    clean_metadata = _normalize_metadata(metadata)
    now = _now()

    with _connect() as conn:
        source_row, source_created = _get_or_create_entity(conn, source, "unknown", now)
        target_row, target_created = _get_or_create_entity(conn, target, "unknown", now)
        source_id = int(source_row["id"])
        target_id = int(target_row["id"])
        existing = conn.execute(
            "SELECT * FROM relations WHERE source_id = ? AND relation = ? AND target_id = ?",
            (source_id, clean_relation, target_id),
        ).fetchone()
        if existing is not None:
            merged_metadata = {
                **_load_metadata(existing["metadata"]),
                **clean_metadata,
            }
            conn.execute(
                "UPDATE relations SET weight = ?, metadata = ?, updated_at = ? WHERE id = ?",
                (
                    clean_weight,
                    json.dumps(merged_metadata, default=str, sort_keys=True),
                    now,
                    int(existing["id"]),
                ),
            )
            relation_id = int(existing["id"])
            created = False
        else:
            cursor = conn.execute(
                "INSERT INTO relations(source_id, target_id, relation, weight, metadata,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    source_id,
                    target_id,
                    clean_relation,
                    clean_weight,
                    json.dumps(clean_metadata, default=str, sort_keys=True),
                    now,
                    now,
                ),
            )
            relation_id = int(cursor.lastrowid)
            created = True
        for entity_id, row in ((source_id, source_row), (target_id, target_row)):
            _sync_fts(conn, entity_id, str(row["name"]), str(row["entity_type"]))
        source_row = conn.execute("SELECT * FROM entities WHERE id = ?", (source_id,)).fetchone()
        target_row = conn.execute("SELECT * FROM entities WHERE id = ?", (target_id,)).fetchone()
        assert source_row is not None and target_row is not None

    edge = {
        "id": relation_id,
        "source": str(source_row["name"]),
        "target": str(target_row["name"]),
        "relation": clean_relation,
        "weight": clean_weight,
        "metadata": clean_metadata,
        "created": created,
    }
    return ok(
        {
            **edge,
            "source_name": edge["source"],
            "target_name": edge["target"],
            "source_created": source_created,
            "target_created": target_created,
            "edge": edge,
        }
    )


def _fts_search_ids(conn: sqlite3.Connection, query: str, limit: int) -> list[int]:
    if not _fts_available(conn):
        return []
    tokens = re.findall(r"[A-Za-z0-9_]+", query.lower())
    if not tokens:
        return []
    match = " OR ".join('"' + token.replace('"', '""') + '"' for token in tokens)
    try:
        rows = conn.execute(
            "SELECT entity_id FROM entity_fts WHERE entity_fts MATCH ?"
            " ORDER BY bm25(entity_fts) LIMIT ?",
            (match, limit),
        ).fetchall()
        return [int(row["entity_id"]) for row in rows]
    except sqlite3.Error:
        return []


def _like_search_ids(conn: sqlite3.Connection, query: str, limit: int) -> list[int]:
    pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    rows = conn.execute(
        """
        SELECT e.id
        FROM entities e
        LEFT JOIN observations o ON o.entity_id = e.id
        WHERE e.name LIKE ? ESCAPE '\\'
           OR e.entity_type LIKE ? ESCAPE '\\'
           OR o.observation LIKE ? ESCAPE '\\'
        GROUP BY e.id
        ORDER BY e.id
        LIMIT ?
        """,
        (pattern, pattern, pattern, limit),
    ).fetchall()
    return [int(row["id"]) for row in rows]


def _relation_filter_set(value: Any) -> set[str]:
    if value is None:
        return set()
    if isinstance(value, str):
        items = [value]
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        raise ToolError("relation_filter must be a string or list of strings", "INVALID_ARGUMENT")
    clean: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            raise ToolError("relation_filter items must be strings", "INVALID_ARGUMENT")
        for part in item.split(","):
            text = part.strip().lower()
            if text:
                clean.add(text)
    return clean


@tool("read")
def graph_query_neighbors(
    query: str,
    depth: int = 2,
    relation_filter: list[str] | str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Search entities and return a bounded multi-hop neighborhood subgraph."""
    if not isinstance(query, str) or not query.strip():
        raise ToolError("query must be a non-empty string", "INVALID_ARGUMENT")
    clean_query = query.strip()
    if isinstance(depth, bool):
        raise ToolError("depth must be an integer", "INVALID_ARGUMENT")
    try:
        clean_depth = int(depth)
    except (TypeError, ValueError) as exc:
        raise ToolError("depth must be an integer", "INVALID_ARGUMENT") from exc
    if clean_depth < 0 or clean_depth > _MAX_DEPTH:
        raise ToolError(f"depth must be between 0 and {_MAX_DEPTH}", "INVALID_ARGUMENT")
    if isinstance(limit, bool):
        raise ToolError("limit must be an integer", "INVALID_ARGUMENT")
    try:
        clean_limit = int(limit)
    except (TypeError, ValueError) as exc:
        raise ToolError("limit must be an integer", "INVALID_ARGUMENT") from exc
    if clean_limit < 1:
        raise ToolError("limit must be at least 1", "INVALID_ARGUMENT")
    clean_limit = min(clean_limit, _MAX_LIMIT)
    relations_filter = _relation_filter_set(relation_filter)

    with _connect() as conn:
        seed_rows = conn.execute(
            "SELECT * FROM entities WHERE name = ? COLLATE NOCASE ORDER BY id LIMIT ?",
            (clean_query, clean_limit),
        ).fetchall()
        if not seed_rows:
            ids = _fts_search_ids(conn, clean_query, clean_limit)
            if not ids:
                ids = _like_search_ids(conn, clean_query, clean_limit)
            seed_rows = []
            if ids:
                placeholders = ",".join("?" for _ in ids)
                rows = conn.execute(
                    f"SELECT * FROM entities WHERE id IN ({placeholders})",
                    tuple(ids),
                ).fetchall()
                by_id = {int(row["id"]): row for row in rows}
                seed_rows = [by_id[entity_id] for entity_id in ids if entity_id in by_id]

        if not seed_rows:
            return ok(
                {
                    "query": clean_query,
                    "depth": clean_depth,
                    "limit": clean_limit,
                    "seeds": [],
                    "entities": [],
                    "relations": [],
                    "truncated": False,
                }
            )

        seed_ids = [int(row["id"]) for row in seed_rows[:clean_limit]]
        visited: dict[int, int] = {}
        queue: deque[tuple[int, int]] = deque()
        for entity_id in seed_ids:
            if len(visited) >= clean_limit:
                break
            visited[entity_id] = 0
            queue.append((entity_id, 0))
        seed_set = set(visited)
        edge_map: dict[tuple[int, str, int], sqlite3.Row] = {}
        truncated = len(seed_rows) > clean_limit or _has_more_seeds(conn, clean_query, clean_limit)

        while queue:
            entity_id, distance = queue.popleft()
            if distance >= clean_depth:
                continue
            sql = (
                "SELECT * FROM relations WHERE (source_id = ? OR target_id = ?)"
            )
            params: list[Any] = [entity_id, entity_id]
            if relations_filter:
                placeholders = ",".join("?" for _ in relations_filter)
                sql += f" AND relation IN ({placeholders})"
                params.extend(sorted(relations_filter))
            sql += " ORDER BY id"
            for edge in conn.execute(sql, params).fetchall():
                source_id = int(edge["source_id"])
                target_id = int(edge["target_id"])
                if source_id not in visited and target_id not in visited:
                    continue
                other = target_id if source_id == entity_id else source_id
                edge_map.setdefault(
                    (source_id, str(edge["relation"]), target_id), edge
                )
                if other in visited:
                    continue
                if len(visited) >= clean_limit:
                    truncated = True
                    continue
                visited[other] = distance + 1
                queue.append((other, distance + 1))

        # Keep edges whose two endpoints are in the explored subgraph.
        kept_edges = [
            edge
            for (source_id, _relation, target_id), edge in edge_map.items()
            if source_id in visited and target_id in visited
        ]
        entity_ids = list(visited.keys())
        placeholders = ",".join("?" for _ in entity_ids)
        rows = conn.execute(
            f"SELECT * FROM entities WHERE id IN ({placeholders})", tuple(entity_ids)
        ).fetchall()
        row_by_id = {int(row["id"]): row for row in rows}
        name_by_id = {int(row["id"]): str(row["name"]) for row in rows}
        entities: list[dict[str, Any]] = []
        for entity_id in entity_ids:
            row = row_by_id.get(entity_id)
            if row is None:
                continue
            payload = _entity_payload(conn, row)
            payload["depth"] = visited[entity_id]
            payload["is_seed"] = entity_id in seed_set
            entities.append(payload)
        relations = [
            {
                "source": name_by_id.get(int(edge["source_id"]), ""),
                "target": name_by_id.get(int(edge["target_id"]), ""),
                "relation": str(edge["relation"]),
                "weight": float(edge["weight"]),
                "metadata": _load_metadata(edge["metadata"]),
            }
            for edge in kept_edges
        ]

    return ok(
        {
            "query": clean_query,
            "depth": clean_depth,
            "limit": clean_limit,
            "seeds": [
                {
                    "id": int(row["id"]),
                    "name": str(row["name"]),
                    "entity_type": str(row["entity_type"]),
                }
                for row in seed_rows[:clean_limit]
            ],
            "entities": entities,
            "relations": relations,
            "truncated": truncated,
            "result_count": len(entities),
        },
        truncated=truncated,
    )


def _has_more_seeds(conn: sqlite3.Connection, query: str, limit: int) -> bool:
    """Best-effort check that a search has additional matches beyond ``limit``."""
    if not query:
        return False
    ids = _like_search_ids(conn, query, limit + 1)
    return len(ids) > limit


@tool("read")
def graph_find_path(
    source_name: str,
    target_name: str,
    max_hops: int = 4,
) -> dict[str, Any]:
    """Find the shortest directed relation path between two entities."""
    source = _validate_name(source_name, "source_name")
    target = _validate_name(target_name, "target_name")
    if isinstance(max_hops, bool):
        raise ToolError("max_hops must be an integer", "INVALID_ARGUMENT")
    try:
        hops_limit = int(max_hops)
    except (TypeError, ValueError) as exc:
        raise ToolError("max_hops must be an integer", "INVALID_ARGUMENT") from exc
    if hops_limit < 1 or hops_limit > 10:
        raise ToolError("max_hops must be between 1 and 10", "INVALID_ARGUMENT")

    with _connect() as conn:
        source_row = conn.execute(
            "SELECT * FROM entities WHERE name = ? COLLATE NOCASE ORDER BY id LIMIT 1",
            (source,),
        ).fetchone()
        target_row = conn.execute(
            "SELECT * FROM entities WHERE name = ? COLLATE NOCASE ORDER BY id LIMIT 1",
            (target,),
        ).fetchone()
        if source_row is None or target_row is None:
            return ok(
                {
                    "source": source,
                    "target": target,
                    "found": False,
                    "hops": None,
                    "path": [],
                    "edges": [],
                    "reason": "source or target entity does not exist",
                }
            )
        source_id = int(source_row["id"])
        target_id = int(target_row["id"])
        if source_id == target_id:
            return ok(
                {
                    "source": str(source_row["name"]),
                    "target": str(target_row["name"]),
                    "found": True,
                    "hops": 0,
                    "path": [str(source_row["name"])],
                    "edges": [],
                }
            )

        parent: dict[int, tuple[int, sqlite3.Row]] = {}
        distance: dict[int, int] = {source_id: 0}
        queue: deque[int] = deque([source_id])
        found = False
        while queue and not found:
            current = queue.popleft()
            current_distance = distance[current]
            if current_distance >= hops_limit:
                continue
            edges = conn.execute(
                "SELECT * FROM relations WHERE source_id = ? ORDER BY id", (current,)
            ).fetchall()
            for edge in edges:
                nxt = int(edge["target_id"])
                if nxt in distance:
                    continue
                distance[nxt] = current_distance + 1
                parent[nxt] = (current, edge)
                if nxt == target_id:
                    found = True
                    break
                queue.append(nxt)

        if not found:
            return ok(
                {
                    "source": str(source_row["name"]),
                    "target": str(target_row["name"]),
                    "found": False,
                    "hops": None,
                    "path": [],
                    "edges": [],
                }
            )

        chain_edges: list[sqlite3.Row] = []
        node_id = target_id
        while node_id != source_id:
            previous, edge = parent[node_id]
            chain_edges.append(edge)
            node_id = previous
        chain_edges.reverse()
        node_ids = [source_id]
        for edge in chain_edges:
            node_ids.append(int(edge["target_id"]))
        placeholders = ",".join("?" for _ in node_ids)
        rows = conn.execute(
            f"SELECT id, name FROM entities WHERE id IN ({placeholders})", tuple(node_ids)
        ).fetchall()
        names = {int(row["id"]): str(row["name"]) for row in rows}
        path = [names[nid] for nid in node_ids]
        edges_payload = [
            {
                "source": names.get(int(edge["source_id"]), ""),
                "target": names.get(int(edge["target_id"]), ""),
                "relation": str(edge["relation"]),
                "weight": float(edge["weight"]),
                "metadata": _load_metadata(edge["metadata"]),
            }
            for edge in chain_edges
        ]

    return ok(
        {
            "source": path[0],
            "target": path[-1],
            "found": True,
            "hops": len(chain_edges),
            "path": path,
            "edges": edges_payload,
        }
    )
