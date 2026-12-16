"""Data and web tools: shared memory, read-only SQLite queries, URL-to-Markdown.

All tools return the shared structured envelope from :mod:`._common` and are
tagged with an explicit permission tier. Filesystem paths are confined to the
workspace root. SQLite is always opened read-only; SQL statements are limited
to SELECT, PRAGMA and EXPLAIN.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import re
import socket
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from ._common import ToolError, ok, resolve_workspace_path, tool, workspace_root

_MAX_DOWNLOAD_BYTES = 2 * 1024 * 1024
_ALLOWED_SQL_KEYWORDS = frozenset({"select", "pragma", "explain"})
_TAGS_TABLE = "memory_record_tags"
_DANGEROUS_SQL_RE = re.compile(
    r"\b(insert|update|delete|drop|alter|create|replace|attach|detach|vacuum|"
    r"reindex|trigger|begin|commit|rollback|savepoint|release)\b",
    re.IGNORECASE,
)
_SKIP_HTML_TAGS = frozenset(
    {
        "script",
        "style",
        "noscript",
        "nav",
        "header",
        "footer",
        "aside",
        "svg",
        "form",
        "template",
        "head",
        "iframe",
        "canvas",
    }
)
_BLOCK_TAGS = frozenset(
    {
        "p",
        "div",
        "section",
        "article",
        "main",
        "tr",
        "table",
        "blockquote",
        "hr",
        "figure",
        "figcaption",
        "dl",
        "dt",
        "dd",
    }
)


def _memory_db_path() -> Path:
    """Resolve the shared memory database path (operator override wins)."""
    configured = os.environ.get("BRIDGE_MEMORY_DB")
    if configured and configured.strip():
        return Path(configured).expanduser().resolve()
    return workspace_root() / "data" / "mcp_ide_memory.db"


def _load_memory_api() -> tuple[Any, Any, Any, Any]:
    """Import the trusted IDE server memory API without loading workspace code."""
    candidates: list[Path] = []
    override = os.environ.get("BRIDGE_IDE_SRC", "").strip()
    if override:
        candidates.append(Path(override).expanduser())
    candidates.append(Path(__file__).resolve().parents[4] / "src")
    for candidate in candidates:
        if candidate.is_dir():
            text = str(candidate)
            if text not in sys.path:
                sys.path.insert(0, text)
    try:
        from ide_server.db import Database  # type: ignore[import-not-found]
        from ide_server.memory import (  # type: ignore[import-not-found]
            MemoryStore,
            validate_key,
            validate_value,
        )
    except Exception as exc:  # noqa: BLE001 - import/availability report
        raise ToolError(
            f"ide_server memory API unavailable: {exc.__class__.__name__}: {exc}",
            "MEMORY_UNAVAILABLE",
        ) from exc
    return Database, MemoryStore, validate_key, validate_value


# -- memory ------------------------------------------------------------------
@tool("read")
def memory_search(query: str = "", limit: int = 10) -> dict[str, Any]:
    """Search persistent shared project memory records by key/value text."""
    try:
        bounded = max(1, min(int(limit), 200))
    except (TypeError, ValueError) as exc:
        raise ToolError("limit must be an integer", "INVALID_ARGUMENT") from exc
    text = "" if query is None else str(query)
    db_path = _memory_db_path()
    if not db_path.is_file():
        return ok(
            {
                "query": text,
                "count": 0,
                "records": [],
                "available": False,
                "reason": "memory database not found",
                "db_path": str(db_path),
            }
        )
    Database, MemoryStore, _, _ = _load_memory_api()
    try:
        store = MemoryStore(Database(db_path))
        records = store.search(query=text, namespace="all", limit=bounded)
        tags_map = _read_tags(db_path, records)
        for record in records:
            marker = (record.get("namespace"), record.get("key"))
            if marker in tags_map:
                record["tags"] = tags_map[marker]
    except Exception as exc:  # noqa: BLE001 - reported, not hidden
        raise ToolError(
            f"memory search failed: {exc.__class__.__name__}: {exc}", "MEMORY_ERROR"
        ) from exc
    return ok(
        {
            "query": text,
            "count": len(records),
            "records": records,
            "available": True,
            "db_path": str(db_path),
        }
    )


@tool("write")
def memory_upsert(
    key: str,
    value: str,
    tags: list[str] | None = None,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Create or update one persistent shared memory record by key."""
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

    namespace = "default"
    reason = "bridge memory_upsert"
    if clean_tags:
        reason += " tags=" + ",".join(clean_tags)
    db_path = _memory_db_path()
    try:
        store = MemoryStore(Database(db_path))
        matches = store.search(query=clean_key, namespace=namespace, limit=200)
        existing = next(
            (record for record in matches if record.get("key") == clean_key), None
        )
        if existing is not None:
            proposal = store.propose(
                operation="update",
                namespace=namespace,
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
                namespace=namespace,
                key=clean_key,
                value=clean_value,
                source="bridge-tool",
                reason=reason,
            )
            _, record = store.approve(proposal_id=proposal["id"], actor="bridge-tool")
            created, updated = True, False
        _write_tags(db_path, namespace, clean_key, clean_tags)
    except Exception as exc:  # noqa: BLE001 - reported, not hidden
        raise ToolError(
            f"memory upsert failed: {exc.__class__.__name__}: {exc}", "MEMORY_ERROR"
        ) from exc
    return ok(
        {
            "key": clean_key,
            "namespace": namespace,
            "value": clean_value,
            "tags": clean_tags,
            "created": created,
            "updated": updated,
            "record": record,
            "db_path": str(db_path),
        }
    )


def _write_tags(db_path: Path, namespace: str, key: str, tags: list[str]) -> None:
    """Persist optional memory tags beside the IDE memory tables."""
    connection = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        connection.execute(
            f"CREATE TABLE IF NOT EXISTS {_TAGS_TABLE} ("
            "namespace TEXT NOT NULL, key TEXT NOT NULL, tags TEXT NOT NULL, "
            "updated_at TEXT NOT NULL, PRIMARY KEY (namespace, key))"
        )
        connection.execute(
            f"INSERT INTO {_TAGS_TABLE} (namespace, key, tags, updated_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(namespace, key) DO UPDATE SET "
            "tags = excluded.tags, updated_at = excluded.updated_at",
            (
                namespace,
                key,
                json.dumps(tags, ensure_ascii=False),
                datetime.now(UTC).isoformat(timespec="milliseconds"),
            ),
        )
        connection.commit()
    finally:
        connection.close()


def _read_tags(db_path: Path, records: list[dict[str, Any]]) -> dict[tuple[Any, Any], list[str]]:
    """Read persisted tags for the returned memory records, if the table exists."""
    markers = {
        (record.get("namespace"), record.get("key"))
        for record in records
        if isinstance(record, dict)
    }
    if not markers or not db_path.is_file():
        return {}
    connection: sqlite3.Connection | None = None
    try:
        encoded = urllib.parse.quote(str(db_path), safe="/")
        connection = sqlite3.connect(f"file:{encoded}?mode=ro", uri=True, timeout=5.0)
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (_TAGS_TABLE,),
        ).fetchone()
        if table is None:
            return {}
        result: dict[tuple[Any, Any], list[str]] = {}
        for namespace, key in markers:
            row = connection.execute(
                f"SELECT tags FROM {_TAGS_TABLE} WHERE namespace = ? AND key = ?",
                (namespace, key),
            ).fetchone()
            if row is None:
                continue
            try:
                parsed = json.loads(row[0])
            except (TypeError, ValueError):
                parsed = []
            result[(namespace, key)] = [str(item) for item in parsed] if isinstance(parsed, list) else []
        return result
    except sqlite3.Error:
        return {}
    finally:
        if connection is not None:
            connection.close()


# -- read-only sqlite --------------------------------------------------------
def _strip_leading_sql_comments(sql: str) -> str:
    text = sql.lstrip()
    while text:
        if text.startswith("--"):
            newline = text.find("\n")
            text = "" if newline == -1 else text[newline + 1 :].lstrip()
            continue
        if text.startswith("/*"):
            end = text.find("*/", 2)
            if end == -1:
                raise ToolError("unterminated SQL comment", "SQL_DENIED")
            text = text[end + 2 :].lstrip()
            continue
        break
    return text


def _sanitize_sql(text: str) -> str:
    """Blank out SQL literals, quoted identifiers and comments for keyword checks."""
    parts: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        ch = text[index]
        if ch in {"'", '"'}:
            quote = ch
            index += 1
            while index < length:
                if text[index] == quote:
                    if index + 1 < length and text[index + 1] == quote:
                        index += 2
                        continue
                    index += 1
                    break
                index += 1
            parts.append(" ")
            continue
        if ch == "`":
            index += 1
            while index < length and text[index] != "`":
                index += 1
            index = min(length, index + 1)
            parts.append(" ")
            continue
        if ch == "[":
            end = text.find("]", index + 1)
            index = length if end == -1 else end + 1
            parts.append(" ")
            continue
        if ch == "-" and index + 1 < length and text[index + 1] == "-":
            end = text.find("\n", index + 2)
            index = length if end == -1 else end
            parts.append(" ")
            continue
        if ch == "/" and index + 1 < length and text[index + 1] == "*":
            end = text.find("*/", index + 2)
            index = length if end == -1 else end + 2
            parts.append(" ")
            continue
        parts.append(ch)
        index += 1
    return "".join(parts)


def _validate_readonly_sql(sql: str) -> str:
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
        raise ToolError("sql must start with SELECT, PRAGMA or EXPLAIN", "SQL_DENIED")
    keyword = match.group(1).lower()
    if keyword not in _ALLOWED_SQL_KEYWORDS:
        raise ToolError(
            "only SELECT, PRAGMA and EXPLAIN statements are allowed", "SQL_DENIED"
        )
    if keyword == "pragma" and ("=" in check or "writable_schema" in check.lower()):
        raise ToolError("PRAGMA assignments are not allowed", "SQL_DENIED")
    if _DANGEROUS_SQL_RE.search(check) or "writable_schema" in check.lower():
        raise ToolError("SQL contains a forbidden write statement", "SQL_DENIED")
    if keyword == "explain":
        inner = check[len(match.group(0)) :].lstrip()
        inner_match = re.match(r"^([A-Za-z]+)\b", inner)
        if inner_match is not None and inner_match.group(1).lower() not in {
            "select",
            "pragma",
            "query",
            "plan",
        }:
            raise ToolError("EXPLAIN is limited to SELECT/PRAGMA statements", "SQL_DENIED")
    return text


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return base64.b64encode(raw).decode("ascii")
    return str(value)


@tool("read")
def sqlite_query(
    db_path: str,
    sql: str,
    params: list[Any] | tuple[Any, ...] | dict[str, Any] | None = None,
    max_rows: int = 200,
) -> dict[str, Any]:
    """Run a single read-only SELECT/PRAGMA/EXPLAIN query against a workspace SQLite file."""
    path = resolve_workspace_path(db_path, must_exist=True, allow_root=False)
    if not path.is_file():
        raise ToolError(f"not a SQLite file: {db_path}", "NOT_A_FILE")
    try:
        row_cap = max(1, min(int(max_rows), 1000))
    except (TypeError, ValueError) as exc:
        raise ToolError("max_rows must be an integer", "INVALID_ARGUMENT") from exc
    if params is not None and not isinstance(params, (list, tuple, dict)):
        raise ToolError("params must be a list, tuple, object or null", "INVALID_PARAMS")
    statement = _validate_readonly_sql(sql)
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
        raise ToolError(f"sqlite query failed: {exc}", "SQLITE_ERROR") from exc
    finally:
        if connection is not None:
            connection.close()
    return ok(
        {
            "db_path": resolve_workspace_path(db_path, allow_root=False).relative_to(
                workspace_root()
            ).as_posix(),
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "truncated": truncated_rows,
            "mode": "ro",
        },
        truncated=truncated_rows,
    )


# -- URL to Markdown ---------------------------------------------------------
_FETCH_BLOCKED_HOSTS = frozenset(
    {"metadata", "metadata.google.internal", "instance-data.ec2.internal"}
)


def _validate_fetch_host(host: str) -> None:
    """Refuse targets that resolve outside the public internet."""
    text = (host or "").strip().strip("[]").lower()
    if not text:
        raise ToolError("URL has no host", "INVALID_URL")
    if text in _FETCH_BLOCKED_HOSTS:
        raise ToolError(f"SSRF refusal: blocked host {text!r}", "SSRF_REFUSED")
    try:
        infos = socket.getaddrinfo(text, None, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ToolError(
            f"cannot resolve URL host {text!r}: {exc}", "SSRF_REFUSED"
        ) from exc
    addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in infos:
        raw = str(info[4][0]).split("%", 1)[0]
        try:
            address = ipaddress.ip_address(raw)
        except ValueError:
            continue
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        addresses.append(address)
    if not addresses or any(not address.is_global for address in addresses):
        raise ToolError(
            f"SSRF refusal: host {text!r} resolves to a non-public address",
            "SSRF_REFUSED",
        )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        raise ToolError("SSRF refusal: redirects are not followed", "SSRF_REFUSED")


_FETCH_OPENER = urllib.request.build_opener(_NoRedirect())


class _MarkdownExtractor(HTMLParser):
    """Small dependency-free HTML -> Markdown converter for readable pages."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0
        self._links: list[str | None] = []
        self._pre_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        name = tag.lower()
        if name in _SKIP_HTML_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        attributes = {key.lower(): (value or "") for key, value in attrs}
        if name in {f"h{level}" for level in range(1, 7)}:
            self.parts.append("\n\n" + "#" * int(name[1]) + " ")
        elif name in _BLOCK_TAGS or name == "br":
            self.parts.append("\n")
        elif name == "li":
            self.parts.append("\n- ")
        elif name in {"ul", "ol"}:
            self.parts.append("\n")
        elif name == "a":
            href = attributes.get("href", "").strip()
            self._links.append(href or None)
            if href and not href.lower().startswith("javascript:"):
                self.parts.append("[")
            else:
                self._links[-1] = None
        elif name == "img":
            alt = attributes.get("alt", "").strip()
            if alt:
                self.parts.append(f"[image: {alt}]")
        elif name == "pre":
            self._pre_depth += 1
            self.parts.append("\n\n```\n")
        elif name == "code" and self._pre_depth == 0:
            self.parts.append("`")
        elif name in {"strong", "b"}:
            self.parts.append("**")
        elif name in {"em", "i"}:
            self.parts.append("*")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() not in {"br", "img", "hr", "meta", "link", "input"}:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        name = tag.lower()
        if name in _SKIP_HTML_TAGS:
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if name in {f"h{level}" for level in range(1, 7)}:
            self.parts.append("\n\n")
        elif name in _BLOCK_TAGS:
            self.parts.append("\n")
        elif name in {"ul", "ol"}:
            self.parts.append("\n")
        elif name == "a":
            href = self._links.pop() if self._links else None
            if href is not None:
                self.parts.append(f"]({href})")
        elif name == "pre":
            if self._pre_depth:
                self._pre_depth -= 1
            self.parts.append("\n```\n\n")
        elif name == "code" and self._pre_depth == 0:
            self.parts.append("`")
        elif name in {"strong", "b"}:
            self.parts.append("**")
        elif name in {"em", "i"}:
            self.parts.append("*")

    def handle_data(self, data: str) -> None:
        if self._skip_depth or not data:
            return
        if self._pre_depth:
            self.parts.append(data.replace("\r\n", "\n").replace("\r", "\n"))
        else:
            self.parts.append(re.sub(r"\s+", " ", data))


def _html_to_markdown(html: str) -> str:
    parser = _MarkdownExtractor()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001 - malformed HTML degrades to collected text
        pass
    raw = "".join(parser.parts).replace("\xa0", " ")
    lines: list[str] = []
    in_code = False
    for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            lines.append("```")
            continue
        if in_code:
            lines.append(line.rstrip())
        else:
            lines.append(re.sub(r"[ \t]+", " ", stripped))
    markdown = "\n".join(lines)
    markdown = re.sub(r"\n{3,}", "\n\n", markdown)
    return markdown.strip()


@tool("read")
def fetch_url_markdown(
    url: str, max_chars: int = 20000, timeout_sec: int = 15
) -> dict[str, Any]:
    """Fetch an HTTP(S) page and return clean Markdown, capped to max_chars."""
    raw_url = str(url or "").strip()
    parsed = urllib.parse.urlsplit(raw_url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ToolError("only http(s) URLs with a host are allowed", "INVALID_URL")
    _validate_fetch_host(parsed.hostname or "")
    try:
        budget = max(1.0, min(float(timeout_sec or 15), 60.0))
    except (TypeError, ValueError) as exc:
        raise ToolError("timeout_sec must be a number", "INVALID_ARGUMENT") from exc
    try:
        char_cap = max(1, min(int(max_chars or 20000), 500_000))
    except (TypeError, ValueError) as exc:
        raise ToolError("max_chars must be an integer", "INVALID_ARGUMENT") from exc

    request = urllib.request.Request(
        raw_url,
        headers={
            "User-Agent": "tim-mcp-bridge/1.0 (+local reader)",
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
        },
        method="GET",
    )
    try:
        with _FETCH_OPENER.open(request, timeout=budget) as response:  # noqa: S310 - SSRF validated
            body = response.read(_MAX_DOWNLOAD_BYTES + 1)
            download_truncated = len(body) > _MAX_DOWNLOAD_BYTES
            body = body[:_MAX_DOWNLOAD_BYTES]
            status = int(getattr(response, "status", response.getcode() or 200))
            final_url = response.geturl()
            content_type = response.headers.get("Content-Type", "") or ""
            charset_match = re.search(r"charset=([^;\s]+)", content_type, re.IGNORECASE)
            charset = charset_match.group(1).strip("\"'") if charset_match else "utf-8"
    except urllib.error.HTTPError as exc:
        raise ToolError(f"HTTP error {exc.code}: {exc.reason}", "FETCH_ERROR") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise ToolError(f"fetch failed: {exc.__class__.__name__}: {exc}", "FETCH_ERROR") from exc

    try:
        text = body.decode(charset, errors="replace")
    except LookupError:
        text = body.decode("utf-8", errors="replace")
    media_type = content_type.split(";")[0].strip().lower()
    if media_type and media_type not in {"text/html", "application/xhtml+xml"} and not media_type.startswith("text/"):
        markdown = re.sub(r"\n{3,}", "\n\n", text).strip()
    elif media_type == "text/plain":
        markdown = text.strip()
    else:
        markdown = _html_to_markdown(text)
    truncated = False
    if len(markdown) > char_cap:
        markdown = markdown[:char_cap]
        truncated = True
    truncated = truncated or download_truncated
    return ok(
        {
            "url": raw_url,
            "final_url": final_url,
            "status": status,
            "content_type": content_type,
            "markdown": markdown,
            "chars": len(markdown),
            "truncated": truncated,
        },
        truncated=truncated,
    )


__all__ = ["fetch_url_markdown", "memory_search", "memory_upsert", "sqlite_query"]
