"""Zero-dependency JSON and mixed JSONL/log repair tools.

The repairer is intentionally conservative: it fixes common transport damage
(markdown fences, trailing commas, single quotes, Python literals, unquoted
keys and truncated containers) without evaluating input as Python code.
"""

from __future__ import annotations

import json
import re
from typing import Any

from ._common import ToolError, ok, tool

_MAX_INPUT_CHARS = 1_000_000
_FENCE_RE = re.compile(r"```(?:json5?|jsonc|javascript|js)?\s*([\s\S]*?)(?:```|$)", re.I)
_PARTIAL_LITERAL_RE = re.compile(r"(?<![A-Za-z0-9_])(t|tr|tru|f|fa|fal|fals|n|nu|nul)$")
_UNTERMINATED_KEY_RE = re.compile(r'(?:^|[,{])\s*"[^"\\]*"\s*$')


def _add_repair(repairs: list[str], message: str) -> None:
    if message not in repairs:
        repairs.append(message)


def _strip_fence(text: str, repairs: list[str]) -> str:
    if "```" not in text:
        return text
    match = _FENCE_RE.search(text)
    if match is None:
        return text
    _add_repair(repairs, "stripped markdown code fence")
    return match.group(1).strip()


def _copy_double_string(text: str, start: int, repairs: list[str]) -> tuple[str, int]:
    """Copy a double-quoted JSON string, repairing closure and bad escapes."""
    n = len(text)
    index = start + 1
    out = ['"']
    closed = False
    while index < n:
        char = text[index]
        if char == "\\":
            if index + 1 >= n:
                _add_repair(repairs, "removed dangling escape in string")
                index += 1
                break
            nxt = text[index + 1]
            if nxt == "\n":
                out.append("\\n")
                _add_repair(repairs, "escaped newline in string")
                index += 2
                continue
            if nxt == "\r":
                out.append("\\r")
                _add_repair(repairs, "escaped newline in string")
                index += 2
                continue
            if nxt == "\t":
                out.append("\\t")
                _add_repair(repairs, "escaped tab in string")
                index += 2
                continue
            if nxt == "u":
                hex_text = text[index + 2 : index + 6]
                if len(hex_text) == 4 and re.fullmatch(r"[0-9A-Fa-f]{4}", hex_text):
                    out.append("\\u" + hex_text)
                    index += 6
                    continue
                out.append("u")
                _add_repair(repairs, "normalized invalid unicode escape")
                index += 2
                continue
            if nxt in '"\\/bfnrt':
                out.append("\\" + nxt)
            else:
                out.append(nxt)
                _add_repair(repairs, "normalized invalid string escape")
            index += 2
            continue
        if char == '"':
            out.append('"')
            index += 1
            closed = True
            break
        if char == "\n":
            out.append("\\n")
            _add_repair(repairs, "escaped newline in string")
            index += 1
            continue
        if char == "\r":
            out.append("\\r")
            _add_repair(repairs, "escaped carriage return in string")
            index += 1
            continue
        if char == "\t":
            out.append("\\t")
            _add_repair(repairs, "escaped tab in string")
            index += 1
            continue
        out.append(char)
        index += 1
    if not closed:
        out.append('"')
        _add_repair(repairs, "closed unterminated string")
    return "".join(out), index


def _convert_single_string(text: str, start: int, repairs: list[str]) -> tuple[str, int]:
    """Convert a single-quoted string to a valid double-quoted JSON string."""
    n = len(text)
    index = start + 1
    out: list[str] = ['"']
    closed = False
    while index < n:
        char = text[index]
        if char == "\\":
            if index + 1 >= n:
                _add_repair(repairs, "removed dangling escape in string")
                index += 1
                break
            nxt = text[index + 1]
            if nxt == "'":
                out.append("'")
                index += 2
                continue
            if nxt in '"\\/bfnrt':
                out.append("\\" + nxt)
                index += 2
                continue
            if nxt == "u":
                hex_text = text[index + 2 : index + 6]
                if len(hex_text) == 4 and re.fullmatch(r"[0-9A-Fa-f]{4}", hex_text):
                    out.append("\\u" + hex_text)
                    index += 6
                    continue
                out.append("u")
                _add_repair(repairs, "normalized invalid unicode escape")
                index += 2
                continue
            if nxt == "x":
                hex_text = text[index + 2 : index + 4]
                if len(hex_text) == 2 and re.fullmatch(r"[0-9A-Fa-f]{2}", hex_text):
                    out.append("\\u00" + hex_text)
                    index += 4
                    continue
            if nxt == "\n":
                out.append("\\n")
                index += 2
                continue
            if nxt == "\r":
                out.append("\\r")
                index += 2
                continue
            if nxt == "\t":
                out.append("\\t")
                index += 2
                continue
            out.append(nxt)
            _add_repair(repairs, "normalized string escape")
            index += 2
            continue
        if char == "'":
            out.append('"')
            index += 1
            closed = True
            break
        if char == '"':
            out.append('\\"')
            index += 1
            continue
        if char == "\n":
            out.append("\\n")
            index += 1
            continue
        if char == "\r":
            out.append("\\r")
            index += 1
            continue
        if char == "\t":
            out.append("\\t")
            index += 1
            continue
        out.append(char)
        index += 1
    if not closed:
        out.append('"')
        _add_repair(repairs, "closed unterminated string")
    _add_repair(repairs, "converted single-quoted string")
    return "".join(out), index


def _repair_json_text(text: str, repairs: list[str]) -> str:
    """Repair common JSON dialect and truncation issues into strict JSON text."""
    out: list[str] = []
    stack: list[str] = []
    index = 0
    n = len(text)
    while index < n:
        char = text[index]
        if char == '"':
            block, index = _copy_double_string(text, index, repairs)
            out.append(block)
            continue
        if char == "'":
            block, index = _convert_single_string(text, index, repairs)
            out.append(block)
            continue
        if char == "/" and index + 1 < n and text[index + 1] == "/":
            end = text.find("\n", index + 2)
            index = n if end < 0 else end
            _add_repair(repairs, "removed line comment")
            continue
        if char == "/" and index + 1 < n and text[index + 1] == "*":
            end = text.find("*/", index + 2)
            index = n if end < 0 else end + 2
            _add_repair(repairs, "removed block comment")
            continue
        if char == "{":
            out.append(char)
            stack.append("}")
            index += 1
            continue
        if char == "[":
            out.append(char)
            stack.append("]")
            index += 1
            continue
        if char in "}]":
            if not stack:
                _add_repair(repairs, "removed extra closing bracket")
                index += 1
                continue
            expected = stack.pop()
            if char != expected:
                _add_repair(repairs, "fixed mismatched closing bracket")
                out.append(expected)
            else:
                out.append(char)
            index += 1
            continue
        if char == ",":
            look = index + 1
            while look < n and text[look].isspace():
                look += 1
            if look >= n or text[look] in "}]":
                _add_repair(repairs, "removed trailing comma")
                index += 1
                continue
            out.append(char)
            index += 1
            continue
        if char.isalpha() or char in "_$":
            match = re.match(r"[A-Za-z_$][A-Za-z0-9_$-]*", text[index:])
            assert match is not None
            token = match.group(0)
            after = index + len(token)
            look = after
            while look < n and text[look].isspace():
                look += 1
            if look < n and text[look] == ":":
                out.append(json.dumps(token, ensure_ascii=False))
                _add_repair(repairs, "quoted unquoted key")
            elif token == "True":
                out.append("true")
                _add_repair(repairs, "converted Python literal True")
            elif token == "False":
                out.append("false")
                _add_repair(repairs, "converted Python literal False")
            elif token == "None":
                out.append("null")
                _add_repair(repairs, "converted Python literal None")
            elif token in {"undefined", "NaN", "Infinity"}:
                out.append("null")
                _add_repair(repairs, f"converted non-JSON literal {token}")
            else:
                out.append(token)
            index = after
            continue
        if char in "+-" or char.isdigit():
            match = re.match(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", text[index:])
            if match is not None and match.group(0):
                token = match.group(0)
                if token.endswith("."):
                    token += "0"
                    _add_repair(repairs, "completed truncated decimal number")
                out.append(token)
                index += len(match.group(0))
                continue
        out.append(char)
        index += 1

    joined = "".join(out).rstrip()
    if joined.endswith(":"):
        joined += " null"
        _add_repair(repairs, "added null for truncated value")
    if stack:
        partial = _PARTIAL_LITERAL_RE.search(joined)
        if partial is not None:
            completion = {
                "t": "true",
                "tr": "true",
                "tru": "true",
                "f": "false",
                "fa": "false",
                "fal": "false",
                "fals": "false",
                "n": "null",
                "nu": "null",
                "nul": "null",
            }[partial.group(1)]
            joined = joined[: partial.start(1)] + completion
            _add_repair(repairs, "completed truncated literal")
        candidate = joined + "".join(reversed(stack))
        try:
            json.loads(candidate)
        except ValueError:
            base = joined
            if stack[-1] == "}" and _UNTERMINATED_KEY_RE.search(base):
                base += ": null"
                _add_repair(repairs, "added null for truncated key")
                candidate = base + "".join(reversed(stack))
        _add_repair(repairs, "closed truncated object/array")
        joined = candidate
    return joined


def _parse_json_text(
    text: str, repairs: list[str]
) -> tuple[Any, str]:
    candidate = _repair_json_text(text, repairs)
    try:
        parsed = json.loads(candidate)
    except (ValueError, TypeError) as exc:
        raise ToolError(f"could not repair JSON: {exc}", "JSON_REPAIR_FAILED") from exc
    repaired_json = json.dumps(parsed, ensure_ascii=False, indent=2)
    return parsed, repaired_json


def _extract_embedded_json(line: str) -> str | None:
    starts = [pos for pos in (line.find("{"), line.find("[")) if pos >= 0]
    if not starts:
        return None
    start = min(starts)
    return line[start:].strip()


def _parse_jsonl(text: str, repairs: list[str]) -> tuple[list[Any], list[dict[str, Any]]]:
    items: list[Any] = []
    skipped: list[dict[str, Any]] = []
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("```"):
            continue
        local_repairs: list[str] = []
        try:
            parsed, _ = _parse_json_text(stripped, local_repairs)
            items.append(parsed)
            repairs.extend(f"line {line_no}: {item}" for item in local_repairs)
            continue
        except ToolError:
            pass
        embedded = _extract_embedded_json(stripped)
        if embedded and embedded != stripped:
            local_repairs = []
            try:
                parsed, _ = _parse_json_text(embedded, local_repairs)
                items.append(parsed)
                repairs.append(f"line {line_no}: extracted JSON from log line")
                repairs.extend(f"line {line_no}: {item}" for item in local_repairs)
                continue
            except ToolError:
                pass
        skipped.append({"line": line_no, "text": stripped[:200]})
    if not items:
        raise ToolError("no JSON values found in JSONL input", "JSON_REPAIR_FAILED")
    return items, skipped


@tool("read")
def json_repair(raw_text: str, mode: str = "auto") -> dict[str, Any]:
    """Repair malformed or truncated JSON, markdown-fenced JSON and mixed JSONL/log lines."""
    if not isinstance(raw_text, str):
        raise ToolError("raw_text must be a string", "INVALID_ARGUMENT")
    if len(raw_text) > _MAX_INPUT_CHARS:
        raise ToolError(
            f"raw_text is too large (limit {_MAX_INPUT_CHARS} characters)",
            "INPUT_TOO_LARGE",
        )
    if not isinstance(mode, str):
        raise ToolError("mode must be json, jsonl or auto", "INVALID_ARGUMENT")
    clean_mode = mode.strip().lower() or "auto"
    if clean_mode not in {"auto", "json", "jsonl"}:
        raise ToolError("mode must be json, jsonl or auto", "INVALID_ARGUMENT")
    text = raw_text.lstrip("\ufeff").strip()
    if not text:
        raise ToolError("raw_text must not be empty", "INVALID_ARGUMENT")

    repairs: list[str] = []
    fenced = _strip_fence(text, repairs)
    if clean_mode == "json":
        parsed, repaired_json = _parse_json_text(fenced, repairs)
        return ok(
            {
                "parsed": parsed,
                "json": repaired_json,
                "repaired_json": repaired_json,
                "repairs": repairs,
                "mode": "json",
                "skipped_lines": [],
            }
        )
    if clean_mode == "jsonl":
        items, skipped = _parse_jsonl(text, repairs)
        repaired_json = json.dumps(items, ensure_ascii=False, indent=2)
        return ok(
            {
                "parsed": items,
                "items": items,
                "json": repaired_json,
                "repaired_json": repaired_json,
                "repairs": repairs,
                "mode": "jsonl",
                "skipped_lines": skipped,
                "count": len(items),
            }
        )

    # auto: prefer whole-document JSON, then mixed JSONL/log lines.
    whole_repairs = list(repairs)
    whole_error: ToolError | None = None
    try:
        parsed, repaired_json = _parse_json_text(fenced, whole_repairs)
        return ok(
            {
                "parsed": parsed,
                "json": repaired_json,
                "repaired_json": repaired_json,
                "repairs": whole_repairs,
                "mode": "json",
                "skipped_lines": [],
            }
        )
    except ToolError as exc:
        whole_error = exc

    line_repairs = list(repairs)
    try:
        items, skipped = _parse_jsonl(fenced, line_repairs)
    except ToolError:
        assert whole_error is not None
        raise whole_error
    repaired_json = json.dumps(items, ensure_ascii=False, indent=2)
    return ok(
        {
            "parsed": items,
            "items": items,
            "json": repaired_json,
            "repaired_json": repaired_json,
            "repairs": line_repairs,
            "mode": "jsonl",
            "skipped_lines": skipped,
            "count": len(items),
        }
    )
