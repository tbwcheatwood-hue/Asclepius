"""Code intelligence tools: search, AST outline and atomic patching."""

from __future__ import annotations

import ast
import difflib
import fnmatch
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

from ._common import (
    ToolError,
    current_policy,
    ok,
    relative_to_workspace,
    require_write_scope,
    resolve_workspace_path,
    run_command,
    tool,
)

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
        ".cache",
        "release",
        "out",
        "build",
        "dist",
    }
)
_PROTECTED_NAMES = frozenset({".env", "bridge-http.env", "bridge_oauth.json"})
_PROTECTED_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
_MAX_SCAN_BYTES = 262_144
_DIFF_CAP = 4000


def _is_protected(name: str) -> bool:
    lowered = name.lower()
    return lowered in _PROTECTED_NAMES or lowered.endswith(_PROTECTED_SUFFIXES)


def _relative(path: Path, root: Path) -> str:
    try:
        rel = path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return path.as_posix()
    return rel.as_posix()


def _normalize_rg_path(raw: str) -> str:
    text = raw.replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def _is_protected_rel(rel: str) -> bool:
    parts = PurePosixPath(_normalize_rg_path(rel)).parts
    if not parts:
        return True
    if any(part.lower() in _SKIP_DIRS for part in parts[:-1]):
        return True
    return _is_protected(parts[-1])


def _rg_search(
    pattern: str,
    glob: str | None,
    context: int,
    max_results: int,
    root: Path,
) -> tuple[list[dict[str, Any]], bool, bool] | None:
    """Run ripgrep JSON mode. Return None when rg cannot be used."""
    if not shutil.which("rg"):
        return None
    argv = [
        "rg",
        "--json",
        "--line-number",
        "--no-heading",
        "--color",
        "never",
        "--context",
        str(context),
    ]
    if glob:
        argv.extend(["--glob", glob])
    argv.extend(["--", pattern, "."])
    result = run_command(argv, cwd=root, timeout_sec=20, max_output_chars=500_000)
    if result.get("missing"):
        return None
    if result.get("exit_code") not in (0, 1):
        # Exit code 2 can mean an unsupported pattern; let Python decide.
        return None
    events: list[dict[str, Any]] = []
    for line in result["stdout"].splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            # Truncated trailing JSON line; stop at the last complete record.
            break
        kind = event.get("type")
        if kind not in {"match", "context"}:
            continue
        data = event.get("data") or {}
        path_text = (data.get("path") or {}).get("text")
        if not isinstance(path_text, str):
            continue
        line_no = data.get("line_number")
        text = (data.get("lines") or {}).get("text")
        if not isinstance(line_no, int) or not isinstance(text, str):
            continue
        if _is_protected_rel(path_text):
            continue
        events.append(
            {
                "kind": kind,
                "path": _normalize_rg_path(path_text),
                "line": line_no,
                "text": text.rstrip("\r\n"),
            }
        )

    matches = [index for index, item in enumerate(events) if item["kind"] == "match"]
    results: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    truncated = False
    for index in matches:
        item = events[index]
        key = (item["path"], item["line"])
        if key in seen:
            continue
        seen.add(key)
        context_items: list[dict[str, Any]] = []
        if context > 0:
            for other in events:
                if other["path"] != item["path"] or other["kind"] != "context":
                    continue
                if abs(other["line"] - item["line"]) <= context:
                    context_items.append({"line": other["line"], "text": other["text"]})
            context_items.sort(key=lambda entry: entry["line"])
        results.append(
            {
                "path": item["path"],
                "line": item["line"],
                "text": item["text"],
                "context": context_items,
                "context_lines": context_items,
            }
        )
        if len(results) > max_results:
            truncated = True
            results = results[:max_results]
            break
    if result.get("truncated") and len(matches) >= max_results:
        truncated = True
    return results, truncated, True


def _python_search(
    pattern: str,
    glob: str | None,
    context: int,
    max_results: int,
    root: Path,
) -> tuple[list[dict[str, Any]], bool]:
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        raise ToolError(f"invalid regular expression: {exc}", "INVALID_PATTERN") from exc

    results: list[dict[str, Any]] = []
    truncated = False
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(
            d
            for d in dirs
            if d.lower() not in _SKIP_DIRS and not d.startswith(".")
        )
        base = Path(current)
        for name in sorted(files):
            if _is_protected(name):
                continue
            path = base / name
            if path.is_symlink():
                try:
                    if not path.resolve().is_relative_to(root):
                        continue
                except OSError:
                    continue
            rel = _relative(path, root)
            if glob and not (
                fnmatch.fnmatch(rel, glob) or fnmatch.fnmatch(name, glob)
            ):
                continue
            try:
                if path.stat().st_size > _MAX_SCAN_BYTES:
                    continue
                raw = path.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw[:4096]:
                continue
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = raw.decode("utf-8", "replace")
            lines = text.splitlines()
            for index, line in enumerate(lines):
                if not regex.search(line):
                    continue
                context_items: list[dict[str, Any]] = []
                if context > 0:
                    start = max(0, index - context)
                    stop = min(len(lines), index + context + 1)
                    for offset in range(start, stop):
                        if offset == index:
                            continue
                        context_items.append(
                            {"line": offset + 1, "text": lines[offset]}
                        )
                results.append(
                    {
                        "path": rel,
                        "line": index + 1,
                        "text": line,
                        "context": context_items,
                        "context_lines": context_items,
                    }
                )
                if len(results) > max_results:
                    truncated = True
                    return results[:max_results], truncated
    return results, truncated


@tool("read")
def ripgrep_search(
    pattern: str,
    glob: str | None = None,
    context_lines: int = 2,
    max_results: int = 100,
) -> dict[str, Any]:
    """Search workspace text with ripgrep, falling back to pure-Python regex search."""
    if not isinstance(pattern, str) or not pattern.strip():
        raise ToolError("pattern must be a non-empty string", "INVALID_PATTERN")
    if "\x00" in pattern:
        raise ToolError("pattern contains a NUL byte", "INVALID_PATTERN")
    if glob is not None and not isinstance(glob, str):
        raise ToolError("glob must be a string or None", "INVALID_ARGUMENT")
    try:
        context = max(0, min(int(context_lines), 10))
        cap = max(1, min(int(max_results), 500))
    except (TypeError, ValueError) as exc:
        raise ToolError("context_lines and max_results must be integers", "INVALID_ARGUMENT") from exc
    root = current_policy().root.expanduser().resolve()
    if not root.is_dir():
        raise ToolError(f"workspace root is not a directory: {root}", "WORKSPACE_MISSING")

    rg_result = _rg_search(pattern, glob, context, cap, root)
    if rg_result is None:
        results, truncated = _python_search(pattern, glob, context, cap, root)
        engine = "python"
    else:
        results, truncated, _ = rg_result
        engine = "rg"
    data = {
        "pattern": pattern,
        "glob": glob,
        "engine": engine,
        "results": results,
        "matches": results,
        "count": len(results),
        "max_results": cap,
        "truncated": truncated,
    }
    return ok(data, truncated=truncated)


def _py_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    args = ast.unparse(node.args)
    returns = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    return f"({args}){returns}"


@tool("read")
def ast_outline(file_path: str) -> dict[str, Any]:
    """Outline classes, functions and methods in Python, JS/TS or HTML files."""
    target = resolve_workspace_path(file_path, must_exist=True)
    if not target.is_file():
        raise ToolError(f"not a file: {relative_to_workspace(target)}", "NOT_A_FILE")
    rel = relative_to_workspace(target)
    try:
        text = target.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ToolError(f"{rel} is not UTF-8 text", "BINARY_FILE") from exc
    except OSError as exc:
        raise ToolError(f"cannot read {rel}: {exc}", "READ_FAILED") from exc

    suffix = target.suffix.lower()
    symbols: list[dict[str, Any]] = []

    if suffix in {".py", ".pyi"}:
        try:
            tree = ast.parse(text, filename=rel)
        except SyntaxError as exc:
            raise ToolError(
                f"Python syntax error at line {exc.lineno}: {exc.msg}",
                "SYNTAX_ERROR",
            ) from exc

        def visit_body(
            body: list[ast.stmt], parent: str | None, prefix: str
        ) -> None:
            for node in body:
                if isinstance(node, ast.ClassDef):
                    qualified = f"{prefix}{node.name}" if prefix else node.name
                    bases = [ast.unparse(base) for base in node.bases]
                    keywords = [
                        f"{kw.arg}={ast.unparse(kw.value)}" if kw.arg else f"**{ast.unparse(kw.value)}"
                        for kw in node.keywords
                    ]
                    symbols.append(
                        {
                            "type": "class",
                            "name": node.name,
                            "qualified_name": qualified,
                            "signature": f"class {node.name}",
                            "bases": bases + keywords,
                            "start_line": node.lineno,
                            "end_line": getattr(node, "end_lineno", node.lineno) or node.lineno,
                            "parent": parent,
                        }
                    )
                    visit_body(node.body, node.name, qualified + ".")
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qualified = f"{prefix}{node.name}" if prefix else node.name
                    is_async = isinstance(node, ast.AsyncFunctionDef)
                    symbols.append(
                        {
                            "type": "method" if parent else "function",
                            "name": node.name,
                            "qualified_name": qualified,
                            "signature": ("async " if is_async else "") + _py_signature(node),
                            "start_line": node.lineno,
                            "end_line": getattr(node, "end_lineno", node.lineno) or node.lineno,
                            "parent": parent,
                        }
                    )
                    visit_body(node.body, node.name, qualified + ".")

        visit_body(tree.body, None, "")
        language = "python"
    elif suffix in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}:
        language = "typescript" if suffix in {".ts", ".tsx"} else "javascript"
        symbols = _outline_js(text)
    elif suffix in {".html", ".htm"}:
        language = "html"
        symbols = _outline_html(text)
    else:
        raise ToolError(f"unsupported file type: {suffix or '(none)'}", "UNSUPPORTED_FILE")

    data = {
        "path": rel,
        "language": language,
        "symbols": symbols,
        "classes": [item for item in symbols if item.get("type") == "class"],
        "functions": [item for item in symbols if item.get("type") == "function"],
        "methods": [item for item in symbols if item.get("type") == "method"],
        "count": len(symbols),
    }
    return ok(data)


def _find_block_end(lines: list[str], start_index: int) -> int:
    """Best-effort matching-brace end line (1-based) for a declaration."""
    depth = 0
    seen_open = False
    in_block_comment = False
    for index in range(start_index, len(lines)):
        line = lines[index]
        cleaned = []
        quote: str | None = None
        escaped = False
        pos = 0
        while pos < len(line):
            ch = line[pos]
            if in_block_comment:
                if ch == "*" and pos + 1 < len(line) and line[pos + 1] == "/":
                    in_block_comment = False
                    pos += 2
                    continue
                pos += 1
                continue
            if quote:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == quote:
                    quote = None
                pos += 1
                continue
            if ch in {"'", '"', "`"}:
                quote = ch
                pos += 1
                continue
            if ch == "/" and pos + 1 < len(line) and line[pos + 1] == "/":
                break
            if ch == "/" and pos + 1 < len(line) and line[pos + 1] == "*":
                in_block_comment = True
                pos += 2
                continue
            if ch == "{":
                depth += 1
                seen_open = True
            elif ch == "}":
                depth -= 1
                if seen_open and depth <= 0:
                    return index + 1
            pos += 1
        if not seen_open and index > start_index:
            # One-line arrow/function declaration without braces.
            return index + 1
    return len(lines)


_JS_CONTROL = frozenset(
    {"if", "for", "while", "switch", "catch", "with", "function", "return", "else"}
)
_JS_CLASS_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?class\s+([A-Za-z_$][\w$]*)"
    r"(?:\s+extends\s+([^{]+))?"
)
_JS_FUNCTION_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(async\s+)?function\s*\*?\s*"
    r"([A-Za-z_$][\w$]*)\s*\(([^)]*)\)"
)
_JS_ARROW_RE = re.compile(
    r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*"
    r"(async\s*)?\(([^)]*)\)\s*=>"
)
_JS_ARROW_SINGLE_RE = re.compile(
    r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*"
    r"(async\s*)?([A-Za-z_$][\w$]*)\s*=>"
)
_JS_METHOD_RE = re.compile(
    r"^(\s+)(async\s+)?([A-Za-z_$][\w$]*)\s*\(([^)]*)\)\s*\{"
)


def _outline_js(text: str) -> list[dict[str, Any]]:
    lines = text.splitlines()
    symbols: list[dict[str, Any]] = []
    classes: list[tuple[int, int, str]] = []  # (start_line, end_line, name)
    for index, line in enumerate(lines):
        class_match = _JS_CLASS_RE.match(line)
        if class_match:
            name = class_match.group(1)
            extends = (class_match.group(2) or "").strip()
            end_line = _find_block_end(lines, index)
            symbol: dict[str, Any] = {
                "type": "class",
                "name": name,
                "qualified_name": name,
                "signature": f"class {name}" + (f" extends {extends}" if extends else ""),
                "start_line": index + 1,
                "end_line": end_line,
                "parent": None,
            }
            if extends:
                symbol["bases"] = [extends]
            symbols.append(symbol)
            classes.append((index + 1, end_line, name))
            continue
        fn_match = _JS_FUNCTION_RE.match(line)
        if fn_match:
            is_async, name, params = fn_match.groups()
            end_line = _find_block_end(lines, index)
            symbols.append(
                {
                    "type": "function",
                    "name": name,
                    "qualified_name": name,
                    "signature": f"{'async ' if is_async else ''}({params.strip()})",
                    "start_line": index + 1,
                    "end_line": end_line,
                    "parent": None,
                }
            )
            continue
        arrow_match = _JS_ARROW_RE.match(line) or _JS_ARROW_SINGLE_RE.match(line)
        if arrow_match:
            name = arrow_match.group(1)
            is_async = arrow_match.group(2)
            params = arrow_match.group(3).strip()
            end_line = _find_block_end(lines, index)
            symbols.append(
                {
                    "type": "function",
                    "name": name,
                    "qualified_name": name,
                    "signature": f"{'async ' if is_async else ''}({params}) =>",
                    "start_line": index + 1,
                    "end_line": end_line,
                    "parent": None,
                }
            )
            continue

    # Methods inside classes.
    for line_no, (start, end, class_name) in enumerate(classes):
        seen_lines: set[int] = set()
        for index in range(start, min(end, len(lines))):
            line = lines[index]
            method_match = _JS_METHOD_RE.match(line)
            if not method_match:
                continue
            indent, is_async, name, params = method_match.groups()
            if name in _JS_CONTROL:
                continue
            if index + 1 in seen_lines:
                continue
            seen_lines.add(index + 1)
            brace_index = line.find("{", line.find(params))
            end_line = _find_block_end(lines, index)
            symbols.append(
                {
                    "type": "method",
                    "name": name,
                    "qualified_name": f"{class_name}.{name}",
                    "signature": f"{'async ' if is_async else ''}({params.strip()})",
                    "start_line": index + 1,
                    "end_line": end_line,
                    "parent": class_name,
                }
            )
    symbols.sort(key=lambda item: (item["start_line"], item.get("name", "")))
    return symbols


_HTML_HEADING_RE = re.compile(
    r"<h([1-6])\b[^>]*>(.*?)</h\1>", re.IGNORECASE | re.DOTALL
)
_HTML_SCRIPT_RE = re.compile(
    r"<script\b([^>]*)>(.*?)</script>", re.IGNORECASE | re.DOTALL
)
_TAG_RE = re.compile(r"<[^>]+>")


def _line_of_offset(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _outline_html(text: str) -> list[dict[str, Any]]:
    symbols: list[dict[str, Any]] = []
    for match in _HTML_HEADING_RE.finditer(text):
        level = match.group(1)
        title = re.sub(r"\s+", " ", _TAG_RE.sub("", match.group(2))).strip()
        start_line = _line_of_offset(text, match.start())
        end_line = _line_of_offset(text, match.end())
        symbols.append(
            {
                "type": "heading",
                "name": title or f"h{level}",
                "qualified_name": f"h{level}:{title}" if title else f"h{level}",
                "signature": f"<h{level}>{title}</h{level}>",
                "level": int(level),
                "start_line": start_line,
                "end_line": end_line,
                "parent": None,
            }
        )
    for match in _HTML_SCRIPT_RE.finditer(text):
        attrs = match.group(1) or ""
        body = match.group(2) or ""
        src_match = re.search(r'src\s*=\s*["\']([^"\']+)["\']', attrs, re.IGNORECASE)
        id_match = re.search(r'id\s*=\s*["\']([^"\']+)["\']', attrs, re.IGNORECASE)
        name = (
            src_match.group(1)
            if src_match
            else (id_match.group(1) if id_match else "inline-script")
        )
        start_line = _line_of_offset(text, match.start())
        end_line = _line_of_offset(text, match.end())
        symbols.append(
            {
                "type": "script",
                "name": name,
                "qualified_name": f"script:{name}",
                "signature": f"<script {attrs.strip()}>".strip(),
                "start_line": start_line,
                "end_line": end_line,
                "parent": None,
            }
        )
        inner_offset = match.start(2)
        for inner in _outline_js(body):
            inner["type"] = "script:" + inner["type"]
            inner["qualified_name"] = f"script:{inner['qualified_name']}"
            inner["start_line"] += _line_of_offset(text, inner_offset) - 1
            inner["end_line"] += _line_of_offset(text, inner_offset) - 1
            inner["parent"] = name
            symbols.append(inner)
    symbols.sort(key=lambda item: (item["start_line"], item.get("name", "")))
    return symbols


@tool("write")
def patch_file(
    file_path: str,
    start_line: int,
    end_line: int,
    replacement: str,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Atomically replace an inclusive line range in a workspace file."""
    if not isinstance(replacement, str):
        raise ToolError("replacement must be a string", "INVALID_ARGUMENT")
    if "\x00" in replacement:
        raise ToolError("replacement contains a NUL byte", "INVALID_ARGUMENT")
    if isinstance(start_line, bool) or isinstance(end_line, bool):
        raise ToolError("line numbers must be integers", "INVALID_ARGUMENT")
    try:
        start = int(start_line)
        stop = int(end_line)
    except (TypeError, ValueError) as exc:
        raise ToolError("line numbers must be integers", "INVALID_ARGUMENT") from exc
    target = resolve_workspace_path(file_path, must_exist=True)
    if not target.is_file():
        raise ToolError(f"not a file: {relative_to_workspace(target)}", "NOT_A_FILE")
    require_write_scope(target)
    rel = relative_to_workspace(target)
    try:
        old_text = target.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ToolError(f"{rel} is not UTF-8 text", "BINARY_FILE") from exc
    except OSError as exc:
        raise ToolError(f"cannot read {rel}: {exc}", "READ_FAILED") from exc

    lines = old_text.splitlines(keepends=True)
    if not lines:
        raise ToolError("file is empty; no line range can be replaced", "OUT_OF_RANGE")
    if not (1 <= start <= stop <= len(lines)):
        raise ToolError(
            f"line range must satisfy 1 <= start_line <= end_line <= {len(lines)}",
            "OUT_OF_RANGE",
        )
    original_trailing_newline = old_text.endswith(("\n", "\r"))
    if replacement == "":
        new_block: list[str] = []
    else:
        new_block = replacement.splitlines(keepends=True)
        if new_block and not new_block[-1].endswith(("\n", "\r")):
            if stop < len(lines) or original_trailing_newline:
                new_block[-1] += "\n"
        if (
            new_block
            and stop == len(lines)
            and not original_trailing_newline
            and new_block[-1].endswith(("\n", "\r"))
        ):
            new_block[-1] = new_block[-1].rstrip("\r\n")

    new_lines = lines[: start - 1] + new_block + lines[stop:]
    new_text = "".join(new_lines)
    if old_text == new_text:
        diff_lines: list[str] = []
        diff_truncated = False
    else:
        diff_lines = list(
            difflib.unified_diff(
                old_text.splitlines(),
                new_text.splitlines(),
                fromfile=f"a/{rel}",
                tofile=f"b/{rel}",
                lineterm="",
            )
        )
        diff_text = "\n".join(diff_lines)
        diff_truncated = len(diff_text) > _DIFF_CAP
        if diff_truncated:
            diff_lines = [diff_text[:_DIFF_CAP] + "\n... (truncated)"]
    diff = "\n".join(diff_lines)

    tmp_path: Path | None = None
    try:
        mode = target.stat().st_mode & 0o7777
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

    data = {
        "path": rel,
        "lines_before": len(lines),
        "lines_after": len(new_lines),
        "lines_replaced": stop - start + 1,
        "sha256": hashlib.sha256(new_text.encode("utf-8")).hexdigest(),
        "diff": diff,
    }
    return ok(data, truncated=diff_truncated)


__all__ = ["ast_outline", "patch_file", "ripgrep_search"]
