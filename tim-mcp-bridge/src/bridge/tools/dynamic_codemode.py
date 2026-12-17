"""Dynamic tool discovery and sandboxed Python orchestration tools.

This module keeps local-model context small: ``tool_search`` and
``tool_describe`` expose compact metadata on demand, while ``run_code_mode``
runs short orchestration scripts in a restricted AST-validated sandbox. Every
proxied tool call goes through the normal decorated bridge tool, including its
permission gate and audit record.
"""

from __future__ import annotations

import ast
import contextlib
import functools
import io
import json
import math
import re
import signal
import threading
import time
import types
from collections import Counter
from typing import Any

from ._common import (
    MAX_OUTPUT_CHARS,
    TOOL_REGISTRY,
    ToolError,
    clamp_timeout,
    current_policy,
    elapsed_ms,
    ok,
    tool,
    truncate_output,
)

_ALLOWED_MODULES = frozenset(
    {"collections", "datetime", "itertools", "json", "math", "re", "statistics"}
)
_FORBIDDEN_NAMES = frozenset(
    {
        "__import__",
        "breakpoint",
        "compile",
        "delattr",
        "eval",
        "exec",
        "getattr",
        "globals",
        "input",
        "locals",
        "open",
        "setattr",
        "vars",
    }
)
_ALLOWED_BUILTINS = {
    "abs": abs,
    "all": all,
    "any": any,
    "ascii": ascii,
    "bin": bin,
    "bool": bool,
    "bytearray": bytearray,
    "bytes": bytes,
    "callable": callable,
    "chr": chr,
    "complex": complex,
    "dict": dict,
    "divmod": divmod,
    "enumerate": enumerate,
    "filter": filter,
    "float": float,
    "format": format,
    "frozenset": frozenset,
    "hash": hash,
    "hex": hex,
    "int": int,
    "isinstance": isinstance,
    "iter": iter,
    "len": len,
    "list": list,
    "map": map,
    "max": max,
    "min": min,
    "next": next,
    "oct": oct,
    "ord": ord,
    "pow": pow,
    "print": print,
    "range": range,
    "repr": repr,
    "reversed": reversed,
    "round": round,
    "set": set,
    "slice": slice,
    "sorted": sorted,
    "str": str,
    "sum": sum,
    "tuple": tuple,
    "zip": zip,
    "Exception": Exception,
    "IndexError": IndexError,
    "KeyError": KeyError,
    "RuntimeError": RuntimeError,
    "TypeError": TypeError,
    "ValueError": ValueError,
    "ZeroDivisionError": ZeroDivisionError,
}
_RE_FORBIDDEN_ATTR = re.compile(r"^__")
_RE_TOKEN = re.compile(r"[A-Za-z0-9_]+")
_MAX_SCRIPT_CHARS = 100_000


def _ensure_registry() -> dict[str, dict[str, Any]]:
    if not TOOL_REGISTRY:
        try:
            import bridge.tools  # noqa: F401 - triggers tool module imports
        except Exception:  # noqa: BLE001 - leave registry empty if import fails
            pass
    return TOOL_REGISTRY


def _tokens(text: str) -> list[str]:
    lowered = text.lower()
    parts: list[str] = []
    for match in _RE_TOKEN.finditer(lowered):
        token = match.group(0)
        parts.append(token)
        if "_" in token:
            parts.extend(part for part in token.split("_") if part)
    return parts


def _search_document(name: str, entry: dict[str, Any]) -> str:
    schema = entry.get("input_schema") or {}
    params = " ".join(str(key) for key in (schema.get("properties") or {}))
    return " ".join(
        [
            name,
            str(entry.get("module") or ""),
            " ".join(str(tag) for tag in entry.get("tags") or []),
            str(entry.get("summary") or ""),
            str(entry.get("docstring") or ""),
            params,
        ]
    )


@tool("read")
def tool_search(
    query: str,
    top_k: int = 5,
    tier_filter: str | None = None,
    module_filter: str | None = None,
) -> dict[str, Any]:
    """Search registered bridge tools by lightweight BM25 plus regex matching.

    Returns compact matches (name, tier, module, summary and score) so models
    can load full schemas only when needed.
    """
    if not isinstance(query, str) or not query.strip():
        raise ToolError("query must be a non-empty string", "INVALID_ARGUMENT")
    if isinstance(top_k, bool):
        raise ToolError("top_k must be an integer", "INVALID_ARGUMENT")
    try:
        limit = max(1, min(int(top_k), 25))
    except (TypeError, ValueError) as exc:
        raise ToolError("top_k must be an integer", "INVALID_ARGUMENT") from exc
    tier = str(tier_filter).strip().lower() if tier_filter is not None else None
    if tier is not None and tier not in {"read", "write", "exec"}:
        raise ToolError("tier_filter must be read, write or exec", "INVALID_ARGUMENT")
    module = str(module_filter).strip().lower() if module_filter is not None else None

    registry = _ensure_registry()
    read_only = current_policy().read_only
    entries: list[tuple[str, dict[str, Any]]] = []
    for name, entry in sorted(registry.items()):
        if read_only and entry.get("tier") in {"write", "exec"}:
            continue
        if tier is not None and entry.get("tier") != tier:
            continue
        if module and str(entry.get("module") or "").lower() != module:
            continue
        entries.append((name, entry))
    if not entries:
        return ok({"query": query, "matches": [], "count": 0})

    documents: list[list[str]] = []
    raw_docs: list[str] = []
    for name, entry in entries:
        raw = _search_document(name, entry)
        raw_docs.append(raw.lower())
        documents.append(_tokens(raw))
    query_tokens = _tokens(query)
    if not query_tokens:
        query_tokens = [query.strip().lower()]
    avg_len = sum(len(doc) for doc in documents) / max(1, len(documents))
    doc_freq: Counter[str] = Counter()
    for doc in documents:
        for token in set(doc):
            doc_freq[token] += 1
    total_docs = len(documents)
    try:
        regex = re.compile(query.strip(), re.IGNORECASE)
    except re.error:
        regex = re.compile(re.escape(query.strip()), re.IGNORECASE)

    scored: list[tuple[float, str, dict[str, Any]]] = []
    k1, b = 1.5, 0.75
    for (name, entry), doc_tokens, raw in zip(entries, documents, raw_docs):
        counts = Counter(doc_tokens)
        doc_len = max(1, len(doc_tokens))
        score = 0.0
        for term in query_tokens:
            tf = counts.get(term, 0)
            if not tf:
                continue
            df = doc_freq.get(term, 0)
            idf = math.log(1.0 + (total_docs - df + 0.5) / (df + 0.5))
            denom = tf + k1 * (1.0 - b + b * doc_len / max(1.0, avg_len))
            score += idf * (tf * (k1 + 1.0)) / max(1e-9, denom)
        if regex.search(raw):
            score += 1.5
        if query.strip().lower() in name.lower():
            score += 1.0
        if score > 0:
            scored.append((score, name, entry))
    scored.sort(key=lambda item: (-item[0], item[1]))
    matches = [
        {
            "name": name,
            "tier": entry.get("tier"),
            "module": entry.get("module"),
            "summary": entry.get("summary"),
            "score": round(score, 4),
        }
        for score, name, entry in scored[:limit]
    ]
    return ok({"query": query, "matches": matches, "count": len(matches)})


def _normalize_tool_names(tool_names: Any) -> list[str]:
    if isinstance(tool_names, str):
        raw = [part for part in re.split(r"[,\s]+", tool_names.strip()) if part]
    elif isinstance(tool_names, (list, tuple)):
        raw = []
        for item in tool_names:
            if not isinstance(item, str):
                raise ToolError("tool_names must contain strings", "INVALID_ARGUMENT")
            raw.extend(part for part in re.split(r"[,\s]+", item.strip()) if part)
    else:
        raise ToolError("tool_names must be a list or comma-separated string", "INVALID_ARGUMENT")
    names: list[str] = []
    for name in raw:
        if name not in names:
            names.append(name)
    if len(names) > 10:
        raise ToolError("at most 10 tool names can be described at once", "INVALID_ARGUMENT")
    return names


@tool("read")
def tool_describe(tool_names: list[str] | str) -> dict[str, Any]:
    """Return full parameter JSON schemas and docstrings for up to 10 named tools."""
    names = _normalize_tool_names(tool_names)
    registry = _ensure_registry()
    read_only = current_policy().read_only
    found: list[dict[str, Any]] = []
    missing: list[str] = []
    for name in names:
        entry = registry.get(name)
        if entry is None or (read_only and entry.get("tier") in {"write", "exec"}):
            missing.append(name)
            continue
        found.append(
            {
                "name": name,
                "tier": entry.get("tier"),
                "module": entry.get("module"),
                "tags": list(entry.get("tags") or []),
                "summary": entry.get("summary"),
                "docstring": entry.get("docstring"),
                "input_schema": entry.get("input_schema"),
            }
        )
    return ok({"tools": found, "missing": missing, "count": len(found)})


class _CodeValidator(ast.NodeVisitor):
    """Reject imports, reflection helpers and AST constructs unsafe in code mode."""

    def visit_Import(self, node: ast.Import) -> Any:
        for alias in node.names:
            root = alias.name.split(".", 1)[0]
            if alias.name not in _ALLOWED_MODULES or root not in _ALLOWED_MODULES:
                raise ToolError(
                    f"import of {alias.name!r} is not allowed in code mode", "CODE_MODE_DENIED"
                )
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> Any:
        if node.level:
            raise ToolError("relative imports are not allowed in code mode", "CODE_MODE_DENIED")
        if not node.module or node.module not in _ALLOWED_MODULES:
            raise ToolError(
                f"import from {node.module!r} is not allowed in code mode", "CODE_MODE_DENIED"
            )
        if any(alias.name == "*" for alias in node.names):
            raise ToolError("wildcard imports are not allowed in code mode", "CODE_MODE_DENIED")
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> Any:
        if _RE_FORBIDDEN_ATTR.match(node.attr):
            raise ToolError(
                f"access to dunder attribute {node.attr!r} is not allowed", "CODE_MODE_DENIED"
            )
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> Any:
        if node.id.startswith("__") or node.id in _FORBIDDEN_NAMES:
            raise ToolError(f"name {node.id!r} is not allowed in code mode", "CODE_MODE_DENIED")
        self.generic_visit(node)


def _safe_import(
    name: str,
    globals_: Any = None,
    locals_: Any = None,
    fromlist: Any = (),
    level: int = 0,
) -> Any:
    root = str(name).split(".", 1)[0]
    if level or str(name) not in _ALLOWED_MODULES or root not in _ALLOWED_MODULES:
        raise ImportError(f"module {name!r} is not allowed in code mode")
    return __import__(name, globals_, locals_, fromlist, 0)


class _ToolNamespace:
    def __init__(self, registry: dict[str, dict[str, Any]]) -> None:
        self._registry = registry

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        entry = self._registry.get(name)
        if entry is None:
            raise ToolError(f"unknown tool: {name}", "TOOL_NOT_FOUND")
        fn = entry.get("func")
        if not callable(fn):
            raise ToolError(f"tool {name} is not callable", "TOOL_NOT_FOUND")

        def proxy(*args: Any, **kwargs: Any) -> Any:
            # Call the decorated function so policy gates and audit logs apply.
            return fn(*args, **kwargs)

        proxy.__name__ = name
        return proxy

    def __dir__(self) -> list[str]:
        return sorted(self._registry)


class _CodeTimeout(Exception):
    pass


def _json_result(value: Any, cap: int) -> tuple[Any, bool]:
    if value is None or isinstance(value, (bool, int, float, str)):
        if isinstance(value, str) and len(value) > cap:
            return value[:cap], True
        return value, False
    try:
        encoded = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = repr(value)
        return (text[:cap], len(text) > cap)
    if len(encoded) > cap:
        return encoded[:cap], True
    try:
        return json.loads(encoded), False
    except ValueError:
        return encoded[:cap], False


@tool("exec")
def run_code_mode(
    python_script: str,
    timeout_sec: int = 30,
    max_output_chars: int = 16000,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Run a short Python orchestration script in a hardened sandbox.

    Exposes registered tools through a ``tools`` namespace. Every proxied call
    uses the normal permission gate and audit logger. Imports are restricted to
    pure stdlib helpers and reflection/dunder escapes are rejected.
    """
    if not isinstance(python_script, str) or not python_script.strip():
        raise ToolError("python_script must be a non-empty string", "INVALID_ARGUMENT")
    if "\x00" in python_script:
        raise ToolError("python_script must not contain NUL bytes", "INVALID_ARGUMENT")
    if len(python_script) > _MAX_SCRIPT_CHARS:
        raise ToolError("python_script is too long", "INVALID_ARGUMENT")
    if isinstance(max_output_chars, bool):
        raise ToolError("max_output_chars must be an integer", "INVALID_ARGUMENT")
    try:
        cap = max(200, min(int(max_output_chars), MAX_OUTPUT_CHARS * 10))
    except (TypeError, ValueError) as exc:
        raise ToolError("max_output_chars must be an integer", "INVALID_ARGUMENT") from exc
    timeout = clamp_timeout(timeout_sec, default=30, maximum=300)
    try:
        tree = ast.parse(python_script, filename="<code_mode>", mode="exec")
    except SyntaxError as exc:
        raise ToolError(f"code mode script has a syntax error: {exc}", "CODE_MODE_SYNTAX") from exc
    _CodeValidator().visit(tree)

    registry = _ensure_registry()
    safe_builtins = dict(_ALLOWED_BUILTINS)
    safe_builtins["__import__"] = _safe_import
    env: dict[str, Any] = {
        "__builtins__": safe_builtins,
        "tools": _ToolNamespace(registry),
    }
    stdout_buffer = io.StringIO()
    last_value: Any = None
    started = time.perf_counter()
    use_signal = (
        hasattr(signal, "SIGALRM")
        and threading.current_thread() is threading.main_thread()
    )
    old_handler: Any = None
    try:
        if use_signal:
            def _on_alarm(signum: int, frame: Any) -> None:
                raise _CodeTimeout()

            old_handler = signal.getsignal(signal.SIGALRM)
            signal.signal(signal.SIGALRM, _on_alarm)
            signal.setitimer(signal.ITIMER_REAL, timeout)
        with contextlib.redirect_stdout(stdout_buffer):
            body = list(tree.body)
            if body and isinstance(body[-1], ast.Expr):
                prefix = ast.Module(body=body[:-1], type_ignores=[])
                ast.fix_missing_locations(prefix)
                if body[:-1]:
                    exec(compile(prefix, "<code_mode>", "exec"), env, env)
                expression = ast.Expression(body=body[-1].value)
                ast.fix_missing_locations(expression)
                last_value = eval(compile(expression, "<code_mode>", "eval"), env, env)
            else:
                exec(compile(tree, "<code_mode>", "exec"), env, env)
    except _CodeTimeout as exc:
        raise ToolError(f"code mode timed out after {timeout:.1f}s", "CODE_MODE_TIMEOUT") from exc
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001 - returned as controlled tool failure
        raise ToolError(
            f"code mode execution failed: {exc.__class__.__name__}: {exc}",
            "CODE_MODE_ERROR",
        ) from exc
    finally:
        if use_signal:
            signal.setitimer(signal.ITIMER_REAL, 0)
            if old_handler is not None:
                signal.signal(signal.SIGALRM, old_handler)

    stdout, stdout_cut = truncate_output(stdout_buffer.getvalue(), cap)
    result = env.get("result", last_value)
    clean_result, result_cut = _json_result(result, cap)
    return ok(
        {
            "result": clean_result,
            "stdout": stdout,
            "truncated": bool(stdout_cut or result_cut),
            "script_chars": len(python_script),
            "duration_ms": elapsed_ms(started),
        },
        truncated=bool(stdout_cut or result_cut),
    )


@tool("read", tags=("dynamic", "discovery", "proxy"))
def call_discovered_tool(
    tool_name: str,
    arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Invoke any registered bridge tool by name after discovery.

    The target tool still runs through its own permission tier, approval
    check and audit logger, so dynamic exposure cannot bypass write gates.
    """
    if not isinstance(tool_name, str) or not tool_name.strip():
        raise ToolError("tool_name must be a non-empty string", "INVALID_TOOL_NAME")
    clean_name = tool_name.strip()
    if clean_name == "call_discovered_tool":
        raise ToolError("recursive proxy calls are not allowed", "INVALID_TOOL_NAME")
    registry = _ensure_registry()
    entry = registry.get(clean_name)
    if not isinstance(entry, dict) or not callable(entry.get("func")):
        raise ToolError(f"unknown tool: {clean_name}", "TOOL_NOT_FOUND")
    if arguments is None:
        clean_args: dict[str, Any] = {}
    elif isinstance(arguments, dict):
        clean_args = dict(arguments)
    else:
        raise ToolError("arguments must be a JSON object", "INVALID_ARGUMENTS")
    try:
        json.dumps(clean_args, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise ToolError("arguments must be JSON serializable", "INVALID_ARGUMENTS") from exc
    result = entry["func"](**clean_args)
    if not isinstance(result, dict):
        raise ToolError("target tool returned an invalid result", "TOOL_ERROR")
    return result
