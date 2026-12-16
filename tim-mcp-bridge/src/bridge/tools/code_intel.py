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

try:  # Python 3.11+
    import tomllib
except ImportError:  # pragma: no cover - Python 3.10 fallback
    tomllib = None  # type: ignore[assignment]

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
        "target",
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
    *,
    case_sensitive: bool = True,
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
    if not case_sensitive:
        argv.append("--ignore-case")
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
    *,
    case_sensitive: bool = True,
) -> tuple[list[dict[str, Any]], bool]:
    try:
        regex = re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)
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


def _search_workspace(
    pattern: str,
    glob: str | None,
    context: int,
    cap: int,
    *,
    case_sensitive: bool = True,
) -> tuple[list[dict[str, Any]], bool, str]:
    root = current_policy().root.expanduser().resolve()
    if not root.is_dir():
        raise ToolError(f"workspace root is not a directory: {root}", "WORKSPACE_MISSING")
    rg_result = _rg_search(
        pattern, glob, context, cap, root, case_sensitive=case_sensitive
    )
    if rg_result is None:
        results, truncated = _python_search(
            pattern, glob, context, cap, root, case_sensitive=case_sensitive
        )
        return results, truncated, "python"
    results, truncated, _ = rg_result
    return results, truncated, "rg"


@tool("read")
def ripgrep_search(
    pattern: str,
    glob: str | None = None,
    context_lines: int = 2,
    max_results: int = 100,
    case_sensitive: bool = True,
) -> dict[str, Any]:
    """Search workspace text with ripgrep, falling back to pure-Python regex search."""
    if not isinstance(pattern, str) or not pattern.strip():
        raise ToolError("pattern must be a non-empty string", "INVALID_PATTERN")
    if "\x00" in pattern:
        raise ToolError("pattern contains a NUL byte", "INVALID_PATTERN")
    if glob is not None and not isinstance(glob, str):
        raise ToolError("glob must be a string or None", "INVALID_ARGUMENT")
    if not isinstance(case_sensitive, bool):
        raise ToolError("case_sensitive must be a boolean", "INVALID_ARGUMENT")
    try:
        context = max(0, min(int(context_lines), 10))
        cap = max(1, min(int(max_results), 500))
    except (TypeError, ValueError) as exc:
        raise ToolError("context_lines and max_results must be integers", "INVALID_ARGUMENT") from exc
    results, truncated, engine = _search_workspace(
        pattern, glob, context, cap, case_sensitive=case_sensitive
    )
    data = {
        "pattern": pattern,
        "glob": glob,
        "case_sensitive": case_sensitive,
        "engine": engine,
        "results": results,
        "matches": results,
        "count": len(results),
        "max_results": cap,
        "truncated": truncated,
    }
    return ok(data, truncated=truncated)


@tool("read")
def find_files(glob_pattern: str = "*", max_results: int = 200) -> dict[str, Any]:
    """Find workspace files matching a glob, skipping VCS, build and secret folders."""
    if not isinstance(glob_pattern, str) or not glob_pattern.strip():
        raise ToolError("glob_pattern must be a non-empty string", "INVALID_ARGUMENT")
    if "\x00" in glob_pattern:
        raise ToolError("glob_pattern contains a NUL byte", "INVALID_ARGUMENT")
    try:
        cap = max(1, min(int(max_results), 2000))
    except (TypeError, ValueError) as exc:
        raise ToolError("max_results must be an integer", "INVALID_ARGUMENT") from exc
    root = current_policy().root.expanduser().resolve()
    if not root.is_dir():
        raise ToolError(f"workspace root is not a directory: {root}", "WORKSPACE_MISSING")
    files: list[str] = []
    truncated = False
    for current, dirs, names in os.walk(root):
        dirs[:] = sorted(
            d for d in dirs if d.lower() not in _SKIP_DIRS and not d.startswith(".")
        )
        base = Path(current)
        for name in sorted(names):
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
            if not (
                fnmatch.fnmatch(rel, glob_pattern)
                or fnmatch.fnmatch(name, glob_pattern)
            ):
                continue
            if len(files) >= cap:
                truncated = True
                break
            files.append(rel)
        if truncated:
            break
    data = {
        "pattern": glob_pattern,
        "files": files,
        "results": files,
        "count": len(files),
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
                            "decorators": [
                                ast.unparse(decorator) for decorator in node.decorator_list
                            ],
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
                            "decorators": [
                                ast.unparse(decorator) for decorator in node.decorator_list
                            ],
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
    elif suffix == ".rs":
        language = "rust"
        symbols = _outline_rust(text)
    elif suffix in {".c", ".h"}:
        language = "c"
        symbols = _outline_c(text, cpp=False)
    elif suffix in {".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx"}:
        language = "cpp"
        symbols = _outline_c(text, cpp=True)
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


def _find_decl_end(lines: list[str], start_index: int) -> int:
    """Best-effort end line (1-based) for a brace or semicolon declaration."""
    depth = 0
    seen_open = False
    in_block_comment = False
    for index in range(start_index, len(lines)):
        line = lines[index]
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
            elif ch == ";" and not seen_open and depth == 0:
                return index + 1
            pos += 1
        if not seen_open and index > start_index:
            stripped = line.strip()
            if not stripped or not stripped.endswith(
                (",", "(", ")", "=", ":", "->", "<")
            ):
                return index
    if seen_open:
        return len(lines)
    return min(len(lines), start_index + 1)


_RUST_ATTR_RE = re.compile(r"^\s*#\[")
_RUST_STRUCT_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?struct\s+([A-Za-z_]\w*)")
_RUST_ENUM_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?enum\s+([A-Za-z_]\w*)")
_RUST_TRAIT_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:unsafe\s+)?trait\s+([A-Za-z_]\w*)")
_RUST_IMPL_RE = re.compile(
    r"^\s*(?:unsafe\s+)?impl(?:<[^>]*>)?\s+(?:([A-Za-z_][\w:]*)\s+for\s+)?([A-Za-z_][\w:]*)"
)
_RUST_FN_RE = re.compile(
    r"^\s*((?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?"
    r"(?:extern\s+\"[^\"]*\"\s+)?(?:const\s+)?fn\s+)"
    r"([A-Za-z_]\w*)\s*(?:<[^>]*>)?\s*\(([^)]*)\)"
)


def _outline_rust(text: str) -> list[dict[str, Any]]:
    lines = text.splitlines()
    symbols: list[dict[str, Any]] = []
    containers: list[tuple[int, int, str]] = []
    pending_decorators: list[str] = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if _RUST_ATTR_RE.match(line):
            pending_decorators.append(stripped)
            continue
        if not stripped or stripped.startswith("//"):
            continue
        decorators = pending_decorators
        pending_decorators = []
        end_line = _find_decl_end(lines, index)
        impl_match = _RUST_IMPL_RE.match(line)
        if impl_match:
            trait_name, type_name = impl_match.groups()
            containers.append((index + 1, end_line, type_name))
            symbols.append(
                {
                    "type": "impl",
                    "name": type_name,
                    "qualified_name": type_name,
                    "signature": stripped.rstrip("{").strip(),
                    "bases": [trait_name] if trait_name else [],
                    "decorators": decorators,
                    "start_line": index + 1,
                    "end_line": end_line,
                    "parent": None,
                }
            )
            continue
        trait_match = _RUST_TRAIT_RE.match(line)
        if trait_match:
            name = trait_match.group(1)
            containers.append((index + 1, end_line, name))
            symbols.append(
                {
                    "type": "trait",
                    "name": name,
                    "qualified_name": name,
                    "signature": stripped.rstrip("{").strip(),
                    "decorators": decorators,
                    "start_line": index + 1,
                    "end_line": end_line,
                    "parent": None,
                }
            )
            continue
        struct_match = _RUST_STRUCT_RE.match(line)
        if struct_match:
            name = struct_match.group(1)
            symbols.append(
                {
                    "type": "struct",
                    "name": name,
                    "qualified_name": name,
                    "signature": stripped.rstrip("{").strip(),
                    "decorators": decorators,
                    "start_line": index + 1,
                    "end_line": end_line,
                    "parent": None,
                }
            )
            continue
        enum_match = _RUST_ENUM_RE.match(line)
        if enum_match:
            name = enum_match.group(1)
            symbols.append(
                {
                    "type": "enum",
                    "name": name,
                    "qualified_name": name,
                    "signature": stripped.rstrip("{").strip(),
                    "decorators": decorators,
                    "start_line": index + 1,
                    "end_line": end_line,
                    "parent": None,
                }
            )
            continue
        fn_match = _RUST_FN_RE.match(line)
        if fn_match:
            prefix, name, params = fn_match.groups()
            parent: str | None = None
            for start, stop, container in containers:
                if start < index + 1 <= stop:
                    parent = container
            qualified = f"{parent}.{name}" if parent else name
            signature = f"{prefix.strip()} {name}({params.strip()})".strip()
            symbols.append(
                {
                    "type": "method" if parent else "function",
                    "name": name,
                    "qualified_name": qualified,
                    "signature": signature,
                    "decorators": decorators,
                    "start_line": index + 1,
                    "end_line": end_line,
                    "parent": parent,
                }
            )
    symbols.sort(key=lambda item: (item["start_line"], item.get("name", "")))
    return symbols


_C_CLASS_RE = re.compile(
    r"^\s*(?:template\s*<[^>]*>\s*)?(class|struct)\s+([A-Za-z_]\w*)"
    r"(?:\s*:\s*([^{;]+))?"
)
_C_ENUM_RE = re.compile(r"^\s*enum(?:\s+class)?\s+([A-Za-z_]\w*)")
_C_SKIP_WORDS = frozenset(
    {
        "if",
        "for",
        "while",
        "switch",
        "return",
        "catch",
        "sizeof",
        "else",
        "do",
        "namespace",
        "using",
        "typedef",
        "template",
        "class",
        "struct",
        "enum",
        "union",
    }
)


def _outline_c(text: str, *, cpp: bool) -> list[dict[str, Any]]:
    lines = text.splitlines()
    symbols: list[dict[str, Any]] = []
    containers: list[tuple[int, int, str]] = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "//", "/*", "*")):
            continue
        end_line = _find_decl_end(lines, index)
        class_match = _C_CLASS_RE.match(line)
        if class_match and (cpp or class_match.group(1) == "struct"):
            kind, name, bases_text = class_match.groups()
            bases = [part.strip() for part in (bases_text or "").split(",") if part.strip()]
            containers.append((index + 1, end_line, name))
            symbols.append(
                {
                    "type": kind,
                    "name": name,
                    "qualified_name": name,
                    "signature": stripped.rstrip("{").strip(),
                    "bases": bases,
                    "decorators": [],
                    "start_line": index + 1,
                    "end_line": end_line,
                    "parent": None,
                }
            )
            continue
        enum_match = _C_ENUM_RE.match(line)
        if enum_match:
            name = enum_match.group(1)
            symbols.append(
                {
                    "type": "enum",
                    "name": name,
                    "qualified_name": name,
                    "signature": stripped.rstrip("{").strip(),
                    "decorators": [],
                    "start_line": index + 1,
                    "end_line": end_line,
                    "parent": None,
                }
            )
            continue
        if "(" not in stripped or ")" not in stripped or "=" in stripped.split("(", 1)[0]:
            continue
        head = stripped.split("(", 1)[0].strip()
        if not head or any(ch in head for ch in ".->"):
            continue
        if any(word in head.split() for word in _C_SKIP_WORDS):
            continue
        brace_pos = stripped.find("{")
        looks_like_def = brace_pos != -1 and ")" in stripped[:brace_pos]
        if not looks_like_def:
            next_line = next((l.strip() for l in lines[index + 1 :] if l.strip()), "")
            looks_like_def = next_line.startswith("{") and stripped.endswith(
                (")", "const", "override", "noexcept", "final")
            )
        if not looks_like_def:
            continue
        # Name is the last token before the parameter list.
        tokens = head.split()
        raw_name = tokens[-1].lstrip("*&")
        if not re.fullmatch(r"[A-Za-z_~]\w*(?:::[A-Za-z_~]\w*)*", raw_name):
            continue
        if raw_name in _C_SKIP_WORDS:
            continue
        if "::" in raw_name:
            scope, name = raw_name.rsplit("::", 1)
        else:
            scope, name = None, raw_name
        parent = scope
        for start, stop, container in containers:
            if start < index + 1 <= stop:
                parent = container
                break
        qualified = f"{parent}.{name}" if parent else name
        signature = stripped.rstrip("{").strip()
        symbols.append(
            {
                "type": "method" if parent else "function",
                "name": name,
                "qualified_name": qualified,
                "signature": signature,
                "decorators": [],
                "start_line": index + 1,
                "end_line": end_line,
                "parent": parent,
            }
        )
    symbols.sort(key=lambda item: (item["start_line"], item.get("name", "")))
    return symbols


_SYMBOL_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$.-]*(?:::[A-Za-z_~][A-Za-z0-9_~]*)*$")


@tool("read")
def find_symbol_references(
    symbol: str,
    glob: str | None = None,
    max_results: int = 100,
) -> dict[str, Any]:
    """Find word-boundary symbol references and separate likely definitions from call sites."""
    if not isinstance(symbol, str) or not symbol.strip():
        raise ToolError("symbol must be a non-empty string", "INVALID_SYMBOL")
    if "\x00" in symbol:
        raise ToolError("symbol contains a NUL byte", "INVALID_SYMBOL")
    clean_symbol = symbol.strip()
    if not _SYMBOL_RE.fullmatch(clean_symbol):
        raise ToolError("symbol must be an identifier", "INVALID_SYMBOL")
    if glob is not None and not isinstance(glob, str):
        raise ToolError("glob must be a string or None", "INVALID_ARGUMENT")
    try:
        cap = max(1, min(int(max_results), 500))
    except (TypeError, ValueError) as exc:
        raise ToolError("max_results must be an integer", "INVALID_ARGUMENT") from exc
    pattern = rf"\b{re.escape(clean_symbol)}\b"
    matches, truncated, engine = _search_workspace(
        pattern, glob, 0, cap, case_sensitive=True
    )
    def_re = re.compile(
        rf"^\s*(?:@\w+(?:\([^)]*\))?\s*)*"
        rf"(?:export\s+)?(?:default\s+)?(?:pub(?:\([^)]*\))?\s+)?"
        rf"(?:public\s+|private\s+|protected\s+|static\s+)?(?:async\s+)?"
        rf"(?:def|class|function|fn|struct|const|let|var|interface|trait|type|enum)\s+"
        rf"(?:[A-Za-z_][\w:<>]*\s+)?{re.escape(clean_symbol)}\b"
    )
    definitions: list[dict[str, Any]] = []
    references: list[dict[str, Any]] = []
    for match in matches:
        item = {
            "path": match["path"],
            "line": match["line"],
            "text": match["text"],
        }
        if def_re.match(match["text"]):
            definitions.append(item)
        else:
            references.append(item)
    data = {
        "symbol": clean_symbol,
        "glob": glob,
        "pattern": pattern,
        "engine": engine,
        "definitions": definitions,
        "references": references,
        "definition_count": len(definitions),
        "reference_count": len(references),
        "count": len(matches),
        "max_results": cap,
        "truncated": truncated,
    }
    return ok(data, truncated=truncated)


def _load_toml(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_bytes()
    except OSError:
        return {}
    if tomllib is not None:
        try:
            parsed = tomllib.loads(raw.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else {}
        except (ValueError, UnicodeDecodeError):
            return {}
    # Minimal fallback for Python 3.10: only top-level dependency arrays.
    text = raw.decode("utf-8", "replace")
    result: dict[str, Any] = {}
    match = re.search(r"(?ms)^dependencies\s*=\s*\[(.*?)\]", text)
    if match:
        result["dependencies"] = re.findall(r'["\']([^"\']+)["\']', match.group(1))
    scripts_match = re.search(r"(?ms)^\[project\.scripts\]\s*(.*?)(?=^\[|\Z)", text)
    if scripts_match:
        scripts: dict[str, str] = {}
        for entry in scripts_match.group(1).splitlines():
            key, sep, value = entry.partition("=")
            if sep and key.strip():
                scripts[key.strip().strip('"')] = value.strip().strip('"')
        result["scripts"] = scripts
    return result


def _dep_entry(
    ecosystem: str, manager: str, name: str, version: Any, source: str, *, dev: bool
) -> dict[str, Any]:
    return {
        "ecosystem": ecosystem,
        "manager": manager,
        "name": str(name),
        "version": str(version) if version is not None else "",
        "source": source,
        "dev": dev,
    }


@tool("read")
def dependency_map(path: str = ".") -> dict[str, Any]:
    """List declared Python, Node and Rust dependencies, dev-dependencies and scripts."""
    directory = resolve_workspace_path(path, must_exist=True)
    if not directory.is_dir():
        raise ToolError(f"not a directory: {relative_to_workspace(directory)}", "NOT_A_DIRECTORY")
    dependencies: list[dict[str, Any]] = []
    dev_dependencies: list[dict[str, Any]] = []
    scripts: list[dict[str, Any]] = []
    files: list[str] = []
    ecosystems = {"python": False, "node": False, "rust": False}

    pyproject = directory / "pyproject.toml"
    if pyproject.is_file():
        ecosystems["python"] = True
        files.append("pyproject.toml")
        parsed = _load_toml(pyproject)
        project = parsed.get("project") if isinstance(parsed.get("project"), dict) else {}
        for spec in project.get("dependencies") or []:
            name = re.split(r"[<>=!~;\[ ]", str(spec).strip(), maxsplit=1)[0]
            if not name:
                continue
            dependencies.append(
                _dep_entry("python", "pyproject", name, str(spec).strip(), "pyproject.toml", dev=False)
            )
        optional = project.get("optional-dependencies")
        if isinstance(optional, dict):
            for group, specs in optional.items():
                for spec in specs or []:
                    name = re.split(r"[<>=!~;\[ ]", str(spec).strip(), maxsplit=1)[0]
                    if not name:
                        continue
                    dev_dependencies.append(
                        _dep_entry(
                            "python",
                            "pyproject",
                            name,
                            str(spec).strip(),
                            f"pyproject.toml:optional-dependencies.{group}",
                            dev=True,
                        )
                    )
        project_scripts = project.get("scripts")
        if isinstance(project_scripts, dict):
            for name, command in project_scripts.items():
                scripts.append(
                    {"source": "pyproject.toml", "name": str(name), "command": str(command)}
                )
        poetry = parsed.get("tool", {}).get("poetry", {}) if isinstance(parsed.get("tool"), dict) else {}
        if isinstance(poetry, dict):
            for name, version in (poetry.get("dependencies") or {}).items():
                if str(name).lower() == "python":
                    continue
                dependencies.append(
                    _dep_entry("python", "poetry", name, version, "pyproject.toml", dev=False)
                )
            groups = poetry.get("group")
            if isinstance(groups, dict):
                for group, group_data in groups.items():
                    if not isinstance(group_data, dict):
                        continue
                    for name, version in (group_data.get("dependencies") or {}).items():
                        dev_dependencies.append(
                            _dep_entry(
                                "python",
                                "poetry",
                                name,
                                version,
                                f"pyproject.toml:group.{group}",
                                dev=True,
                            )
                        )
            poetry_scripts = poetry.get("scripts")
            if isinstance(poetry_scripts, dict):
                for name, command in poetry_scripts.items():
                    scripts.append(
                        {"source": "pyproject.toml", "name": str(name), "command": str(command)}
                    )

    for req_file in sorted(directory.glob("requirements*.txt")):
        if not req_file.is_file():
            continue
        ecosystems["python"] = True
        rel_req = req_file.relative_to(directory).as_posix()
        files.append(rel_req)
        is_dev = any(token in req_file.name.lower() for token in ("dev", "test", "lint"))
        try:
            req_lines = req_file.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            req_lines = []
        for raw_line in req_lines:
            line = raw_line.split("#", 1)[0].strip()
            if not line or line.startswith("-"):
                continue
            name = re.split(r"[<>=!~;\[ ]", line, maxsplit=1)[0]
            if not name:
                continue
            entry = _dep_entry("python", "pip", name, line, rel_req, dev=is_dev)
            (dev_dependencies if is_dev else dependencies).append(entry)

    package_json = directory / "package.json"
    if package_json.is_file():
        ecosystems["node"] = True
        files.append("package.json")
        try:
            payload = json.loads(package_json.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            payload = {}
        if isinstance(payload, dict):
            for name, version in (payload.get("dependencies") or {}).items():
                dependencies.append(
                    _dep_entry("node", "npm", name, version, "package.json", dev=False)
                )
            for name, version in (payload.get("devDependencies") or {}).items():
                dev_dependencies.append(
                    _dep_entry("node", "npm", name, version, "package.json", dev=True)
                )
            for name, command in (payload.get("scripts") or {}).items():
                scripts.append(
                    {"source": "package.json", "name": str(name), "command": str(command)}
                )

    cargo_toml = directory / "Cargo.toml"
    if cargo_toml.is_file():
        ecosystems["rust"] = True
        files.append("Cargo.toml")
        parsed = _load_toml(cargo_toml)
        for table, is_dev in (
            ("dependencies", False),
            ("dev-dependencies", True),
            ("build-dependencies", True),
        ):
            section = parsed.get(table)
            if not isinstance(section, dict):
                continue
            for name, spec in section.items():
                version = spec.get("version", spec) if isinstance(spec, dict) else spec
                entry = _dep_entry("rust", "cargo", name, version, "Cargo.toml", dev=is_dev)
                (dev_dependencies if is_dev else dependencies).append(entry)
        for target, target_data in (parsed.get("target") or {}).items():
            if not isinstance(target_data, dict):
                continue
            for name, spec in (target_data.get("dependencies") or {}).items():
                version = spec.get("version", spec) if isinstance(spec, dict) else spec
                dependencies.append(
                    _dep_entry(
                        "rust", "cargo", name, version, f"Cargo.toml:target.{target}", dev=False
                    )
                )

    return ok(
        {
            "path": relative_to_workspace(directory),
            "ecosystems": ecosystems,
            "files": files,
            "dependencies": dependencies,
            "dev_dependencies": dev_dependencies,
            "scripts": scripts,
            "counts": {
                "dependencies": len(dependencies),
                "dev_dependencies": len(dev_dependencies),
                "scripts": len(scripts),
            },
        }
    )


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


__all__ = [
    "ast_outline",
    "dependency_map",
    "find_files",
    "find_symbol_references",
    "patch_file",
    "ripgrep_search",
]
