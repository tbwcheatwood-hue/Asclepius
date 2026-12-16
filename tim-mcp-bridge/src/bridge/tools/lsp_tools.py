"""LSP navigation and refactoring tools for the Tim MCP bridge."""

from __future__ import annotations

import ast
import difflib
import json
import os
import re
import select
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from ._common import (
    ToolError,
    child_env,
    current_policy,
    ok,
    register_shutdown_hook,
    relative_to_workspace,
    require_write_scope,
    resolve_workspace_path,
    tool,
)

_LANGUAGE_SERVERS: dict[str, list[tuple[str, list[str]]]] = {
    "python": [("pyright-langserver", ["--stdio"]), ("pylsp", [])],
    "rust": [("rust-analyzer", [])],
    "typescript": [("typescript-language-server", ["--stdio"])],
    "javascript": [("typescript-language-server", ["--stdio"])],
    "c": [("clangd", [])],
    "cpp": [("clangd", [])],
}
_EXT_LANGUAGE = {
    ".py": "python",
    ".rs": "rust",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
}
_LANGUAGE_ID = {
    "python": "python",
    "rust": "rust",
    "typescript": "typescript",
    "javascript": "javascript",
    "c": "c",
    "cpp": "cpp",
}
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
        ".mcp_state",
        ".mcp_artifacts",
        "target",
        "dist",
        "build",
    }
)
_SYMBOL_KINDS = {
    1: "file",
    2: "module",
    3: "namespace",
    4: "package",
    5: "class",
    6: "method",
    7: "property",
    8: "field",
    9: "constructor",
    10: "enum",
    11: "interface",
    12: "function",
    13: "variable",
    14: "constant",
    15: "string",
    16: "number",
    17: "boolean",
    18: "array",
    19: "object",
    20: "key",
    21: "null",
    22: "enum_member",
    23: "struct",
    24: "event",
    25: "operator",
    26: "type_parameter",
}
_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_LSP_TIMEOUT_ENV = "BRIDGE_LSP_TIMEOUT_SEC"
_LSP_IDLE_ENV = "BRIDGE_LSP_IDLE_TTL_SEC"


class _LspUnavailable(Exception):
    def __init__(self, message: str, language: str = "auto") -> None:
        super().__init__(message)
        self.message = message
        self.language = language


def _timeout_sec() -> float:
    try:
        value = float(os.environ.get(_LSP_TIMEOUT_ENV, "20"))
    except ValueError:
        value = 20.0
    return max(1.0, min(value, 120.0))


def _idle_ttl() -> float:
    try:
        value = float(os.environ.get(_LSP_IDLE_ENV, "300"))
    except ValueError:
        value = 300.0
    return max(5.0, min(value, 3600.0))


def _language_for_path(path: Path | str | None) -> str:
    if not path:
        return "python"
    suffix = Path(str(path)).suffix.lower()
    return _EXT_LANGUAGE.get(suffix, "")


def _language_id(language: str) -> str:
    return _LANGUAGE_ID.get(language, language)


def _uri_to_path(uri: str) -> Path:
    if not isinstance(uri, str) or not uri.startswith("file:"):
        raise ToolError("LSP returned a non-file URI", "INVALID_URI")
    parsed = urllib.parse.urlparse(uri)
    return Path(urllib.parse.unquote(parsed.path))


def _path_to_uri(path: Path) -> str:
    return path.resolve().as_uri()


def _jsonrpc_message(payload: dict[str, Any]) -> bytes:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    return header + body


class _LspClient:
    """Small synchronous JSON-RPC 2.0 client over stdio with Content-Length framing."""

    def __init__(self, argv: list[str], root: Path, language: str) -> None:
        self.argv = argv
        self.root = root
        self.language = language
        self._next_id = 1
        self._buffer = b""
        self._opened: dict[str, tuple[float, int]] = {}
        self.last_used = time.monotonic()
        self.proc = subprocess.Popen(  # noqa: S603 - validated executable argv, shell=False
            argv,
            cwd=str(root),
            env=child_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
            shell=False,
            start_new_session=True,
        )
        self._initialize()

    @property
    def alive(self) -> bool:
        return self.proc.poll() is None

    def _send(self, payload: dict[str, Any]) -> None:
        if not self.alive or self.proc.stdin is None:
            raise ToolError("language server process exited", "LSP_EXITED")
        try:
            self.proc.stdin.write(_jsonrpc_message(payload))
            self.proc.stdin.flush()
        except OSError as exc:
            raise ToolError(f"cannot write to language server: {exc}", "LSP_IO") from exc

    def _read_exact(self, count: int, deadline: float) -> bytes:
        if self.proc.stdout is None:
            raise ToolError("language server has no stdout", "LSP_IO")
        fd = self.proc.stdout.fileno()
        while len(self._buffer) < count:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ToolError("language server request timed out", "LSP_TIMEOUT")
            ready, _, _ = select.select([fd], [], [], remaining)
            if not ready:
                raise ToolError("language server request timed out", "LSP_TIMEOUT")
            try:
                chunk = os.read(fd, 65536)
            except OSError as exc:
                raise ToolError(f"cannot read from language server: {exc}", "LSP_IO") from exc
            if not chunk:
                raise ToolError("language server closed its output", "LSP_EXITED")
            self._buffer += chunk
        data = self._buffer[:count]
        self._buffer = self._buffer[count:]
        return data

    def _read_message(self, deadline: float) -> dict[str, Any]:
        while True:
            header_end = self._buffer.find(b"\r\n\r\n")
            sep_len = 4
            if header_end < 0:
                header_end = self._buffer.find(b"\n\n")
                sep_len = 2
            if header_end < 0:
                # Read header bytes in small chunks until the blank line arrives.
                if self.proc.stdout is None:
                    raise ToolError("language server has no stdout", "LSP_IO")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ToolError("language server request timed out", "LSP_TIMEOUT")
                ready, _, _ = select.select([self.proc.stdout.fileno()], [], [], remaining)
                if not ready:
                    raise ToolError("language server request timed out", "LSP_TIMEOUT")
                chunk = os.read(self.proc.stdout.fileno(), 65536)
                if not chunk:
                    raise ToolError("language server closed its output", "LSP_EXITED")
                self._buffer += chunk
                continue
            header_bytes = self._buffer[:header_end]
            length = None
            for line in header_bytes.decode("ascii", "replace").splitlines():
                if line.lower().startswith("content-length:"):
                    try:
                        length = int(line.split(":", 1)[1].strip())
                    except ValueError:
                        length = None
            if length is None or length < 0 or length > 50_000_000:
                self._buffer = self._buffer[header_end + sep_len :]
                raise ToolError("language server sent an invalid LSP header", "LSP_PROTOCOL")
            total = header_end + sep_len + length
            while len(self._buffer) < total:
                needed = total - len(self._buffer)
                self._buffer += self._read_exact(needed, deadline)
            body = self._buffer[header_end + sep_len : total]
            self._buffer = self._buffer[total:]
            try:
                message = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                raise ToolError("language server sent invalid JSON", "LSP_PROTOCOL") from exc
            if isinstance(message, dict):
                return message

    def _reply_server_request(self, message: dict[str, Any]) -> None:
        method = str(message.get("method") or "")
        request_id = message.get("id")
        if request_id is None:
            return
        result: Any = None
        if method == "workspace/configuration":
            items = (message.get("params") or {}).get("items") or []
            result = [{} for _ in items] if isinstance(items, list) else []
        self._send({"jsonrpc": "2.0", "id": request_id, "result": result})

    def request(self, method: str, params: dict[str, Any], *, timeout: float | None = None) -> Any:
        self.last_used = time.monotonic()
        request_id = self._next_id
        self._next_id += 1
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + (timeout if timeout is not None else _timeout_sec())
        while True:
            message = self._read_message(deadline)
            if message.get("id") == request_id and ("result" in message or "error" in message):
                error = message.get("error")
                if error:
                    text = error.get("message") if isinstance(error, dict) else str(error)
                    raise ToolError(f"LSP error for {method}: {text}", "LSP_ERROR")
                return message.get("result")
            if "id" in message and "method" in message:
                self._reply_server_request(message)
            # Notifications and unrelated responses are ignored.

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self.last_used = time.monotonic()
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def _initialize(self) -> None:
        root_uri = self.root.as_uri()
        self.request(
            "initialize",
            {
                "processId": os.getpid(),
                "rootUri": root_uri,
                "rootPath": str(self.root),
                "workspaceFolders": [{"uri": root_uri, "name": self.root.name}],
                "capabilities": {
                    "textDocument": {
                        "documentSymbol": {"hierarchicalDocumentSymbolSupport": True},
                        "references": {},
                        "rename": {"prepareSupport": False},
                    },
                    "workspace": {
                        "symbol": {},
                        "workspaceFolders": True,
                    },
                },
            },
        )
        self.notify("initialized", {})

    def ensure_open(self, path: Path) -> None:
        resolved = path.resolve()
        uri = _path_to_uri(resolved)
        text = resolved.read_text(encoding="utf-8", errors="replace")
        mtime = resolved.stat().st_mtime
        language = _language_for_path(resolved) or self.language
        previous = self._opened.get(uri)
        if previous is None:
            self._opened[uri] = (mtime, 1)
            self.notify(
                "textDocument/didOpen",
                {
                    "textDocument": {
                        "uri": uri,
                        "languageId": _language_id(language),
                        "version": 1,
                        "text": text,
                    }
                },
            )
        elif previous[0] != mtime:
            version = previous[1] + 1
            self._opened[uri] = (mtime, version)
            self.notify(
                "textDocument/didChange",
                {
                    "textDocument": {"uri": uri, "version": version},
                    "contentChanges": [{"text": text}],
                },
            )

    def close(self) -> None:
        if not self.alive:
            return
        try:
            self.request("shutdown", {}, timeout=2.0)
            self.notify("exit", {})
        except Exception:  # noqa: BLE001 - best effort shutdown
            pass
        try:
            self.proc.terminate()
            self.proc.wait(timeout=2)
        except Exception:  # noqa: BLE001
            try:
                self.proc.kill()
            except Exception:  # noqa: BLE001
                pass
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            if self.proc.stdout:
                self.proc.stdout.close()
        except Exception:  # noqa: BLE001
            pass


_CLIENTS: dict[tuple[str, tuple[str, ...], str], _LspClient] = {}
_CLIENTS_LOCK = threading.Lock()


def _shutdown_all() -> None:
    with _CLIENTS_LOCK:
        clients = list(_CLIENTS.values())
        _CLIENTS.clear()
    for client in clients:
        client.close()


register_shutdown_hook(_shutdown_all)


def _evict_idle() -> None:
    now = time.monotonic()
    ttl = _idle_ttl()
    with _CLIENTS_LOCK:
        for key, client in list(_CLIENTS.items()):
            if not client.alive or now - client.last_used > ttl:
                _CLIENTS.pop(key, None)
                client.close()


def _find_server(language: str) -> tuple[str, list[str]]:
    candidates = _LANGUAGE_SERVERS.get(language, [])
    for executable, args in candidates:
        if shutil.which(executable):
            return executable, list(args)
    names = ", ".join(name for name, _ in candidates) or "no known server"
    raise _LspUnavailable(
        f"no language server installed for {language} (tried: {names})", language
    )


def _get_client(root: Path, language: str) -> _LspClient:
    _evict_idle()
    executable, args = _find_server(language)
    argv = [executable, *args]
    key = (str(root.resolve()), tuple(argv), language)
    with _CLIENTS_LOCK:
        existing = _CLIENTS.get(key)
        if existing is not None and existing.alive:
            existing.last_used = time.monotonic()
            return existing
        if existing is not None:
            _CLIENTS.pop(key, None)
            existing.close()
        try:
            client = _LspClient(argv, root.resolve(), language)
        except OSError as exc:
            raise _LspUnavailable(f"cannot start language server {argv[0]}: {exc}", language) from exc
        _CLIENTS[key] = client
        return client


def _clamp_int(value: Any, default: int, minimum: int, maximum: int, label: str) -> int:
    if isinstance(value, bool):
        raise ToolError(f"{label} must be an integer", "INVALID_ARGUMENT")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ToolError(f"{label} must be an integer", "INVALID_ARGUMENT") from exc
    return max(minimum, min(parsed, maximum))


def _workspace_files(root: Path, extensions: set[str]) -> list[Path]:
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d.lower() not in _SKIP_DIRS)
        for filename in sorted(filenames):
            path = Path(dirpath) / filename
            if path.suffix.lower() in extensions and not path.is_symlink():
                try:
                    if path.stat().st_size <= 2_000_000:
                        files.append(path)
                except OSError:
                    continue
        if len(files) >= 10_000:
            break
    return files


def _range_dict(rng: dict[str, Any]) -> dict[str, Any]:
    start = rng.get("start") or {}
    end = rng.get("end") or {}
    return {
        "start": {
            "line": int(start.get("line", 0)) + 1,
            "character": int(start.get("character", 0)),
        },
        "end": {
            "line": int(end.get("line", 0)) + 1,
            "character": int(end.get("character", 0)),
        },
    }


def _symbol_record(
    name: str,
    kind: Any,
    container: str | None,
    uri: str,
    rng: dict[str, Any],
    root: Path,
) -> dict[str, Any] | None:
    try:
        path = _uri_to_path(uri)
        resolved = path.resolve()
        rel = resolved.relative_to(root.resolve()).as_posix()
    except (ToolError, OSError, ValueError):
        return None
    if isinstance(kind, int):
        kind_name = _SYMBOL_KINDS.get(kind, f"kind_{kind}")
    else:
        kind_name = str(kind or "unknown")
    return {
        "name": str(name),
        "kind": kind_name,
        "container": container or None,
        "path": rel,
        "uri": uri,
        "line": int((rng.get("start") or {}).get("line", 0)) + 1,
        "range": _range_dict(rng),
    }


def _flatten_document_symbols(
    items: Any,
    *,
    uri: str,
    root: Path,
    container: str | None = None,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    if not isinstance(items, list):
        return records
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        kind = item.get("kind")
        location = item.get("location") if isinstance(item.get("location"), dict) else None
        if location is not None and isinstance(location.get("uri"), str):
            record = _symbol_record(
                name,
                kind,
                container or item.get("containerName"),
                location["uri"],
                location.get("range") or {},
                root,
            )
            if record:
                records.append(record)
            continue
        rng = item.get("range") or item.get("selectionRange") or {}
        record = _symbol_record(name, kind, container, uri, rng, root)
        if record:
            records.append(record)
        children = item.get("children")
        if children:
            records.extend(
                _flatten_document_symbols(
                    children,
                    uri=uri,
                    root=root,
                    container=f"{container}.{name}" if container else name,
                )
            )
    return records


def _ast_symbols(path: Path, root: Path, query: str, max_results: int) -> list[dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(text)
    except (OSError, SyntaxError):
        return []
    needle = query.lower()
    results: list[dict[str, Any]] = []
    rel = path.resolve().relative_to(root.resolve()).as_posix()

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.stack: list[str] = []

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            self._record(node, "class")
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self._record(node, "method" if self.stack else "function")
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self._record(node, "method" if self.stack else "function")
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        def _record(self, node: Any, kind: str) -> None:
            if needle and needle not in node.name.lower():
                return
            if len(results) >= max_results:
                return
            start_line = int(getattr(node, "lineno", 1))
            start_col = int(getattr(node, "col_offset", 0))
            end_line = int(getattr(node, "end_lineno", start_line) or start_line)
            end_col = int(getattr(node, "end_col_offset", 0) or 0)
            results.append(
                {
                    "name": node.name,
                    "kind": kind,
                    "container": ".".join(self.stack) or None,
                    "path": rel,
                    "uri": path.resolve().as_uri(),
                    "line": start_line,
                    "range": {
                        "start": {"line": start_line, "character": start_col},
                        "end": {"line": end_line, "character": end_col},
                    },
                }
            )

    Visitor().visit(tree)
    return results


@tool("read", tags=["lsp", "symbols", "navigation"])
def lsp_find_symbol(
    query: str,
    file_path: str | None = None,
    language: str = "auto",
    max_results: int = 50,
) -> dict[str, Any]:
    """Search workspace or document symbols with an LSP server.

    Lines are 1-based and character columns are 0-based. Returns a structured
    unavailable result when no language server binary is installed.
    """
    if not isinstance(query, str) or not query.strip():
        raise ToolError("query must be a non-empty string", "INVALID_ARGUMENT")
    clean_query = query.strip()
    limit = _clamp_int(max_results, 50, 1, 200, "max_results")
    root = current_policy().root.resolve()
    target: Path | None = None
    lang = str(language or "auto").strip().lower()
    if file_path is not None and str(file_path).strip():
        target = resolve_workspace_path(file_path, must_exist=True)
        if not target.is_file():
            raise ToolError("file_path must be a file", "INVALID_PATH")
        if lang == "auto":
            lang = _language_for_path(target)
    elif lang == "auto":
        lang = "python"
    if lang not in _LANGUAGE_SERVERS:
        return ok(
            {
                "available": False,
                "query": clean_query,
                "language": lang,
                "reason": f"unsupported language: {lang}",
                "symbols": [],
                "count": 0,
                "truncated": False,
            }
        )
    try:
        client = _get_client(root, lang)
    except _LspUnavailable as exc:
        return ok(
            {
                "available": False,
                "query": clean_query,
                "language": lang,
                "reason": exc.message,
                "symbols": [],
                "count": 0,
                "truncated": False,
            }
        )
    symbols: list[dict[str, Any]] = []
    truncated = False
    try:
        if target is not None:
            client.ensure_open(target)
            result = client.request(
                "workspace/symbol",
                {"query": clean_query},
            )
            for record in _flatten_document_symbols(
                result, uri=target.as_uri(), root=root
            ):
                if record["path"] != target.resolve().relative_to(root).as_posix():
                    continue
                if clean_query.lower() not in record["name"].lower():
                    continue
                symbols.append(record)
            if not symbols:
                doc_result = client.request(
                    "textDocument/documentSymbol",
                    {"textDocument": {"uri": target.as_uri()}},
                )
                uri = target.as_uri()
                if isinstance(doc_result, list) and doc_result and "location" in doc_result[0]:
                    for item in doc_result:
                        loc = item.get("location") or {}
                        record = _symbol_record(
                            str(item.get("name") or ""),
                            item.get("kind"),
                            item.get("containerName"),
                            loc.get("uri", uri),
                            loc.get("range") or {},
                            root,
                        )
                        if record and clean_query.lower() in record["name"].lower():
                            symbols.append(record)
                else:
                    for record in _flatten_document_symbols(doc_result, uri=uri, root=root):
                        if clean_query.lower() in record["name"].lower():
                            symbols.append(record)
        else:
            result = client.request("workspace/symbol", {"query": clean_query})
            for item in result if isinstance(result, list) else []:
                if not isinstance(item, dict):
                    continue
                loc = item.get("location") or {}
                record = _symbol_record(
                    str(item.get("name") or ""),
                    item.get("kind"),
                    item.get("containerName"),
                    str(loc.get("uri") or ""),
                    loc.get("range") or {},
                    root,
                )
                if record:
                    symbols.append(record)
    except _LspUnavailable as exc:
        return ok(
            {
                "available": False,
                "query": clean_query,
                "language": lang,
                "reason": exc.message,
                "symbols": [],
                "count": 0,
                "truncated": False,
            }
        )
    if len(symbols) > limit:
        truncated = True
        symbols = symbols[:limit]
    return ok(
        {
            "available": True,
            "query": clean_query,
            "language": lang,
            "backend": "lsp",
            "symbols": symbols,
            "count": len(symbols),
            "truncated": truncated,
        },
        truncated=truncated,
    )


@tool("read", tags=["lsp", "references", "navigation"])
def lsp_references(
    file_path: str,
    line: int,
    character: int,
    include_declaration: bool = True,
    max_results: int = 100,
) -> dict[str, Any]:
    """Find compiler-accurate references for a symbol at 1-based line and 0-based column."""
    target = resolve_workspace_path(file_path, must_exist=True)
    if not target.is_file():
        raise ToolError("file_path must be a file", "INVALID_PATH")
    line_no = _clamp_int(line, 1, 1, 10_000_000, "line")
    char_no = _clamp_int(character, 0, 0, 10_000_000, "character")
    limit = _clamp_int(max_results, 100, 1, 500, "max_results")
    root = current_policy().root.resolve()
    lang = _language_for_path(target)
    if not lang:
        return ok(
            {
                "available": False,
                "path": relative_to_workspace(target),
                "reason": f"unsupported file extension for LSP: {target.suffix}",
                "references": [],
                "count": 0,
                "truncated": False,
            }
        )
    try:
        client = _get_client(root, lang)
        client.ensure_open(target)
        result = client.request(
            "textDocument/references",
            {
                "textDocument": {"uri": target.as_uri()},
                "position": {"line": line_no - 1, "character": char_no},
                "context": {"includeDeclaration": bool(include_declaration)},
            },
        )
    except _LspUnavailable as exc:
        return ok(
            {
                "available": False,
                "path": relative_to_workspace(target),
                "language": lang,
                "reason": exc.message,
                "references": [],
                "count": 0,
                "truncated": False,
            }
        )
    references: list[dict[str, Any]] = []
    for item in result if isinstance(result, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            path = _uri_to_path(str(item.get("uri") or ""))
            resolved = path.resolve()
            rel = resolved.relative_to(root).as_posix()
        except (ToolError, OSError, ValueError):
            continue
        rng = _range_dict(item.get("range") or {})
        references.append(
            {
                "path": rel,
                "uri": item.get("uri"),
                "line": rng["start"]["line"],
                "character": rng["start"]["character"],
                "range": rng,
            }
        )
    truncated = len(references) > limit
    references = references[:limit]
    return ok(
        {
            "available": True,
            "path": relative_to_workspace(target),
            "language": lang,
            "references": references,
            "count": len(references),
            "truncated": truncated,
        },
        truncated=truncated,
    )


def _collect_text_edits(result: Any) -> dict[Path, list[dict[str, Any]]]:
    if not isinstance(result, dict):
        raise ToolError("LSP rename returned no edits", "RENAME_FAILED")
    edits: dict[Path, list[dict[str, Any]]] = {}
    changes = result.get("changes")
    if isinstance(changes, dict):
        for uri, items in changes.items():
            path = _uri_to_path(str(uri))
            edits.setdefault(path, []).extend(item for item in items if isinstance(item, dict))
    document_changes = result.get("documentChanges")
    if isinstance(document_changes, list):
        for change in document_changes:
            if not isinstance(change, dict) or "textDocument" not in change:
                continue
            uri = (change.get("textDocument") or {}).get("uri")
            if not isinstance(uri, str):
                continue
            path = _uri_to_path(uri)
            items = change.get("edits")
            if isinstance(items, list):
                edits.setdefault(path, []).extend(item for item in items if isinstance(item, dict))
    if not edits:
        raise ToolError("LSP returned no file edits", "RENAME_FAILED")
    return edits


def _line_offsets(text: str) -> list[int]:
    offsets = [0]
    for line in text.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    return offsets


def _position_to_offset(text: str, line: int, character: int) -> int:
    lines = text.splitlines(keepends=True)
    if line < 0:
        line = 0
    if line >= len(lines):
        return len(text)
    content = lines[line]
    stripped = content.rstrip("\r\n")
    char = max(0, min(int(character), len(stripped)))
    return sum(len(item) for item in lines[:line]) + char


def _apply_edits_to_text(text: str, edits: list[dict[str, Any]]) -> str:
    normalized: list[tuple[int, int, str]] = []
    for edit in edits:
        if not isinstance(edit, dict):
            continue
        rng = edit.get("range") or {}
        start = rng.get("start") or {}
        end = rng.get("end") or {}
        try:
            start_offset = _position_to_offset(
                text, int(start.get("line", 0)), int(start.get("character", 0))
            )
            end_offset = _position_to_offset(
                text, int(end.get("line", 0)), int(end.get("character", 0))
            )
        except (TypeError, ValueError):
            continue
        new_text = edit.get("newText")
        if not isinstance(new_text, str) or end_offset < start_offset:
            continue
        normalized.append((start_offset, end_offset, new_text))
    normalized.sort(key=lambda item: (item[0], item[1]), reverse=True)
    result = text
    last_start = len(text) + 1
    for start_offset, end_offset, new_text in normalized:
        if end_offset > last_start:
            raise ToolError("LSP returned overlapping edits", "RENAME_FAILED")
        result = result[:start_offset] + new_text + result[end_offset:]
        last_start = start_offset
    return result


def _unified_diff(path: Path, before: str, after: str, root: Path) -> str:
    rel = path.resolve().relative_to(root.resolve()).as_posix()
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{rel}",
            tofile=f"b/{rel}",
        )
    )


def _write_atomic(path: Path, content: str) -> None:
    mode = path.stat().st_mode if path.exists() else 0o644
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            handle.write(content)
            temp_name = handle.name
        os.chmod(temp_name, mode & 0o7777)
        os.replace(temp_name, path)
    finally:
        if temp_name and os.path.exists(temp_name):
            try:
                os.unlink(temp_name)
            except OSError:
                pass


def _apply_file_changes(
    changes: dict[Path, str],
    *,
    root: Path,
    dry_run: bool,
) -> tuple[list[dict[str, Any]], str, bool]:
    validated: list[tuple[Path, str, str]] = []
    for raw_path, after in changes.items():
        resolved = resolve_workspace_path(str(raw_path), must_exist=True)
        resolved.relative_to(root.resolve())  # explicit containment check
        require_write_scope(resolved)
        before = resolved.read_text(encoding="utf-8", errors="replace")
        validated.append((resolved, before, after))
    diff_parts = [
        _unified_diff(path, before, after, root) for path, before, after in validated
    ]
    diff = "".join(diff_parts)
    truncated = len(diff) > 50_000
    diff = diff[:50_000]
    changed: list[dict[str, Any]] = []
    if not dry_run:
        written: list[tuple[Path, str]] = []
        try:
            for path, before, after in validated:
                _write_atomic(path, after)
                written.append((path, before))
        except Exception:
            for path, before in reversed(written):
                try:
                    _write_atomic(path, before)
                except OSError:
                    pass
            raise
    for path, before, after in validated:
        rel = path.resolve().relative_to(root.resolve()).as_posix()
        changed.append(
            {
                "path": rel,
                "changed": before != after,
                "bytes_before": len(before.encode("utf-8")),
                "bytes_after": len(after.encode("utf-8")),
            }
        )
    return changed, diff, truncated


@tool("write", tags=["lsp", "rename", "refactor"])
def lsp_rename_symbol(
    file_path: str,
    line: int,
    character: int,
    new_name: str,
    dry_run: bool = False,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Rename a symbol via LSP textDocument/rename with workspace containment.

    ``line`` is 1-based and ``character`` is a 0-based column. When ``dry_run``
    is true, returns a unified diff without modifying files.
    """
    target = resolve_workspace_path(file_path, must_exist=True)
    if not target.is_file():
        raise ToolError("file_path must be a file", "INVALID_PATH")
    line_no = _clamp_int(line, 1, 1, 10_000_000, "line")
    char_no = _clamp_int(character, 0, 0, 10_000_000, "character")
    if not isinstance(new_name, str) or not _NAME_RE.match(new_name.strip()):
        raise ToolError("new_name must be a valid identifier", "INVALID_NAME")
    clean_name = new_name.strip()
    root = current_policy().root.resolve()
    lang = _language_for_path(target)
    if not lang:
        return ok(
            {
                "available": False,
                "path": relative_to_workspace(target),
                "reason": f"unsupported file extension for LSP: {target.suffix}",
                "changed_files": [],
                "diff": "",
                "dry_run": bool(dry_run),
            }
        )
    try:
        client = _get_client(root, lang)
        client.ensure_open(target)
        result = client.request(
            "textDocument/rename",
            {
                "textDocument": {"uri": target.as_uri()},
                "position": {"line": line_no - 1, "character": char_no},
                "newName": clean_name,
            },
        )
    except _LspUnavailable as exc:
        return ok(
            {
                "available": False,
                "path": relative_to_workspace(target),
                "language": lang,
                "reason": exc.message,
                "changed_files": [],
                "diff": "",
                "dry_run": bool(dry_run),
            }
        )
    raw_edits = _collect_text_edits(result)
    new_contents: dict[Path, str] = {}
    for raw_path, edits in raw_edits.items():
        resolved = resolve_workspace_path(str(raw_path), must_exist=True)
        resolved.relative_to(root)
        before = resolved.read_text(encoding="utf-8", errors="replace")
        new_contents[resolved] = _apply_edits_to_text(before, edits)
    changed, diff, truncated = _apply_file_changes(
        new_contents, root=root, dry_run=bool(dry_run)
    )
    return ok(
        {
            "available": True,
            "language": lang,
            "new_name": clean_name,
            "dry_run": bool(dry_run),
            "applied": not bool(dry_run),
            "changed_files": changed,
            "diff": diff,
            "truncated": truncated,
        },
        truncated=truncated,
    )


def _find_python_symbol(tree: ast.Module, symbol_name: str) -> Any | None:
    matches: list[Any] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name == symbol_name:
                matches.append(node)
    if not matches:
        return None
    matches.sort(key=lambda node: (getattr(node, "lineno", 0), getattr(node, "col_offset", 0)))
    return matches[0]


def _indent_block(body: str, indent: str) -> str:
    lines = body.splitlines()
    if not lines:
        return indent + "pass\n"
    if all(not line.strip() or line.startswith(indent) for line in lines):
        out = "\n".join(line if line.strip() else "" for line in lines)
    elif all(not line.strip() or not line.startswith((" ", "\t")) for line in lines):
        out = "\n".join((indent + line) if line.strip() else "" for line in lines)
    else:
        min_indent = min(
            (len(line) - len(line.lstrip()) for line in lines if line.strip()), default=0
        )
        out = "\n".join(
            (indent + line[min_indent:]) if line.strip() else "" for line in lines
        )
    return out.rstrip() + "\n"


def _replace_python_symbol(text: str, node: Any, new_body: str) -> str:
    lines = text.splitlines(keepends=True)
    start_idx = max(0, int(getattr(node, "lineno", 1)) - 1)
    end_idx = int(getattr(node, "end_lineno", node.lineno))  # exclusive slice index
    stripped = new_body.lstrip()
    newline = "\r\n" if "\r\n" in text else "\n"
    is_class = isinstance(node, ast.ClassDef)
    full_symbol = stripped.startswith("@") or (
        stripped.startswith("class ") if is_class else stripped.startswith(("def ", "async def "))
    )
    if full_symbol:
        replacement = new_body
        if not replacement.endswith("\n"):
            replacement += newline
        return "".join(lines[:start_idx]) + replacement + "".join(lines[end_idx:])
    body = getattr(node, "body", [])
    if not body:
        raise ToolError("symbol has no body", "INVALID_SYMBOL")
    body_start = max(start_idx, int(getattr(body[0], "lineno", start_idx + 1)) - 1)
    header = "".join(lines[start_idx:body_start])
    if not header.strip():
        raise ToolError("cannot locate symbol header", "INVALID_SYMBOL")
    first_line = lines[body_start] if body_start < len(lines) else ""
    indent = first_line[: len(first_line) - len(first_line.lstrip())]
    if not indent:
        def_indent = lines[start_idx][: len(lines[start_idx]) - len(lines[start_idx].lstrip())]
        indent = def_indent + ("\t" if "\t" in def_indent else "    ")
    replacement = _indent_block(new_body, indent)
    if newline != "\n":
        replacement = replacement.replace("\n", newline)
    return "".join(lines[:start_idx]) + header + replacement + "".join(lines[body_start + (end_idx - body_start) :])


def _lsp_symbol_range(client: _LspClient, target: Path, symbol_name: str, root: Path) -> tuple[int, int] | None:
    result = client.request(
        "textDocument/documentSymbol",
        {"textDocument": {"uri": target.as_uri()}},
    )
    found: list[dict[str, Any]] = []
    for record in _flatten_document_symbols(result, uri=target.as_uri(), root=root):
        if record["name"] == symbol_name:
            found.append(record)
    if not found:
        return None
    record = found[0]
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    start_line = max(0, int(record["range"]["start"]["line"]) - 1)
    end_line = max(start_line, int(record["range"]["end"]["line"]) - 1)
    end_char = int(record["range"]["end"]["character"])
    offsets = _line_offsets("".join(lines))
    start_offset = offsets[min(start_line, len(offsets) - 1)] + int(
        record["range"]["start"]["character"]
    )
    end_offset = (
        offsets[min(end_line, len(offsets) - 1)] + end_char
        if end_line < len(lines)
        else len("".join(lines))
    )
    return start_offset, end_offset


@tool("write", tags=["lsp", "refactor", "symbol"])
def lsp_replace_symbol_body(
    file_path: str,
    symbol_name: str,
    new_body: str,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Replace a symbol body using LSP document symbols with Python AST fallback.

    For Python files without an LSP server, a full ``def``/``class`` block or a
    body-only block (indented automatically) is accepted. Returns a unified diff.
    """
    target = resolve_workspace_path(file_path, must_exist=True)
    if not target.is_file():
        raise ToolError("file_path must be a file", "INVALID_PATH")
    if not isinstance(symbol_name, str) or not _NAME_RE.match(symbol_name.strip()):
        raise ToolError("symbol_name must be an identifier", "INVALID_SYMBOL")
    if not isinstance(new_body, str) or "\x00" in new_body:
        raise ToolError("new_body must be a string", "INVALID_ARGUMENT")
    clean_symbol = symbol_name.strip()
    root = current_policy().root.resolve()
    before = target.read_text(encoding="utf-8", errors="replace")
    after: str | None = None
    backend = "lsp"
    lang = _language_for_path(target)
    if lang:
        try:
            client = _get_client(root, lang)
            client.ensure_open(target)
            span = _lsp_symbol_range(client, target, clean_symbol, root)
            if span is not None:
                start_offset, end_offset = span
                replacement = new_body
                if not replacement.endswith("\n"):
                    replacement += "\r\n" if "\r\n" in before else "\n"
                after = before[:start_offset] + replacement + before[end_offset:]
            elif target.suffix.lower() != ".py":
                return ok(
                    {
                        "available": True,
                        "backend": "lsp",
                        "path": relative_to_workspace(target),
                        "symbol": clean_symbol,
                        "changed": False,
                        "diff": "",
                        "reason": "symbol not found",
                    }
                )
        except _LspUnavailable:
            if target.suffix.lower() != ".py":
                return ok(
                    {
                        "available": False,
                        "backend": "none",
                        "path": relative_to_workspace(target),
                        "symbol": clean_symbol,
                        "reason": "language server is not installed",
                        "changed": False,
                        "diff": "",
                    }
                )
    if after is None:
        if target.suffix.lower() != ".py":
            return ok(
                {
                    "available": False,
                    "backend": "none",
                    "path": relative_to_workspace(target),
                    "symbol": clean_symbol,
                    "reason": "language server is not installed",
                    "changed": False,
                    "diff": "",
                }
            )
        try:
            tree = ast.parse(before)
        except SyntaxError as exc:
            raise ToolError(f"cannot parse Python file: {exc}", "PARSE_ERROR") from exc
        node = _find_python_symbol(tree, clean_symbol)
        if node is None:
            return ok(
                {
                    "available": True,
                    "backend": "python_ast",
                    "path": relative_to_workspace(target),
                    "symbol": clean_symbol,
                    "changed": False,
                    "diff": "",
                    "reason": "symbol not found",
                }
            )
        after = _replace_python_symbol(before, node, new_body)
        backend = "python_ast"
    if after == before:
        return ok(
            {
                "available": True,
                "backend": backend,
                "path": relative_to_workspace(target),
                "symbol": clean_symbol,
                "changed": False,
                "applied": False,
                "diff": "",
            }
        )
    changed, diff, truncated = _apply_file_changes(
        {target: after}, root=root, dry_run=False
    )
    return ok(
        {
            "available": True,
            "backend": backend,
            "path": relative_to_workspace(target),
            "symbol": clean_symbol,
            "changed": True,
            "applied": True,
            "changed_files": changed,
            "diff": diff,
            "truncated": truncated,
        },
        truncated=truncated,
    )
