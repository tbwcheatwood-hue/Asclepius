"""Persistent SQLite code graph: symbols, calls, imports and impact analysis."""

from __future__ import annotations

import ast
import hashlib
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

from ._common import (
    ToolError,
    current_policy,
    ok,
    relative_to_workspace,
    resolve_workspace_path,
    tool,
)

_STATE_DIR = ".mcp_state"
_DB_NAME = "codegraph.db"
_SKIP_DIRS = frozenset(
    {
        ".git",
        ".secrets",
        ".venv",
        "venv",
        "node_modules",
        "target",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".mcp_state",
        ".mcp_artifacts",
        "dist",
        "build",
        ".next",
        ".cache",
    }
)
_EXT_LANGUAGE = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".rs": "rust",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
}
_MAX_FILE_BYTES = 1_000_000
_MAX_FILES = 10_000
_KEYWORDS = frozenset(
    {
        "if",
        "else",
        "elif",
        "for",
        "while",
        "switch",
        "case",
        "return",
        "function",
        "def",
        "class",
        "struct",
        "enum",
        "fn",
        "let",
        "const",
        "var",
        "new",
        "sizeof",
        "typeof",
        "catch",
        "try",
        "do",
        "match",
        "loop",
        "import",
        "from",
        "include",
        "using",
        "namespace",
        "public",
        "private",
        "protected",
        "static",
        "void",
        "int",
        "char",
        "float",
        "double",
        "bool",
        "auto",
        "super",
        "this",
        "self",
        "Some",
        "None",
        "True",
        "False",
        "print",
        "len",
        "range",
    }
)
_CALL_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(")


def _db_path(root: Path, *, create: bool = False) -> Path:
    state = root / _STATE_DIR
    if create:
        state.mkdir(parents=True, exist_ok=True)
        resolved = state.resolve()
        if not resolved.is_relative_to(root.resolve()):
            raise ToolError("state directory escapes workspace root", "PATH_DENIED")
        return resolved / _DB_NAME
    candidate = (state / _DB_NAME).resolve()
    if not candidate.is_relative_to(root.resolve()):
        raise ToolError("state database escapes workspace root", "PATH_DENIED")
    return candidate


def _connect(db: Path, *, create: bool = False) -> sqlite3.Connection:
    if not create and not db.exists():
        raise ToolError("code graph has not been built; run codegraph_build first", "NOT_FOUND")
    conn = sqlite3.connect(str(db), timeout=10.0)
    conn.row_factory = sqlite3.Row
    if create:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS files (
                path TEXT PRIMARY KEY,
                mtime REAL NOT NULL,
                size INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                language TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS nodes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                key TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                qualified_name TEXT NOT NULL,
                kind TEXT NOT NULL,
                path TEXT NOT NULL,
                start_line INTEGER NOT NULL,
                end_line INTEGER NOT NULL,
                signature TEXT
            );
            CREATE TABLE IF NOT EXISTS edges (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_key TEXT NOT NULL,
                source_name TEXT NOT NULL,
                target_name TEXT NOT NULL,
                target_key TEXT,
                kind TEXT NOT NULL,
                path TEXT NOT NULL,
                line INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS imports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_path TEXT NOT NULL,
                target_module TEXT NOT NULL,
                resolved_path TEXT,
                line INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_nodes_name ON nodes(name);
            CREATE INDEX IF NOT EXISTS idx_nodes_path ON nodes(path);
            CREATE INDEX IF NOT EXISTS idx_edges_source ON edges(source_key);
            CREATE INDEX IF NOT EXISTS idx_edges_target ON edges(target_key);
            CREATE INDEX IF NOT EXISTS idx_edges_target_name ON edges(target_name);
            CREATE INDEX IF NOT EXISTS idx_imports_source ON imports(source_path);
            """
        )
    return conn


def _clear_file(conn: sqlite3.Connection, rel: str) -> None:
    keys = [row["key"] for row in conn.execute("SELECT key FROM nodes WHERE path = ?", (rel,))]
    conn.execute("DELETE FROM nodes WHERE path = ?", (rel,))
    conn.execute("DELETE FROM edges WHERE path = ?", (rel,))
    for key in keys:
        conn.execute("DELETE FROM edges WHERE source_key = ?", (key,))
    conn.execute("DELETE FROM imports WHERE source_path = ?", (rel,))


def _insert_node(
    nodes: list[dict[str, Any]],
    *,
    rel: str,
    name: str,
    qualified: str,
    kind: str,
    start_line: int,
    end_line: int,
    signature: str | None = None,
) -> None:
    key = f"{rel}:{qualified}"
    nodes.append(
        {
            "key": key,
            "name": name,
            "qualified_name": qualified,
            "kind": kind,
            "path": rel,
            "start_line": max(1, int(start_line)),
            "end_line": max(int(start_line), int(end_line)),
            "signature": signature,
        }
    )


def _source_lines(text: str) -> list[str]:
    return text.splitlines()


def _parse_python(text: str, rel: str) -> tuple[list[dict[str, Any]], list[tuple[str, str, int]]]:
    nodes: list[dict[str, Any]] = []
    imports: list[tuple[str, str, int]] = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return nodes, imports
    lines = _source_lines(text)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append((alias.name, alias.name, getattr(node, "lineno", 1)))
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            level = int(getattr(node, "level", 0) or 0)
            line_no = getattr(node, "lineno", 1)
            if level:
                prefix = "." * level
                if module:
                    module_name = prefix + module
                    imports.append((module_name, module_name, line_no))
                    for alias in node.names:
                        if alias.name != "*":
                            submodule = f"{module_name}.{alias.name}"
                            imports.append((submodule, submodule, line_no))
                else:
                    for alias in node.names:
                        target = prefix + alias.name
                        imports.append((target, target, line_no))
            elif module:
                imports.append((module, module, line_no))
                # ``from pkg import b`` may import the submodule ``pkg.b``.
                for alias in node.names:
                    if alias.name != "*":
                        submodule = f"{module}.{alias.name}"
                        imports.append((submodule, submodule, line_no))
            else:
                for alias in node.names:
                    imports.append((alias.name, alias.name, line_no))

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.stack: list[str] = []

        def _add(self, node: Any, kind: str) -> None:
            qualified = ".".join([*self.stack, node.name])
            start = int(getattr(node, "lineno", 1))
            end = int(getattr(node, "end_lineno", start) or start)
            signature = lines[start - 1].strip()[:240] if start - 1 < len(lines) else node.name
            _insert_node(
                nodes,
                rel=rel,
                name=node.name,
                qualified=qualified,
                kind=kind,
                start_line=start,
                end_line=end,
                signature=signature,
            )

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            self._add(node, "class")
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self._add(node, "method" if self.stack else "function")
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self._add(node, "method" if self.stack else "function")
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

    Visitor().visit(tree)
    return nodes, imports


def _structural_symbols(
    text: str,
    rel: str,
    language: str,
) -> tuple[list[dict[str, Any]], list[tuple[str, str, int]]]:
    """Lightweight parser for JS/TS, Rust and C/C++ when tree-sitter is absent."""
    nodes: list[dict[str, Any]] = []
    imports: list[tuple[str, str, int]] = []
    lines = _source_lines(text)
    brace_depth = 0
    class_stack: list[tuple[str, int]] = []

    patterns: list[tuple[re.Pattern[str], str]] = []
    if language in {"javascript", "typescript"}:
        patterns = [
            (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?class\s+([A-Za-z_]\w*)"), "class"),
            (re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_]\w*)\s*\("), "function"),
            (
                re.compile(
                    r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_]\w*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_]\w*)\s*=>"
                ),
                "function",
            ),
            (
                re.compile(
                    r"^\s*(?:public\s+|private\s+|protected\s+|static\s+|async\s+|get\s+|set\s+)*([A-Za-z_]\w*)\s*\([^;]*\)\s*(?::\s*[^={]+)?\{"
                ),
                "method",
            ),
        ]
        import_res = [
            re.compile(r"""^\s*import\s+.*?\s+from\s+['"]([^'"]+)['"]"""),
            re.compile(r"""^\s*import\s+['"]([^'"]+)['"]"""),
            re.compile(r"""require\(\s*['"]([^'"]+)['"]\s*\)"""),
        ]
    elif language == "rust":
        patterns = [
            (re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+([A-Za-z_]\w*)"), "function"),
            (re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?struct\s+([A-Za-z_]\w*)"), "struct"),
            (re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?enum\s+([A-Za-z_]\w*)"), "enum"),
            (re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?trait\s+([A-Za-z_]\w*)"), "trait"),
            (re.compile(r"^\s*impl(?:<[^>]*>)?\s+([A-Za-z_]\w*)"), "impl"),
        ]
        import_res = [re.compile(r"^\s*(?:pub\s+)?use\s+([A-Za-z_][\w:]*)")]
    else:
        patterns = [
            (re.compile(r"^\s*(?:template\s*<[^>]*>\s*)?(?:class|struct|enum)\s+([A-Za-z_]\w*)"), "class"),
            (
                re.compile(
                    r"^\s*(?:[\w:<>,*&~]+\s+)+([A-Za-z_]\w*(?:::[A-Za-z_]\w*)?)\s*\([^;{}]*\)\s*(?:const\s*)?(?:noexcept\s*)?\{"
                ),
                "function",
            ),
        ]
        import_res = [
            re.compile(r"""^\s*#\s*include\s*[<"]([^>"]+)[>"]"""),
            re.compile(r"""^\s*(?:import|from)\s+['"]([^'"]+)['"]"""),
        ]

    for line_no, line in enumerate(lines, start=1):
        for pattern in import_res:
            match = pattern.search(line)
            if match:
                imports.append((match.group(1), match.group(1), line_no))
                break
        if language in {"javascript", "typescript"} and class_stack:
            stripped = line.strip()
            if stripped.startswith("}") and brace_depth <= class_stack[-1][1]:
                class_stack.pop()
        symbol: tuple[str, str, str] | None = None
        for pattern, kind in patterns:
            match = pattern.match(line)
            if not match:
                continue
            name = match.group(1)
            if name in _KEYWORDS or name in {"constructor"}:
                continue
            if kind == "method" and not class_stack:
                continue
            if language == "rust" and "::" in name:
                name = name.split("::")[-1]
            container = ".".join(item[0] for item in class_stack)
            qualified = f"{container}.{name}" if container else name
            if kind == "class":
                class_stack.append((name, brace_depth + 1))
                qualified = name
            symbol = (name, qualified, kind)
            break
        if symbol is not None:
            name, qualified, kind = symbol
            end_line = line_no
            if "{" in line:
                depth = brace_depth + line.count("{") - line.count("}")
                scan = line_no
                while depth > 0 and scan < len(lines):
                    depth += lines[scan].count("{") - lines[scan].count("}")
                    scan += 1
                end_line = scan
            _insert_node(
                nodes,
                rel=rel,
                name=name,
                qualified=qualified,
                kind=kind,
                start_line=line_no,
                end_line=end_line,
                signature=line.strip()[:240],
            )
        brace_depth += line.count("{") - line.count("}")
        if class_stack and brace_depth < class_stack[-1][1]:
            class_stack.pop()
    return nodes, imports


def _try_tree_sitter(text: str, rel: str, language: str) -> tuple[list[dict[str, Any]], list[tuple[str, str, int]]] | None:
    """Use tree-sitter when the optional package is installed; else return None."""
    try:
        import tree_sitter  # type: ignore[import-not-found]  # noqa: F401
        from tree_sitter_languages import get_language, get_parser  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001 - optional dependency
        return None
    lang_map = {
        "python": "python",
        "javascript": "javascript",
        "typescript": "typescript",
        "rust": "rust",
        "c": "c",
        "cpp": "cpp",
    }
    grammar = lang_map.get(language)
    if not grammar:
        return None
    try:
        parser = get_parser(grammar)
        tree = parser.parse(text.encode("utf-8"))
    except Exception:  # noqa: BLE001 - fallback parser handles it
        return None
    if tree is None or tree.root_node is None:
        return None
    nodes: list[dict[str, Any]] = []
    imports: list[tuple[str, str, int]] = []

    def walk(node: Any, stack: list[str]) -> None:
        kind = getattr(node, "type", "")
        if kind in {"function_definition", "method_definition", "class_definition", "function_item", "struct_item", "enum_item", "class_specifier", "struct_specifier"}:
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                name = text.encode("utf-8")[name_node.start_byte : name_node.end_byte].decode("utf-8", "replace")
                mapped = "class" if "class" in kind or "struct" in kind else ("method" if stack else "function")
                qualified = ".".join([*stack, name])
                _insert_node(
                    nodes,
                    rel=rel,
                    name=name,
                    qualified=qualified,
                    kind=mapped,
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    signature=text.splitlines()[node.start_point[0]].strip()[:240]
                    if node.start_point[0] < len(text.splitlines())
                    else name,
                )
        if kind in {"import_statement", "import_from_statement", "use_declaration", "preproc_include"}:
            snippet = text.encode("utf-8")[node.start_byte : node.end_byte].decode("utf-8", "replace")
            match = re.search(r"""['"<]([^'">]+)['">]""", snippet)
            if match:
                imports.append((match.group(1), match.group(1), node.start_point[0] + 1))
        next_stack = list(stack)
        if kind in {"class_definition", "class_specifier", "struct_specifier"}:
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                next_stack.append(
                    text.encode("utf-8")[name_node.start_byte : name_node.end_byte].decode("utf-8", "replace")
                )
        for child in getattr(node, "children", []):
            walk(child, next_stack)

    try:
        walk(tree.root_node, [])
    except Exception:  # noqa: BLE001
        return None
    if not nodes and not imports:
        return None
    return nodes, imports


def _parse_file(text: str, rel: str, language: str) -> tuple[list[dict[str, Any]], list[tuple[str, str, int]]]:
    if language == "python":
        return _parse_python(text, rel)
    parsed = _try_tree_sitter(text, rel, language)
    if parsed is not None:
        return parsed
    return _structural_symbols(text, rel, language)


def _extract_calls(
    text: str,
    nodes: list[dict[str, Any]],
) -> list[tuple[str, str, str, int]]:
    """Return (source_key, source_name, target_name, line) call edges."""
    lines = _source_lines(text)
    edges: list[tuple[str, str, str, int]] = []
    seen: set[tuple[str, str, int]] = set()
    for node in nodes:
        start = max(1, int(node["start_line"]))
        end = min(len(lines), int(node["end_line"]))
        for line_no in range(start, end + 1):
            line = lines[line_no - 1]
            if line.lstrip().startswith(("#", "//", "/*", "*")):
                continue
            for match in _CALL_RE.finditer(line):
                target = match.group(1)
                if target in _KEYWORDS or len(target) > 120:
                    continue
                if target == node["name"] and line_no == start:
                    continue
                signature = node.get("signature") or ""
                if target in signature and f"{target}(" in signature and line_no == start:
                    continue
                key = (node["key"], target, line_no)
                if key in seen:
                    continue
                seen.add(key)
                edges.append((node["key"], node["name"], target, line_no))
    return edges


def _resolve_import_path(source_rel: str, module: str, existing: set[str]) -> str | None:
    if not module:
        return None
    if module.startswith("."):
        dots = len(module) - len(module.lstrip("."))
        rest = module.lstrip(".").replace(".", "/")
        base = Path(source_rel).parent
        for _ in range(max(0, dots - 1)):
            base = base.parent
        candidates: list[str] = []
        if rest:
            candidates.extend([f"{base.as_posix()}/{rest}.py", f"{base.as_posix()}/{rest}/__init__.py"])
            candidates.extend([f"{base.as_posix()}/{rest}.ts", f"{base.as_posix()}/{rest}.tsx", f"{base.as_posix()}/{rest}.js", f"{base.as_posix()}/{rest}.jsx"])
        else:
            candidates.extend([f"{base.as_posix()}/__init__.py", f"{base.as_posix()}/index.ts", f"{base.as_posix()}/index.js"])
        for candidate in candidates:
            normalized = candidate.lstrip("./")
            if normalized in existing:
                return normalized
        return None
    cleaned = module.replace("::", ".").replace(".", "/").replace("\\", "/").lstrip("/")
    if not cleaned:
        return None
    cleaned = re.sub(r"^\.?/+", "", cleaned)
    base_val = Path(source_rel).parent.as_posix()
    variants: set[str] = {
        f"{cleaned}.py",
        f"{cleaned}/__init__.py",
        f"{cleaned}.ts",
        f"{cleaned}.tsx",
        f"{cleaned}.js",
        f"{cleaned}.jsx",
        f"{cleaned}.rs",
        f"{cleaned}.c",
        f"{cleaned}.h",
        f"{cleaned}.cpp",
        f"{cleaned}.hpp",
        f"src/{cleaned}.rs",
        f"src/{cleaned}.py",
    }
    if base_val and base_val != ".":
        variants.add(f"{base_val}/{cleaned}.py")
        variants.add(f"{base_val}/{cleaned}.ts")
        variants.add(f"{base_val}/{cleaned}.js")
    for candidate in sorted(variants):
        normalized = candidate.lstrip("./")
        if normalized in existing:
            return normalized
    # Suffix match for package-style imports.
    suffix = f"/{cleaned}"
    for rel in sorted(existing):
        stem = rel.rsplit(".", 1)[0]
        if stem == cleaned or stem.endswith("/" + cleaned):
            return rel
        if stem.endswith(suffix):
            return rel
        if base_val and base_val != ".":
            local = f"{base_val}/{cleaned}".lstrip("./")
            if stem == local:
                return rel
    return None


def _workspace_source_files(root: Path) -> list[tuple[Path, str, str]]:
    found: list[tuple[Path, str, str]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d.lower() not in _SKIP_DIRS)
        for filename in sorted(filenames):
            path = Path(dirpath) / filename
            if path.is_symlink() or path.suffix.lower() not in _EXT_LANGUAGE:
                continue
            try:
                resolved = path.resolve()
                resolved.relative_to(root.resolve())
                if resolved.stat().st_size > _MAX_FILE_BYTES:
                    continue
                rel = resolved.relative_to(root.resolve()).as_posix()
            except (OSError, ValueError):
                continue
            found.append((resolved, rel, _EXT_LANGUAGE[path.suffix.lower()]))
            if len(found) >= _MAX_FILES:
                return found
    return found


@tool("write", tags=["codegraph", "symbols", "index"])
def codegraph_build(
    root_path: str = ".",
    incremental: bool = True,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Build or incrementally refresh the persistent SQLite code graph."""
    root = resolve_workspace_path(root_path, must_exist=True)
    if not root.is_dir():
        raise ToolError("root_path must be a directory", "INVALID_PATH")
    root = root.resolve()
    db = _db_path(root, create=True)
    conn = _connect(db, create=True)
    files_scanned = 0
    files_indexed = 0
    files_skipped = 0
    files_removed = 0
    total_nodes = 0
    total_edges = 0
    total_imports = 0
    try:
        existing_rows = {
            row["path"]: row
            for row in conn.execute("SELECT path, mtime, size, sha256, language FROM files")
        }
        scanned = _workspace_source_files(root)
        seen_paths: set[str] = set()
        all_nodes: list[dict[str, Any]] = []
        pending_imports: list[tuple[str, str, str, int]] = []
        # First pass: parse changed files and collect everything so imports resolve.
        changed_parsed: dict[str, tuple[list[dict[str, Any]], list[tuple[str, str, int]], str, float, int, str]] = {}
        for path, rel, language in scanned:
            files_scanned += 1
            seen_paths.add(rel)
            try:
                stat = path.stat()
                data = path.read_bytes()
            except OSError:
                files_skipped += 1
                continue
            digest = hashlib.sha256(data).hexdigest()
            previous = existing_rows.get(rel)
            if (
                incremental
                and previous is not None
                and previous["sha256"] == digest
                and previous["language"] == language
            ):
                files_skipped += 1
                continue
            text = data.decode("utf-8", errors="replace")
            try:
                nodes, imports = _parse_file(text, rel, language)
            except Exception:  # noqa: BLE001 - a bad file must not fail the build
                files_skipped += 1
                continue
            changed_parsed[rel] = (nodes, imports, text, float(stat.st_mtime), int(stat.st_size), language)
        existing_paths = set(existing_rows)
        for rel in existing_paths - seen_paths:
            _clear_file(conn, rel)
            conn.execute("DELETE FROM files WHERE path = ?", (rel,))
            files_removed += 1
        # Collect all paths for cross-file import resolution.
        all_paths = seen_paths | existing_paths
        for rel, (nodes, imports, text, mtime, size, language) in changed_parsed.items():
            _clear_file(conn, rel)
            files_indexed += 1
            conn.execute(
                "INSERT OR REPLACE INTO files(path, mtime, size, sha256, language) VALUES (?, ?, ?, ?, ?)",
                (rel, mtime, size, hashlib.sha256(text.encode("utf-8")).hexdigest(), language),
            )
            for node in nodes:
                conn.execute(
                    "INSERT OR REPLACE INTO nodes(key, name, qualified_name, kind, path, start_line, end_line, signature)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        node["key"],
                        node["name"],
                        node["qualified_name"],
                        node["kind"],
                        node["path"],
                        node["start_line"],
                        node["end_line"],
                        node["signature"],
                    ),
                )
                all_nodes.append(node)
            call_edges = _extract_calls(text, nodes)
            for source_key, source_name, target_name, line_no in call_edges:
                conn.execute(
                    "INSERT INTO edges(source_key, source_name, target_name, target_key, kind, path, line)"
                    " VALUES (?, ?, ?, NULL, 'calls', ?, ?)",
                    (source_key, source_name, target_name, rel, line_no),
                )
            for module, raw_module, line_no in imports:
                pending_imports.append((rel, raw_module or module, module, line_no))
        # Resolve call targets in Python for reliable cross-file matching.
        node_rows = conn.execute(
            "SELECT key, name, qualified_name, path FROM nodes ORDER BY start_line"
        ).fetchall()
        by_name_path: dict[tuple[str, str], str] = {}
        by_name: dict[str, list[tuple[str, str]]] = {}
        for row in node_rows:
            for candidate_name in {row["name"], row["qualified_name"]}:
                by_name_path[(row["path"], candidate_name)] = row["key"]
                by_name.setdefault(candidate_name, []).append((row["path"], row["key"]))
        for edge in conn.execute(
            "SELECT id, path, target_name FROM edges WHERE kind = 'calls' AND target_key IS NULL"
        ).fetchall():
            target_name = edge["target_name"]
            target_key = by_name_path.get((edge["path"], target_name))
            if target_key is None:
                candidates = by_name.get(target_name) or []
                if candidates:
                    target_key = sorted(candidates)[0][1]
            if target_key is not None:
                conn.execute("UPDATE edges SET target_key = ? WHERE id = ?", (target_key, edge["id"]))
        for source_rel, raw_module, module, line_no in pending_imports:
            if raw_module.startswith(".") and module != raw_module:
                target = _resolve_import_path(source_rel, module, all_paths)
            else:
                target = _resolve_import_path(source_rel, module, all_paths)
            conn.execute(
                "INSERT INTO imports(source_path, target_module, resolved_path, line) VALUES (?, ?, ?, ?)",
                (source_rel, raw_module, target, line_no),
            )
        conn.commit()
        total_nodes = int(conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0])
        total_edges = int(conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0])
        total_imports = int(conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0])
    finally:
        conn.close()
    return ok(
        {
            "built": True,
            "root": relative_to_workspace(root),
            "db_path": relative_to_workspace(db),
            "incremental": bool(incremental),
            "files_scanned": files_scanned,
            "files_indexed": files_indexed,
            "files_skipped": files_skipped,
            "files_removed": files_removed,
            "symbols": total_nodes,
            "edges": total_edges,
            "imports": total_imports,
        }
    )


def _open_graph(root: Path) -> tuple[sqlite3.Connection, Path]:
    db = _db_path(root)
    return _connect(db), db


def _clamp(value: Any, default: int, minimum: int, maximum: int, label: str) -> int:
    if isinstance(value, bool):
        raise ToolError(f"{label} must be an integer", "INVALID_ARGUMENT")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ToolError(f"{label} must be an integer", "INVALID_ARGUMENT") from exc
    return max(minimum, min(parsed, maximum))


def _node_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "key": row["key"],
        "name": row["name"],
        "qualified_name": row["qualified_name"],
        "kind": row["kind"],
        "path": row["path"],
        "start_line": row["start_line"],
        "end_line": row["end_line"],
        "signature": row["signature"],
    }


def _edge_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "source_key": row["source_key"],
        "source_name": row["source_name"],
        "target_name": row["target_name"],
        "target_key": row["target_key"],
        "kind": row["kind"],
        "path": row["path"],
        "line": row["line"],
    }


def _match_nodes(conn: sqlite3.Connection, query: str, limit: int) -> list[sqlite3.Row]:
    rows = conn.execute(
        "SELECT * FROM nodes WHERE name = ? OR qualified_name = ? OR key = ?"
        " ORDER BY CASE WHEN name = ? THEN 0 ELSE 1 END, path, start_line LIMIT ?",
        (query, query, query, query, limit),
    ).fetchall()
    if len(rows) < limit:
        like = f"%{query}%"
        extra = conn.execute(
            "SELECT * FROM nodes WHERE name LIKE ? OR qualified_name LIKE ? OR path LIKE ?"
            " ORDER BY path, start_line LIMIT ?",
            (like, like, like, limit),
        ).fetchall()
        seen = {row["key"] for row in rows}
        for row in extra:
            if row["key"] not in seen:
                rows.append(row)
                seen.add(row["key"])
            if len(rows) >= limit:
                break
    return rows[:limit]


@tool("read", tags=["codegraph", "neighborhood", "explore"])
def codegraph_explore(
    symbol_or_file: str,
    depth: int = 2,
    max_nodes: int = 80,
) -> dict[str, Any]:
    """Return a bounded local neighborhood subgraph for a symbol or file."""
    if not isinstance(symbol_or_file, str) or not symbol_or_file.strip():
        raise ToolError("symbol_or_file must be a non-empty string", "INVALID_ARGUMENT")
    query = symbol_or_file.strip()
    max_depth = _clamp(depth, 2, 0, 6, "depth")
    limit = _clamp(max_nodes, 80, 1, 300, "max_nodes")
    root = current_policy().root.resolve()
    conn, _ = _open_graph(root)
    try:
        rows = _match_nodes(conn, query, limit)
        if not rows:
            path_query = query.replace("\\", "/").lstrip("./")
            rows = conn.execute(
                "SELECT * FROM nodes WHERE path = ? OR path LIKE ? ORDER BY path, start_line LIMIT ?",
                (path_query, f"%{path_query}%", limit),
            ).fetchall()
        centers = [_node_dict(row) for row in rows[:limit]]
        keys = {item["key"] for item in centers}
        all_nodes = {item["key"]: item for item in centers}
        all_edges: dict[int, dict[str, Any]] = {}
        frontier = list(keys)
        visited = set(keys)
        truncated = len(rows) >= limit
        for _ in range(max_depth):
            if not frontier or len(all_nodes) >= limit:
                break
            next_frontier: list[str] = []
            placeholders = ",".join("?" for _ in frontier)
            edge_rows = conn.execute(
                f"SELECT * FROM edges WHERE source_key IN ({placeholders}) OR target_key IN ({placeholders})",
                (*frontier, *frontier),
            ).fetchall()
            for edge in edge_rows:
                all_edges[int(edge["id"])] = _edge_dict(edge)
                neighbor_keys = [edge["source_key"]]
                if edge["target_key"]:
                    neighbor_keys.append(edge["target_key"])
                for key in neighbor_keys:
                    if key in visited:
                        continue
                    if len(all_nodes) >= limit:
                        truncated = True
                        break
                    row = conn.execute("SELECT * FROM nodes WHERE key = ?", (key,)).fetchone()
                    if row is not None:
                        visited.add(key)
                        all_nodes[key] = _node_dict(row)
                        next_frontier.append(key)
            frontier = next_frontier
        # Include imports touching any involved file.
        paths = sorted({item["path"] for item in all_nodes.values()})
        import_edges: list[dict[str, Any]] = []
        if paths:
            placeholders = ",".join("?" for _ in paths)
            for row in conn.execute(
                f"SELECT * FROM imports WHERE source_path IN ({placeholders}) OR resolved_path IN ({placeholders}) LIMIT ?",
                (*paths, *paths, max(1, limit)),
            ):
                import_edges.append(
                    {
                        "source_path": row["source_path"],
                        "target_module": row["target_module"],
                        "resolved_path": row["resolved_path"],
                        "line": row["line"],
                    }
                )
        return ok(
            {
                "query": query,
                "depth": max_depth,
                "nodes": list(all_nodes.values()),
                "edges": list(all_edges.values()),
                "imports": import_edges,
                "node_count": len(all_nodes),
                "edge_count": len(all_edges),
                "truncated": truncated,
            },
            truncated=truncated,
        )
    finally:
        conn.close()


@tool("read", tags=["codegraph", "callers", "references"])
def codegraph_callers(
    symbol: str,
    max_depth: int = 3,
    max_results: int = 100,
) -> dict[str, Any]:
    """Return reverse call-chain callers for a symbol."""
    if not isinstance(symbol, str) or not symbol.strip():
        raise ToolError("symbol must be a non-empty string", "INVALID_ARGUMENT")
    query = symbol.strip()
    depth_limit = _clamp(max_depth, 3, 1, 6, "max_depth")
    limit = _clamp(max_results, 100, 1, 500, "max_results")
    root = current_policy().root.resolve()
    conn, _ = _open_graph(root)
    try:
        matches = conn.execute(
            "SELECT * FROM nodes WHERE name = ? OR qualified_name = ? ORDER BY path, start_line LIMIT ?",
            (query, query, limit),
        ).fetchall()
        if not matches:
            matches = conn.execute(
                "SELECT * FROM nodes WHERE name LIKE ? ORDER BY path, start_line LIMIT ?",
                (f"%{query}%", limit),
            ).fetchall()
        seed_keys = {row["key"] for row in matches}
        seed_names = {row["name"] for row in matches} | {query}
        if not seed_keys:
            return ok(
                {
                    "symbol": query,
                    "callers": [],
                    "chains": [],
                    "count": 0,
                    "truncated": False,
                }
            )
        callers: list[dict[str, Any]] = []
        chains: list[list[dict[str, Any]]] = []
        seen_keys: set[str] = set()
        truncated = False
        queue: list[tuple[str, int, list[str]]] = [
            (key, 0, [key]) for key in sorted(seed_keys)
        ]
        expanded: set[str] = set()
        while queue:
            current_key, current_depth, chain = queue.pop(0)
            if current_key in expanded:
                continue
            expanded.add(current_key)
            if current_depth >= depth_limit:
                continue
            names = seed_names if current_depth == 0 else {current_key.rsplit(":", 1)[-1].split(".")[-1]}
            edge_rows: list[sqlite3.Row] = []
            for name in names:
                edge_rows.extend(
                    conn.execute(
                        "SELECT * FROM edges WHERE kind = 'calls' AND (target_key = ? OR (target_key IS NULL AND target_name = ?))",
                        (current_key, name),
                    ).fetchall()
                )
            for edge in edge_rows:
                source_key = edge["source_key"]
                if source_key in seen_keys or source_key in seed_keys:
                    continue
                if len(callers) >= limit:
                    truncated = True
                    break
                node_row = conn.execute("SELECT * FROM nodes WHERE key = ?", (source_key,)).fetchone()
                if node_row is None:
                    continue
                seen_keys.add(source_key)
                item = _node_dict(node_row)
                item["depth"] = current_depth + 1
                item["via"] = edge["target_name"]
                item["line"] = edge["line"]
                callers.append(item)
                new_chain = [*chain, source_key]
                chains.append([{"key": key} for key in new_chain])
                queue.append((source_key, current_depth + 1, new_chain))
            if truncated:
                break
        return ok(
            {
                "symbol": query,
                "depth": depth_limit,
                "callers": callers,
                "chains": chains,
                "count": len(callers),
                "truncated": truncated,
            },
            truncated=truncated,
        )
    finally:
        conn.close()


@tool("read", tags=["codegraph", "impact", "dependencies"])
def codegraph_impact(
    file_or_symbol: str,
    max_depth: int = 3,
) -> dict[str, Any]:
    """Compute the transitive blast radius: dependent files, tests and symbols."""
    if not isinstance(file_or_symbol, str) or not file_or_symbol.strip():
        raise ToolError("file_or_symbol must be a non-empty string", "INVALID_ARGUMENT")
    query = file_or_symbol.strip().replace("\\", "/")
    depth_limit = _clamp(max_depth, 3, 1, 8, "max_depth")
    root = current_policy().root.resolve()
    conn, _ = _open_graph(root)
    try:
        nodes = _match_nodes(conn, query, 200)
        seed_paths: set[str] = set()
        path_candidate = query.lstrip("./")
        if conn.execute("SELECT 1 FROM files WHERE path = ?", (path_candidate,)).fetchone():
            seed_paths.add(path_candidate)
        seed_paths.update(row["path"] for row in nodes)
        for row in conn.execute(
            "SELECT path FROM nodes WHERE path LIKE ?", (f"%{path_candidate}%",)
        ):
            seed_paths.add(row["path"])
        seed_paths.update(row["path"] for row in nodes)
        if not seed_paths:
            return ok(
                {
                    "target": query,
                    "seed_files": [],
                    "impacted_files": [],
                    "tests": [],
                    "impacted_symbols": [],
                    "truncated": False,
                }
            )
        impacted_files: set[str] = set(seed_paths)
        frontier_paths = set(seed_paths)
        all_nodes_by_path: dict[str, list[dict[str, Any]]] = {}
        for _ in range(depth_limit):
            if not frontier_paths:
                break
            placeholders = ",".join("?" for _ in frontier_paths)
            # Reverse imports: files importing a frontier file.
            rows = conn.execute(
                f"SELECT DISTINCT source_path FROM imports WHERE resolved_path IN ({placeholders})",
                (*frontier_paths,),
            ).fetchall()
            next_paths = {row["source_path"] for row in rows} - impacted_files
            # Reverse symbol calls into frontier symbols.
            node_rows = conn.execute(
                f"SELECT * FROM nodes WHERE path IN ({placeholders})",
                (*frontier_paths,),
            ).fetchall()
            keys = [row["key"] for row in node_rows]
            names = [row["name"] for row in node_rows]
            caller_keys: set[str] = set()
            if keys:
                key_ph = ",".join("?" for _ in keys)
                for row in conn.execute(
                    f"SELECT DISTINCT source_key FROM edges WHERE kind = 'calls' AND (target_key IN ({key_ph}) OR target_name IN ({','.join('?' for _ in names)}))",
                    (*keys, *names),
                ):
                    caller_keys.add(row["source_key"])
            if caller_keys:
                key_ph = ",".join("?" for _ in caller_keys)
                for row in conn.execute(
                    f"SELECT DISTINCT path FROM nodes WHERE key IN ({key_ph})", (*caller_keys,)
                ):
                    if row["path"] not in impacted_files:
                        next_paths.add(row["path"])
            # Tests for directly impacted files often import or call their symbols.
            for path in list(next_paths):
                impacted_files.add(path)
                frontier_paths = next_paths or frontier_paths
            if not next_paths:
                break
            frontier_paths = next_paths
        for path in sorted(impacted_files):
            rows = conn.execute(
                "SELECT * FROM nodes WHERE path = ? ORDER BY start_line LIMIT 200", (path,)
            ).fetchall()
            all_nodes_by_path[path] = [_node_dict(row) for row in rows]
        tests = sorted(
            path
            for path in impacted_files
            if "test" in Path(path).name.lower()
            or any(part.lower() in {"tests", "test", "__tests__"} for part in Path(path).parts)
        )
        symbols: list[dict[str, Any]] = []
        for path in sorted(impacted_files - seed_paths):
            symbols.extend(all_nodes_by_path.get(path, []))
        truncated = len(symbols) > 500
        return ok(
            {
                "target": query,
                "seed_files": sorted(seed_paths),
                "impacted_files": sorted(impacted_files),
                "tests": tests,
                "impacted_symbols": symbols[:500],
                "count": len(impacted_files),
                "truncated": truncated,
            },
            truncated=truncated,
        )
    finally:
        conn.close()


@tool("read", tags=["codegraph", "imports", "cycles"])
def codegraph_import_cycles(root_path: str = ".") -> dict[str, Any]:
    """Detect circular import chains with Tarjan strongly connected components."""
    root = resolve_workspace_path(root_path, must_exist=True)
    if not root.is_dir():
        raise ToolError("root_path must be a directory", "INVALID_PATH")
    root = root.resolve()
    conn, _ = _open_graph(root)
    try:
        rows = conn.execute(
            "SELECT DISTINCT source_path, resolved_path FROM imports WHERE resolved_path IS NOT NULL"
        ).fetchall()
        graph: dict[str, set[str]] = {}
        for row in rows:
            source = row["source_path"]
            target = row["resolved_path"]
            if source == target:
                graph.setdefault(source, set()).add(target)
            else:
                graph.setdefault(source, set()).add(target)
                graph.setdefault(target, set())
        index = 0
        indices: dict[str, int] = {}
        lowlinks: dict[str, int] = {}
        stack: list[str] = []
        on_stack: set[str] = set()
        components: list[list[str]] = []

        def strongconnect(node: str) -> None:
            nonlocal index
            indices[node] = index
            lowlinks[node] = index
            index += 1
            stack.append(node)
            on_stack.add(node)
            for neighbor in sorted(graph.get(node, ())):
                if neighbor not in indices:
                    strongconnect(neighbor)
                    lowlinks[node] = min(lowlinks[node], lowlinks[neighbor])
                elif neighbor in on_stack:
                    lowlinks[node] = min(lowlinks[node], indices[neighbor])
            if lowlinks[node] == indices[node]:
                component: list[str] = []
                while True:
                    item = stack.pop()
                    on_stack.remove(item)
                    component.append(item)
                    if item == node:
                        break
                if len(component) > 1 or (len(component) == 1 and component[0] in graph.get(component[0], set())):
                    components.append(sorted(component))

        for node in sorted(graph):
            if node not in indices:
                strongconnect(node)
        components.sort(key=lambda comp: (-len(comp), comp[0]))
        cycles = [
            {
                "files": component,
                "length": len(component),
                "edges": [
                    [source, target]
                    for source in component
                    for target in sorted(graph.get(source, set()))
                    if target in component
                ],
            }
            for component in components[:200]
        ]
        return ok(
            {
                "root": relative_to_workspace(root),
                "cycles": cycles,
                "count": len(cycles),
                "files_with_imports": len(graph),
                "truncated": len(components) > 200,
            },
            truncated=len(components) > 200,
        )
    finally:
        conn.close()
