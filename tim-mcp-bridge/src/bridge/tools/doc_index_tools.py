"""Local offline documentation indexing and hybrid search tools.

Documents are chunked with line numbers and stored in a workspace-contained
SQLite FTS5 database. Optional OpenAI-compatible embeddings are stored as
float32 blobs and combined with BM25 scores when available; if embedding is not
configured, unreachable or fails, search degrades cleanly to pure FTS5.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import struct
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from ._common import (
    ToolError,
    ok,
    open_url_no_redirect,
    relative_to_workspace,
    require_write_scope,
    resolve_workspace_path,
    tool,
    validate_local_mesh_url,
    workspace_root,
)

_COLLECTION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_EXTENSIONS = frozenset({".md", ".txt", ".rst", ".py", ".ts", ".js", ".rs"})
_SKIP_DIRS = frozenset(
    {
        ".git",
        ".secrets",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".mcp_artifacts",
        "dist",
        "build",
        "target",
    }
)
_PROTECTED_NAMES = frozenset({".env", "bridge-http.env", "bridge_oauth.json"})
_PROTECTED_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
_CHUNK_LINES = 40
_CHUNK_OVERLAP = 8
_MAX_CHUNK_CHARS = 8000
_MAX_FILE_BYTES = 2 * 1024 * 1024
_EMBED_TIMEOUT_SEC = 15
_EMBED_BATCH = 32
_SNIPPET_CHARS = 400

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS chunks ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " collection TEXT NOT NULL,"
    " file_path TEXT NOT NULL,"
    " start_line INTEGER NOT NULL,"
    " end_line INTEGER NOT NULL,"
    " content TEXT NOT NULL,"
    " embedding BLOB"
    ");"
    "CREATE INDEX IF NOT EXISTS idx_chunks_collection ON chunks(collection);"
    "CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5("
    " collection UNINDEXED, file_path UNINDEXED, content, tokenize='unicode61'"
    ");"
)


def _db_path() -> Path:
    return workspace_root() / ".mcp_artifacts" / "doc_index.sqlite3"


def _validate_collection(collection: Any) -> str:
    if not isinstance(collection, str) or not _COLLECTION_RE.fullmatch(collection.strip()):
        raise ToolError(
            "collection must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$",
            "INVALID_COLLECTION",
        )
    return collection.strip()


def _is_protected_name(name: str) -> bool:
    lowered = name.lower()
    return lowered in _PROTECTED_NAMES or lowered.endswith(_PROTECTED_SUFFIXES)


def _normalize_paths(paths: Any, root: Path) -> list[Path]:
    if isinstance(paths, str):
        raw_list = [paths]
    elif isinstance(paths, (list, tuple)):
        if not paths or len(paths) > 200:
            raise ToolError("paths must contain 1 to 200 entries", "INVALID_ARGUMENT")
        raw_list = list(paths)
    else:
        raise ToolError("paths must be a string or a list of strings", "INVALID_ARGUMENT")
    resolved: list[Path] = []
    for raw in raw_list:
        if not isinstance(raw, str) or not raw.strip():
            raise ToolError("each path must be a non-empty string", "INVALID_ARGUMENT")
        target = resolve_workspace_path(raw, must_exist=True)
        if not (target.is_file() or target.is_dir()):
            raise ToolError(f"path must be a file or directory: {raw}", "INVALID_PATH")
        if target.is_file():
            if target.suffix.lower() not in _EXTENSIONS:
                raise ToolError(
                    f"unsupported document extension: {target.suffix or '(none)'}",
                    "UNSUPPORTED_FILE",
                )
            resolved.append(target)
        else:
            resolved.extend(_walk_documents(target, root))
    # Deduplicate while preserving deterministic order.
    unique: list[Path] = []
    seen: set[Path] = set()
    for item in resolved:
        if item in seen:
            continue
        seen.add(item)
        unique.append(item)
    return unique


def _walk_documents(directory: Path, root: Path) -> list[Path]:
    found: list[Path] = []
    for current, dirs, files in os.walk(directory):
        dirs[:] = sorted(
            name
            for name in dirs
            if name.lower() not in _SKIP_DIRS and not name.startswith(".")
        )
        base = Path(current)
        for name in sorted(files):
            lower = name.lower()
            if _is_protected_name(name):
                continue
            path = base / name
            if path.suffix.lower() not in _EXTENSIONS:
                continue
            try:
                resolved = path.resolve()
            except OSError:
                continue
            if not resolved.is_relative_to(root):
                continue
            # Re-check the resolved target so symlinks cannot expose protected files.
            try:
                resolve_workspace_path(
                    relative_to_workspace(resolved), must_exist=True, allow_root=False
                )
            except ToolError:
                continue
            if any(part.startswith(".") for part in resolved.relative_to(root).parts):
                continue
            if not resolved.is_file():
                continue
            try:
                if resolved.stat().st_size > _MAX_FILE_BYTES:
                    continue
            except OSError:
                continue
            found.append(resolved)
    return found


def _read_text(path: Path) -> str | None:
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:4096]:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("utf-8", "replace")


def _chunk_file(path: Path, root: Path) -> list[dict[str, Any]]:
    text = _read_text(path)
    if text is None:
        return []
    lines = text.splitlines()
    if not lines:
        return []
    rel = relative_to_workspace(path)
    chunks: list[dict[str, Any]] = []
    step = max(1, _CHUNK_LINES - _CHUNK_OVERLAP)
    start = 0
    total = len(lines)
    while start < total:
        end = min(start + _CHUNK_LINES, total)
        content = "\n".join(lines[start:end])
        if len(content) > _MAX_CHUNK_CHARS:
            content = content[:_MAX_CHUNK_CHARS]
        if content.strip():
            chunks.append(
                {
                    "file_path": rel,
                    "start_line": start + 1,
                    "end_line": end,
                    "content": content,
                }
            )
        if end >= total:
            break
        start += step
    return chunks


def _embedding_url(endpoint: str) -> str:
    validated = validate_local_mesh_url(endpoint)
    parsed = urllib.parse.urlparse(validated)
    path = parsed.path.rstrip("/")
    if not path.endswith("/embeddings"):
        path = (path + "/embeddings") if path else "/embeddings"
    return urllib.parse.urlunparse(
        (parsed.scheme, parsed.netloc, path, "", parsed.query, "")
    )


def _embed_texts(
    endpoint: str,
    model: str,
    texts: list[str],
    *,
    timeout_sec: float,
) -> list[list[float]]:
    url = _embedding_url(endpoint)
    vectors: list[list[float]] = []
    for offset in range(0, len(texts), _EMBED_BATCH):
        batch = texts[offset : offset + _EMBED_BATCH]
        payload = json.dumps(
            {"model": model, "input": batch}, ensure_ascii=False
        ).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        with open_url_no_redirect(request, timeout_sec) as response:
            body = response.read(5 * 1024 * 1024 + 1)
        if len(body) > 5 * 1024 * 1024:
            raise ValueError("embedding response exceeded size cap")
        parsed = json.loads(body.decode("utf-8"))
        data = parsed.get("data") if isinstance(parsed, dict) else None
        if not isinstance(data, list) or len(data) != len(batch):
            raise ValueError("embedding response did not match the input count")
        ordered: list[list[float] | None] = [None] * len(batch)
        for index, item in enumerate(data):
            if not isinstance(item, dict) or not isinstance(item.get("embedding"), list):
                raise ValueError("embedding response item is malformed")
            slot = item.get("index", index)
            if not isinstance(slot, int) or not 0 <= slot < len(batch):
                raise ValueError("embedding response index is out of range")
            ordered[slot] = [float(value) for value in item["embedding"]]
        for vector in ordered:
            if vector is None:
                raise ValueError("embedding response lacked a vector")
        vectors.extend(ordered)  # type: ignore[arg-type]
    return vectors


def _pack_vector(vector: list[float]) -> bytes:
    return struct.pack(f"<{len(vector)}f", *vector)


def _unpack_vector(blob: bytes) -> list[float]:
    if not blob or len(blob) % 4 != 0:
        return []
    return list(struct.unpack(f"<{len(blob) // 4}f", blob))


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(y * y for y in b) ** 0.5
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def _tokens(query: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9_]+", query.lower())[:32]


def _snippet(content: str, tokens: list[str]) -> str:
    flattened = " ".join(content.split())
    if len(flattened) <= _SNIPPET_CHARS:
        return flattened
    lowered = flattened.lower()
    position = -1
    for token in tokens:
        found = lowered.find(token.lower())
        if found >= 0 and (position < 0 or found < position):
            position = found
    if position < 0:
        return flattened[:_SNIPPET_CHARS] + "..."
    start = max(0, position - _SNIPPET_CHARS // 3)
    end = min(len(flattened), start + _SNIPPET_CHARS)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(flattened) else ""
    return f"{prefix}{flattened[start:end]}{suffix}"


def _open_readonly(path: Path) -> sqlite3.Connection:
    encoded = urllib.parse.quote(str(path), safe="/")
    connection = sqlite3.connect(f"file:{encoded}?mode=ro", uri=True, timeout=5.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def _fts_search(
    connection: sqlite3.Connection,
    collection: str,
    tokens: list[str],
    limit: int,
) -> list[dict[str, Any]]:
    match_query = " OR ".join(f'"{token}"' for token in tokens)
    try:
        rows = connection.execute(
            "SELECT c.id AS id, c.file_path AS file_path, c.start_line AS start_line,"
            " c.end_line AS end_line, c.content AS content, bm25(chunks_fts) AS rank"
            " FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.rowid"
            " WHERE chunks_fts MATCH ? AND c.collection = ?"
            " ORDER BY rank LIMIT ?",
            (match_query, collection, limit),
        ).fetchall()
        return [
            {
                "id": int(row["id"]),
                "file_path": str(row["file_path"]),
                "start_line": int(row["start_line"]),
                "end_line": int(row["end_line"]),
                "content": str(row["content"]),
                "bm25": -float(row["rank"]),
            }
            for row in rows
        ]
    except sqlite3.OperationalError:
        # FTS syntax/availability fallback: simple LIKE search over tokens.
        clauses = " OR ".join("content LIKE ? ESCAPE '\\'" for _ in tokens)
        params: list[Any] = [collection]
        for token in tokens:
            escaped = token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            params.append(f"%{escaped}%")
        params.append(limit)
        rows = connection.execute(
            "SELECT id, file_path, start_line, end_line, content"
            f" FROM chunks WHERE collection = ? AND ({clauses}) ORDER BY id LIMIT ?",
            params,
        ).fetchall()
        return [
            {
                "id": int(row["id"]),
                "file_path": str(row["file_path"]),
                "start_line": int(row["start_line"]),
                "end_line": int(row["end_line"]),
                "content": str(row["content"]),
                "bm25": 0.0,
            }
            for row in rows
        ]


@tool("write")
def doc_index_build(
    paths: str | list[str],
    collection: str = "workspace",
    embed_endpoint: str | None = None,
    embed_model: str | None = None,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Build or rebuild a workspace documentation index with SQLite FTS5 and optional embeddings."""
    clean_collection = _validate_collection(collection)
    root = workspace_root()
    files = _normalize_paths(paths, root)
    chunks: list[dict[str, Any]] = []
    for path in files:
        chunks.extend(_chunk_file(path, root))

    db_path = _db_path()
    require_write_scope(db_path, allow_artifacts=True)
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ToolError(f"cannot create index directory: {exc}", "WRITE_FAILED") from exc

    embeddings: list[list[float] | None] = [None] * len(chunks)
    embeddings_indexed = 0
    embedding_error: str | None = None
    if embed_endpoint and chunks:
        try:
            vectors = _embed_texts(
                embed_endpoint,
                embed_model or "text-embedding-3-small",
                [item["content"] for item in chunks],
                timeout_sec=_EMBED_TIMEOUT_SEC,
            )
            if len(vectors) != len(chunks):
                raise ValueError("embedding count did not match chunk count")
            for index, vector in enumerate(vectors):
                embeddings[index] = vector
            embeddings_indexed = len(vectors)
        except (OSError, ValueError, TypeError, urllib.error.URLError, ToolError) as exc:
            embedding_error = f"{exc.__class__.__name__}: {exc}"[:300]

    try:
        connection = sqlite3.connect(str(db_path), timeout=10.0)
        try:
            connection.executescript(_SCHEMA)
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("DELETE FROM chunks WHERE collection = ?", (clean_collection,))
            connection.execute("DELETE FROM chunks_fts WHERE collection = ?", (clean_collection,))
            for index, chunk in enumerate(chunks):
                blob = (
                    _pack_vector(embeddings[index])
                    if embeddings[index] is not None
                    else None
                )
                cursor = connection.execute(
                    "INSERT INTO chunks (collection, file_path, start_line, end_line,"
                    " content, embedding) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        clean_collection,
                        chunk["file_path"],
                        chunk["start_line"],
                        chunk["end_line"],
                        chunk["content"],
                        blob,
                    ),
                )
                connection.execute(
                    "INSERT INTO chunks_fts (rowid, collection, file_path, content)"
                    " VALUES (?, ?, ?, ?)",
                    (cursor.lastrowid, clean_collection, chunk["file_path"], chunk["content"]),
                )
            connection.execute("COMMIT")
        except sqlite3.Error as exc:
            try:
                connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise ToolError(f"document index write failed: {exc}", "SQLITE_ERROR") from exc
        finally:
            connection.close()
    except OSError as exc:
        raise ToolError(f"cannot open document index: {exc}", "SQLITE_ERROR") from exc

    data: dict[str, Any] = {
        "collection": clean_collection,
        "files_indexed": len(files),
        "chunks_indexed": len(chunks),
        "embeddings_indexed": embeddings_indexed,
        "embedding_error": embedding_error,
        "db_path": relative_to_workspace(db_path),
        "files": [relative_to_workspace(path) for path in files],
    }
    return ok(data)


@tool("read")
def doc_search(
    query: str,
    collection: str = "workspace",
    top_k: int = 5,
    embed_endpoint: str | None = None,
    embed_model: str | None = None,
) -> dict[str, Any]:
    """Search indexed documentation with hybrid cosine/BM25 ranking or pure FTS5 BM25."""
    if not isinstance(query, str) or not query.strip():
        raise ToolError("query must be a non-empty string", "INVALID_QUERY")
    clean_collection = _validate_collection(collection)
    if isinstance(top_k, bool):
        raise ToolError("top_k must be an integer", "INVALID_ARGUMENT")
    try:
        cap = max(1, min(int(top_k), 50))
    except (TypeError, ValueError) as exc:
        raise ToolError("top_k must be an integer", "INVALID_ARGUMENT") from exc
    tokens = _tokens(query)
    if not tokens:
        raise ToolError("query has no searchable tokens", "INVALID_QUERY")

    db_path = _db_path()
    if not db_path.is_file():
        return ok(
            {
                "query": query,
                "collection": clean_collection,
                "top_k": cap,
                "results": [],
                "count": 0,
                "mode": "fts5",
                "available": False,
                "reason": "document index does not exist; run doc_index_build first",
            }
        )

    connection: sqlite3.Connection | None = None
    try:
        connection = _open_readonly(db_path)
        # Ensure the schema exists before querying; missing tables degrade cleanly.
        try:
            fts_results = _fts_search(connection, clean_collection, tokens, max(cap * 4, 20))
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return ok(
                    {
                        "query": query,
                        "collection": clean_collection,
                        "top_k": cap,
                        "results": [],
                        "count": 0,
                        "mode": "fts5",
                        "available": False,
                        "reason": "document index has no chunks table",
                    }
                )
            raise

        mode = "fts5"
        embedding_error: str | None = None
        ranked: list[dict[str, Any]] = []
        if embed_endpoint:
            try:
                query_vector = _embed_texts(
                    embed_endpoint,
                    embed_model or "text-embedding-3-small",
                    [query],
                    timeout_sec=_EMBED_TIMEOUT_SEC,
                )[0]
                rows = connection.execute(
                    "SELECT id, file_path, start_line, end_line, content, embedding"
                    " FROM chunks WHERE collection = ? AND embedding IS NOT NULL LIMIT 5000",
                    (clean_collection,),
                ).fetchall()
                if rows:
                    fts_scores = [item["bm25"] for item in fts_results]
                    max_bm25 = max(fts_scores) if fts_scores else 0.0
                    fts_by_id = {item["id"]: item for item in fts_results}
                    candidates: dict[int, dict[str, Any]] = {}
                    for row in rows:
                        blob = row["embedding"]
                        cosine = _cosine(query_vector, _unpack_vector(bytes(blob)))
                        item = fts_by_id.get(int(row["id"]), {
                            "id": int(row["id"]),
                            "file_path": str(row["file_path"]),
                            "start_line": int(row["start_line"]),
                            "end_line": int(row["end_line"]),
                            "content": str(row["content"]),
                            "bm25": 0.0,
                        })
                        bm25_norm = (
                            max(0.0, item["bm25"]) / max_bm25 if max_bm25 > 0 else 0.0
                        )
                        candidates[int(row["id"])] = {
                            **item,
                            "score": round(0.6 * cosine + 0.4 * bm25_norm, 6),
                        }
                    for item in fts_results:
                        if item["id"] not in candidates:
                            bm25_norm = (
                                max(0.0, item["bm25"]) / max_bm25 if max_bm25 > 0 else 0.0
                            )
                            candidates[item["id"]] = {
                                **item,
                                "score": round(0.4 * bm25_norm, 6),
                            }
                    ranked = sorted(
                        candidates.values(), key=lambda entry: entry["score"], reverse=True
                    )
                    mode = "hybrid"
            except (OSError, ValueError, TypeError, urllib.error.URLError, ToolError) as exc:
                embedding_error = f"{exc.__class__.__name__}: {exc}"[:300]
                ranked = []

        if mode == "fts5":
            ranked = [
                {**item, "score": round(float(item.get("bm25", 0.0)), 6)}
                for item in sorted(
                    fts_results, key=lambda entry: entry.get("bm25", 0.0), reverse=True
                )
            ]

        truncated = len(ranked) > cap
        results = [
            {
                "file_path": item["file_path"],
                "start_line": item["start_line"],
                "end_line": item["end_line"],
                "score": round(float(item["score"]), 6),
                "snippet": _snippet(str(item["content"]), tokens),
                "collection": clean_collection,
            }
            for item in ranked[:cap]
        ]
    except sqlite3.Error as exc:
        raise ToolError(f"document search failed: {exc}", "SQLITE_ERROR") from exc
    finally:
        if connection is not None:
            connection.close()

    data: dict[str, Any] = {
        "query": query,
        "collection": clean_collection,
        "top_k": cap,
        "results": results,
        "count": len(results),
        "mode": mode,
        "available": True,
    }
    if embedding_error is not None:
        data["embedding_error"] = embedding_error
    return ok(data, truncated=truncated)


__all__ = ["doc_index_build", "doc_search"]
