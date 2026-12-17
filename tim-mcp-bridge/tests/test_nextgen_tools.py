"""Tests for the next-generation MCP tool suites and protocol extensions."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import socket
import stat
import struct
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bridge.protocol import extensions  # noqa: E402
from bridge.server import build_server  # noqa: E402
from bridge.tools import (  # noqa: E402
    DYNAMIC_EXPOSED_TOOL_NAMES,
    TOOL_SPECS,
    TOOL_TIERS,
    resolve_exposure_mode,
)
from bridge.tools import (  # noqa: E402
    blender_tools,
    cdp_tools,
    codegraph_tools,
    dap_tools,
    dynamic_codemode,
    knowledge_graph_tools,
    lsp_tools,
    protocol_tools,
    resilience_tools,
    security_scan_tools,
    versioned_docs_tools,
    wayland_gui_tools,
)
from bridge.tools._common import TOOL_REGISTRY, ToolError, tool_policy  # noqa: E402
from bridge.workspace import Workspace  # noqa: E402


@pytest.fixture()
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "ws"
    (root / "app").mkdir(parents=True)
    (root / "app" / "main.py").write_text("def hello():\n    return 'old'\n", encoding="utf-8")
    (root / "app" / "program.py").write_text("x = 1\nprint(x)\n", encoding="utf-8")
    (root / "outside.txt").write_text("outside\n", encoding="utf-8")
    for key, value in {
        "BRIDGE_WORKSPACE": str(root),
        "BRIDGE_DATA_DIR": str(root / "data"),
        "BRIDGE_READ_ONLY": "false",
        "BRIDGE_KILL_SWITCH": "false",
        "MCP_TOOL_EXPOSURE_MODE": "",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("BRIDGE_WRITE_ALLOW", raising=False)
    monkeypatch.delenv("MCP_ALLOWED_HOSTS", raising=False)
    return root


@pytest.fixture(autouse=True)
def _cleanup_sessions():
    yield
    try:
        lsp_tools._shutdown_all()
    except Exception:
        pass
    try:
        dap_tools.cleanup_all_sessions()
    except Exception:
        pass
    try:
        extensions.shutdown_tasks()
    except Exception:
        pass


# -- manifest, exposure modes and dispatcher ---------------------------------


def test_manifest_contains_all_nextgen_tools_and_tiers():
    assert len(TOOL_SPECS) >= 100
    assert len(TOOL_TIERS) == len(TOOL_SPECS)
    for name in (
        "tool_search",
        "tool_describe",
        "run_code_mode",
        "call_discovered_tool",
        "task_submit",
        "task_status",
        "task_result",
        "task_cancel",
        "ui_emit_widget",
        "skills_list",
        "skills_read",
        "lsp_find_symbol",
        "lsp_references",
        "lsp_rename_symbol",
        "lsp_replace_symbol_body",
        "codegraph_build",
        "codegraph_explore",
        "codegraph_callers",
        "codegraph_impact",
        "codegraph_import_cycles",
        "dap_launch",
        "dap_set_breakpoint",
        "dap_step",
        "dap_eval",
        "dap_inspect_vars",
        "dap_terminate",
        "sast_scan",
        "secret_scan",
        "dependency_cve_scan",
        "gui_launch",
        "gui_click",
        "gui_type",
        "gui_close",
        "gui_screenshot",
        "cdp_perf_trace",
        "cdp_heap_snapshot",
        "cdp_css_inspect",
        "blender_inspect_scene",
        "blender_run_bpy",
        "graph_add_entity",
        "graph_link",
        "graph_query_neighbors",
        "graph_find_path",
        "docs_resolve_library",
        "docs_fetch_versioned",
        "json_repair",
    ):
        assert name in TOOL_TIERS, name
        assert name in TOOL_REGISTRY, name
        spec = next(spec for spec in TOOL_SPECS if spec.name == name)
        assert spec.fn.__bridge_tier__ == spec.tier
    for name in DYNAMIC_EXPOSED_TOOL_NAMES:
        assert name in TOOL_TIERS


def test_dynamic_and_full_exposure_modes(ws: Path, monkeypatch: pytest.MonkeyPatch):
    workspace = Workspace(root=ws, read_only=True, kill_switch=False, write_allow=())
    monkeypatch.delenv("MCP_TOOL_EXPOSURE_MODE", raising=False)
    assert resolve_exposure_mode() == "dynamic"

    default_server = build_server(workspace, include_write_tools=False)
    default_names = {tool.name for tool in asyncio.run(default_server.list_tools())}
    assert "tool_search" in default_names
    assert "tool_describe" in default_names
    assert "call_discovered_tool" in default_names
    assert "task_status" in default_names
    assert "skills_list" in default_names
    assert "git_status" not in default_names
    assert "run_code_mode" not in default_names
    assert "patch_file" not in default_names

    monkeypatch.setenv("MCP_TOOL_EXPOSURE_MODE", "full")
    full_server = build_server(workspace, include_write_tools=False)
    full_names = {tool.name for tool in asyncio.run(full_server.list_tools())}
    for name, tier in TOOL_TIERS.items():
        if tier == "read":
            assert name in full_names
        else:
            assert name not in full_names

    monkeypatch.setenv("MCP_TOOL_EXPOSURE_MODE", "dynamic")
    rw_workspace = Workspace(root=ws, read_only=False, kill_switch=False, write_allow=())
    rw_server = build_server(rw_workspace, include_write_tools=True)
    rw_names = {tool.name for tool in asyncio.run(rw_server.list_tools())}
    for name in ("tool_search", "run_code_mode", "task_submit", "task_cancel", "call_discovered_tool"):
        assert name in rw_names
    assert "patch_file" not in rw_names
    for name in ("ide_write_file", "ide_run_task", "ide_start_server", "ide_stop_server"):
        assert name not in default_names
        assert name not in full_names

    with pytest.raises(ValueError):
        resolve_exposure_mode("broken")


def test_tool_search_describe_and_discovered_dispatch(ws: Path):
    search = dynamic_codemode.tool_search("git commit", top_k=3)
    assert search["ok"] is True
    assert search["data"]["count"] >= 1
    assert search["data"]["matches"][0]["name"]
    assert len(search["data"]["matches"]) <= 3
    filtered = dynamic_codemode.tool_search("browser", tier_filter="read")
    assert filtered["ok"] is True
    assert all(item["tier"] == "read" for item in filtered["data"]["matches"])

    described = dynamic_codemode.tool_describe("json_repair, tool_search")
    assert described["ok"] is True
    assert {item["name"] for item in described["data"]["tools"]} == {"json_repair", "tool_search"}
    missing = dynamic_codemode.tool_describe("not_a_real_tool")
    assert missing["ok"] is True
    assert missing["data"]["missing"] == ["not_a_real_tool"]

    result = dynamic_codemode.call_discovered_tool("json_repair", {"raw_text": '{"a":1,}'})
    assert result["ok"] is True
    assert result["data"]["parsed"] == {"a": 1}

    audit_path = ws / "data" / "bridge_audit.jsonl"
    audit_tools = {
        json.loads(line)["tool"]
        for line in audit_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    assert {"call_discovered_tool", "json_repair"} <= audit_tools

    with tool_policy(
        root=ws,
        read_only=True,
        kill_switch=False,
        data_dir=ws / "data",
        write_allow=(),
    ):
        read_only_search = dynamic_codemode.tool_search("write file", top_k=25)
        assert read_only_search["ok"] is True
        assert all(item["tier"] == "read" for item in read_only_search["data"]["matches"])
        read_only_described = dynamic_codemode.tool_describe("create_or_overwrite_file")
        assert read_only_described["data"]["missing"] == ["create_or_overwrite_file"]
        read_only_blocked = dynamic_codemode.call_discovered_tool(
            "create_or_overwrite_file",
            {"file_path": "app/nested.txt", "content": "x", "approve": True},
        )
    assert read_only_blocked["ok"] is False
    assert "read-only" in (read_only_blocked["error"] or "").lower()
    assert not (ws / "app" / "nested.txt").exists()

    blocked = dynamic_codemode.call_discovered_tool(
        "create_or_overwrite_file",
        {"file_path": "app/new.txt", "content": "x"},
    )
    assert blocked["ok"] is False
    assert "approve=true" in blocked["error"].lower()
    assert not (ws / "app" / "new.txt").exists()

    recursive = dynamic_codemode.call_discovered_tool("call_discovered_tool", {})
    assert recursive["ok"] is False
    unknown = dynamic_codemode.call_discovered_tool("no_such_tool", {})
    assert unknown["ok"] is False


def test_code_mode_search_and_sandbox(ws: Path, monkeypatch: pytest.MonkeyPatch):
    ok_run = dynamic_codemode.run_code_mode(
        'x = tools.json_repair(raw_text=\'{"a": 1,}\')\nresult = x["data"]["parsed"]',
        approve=True,
    )
    assert ok_run["ok"] is True
    assert ok_run["data"]["result"] == {"a": 1}

    gated = dynamic_codemode.run_code_mode(
        'result = tools.create_or_overwrite_file(file_path="app/z.txt", content="x")',
        approve=True,
    )
    assert gated["ok"] is True
    assert gated["data"]["result"]["ok"] is False
    assert "approve=true" in (gated["data"]["result"]["error"] or "").lower()

    for script in (
        "import os\nresult = os.getcwd()",
        "result = open('/etc/passwd').read()",
        "result = ().__class__.__base__.__subclasses__()",
        "result = __import__('os').getcwd()",
        "result = eval('1 + 1')",
        "result = getattr(1, '__class__')",
    ):
        blocked = dynamic_codemode.run_code_mode(script, approve=True)
        assert blocked["ok"] is False, script
        assert "not allowed" in (blocked["error"] or "").lower(), script

    monkeypatch.setenv("BRIDGE_READ_ONLY", "true")
    read_only = dynamic_codemode.run_code_mode("result = 1", approve=True)
    assert read_only["ok"] is False
    assert "read-only" in (read_only["error"] or "").lower()

    monkeypatch.setenv("BRIDGE_READ_ONLY", "false")
    timed = dynamic_codemode.run_code_mode("while True:\n    pass", timeout_sec=1, approve=True)
    assert timed["ok"] is False
    assert "timed out" in (timed["error"] or "").lower()


# -- protocol extensions: tasks, widgets, skills -----------------------------


def test_task_lifecycle_gate_and_cancel(ws: Path, monkeypatch: pytest.MonkeyPatch):
    submitted = protocol_tools.task_submit(
        "json_repair", {"raw_text": '{"x": 2}'}, label="test", approve=True
    )
    assert submitted["ok"] is True
    task_id = submitted["data"]["task_id"]
    deadline = time.monotonic() + 5.0
    status = None
    while time.monotonic() < deadline:
        current = protocol_tools.task_status(task_id)
        assert current["ok"] is True
        status = current["data"]
        if status["status"] in {"completed", "failed", "cancelled"}:
            break
        time.sleep(0.02)
    assert status is not None and status["status"] == "completed"
    result = protocol_tools.task_result(task_id)
    assert result["ok"] is True
    assert result["data"]["result"]["ok"] is True
    assert result["data"]["result"]["data"]["parsed"] == {"x": 2}
    audit_tools = {
        json.loads(line)["tool"]
        for line in (ws / "data" / "bridge_audit.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    assert {"task_submit", "json_repair"} <= audit_tools
    listed = protocol_tools.task_status(include_completed=True)
    assert listed["ok"] is True
    assert any(item["task_id"] == task_id for item in listed["data"]["tasks"])

    no_approval = protocol_tools.task_submit(
        "create_or_overwrite_file",
        {"file_path": "app/task.txt", "content": "no"},
        approve=True,
    )
    assert no_approval["ok"] is False
    assert "approve=true" in (no_approval["error"] or "").lower()

    # A slow synthetic target verifies cancellation of a running queued worker.
    release = threading.Event()

    def slow_target() -> dict[str, Any]:
        release.wait(2.0)
        return {"ok": True, "data": {"done": True}, "error": None, "truncated": False, "duration_ms": 0}

    TOOL_REGISTRY["_test_slow_task"] = {
        "name": "_test_slow_task",
        "func": slow_target,
        "tier": "read",
        "module": "test",
        "tags": [],
        "summary": "slow test target",
        "docstring": "",
        "input_schema": {"type": "object", "properties": {}},
    }
    try:
        slow = protocol_tools.task_submit("_test_slow_task", {}, approve=True)
        assert slow["ok"] is True
        cancel = protocol_tools.task_cancel(slow["data"]["task_id"], approve=True)
        assert cancel["ok"] is True
        assert cancel["data"]["status"] == "cancelled"
    finally:
        release.set()
        TOOL_REGISTRY.pop("_test_slow_task", None)

    monkeypatch.setenv("BRIDGE_READ_ONLY", "true")
    blocked = protocol_tools.task_submit("json_repair", {"raw_text": "{}"}, approve=True)
    assert blocked["ok"] is False
    assert "read-only" in (blocked["error"] or "").lower()


def test_ui_widget_sanitization(ws: Path):
    emitted = protocol_tools.ui_emit_widget(
        "table",
        "<b>Title</b>",
        {
            "columns": ["name"],
            "rows": [{"name": "<script>alert(1)</script>", "href": "javascript:alert(1)"}],
        },
    )
    assert emitted["ok"] is True
    descriptor = emitted["data"]
    assert descriptor["extension"] == "io.modelcontextprotocol/ui"
    assert descriptor["type"] == "io.modelcontextprotocol/ui"
    assert descriptor["widget_type"] == "table"
    serialized = json.dumps(descriptor)
    assert "<script>" not in serialized
    assert "javascript:" not in serialized
    assert "&lt;script&gt;" in serialized

    for invalid in ("unknown", "diff_viewer", "diff_viewer"):
        if invalid == "unknown":
            assert protocol_tools.ui_emit_widget(invalid, "T", {})["ok"] is False
    assert protocol_tools.ui_emit_widget("table", "", {})["ok"] is False
    assert protocol_tools.ui_emit_widget("table", "T", "not-json")["ok"] is False


def test_skills_list_read_and_traversal(ws: Path):
    skill_dir = ws / ".mcp_skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Demo playbook\n---\n# Demo\nUse local tests.\n",
        encoding="utf-8",
    )
    (skill_dir / "notes.md").write_text("helper asset", encoding="utf-8")
    (skill_dir / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (ws / ".mcp_skills" / "escape-link").symlink_to(ws / "outside.txt")

    listed = protocol_tools.skills_list()
    assert listed["ok"] is True
    names = [item["name"] for item in listed["data"]["skills"]]
    assert "demo" in names
    assert "escape-link" not in names

    read = protocol_tools.skills_read("demo", include_assets=True)
    assert read["ok"] is True
    assert "Use local tests" in read["data"]["instructions"]
    asset_names = [asset["name"] for asset in read["data"]["assets"]]
    assert "notes.md" in asset_names
    assert ".env" not in asset_names

    traversal = protocol_tools.skills_read("../outside")
    assert traversal["ok"] is False


# -- LSP and code graph -------------------------------------------------------


_FAKE_LSP = r'''#!{python}
import json, os, sys

buf = b""

def read_msg():
    global buf
    while b"\r\n\r\n" not in buf:
        chunk = os.read(0, 65536)
        if not chunk:
            return None
        buf += chunk
    head, rest = buf.split(b"\r\n\r\n", 1)
    length = 0
    for line in head.decode("ascii", "replace").splitlines():
        if line.lower().startswith("content-length:"):
            length = int(line.split(":", 1)[1].strip())
    while len(rest) < length:
        chunk = os.read(0, 65536)
        if not chunk:
            return None
        rest += chunk
    body, buf = rest[:length], rest[length:]
    return json.loads(body.decode("utf-8"))

def send(obj):
    data = json.dumps(obj).encode("utf-8")
    os.write(1, b"Content-Length: " + str(len(data)).encode() + b"\r\n\r\n" + data)

opened_uri = ""
root_uri = ""
while True:
    msg = read_msg()
    if msg is None:
        break
    if "id" not in msg:
        if msg.get("method") == "textDocument/didOpen":
            opened_uri = msg["params"]["textDocument"]["uri"]
        if msg.get("method") == "exit":
            break
        continue
    method = msg.get("method")
    rid = msg.get("id")
    params = msg.get("params") or {}
    if method == "initialize":
        root_uri = params.get("rootUri") or ""
        send({{"jsonrpc": "2.0", "id": rid, "result": {{"capabilities": {{}}}}}})
    elif method == "workspace/symbol":
        uri = opened_uri or (root_uri + "/app/fixture.py")
        send({{"jsonrpc": "2.0", "id": rid, "result": [{{
            "name": "foo", "kind": 12, "containerName": "mod",
            "location": {{"uri": uri, "range": {{"start": {{"line": 0, "character": 0}}, "end": {{"line": 0, "character": 3}}}}}}
        }}]}})
    elif method == "textDocument/documentSymbol":
        uri = params["textDocument"]["uri"]
        send({{"jsonrpc": "2.0", "id": rid, "result": [{{
            "name": "foo", "kind": 12,
            "range": {{"start": {{"line": 0, "character": 0}}, "end": {{"line": 0, "character": 3}}}},
            "selectionRange": {{"start": {{"line": 0, "character": 0}}, "end": {{"line": 0, "character": 3}}}}
        }}]}})
    elif method == "textDocument/references":
        uri = params["textDocument"]["uri"]
        other = root_uri.rstrip("/") + "/app/other.py"
        rng = {{"start": {{"line": 0, "character": 0}}, "end": {{"line": 0, "character": 3}}}}
        send({{"jsonrpc": "2.0", "id": rid, "result": [{{"uri": uri, "range": rng}}, {{"uri": other, "range": rng}}]}})
    elif method == "textDocument/rename":
        uri = params["textDocument"]["uri"]
        send({{"jsonrpc": "2.0", "id": rid, "result": {{"changes": {{uri: [{{
            "range": {{"start": {{"line": 0, "character": 0}}, "end": {{"line": 0, "character": 3}}}},
            "newText": params["newName"]
        }}]}}}}}})
    else:
        send({{"jsonrpc": "2.0", "id": rid, "result": None}})
'''


def test_lsp_symbols_references_and_rename(ws: Path, monkeypatch: pytest.MonkeyPatch):
    bin_dir = ws / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "pyright-langserver"
    fake.write_text(
        _FAKE_LSP.replace("{python}", sys.executable).replace("{{", "{").replace("}}", "}"),
        encoding="utf-8",
    )
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    fixture = ws / "app" / "fixture.py"
    fixture.write_text("foo = 1\nprint(foo)\n", encoding="utf-8")
    (ws / "app" / "other.py").write_text("foo = 2\n", encoding="utf-8")

    symbols = lsp_tools.lsp_find_symbol("foo", file_path="app/fixture.py")
    assert symbols["ok"] is True
    assert symbols["data"]["available"] is True
    assert symbols["data"]["backend"] == "lsp"
    assert any(item["name"] == "foo" for item in symbols["data"]["symbols"])

    refs = lsp_tools.lsp_references("app/fixture.py", 1, 0)
    assert refs["ok"] is True
    assert refs["data"]["available"] is True
    assert refs["data"]["count"] == 2

    preview = lsp_tools.lsp_rename_symbol(
        "app/fixture.py", 1, 0, "bar", dry_run=True, approve=True
    )
    assert preview["ok"] is True
    assert preview["data"]["dry_run"] is True
    assert preview["data"]["applied"] is False
    assert "-foo = 1" in preview["data"]["diff"]
    assert "+bar = 1" in preview["data"]["diff"]
    assert fixture.read_text(encoding="utf-8").startswith("foo = 1")

    applied = lsp_tools.lsp_rename_symbol(
        "app/fixture.py", 1, 0, "bar", dry_run=False, approve=True
    )
    assert applied["ok"] is True
    assert applied["data"]["applied"] is True
    assert fixture.read_text(encoding="utf-8").startswith("bar = 1")

    escaped = lsp_tools.lsp_references("../outside.txt", 1, 0)
    assert escaped["ok"] is False


def test_lsp_unavailable_and_python_ast_symbol_replace(ws: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        lsp_tools,
        "_find_server",
        lambda language: (_ for _ in ()).throw(lsp_tools._LspUnavailable("none", language)),
    )
    unavailable = lsp_tools.lsp_find_symbol("hello", file_path="app/main.py")
    assert unavailable["ok"] is True
    assert unavailable["data"]["available"] is False

    target = ws / "app" / "main.py"
    replaced = lsp_tools.lsp_replace_symbol_body(
        "app/main.py", "hello", 'return "new"', approve=True
    )
    assert replaced["ok"] is True
    assert replaced["data"]["backend"] == "python_ast"
    assert replaced["data"]["changed"] is True
    assert 'return "new"' in target.read_text(encoding="utf-8")
    assert "def hello" in target.read_text(encoding="utf-8")


def test_codegraph_build_explore_callers_impact_and_cycles(ws: Path):
    (ws / "pkg").mkdir()
    (ws / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (ws / "pkg" / "a.py").write_text(
        "from pkg import b\n\ndef alpha():\n    return b.beta()\n", encoding="utf-8"
    )
    (ws / "pkg" / "b.py").write_text(
        "from pkg import a\n\ndef beta():\n    return a.alpha()\n", encoding="utf-8"
    )
    (ws / "app" / "test_a.py").write_text(
        "from pkg.a import alpha\n\ndef test_alpha():\n    assert alpha()\n", encoding="utf-8"
    )
    built = codegraph_tools.codegraph_build(".", incremental=False, approve=True)
    assert built["ok"] is True
    assert built["data"]["files_indexed"] >= 3
    assert (ws / ".mcp_state" / "codegraph.db").is_file()

    explored = codegraph_tools.codegraph_explore("alpha", depth=2)
    assert explored["ok"] is True
    assert explored["data"]["node_count"] >= 1
    assert any(node["name"] == "alpha" for node in explored["data"]["nodes"])

    callers = codegraph_tools.codegraph_callers("alpha", max_depth=3)
    assert callers["ok"] is True
    assert callers["data"]["count"] >= 1
    assert any(item["name"] == "beta" for item in callers["data"]["callers"])

    impact = codegraph_tools.codegraph_impact("alpha")
    assert impact["ok"] is True
    assert "pkg/a.py" in impact["data"]["impacted_files"]

    cycles = codegraph_tools.codegraph_import_cycles(".")
    assert cycles["ok"] is True
    assert cycles["data"]["cycles"]
    cycle_files = {cycle["files"][0] for cycle in cycles["data"]["cycles"]}
    assert "pkg/a.py" in cycle_files


# -- DAP debugger -------------------------------------------------------------


_FAKE_DAP = r'''#!{python}
import json, os, sys

def read_msg():
    length = 0
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        if line in (b"\r\n", b"\n"):
            break
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":", 1)[1].strip())
    if length <= 0:
        return None
    return json.loads(sys.stdin.buffer.read(length).decode("utf-8"))

seq = 0
program = ""

def write(obj):
    data = json.dumps(obj).encode("utf-8")
    sys.stdout.buffer.write(b"Content-Length: " + str(len(data)).encode() + b"\r\n\r\n" + data)
    sys.stdout.buffer.flush()

def respond(req, body=None, success=True):
    global seq
    seq += 1
    write({{"seq": seq, "type": "response", "request_seq": req.get("seq", req.get("id")), "success": success, "command": req.get("command"), "body": body or {{}}}})

def event(name, body=None):
    global seq
    seq += 1
    write({{"seq": seq, "type": "event", "event": name, "body": body or {{}}}})

while True:
    req = read_msg()
    if req is None:
        break
    if req.get("type") != "request":
        continue
    cmd = req.get("command")
    args = req.get("arguments") or {{}}
    if cmd == "initialize":
        respond(req, {{"capabilities": {{}}}})
    elif cmd == "launch":
        program = args.get("program") or ""
        respond(req)
    elif cmd == "configurationDone":
        respond(req)
        event("stopped", {{"threadId": 1, "reason": "entry", "allThreadsStopped": True}})
    elif cmd == "setBreakpoints":
        bps = [{{"id": index + 1, "verified": True, "line": bp.get("line"), "source": {{"path": args.get("source", {{}}).get("path")}}}} for index, bp in enumerate(args.get("breakpoints") or [])]
        respond(req, {{"breakpoints": bps}})
    elif cmd in ("continue", "next", "stepIn", "stepOut", "pause"):
        respond(req)
        event("stopped", {{"threadId": 1, "reason": "step", "allThreadsStopped": True}})
    elif cmd == "stackTrace":
        respond(req, {{"stackFrames": [{{"id": 100, "name": "main", "line": 1, "column": 1, "source": {{"path": program}}}}]}})
    elif cmd == "threads":
        respond(req, {{"threads": [{{"id": 1, "name": "main"}}]}})
    elif cmd == "scopes":
        respond(req, {{"scopes": [{{"name": "Locals", "variablesReference": 10, "expensive": False}}]}})
    elif cmd == "variables":
        respond(req, {{"variables": [{{"name": "x", "value": "42", "type": "int", "variablesReference": 0}}]}})
    elif cmd == "evaluate":
        respond(req, {{"result": "42", "type": "int", "variablesReference": 0}})
    elif cmd == "disconnect":
        respond(req)
        break
    else:
        respond(req)
'''


def test_dap_session_lifecycle_with_fake_adapter(
    ws: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    adapter = tmp_path / "fake_dap.py"
    adapter.write_text(
        _FAKE_DAP.replace("{python}", sys.executable).replace("{{", "{").replace("}}", "}"),
        encoding="utf-8",
    )
    adapter.chmod(adapter.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(
        dap_tools,
        "_resolve_adapter",
        lambda name, program: {
            "adapter_id": "debugpy",
            "kind": "stdio",
            "argv": [sys.executable, "-u", str(adapter)],
            "label": "fake-dap",
        },
    )
    launched = dap_tools.dap_launch(
        "debugpy", "app/program.py", cwd=".", stop_on_entry=True, approve=True
    )
    assert launched["ok"] is True, launched
    session_id = launched["data"]["session_id"]
    assert launched["data"]["stopped"] is True
    assert launched["data"]["thread_id"] == 1

    bp = dap_tools.dap_set_breakpoint(
        session_id, "app/program.py", [1], condition="x == 1", approve=True
    )
    assert bp["ok"] is True
    assert bp["data"]["verified_lines"] == [1]

    stepped = dap_tools.dap_step(session_id, "next", approve=True)
    assert stepped["ok"] is True
    assert stepped["data"]["stopped"] is True
    assert stepped["data"]["frame"]["source_line"] == "x = 1"

    evaluated = dap_tools.dap_eval(session_id, "x", approve=True)
    assert evaluated["ok"] is True
    assert evaluated["data"]["result"] == "42"

    inspected = dap_tools.dap_inspect_vars(session_id)
    assert inspected["ok"] is True
    assert inspected["data"]["frames"][0]["name"] == "main"
    assert inspected["data"]["scopes"][0]["variables"][0]["name"] == "x"

    terminated = dap_tools.dap_terminate(session_id, approve=True)
    assert terminated["ok"] is True
    assert terminated["data"]["terminated"] is True

    traversal = dap_tools.dap_launch("debugpy", "../outside.txt", approve=True)
    assert traversal["ok"] is False


def test_dap_missing_adapter_and_invalid_session(
    ws: Path, monkeypatch: pytest.MonkeyPatch
):
    import importlib.util

    original = importlib.util.find_spec

    def no_debugpy(name: str, *args: Any, **kwargs: Any):
        if name == "debugpy":
            return None
        return original(name, *args, **kwargs)

    monkeypatch.setattr(importlib.util, "find_spec", no_debugpy)
    missing = dap_tools.dap_launch("debugpy", "app/program.py", approve=True)
    assert missing["ok"] is False
    assert "not installed" in (missing["error"] or "").lower()
    invalid = dap_tools.dap_inspect_vars("does-not-exist")
    assert invalid["ok"] is False


# -- security scanners --------------------------------------------------------


def test_secret_scan_detects_and_redacts_fake_credentials(ws: Path):
    aws = "AKIA" + "ABCDEFGHIJKLMNOP"
    github = "ghp_" + "A1B2C3D4E5F6G7H8I9J0K1L2M3N4O5P6Q7R8"
    google = "AIza" + "SyA1b2C3d4E5f6G7h8I9j0K1l2m3n4o5p6"
    generic = "Zx9Qw8Er7Ty6Ui5Op4As3Df2"
    fixture = ws / "app" / "secrets.txt"
    fixture.write_text(
        "\n".join(
            [
                f"aws = {aws}",
                f"github = {github}",
                f"google_api_key = {google}",
                f"api_key = {generic}",
                "-----BEGIN RSA PRIVATE KEY-----",
                "password = example_placeholder_value",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    result = security_scan_tools.secret_scan("app", max_findings=50)
    assert result["ok"] is True
    assert result["data"]["available"] is True
    serialized = json.dumps(result)
    for secret in (aws, github, google, generic):
        assert secret not in serialized
    findings = result["data"]["findings"]
    assert findings
    rules = {finding["rule_id"] for finding in findings}
    assert "aws-access-key" in rules
    assert "github-pat" in rules
    assert "google-api-key" in rules
    assert "private-key" in rules
    assert all("redacted_secret" in finding for finding in findings)
    assert all(finding["redacted_secret"] != secret for finding in findings for secret in (aws, github, google, generic))

    escaped = security_scan_tools.secret_scan("../outside")
    assert escaped["ok"] is False


def test_sast_and_dependency_scanners_normalize_mocked_output(
    ws: Path, monkeypatch: pytest.MonkeyPatch
):
    (ws / "app" / "bad.py").write_text("import subprocess\nsubprocess.run(cmd, shell=True)\n", encoding="utf-8")
    (ws / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    sarif = {
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "rules": [
                            {
                                "id": "python.lang.security.audit.subprocess-shell-true",
                                "properties": {"tags": ["CWE-78: OS Command Injection"], "security-severity": "8.1"},
                            }
                        ]
                    }
                },
                "results": [
                    {
                        "ruleId": "python.lang.security.audit.subprocess-shell-true",
                        "level": "error",
                        "message": {"text": "shell=True is dangerous"},
                        "locations": [
                            {"physicalLocation": {"artifactLocation": {"uri": "app/bad.py"}, "region": {"startLine": 2}}}
                        ],
                    }
                ],
            }
        ],
    }
    trivy = {
        "Results": [
            {
                "Target": "pyproject.toml",
                "Vulnerabilities": [
                    {
                        "VulnerabilityID": "CVE-2099-0001",
                        "PkgName": "demo-lib",
                        "InstalledVersion": "1.0.0",
                        "FixedVersion": "1.0.1",
                        "Severity": "HIGH",
                        "Title": "Demo issue",
                    }
                ],
            }
        ]
    }
    calls: list[str] = []

    def fake_run(argv: list[str], **kwargs: Any) -> dict[str, Any]:
        calls.append(argv[0])
        if argv[0] == "semgrep":
            return {"exit_code": 0, "stdout": json.dumps(sarif), "stderr": "", "truncated": False, "missing": False, "timed_out": False}
        if argv[0] in {"bandit", "pip-audit"}:
            return {"exit_code": 1, "stdout": "", "stderr": "not found", "truncated": False, "missing": True, "timed_out": False}
        if argv[0] == "trivy":
            return {"exit_code": 0, "stdout": json.dumps(trivy), "stderr": "", "truncated": False, "missing": False, "timed_out": False}
        return {"exit_code": 0, "stdout": "{}", "stderr": "", "truncated": False, "missing": False, "timed_out": False}

    monkeypatch.setattr(security_scan_tools.shutil, "which", lambda name: f"/usr/bin/{name}" if name in {"semgrep", "trivy"} else None)
    monkeypatch.setattr(security_scan_tools, "run_command", fake_run)

    sast = security_scan_tools.sast_scan("app", scanner="semgrep", severity_min="high")
    assert sast["ok"] is True
    assert sast["data"]["available"] is True
    assert sast["data"]["count"] == 1
    finding = sast["data"]["findings"][0]
    assert finding["rule_id"] == "python.lang.security.audit.subprocess-shell-true"
    assert finding["severity"] == "high"
    assert finding["file"] == "app/bad.py"
    assert finding["line"] == 2
    assert finding["cwe"] == "CWE-78"

    dependencies = security_scan_tools.dependency_cve_scan(".", ecosystem="auto")
    assert dependencies["ok"] is True
    assert dependencies["data"]["available"] is True
    cve = dependencies["data"]["findings"][0]
    assert cve["cve"] == "CVE-2099-0001"
    assert cve["package"] == "demo-lib"
    assert cve["severity"] == "high"
    assert "semgrep" in calls and "trivy" in calls


def test_scanners_degrade_gracefully_when_tools_are_missing(
    ws: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(security_scan_tools.shutil, "which", lambda name: None)
    sast = security_scan_tools.sast_scan(".", scanner="auto")
    assert sast["ok"] is True
    assert sast["data"]["available"] is False
    deps = security_scan_tools.dependency_cve_scan(".", ecosystem="auto")
    assert deps["ok"] is True
    assert deps["data"]["available"] is False


# -- Wayland, CDP and Blender -------------------------------------------------


def test_wayland_isolation_and_graceful_degradation(
    ws: Path, monkeypatch: pytest.MonkeyPatch
):
    runtime = ws / ".mcp_state" / "wayland" / "test"
    monkeypatch.setenv("WAYLAND_DISPLAY", "host-wayland-0")
    monkeypatch.setenv("DISPLAY", ":99")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/1000/bus")
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    env = wayland_gui_tools._isolated_env(runtime, "wayland-test")
    assert env["WAYLAND_DISPLAY"] == "wayland-test"
    assert env["XDG_RUNTIME_DIR"] == str(runtime)
    assert "DISPLAY" not in env
    assert "DBUS_SESSION_BUS_ADDRESS" not in env
    assert env["DBUS_STARTER_ADDRESS"] not in {os.environ["DBUS_SESSION_BUS_ADDRESS"], ""} if "DBUS_STARTER_ADDRESS" in env else True

    monkeypatch.setattr(wayland_gui_tools, "_find_tool", lambda *names: None)
    degraded = wayland_gui_tools.gui_launch("true", cwd=".", approve=True)
    assert degraded["ok"] is True
    assert degraded["data"]["available"] is False
    assert "compositor" in degraded["data"]["reason"]

    with pytest.raises(ToolError):
        wayland_gui_tools._validate_command("../outside", None)
    blocked = wayland_gui_tools.gui_launch("../outside", approve=True)
    assert blocked["ok"] is True and blocked["data"]["available"] is False


class _MockCDPServer:
    """Tiny HTTP /json/list plus RFC6455 CDP responder on loopback."""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.sock.listen(5)
        self.running = True
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while self.running:
            try:
                conn, _addr = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        try:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                data += chunk
            head, extra = data.split(b"\r\n\r\n", 1)
            lines = head.decode("iso-8859-1").split("\r\n")
            path = lines[0].split(" ")[1]
            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            if path == "/json/list":
                target = {
                    "id": "1",
                    "type": "page",
                    "title": "Mock",
                    "url": "http://127.0.0.1/",
                    "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}/devtools/page/1",
                }
                body = json.dumps([target]).encode()
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                    + str(len(body)).encode()
                    + b"\r\nConnection: close\r\n\r\n"
                    + body
                )
                return
            key = headers.get("sec-websocket-key", "")
            accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            conn.sendall(
                b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: "
                + accept.encode()
                + b"\r\n\r\n"
            )
            buf = bytearray(extra)

            def read_exact(n: int) -> bytes:
                while len(buf) < n:
                    chunk = conn.recv(4096)
                    if not chunk:
                        raise EOFError
                    buf.extend(chunk)
                out = bytes(buf[:n])
                del buf[:n]
                return out

            def send_text(obj: dict[str, Any]) -> None:
                payload = json.dumps(obj).encode()
                header = bytearray([0x81])
                if len(payload) < 126:
                    header.append(len(payload))
                elif len(payload) < 65536:
                    header.append(126)
                    header.extend(struct.pack("!H", len(payload)))
                else:
                    header.append(127)
                    header.extend(struct.pack("!Q", len(payload)))
                conn.sendall(bytes(header) + payload)

            while True:
                first, second = read_exact(2)
                opcode = first & 0x0F
                masked = bool(second & 0x80)
                length = second & 0x7F
                if length == 126:
                    length = struct.unpack("!H", read_exact(2))[0]
                elif length == 127:
                    length = struct.unpack("!Q", read_exact(8))[0]
                mask = read_exact(4) if masked else b""
                payload = read_exact(length) if length else b""
                if masked:
                    payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
                if opcode == 0x8:
                    return
                if opcode != 0x1:
                    continue
                msg = json.loads(payload.decode())
                method = msg.get("method")
                rid = msg.get("id")
                if method == "Tracing.start":
                    send_text({"id": rid, "result": {}})
                    send_text({"method": "Tracing.dataCollected", "params": {"value": [
                        {"ph": "X", "name": "thread_name", "tid": 1, "args": {"name": "CrRendererMain"}},
                        {"ph": "X", "name": "RunTask", "tid": 1, "ts": 0, "dur": 80000},
                        {"ph": "X", "name": "DrawFrame", "tid": 1, "ts": 0, "dur": 16000},
                        {"ph": "X", "name": "Layout", "tid": 1, "ts": 0, "dur": 3000},
                    ]}})
                elif method == "Tracing.end":
                    send_text({"id": rid, "result": {}})
                    send_text({"method": "Tracing.tracingComplete"})
                elif method == "Performance.getMetrics":
                    send_text({"id": rid, "result": {"metrics": [
                        {"name": "JSHeapUsedSize", "value": 1024},
                        {"name": "JSHeapTotalSize", "value": 4096},
                    ]}})
                elif method == "Runtime.getHeapUsage":
                    send_text({"id": rid, "result": {"usedSize": 1024, "totalSize": 4096}})
                elif method == "Memory.getDOMCounters":
                    send_text({"id": rid, "result": {"documents": 1, "nodes": 12, "jsEventListeners": 3}})
                elif method == "DOM.getDocument":
                    send_text({"id": rid, "result": {"root": {"nodeId": 1}}})
                elif method == "DOM.querySelector":
                    send_text({"id": rid, "result": {"nodeId": 2}})
                elif method == "CSS.getComputedStyleForNode":
                    send_text({"id": rid, "result": {"computedStyle": [
                        {"name": "display", "value": "block"},
                        {"name": "color", "value": "rgb(0, 0, 0)"},
                    ]}})
                elif method == "DOM.getBoxModel":
                    send_text({"id": rid, "result": {"model": {
                        "content": [0, 0, 100, 0, 100, 50, 0, 50],
                        "padding": [0, 0, 100, 0, 100, 50, 0, 50],
                        "border": [0, 0, 100, 0, 100, 50, 0, 50],
                        "margin": [0, 0, 100, 0, 100, 50, 0, 50],
                    }}})
                else:
                    send_text({"id": rid, "result": {}})
        except Exception:
            return
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def close(self) -> None:
        self.running = False
        try:
            self.sock.close()
        except OSError:
            pass


def test_cdp_mock_server_ssrf_and_tools(ws: Path, monkeypatch: pytest.MonkeyPatch):
    for endpoint in ("http://8.8.8.8:9222", "http://169.254.169.254:9222", "http://user:pass@127.0.0.1:9222"):
        blocked = cdp_tools.cdp_heap_snapshot(endpoint)
        assert blocked["ok"] is False
        assert "SSRF" in (blocked["error"] or "") or "credentials" in (blocked["error"] or "").lower()
    with pytest.raises(cdp_tools.ToolError):
        cdp_tools._validate_ws_url("ws://example.com:9222")

    assert cdp_tools.cdp_heap_snapshot("http://127.0.0.1:9222")["ok"] is False
    server = _MockCDPServer()
    try:
        endpoint = f"http://127.0.0.1:{server.port}"
        heap = cdp_tools.cdp_heap_snapshot(endpoint)
        assert heap["ok"] is True, heap
        assert heap["data"]["heap_used_bytes"] == 1024
        assert heap["data"]["dom"]["nodes"] == 12

        css = cdp_tools.cdp_css_inspect("body", endpoint)
        assert css["ok"] is True, css
        assert css["data"]["bounding_box"] == {"x": 0.0, "y": 0.0, "width": 100.0, "height": 50.0}
        assert css["data"]["key_styles"]["display"] == "block"

        trace = cdp_tools.cdp_perf_trace(endpoint, duration_sec=0.1, approve=True)
        assert trace["ok"] is True, trace
        assert trace["data"]["event_count"] == 4
        assert trace["data"]["summary"]["long_tasks"]["count"] == 1
        assert (ws / trace["data"]["path"]).is_file()
    finally:
        server.close()


def test_blender_missing_and_path_containment(ws: Path, monkeypatch: pytest.MonkeyPatch):
    scene = ws / "app" / "scene.blend"
    scene.write_bytes(b"BLENDER")
    monkeypatch.setattr(blender_tools, "_find_blender", lambda: None)
    inspect = blender_tools.blender_inspect_scene("app/scene.blend")
    assert inspect["ok"] is True
    assert inspect["data"]["available"] is False
    run = blender_tools.blender_run_bpy("app/scene.blend", "result = {'x': 1}", approve=True)
    assert run["ok"] is True
    assert run["data"]["available"] is False
    traversal = blender_tools.blender_inspect_scene("../outside.txt")
    assert traversal["ok"] is False
    save_escape = blender_tools.blender_run_bpy(
        "app/scene.blend", "result = {}", save_output_path="../escape.blend", approve=True
    )
    assert save_escape["ok"] is False


# -- knowledge graph, versioned docs and JSON repair --------------------------


def test_knowledge_graph_multi_hop_and_path(ws: Path):
    e1 = knowledge_graph_tools.graph_add_entity(
        "service-a", "service", ["runs on host-1"], {"env": "prod"}, approve=True
    )
    assert e1["ok"] is True
    assert e1["data"]["created"] is True
    duplicate = knowledge_graph_tools.graph_add_entity(
        "service-a", "service", ["runs on host-1", "listens on 8080"], approve=True
    )
    assert duplicate["ok"] is True
    assert duplicate["data"]["added_observations"] == 1
    for name, kind, obs in (
        ("host-1", "host", ["Ubuntu 24.04"]),
        ("database", "service", ["PostgreSQL"]),
    ):
        assert knowledge_graph_tools.graph_add_entity(name, kind, obs, approve=True)["ok"] is True
    assert knowledge_graph_tools.graph_link("service-a", "depends_on", "database", weight=2.5, approve=True)["ok"] is True
    assert knowledge_graph_tools.graph_link("service-a", "deployed_on", "host-1", approve=True)["ok"] is True

    neighbors = knowledge_graph_tools.graph_query_neighbors("service-a", depth=2, limit=20)
    assert neighbors["ok"] is True
    assert neighbors["data"]["result_count"] >= 3
    names = {item["name"] for item in neighbors["data"]["entities"]}
    assert {"service-a", "host-1", "database"} <= names
    filtered = knowledge_graph_tools.graph_query_neighbors("service-a", relation_filter="depends_on")
    assert filtered["ok"] is True
    assert all(edge["relation"] == "depends_on" for edge in filtered["data"]["relations"])

    two_hop = knowledge_graph_tools.graph_find_path("service-a", "database", max_hops=2)
    assert two_hop["ok"] is True
    assert two_hop["data"]["found"] is True
    assert two_hop["data"]["hops"] == 1
    reverse = knowledge_graph_tools.graph_find_path("database", "service-a")
    assert reverse["ok"] is True
    assert reverse["data"]["found"] is False

    searched = knowledge_graph_tools.graph_query_neighbors("Ubuntu")
    assert searched["ok"] is True
    assert any(item["name"] == "host-1" for item in searched["data"]["entities"])


def test_versioned_docs_resolution_cache_and_url_guards(ws: Path):
    (ws / "pyproject.toml").write_text(
        '[project]\nname = "demo"\ndependencies = ["requests==2.32.3"]\n', encoding="utf-8"
    )
    (ws / "package.json").write_text(
        json.dumps({"dependencies": {"left-pad": "1.3.0"}}), encoding="utf-8"
    )
    (ws / "Cargo.toml").write_text(
        '[package]\nname = "demo"\n\n[dependencies]\nserde = "=1.0.200"\n', encoding="utf-8"
    )
    resolved = versioned_docs_tools.docs_resolve_library("requests", ".")
    assert resolved["ok"] is True
    assert resolved["data"]["resolved"] is True
    assert resolved["data"]["version"] == "2.32.3"
    assert resolved["data"]["ecosystem"] == "python"
    assert resolved["data"]["source_url"].startswith("https://")
    assert resolved["data"]["evidence"]

    npm_resolved = versioned_docs_tools.docs_resolve_library("left-pad", ".")
    assert npm_resolved["ok"] is True
    assert npm_resolved["data"]["version"] == "1.3.0"
    assert npm_resolved["data"]["ecosystem"] == "npm"

    cargo_resolved = versioned_docs_tools.docs_resolve_library("serde", ".")
    assert cargo_resolved["ok"] is True
    assert cargo_resolved["data"]["version"] == "1.0.200"
    assert cargo_resolved["data"]["ecosystem"] == "cargo"

    cache_only = versioned_docs_tools.docs_fetch_versioned(
        "requests", "timeouts", version="2.32.3", cache_only=True
    )
    assert cache_only["ok"] is True
    assert cache_only["data"]["found"] is False
    assert cache_only["data"]["cached"] is False

    # Seed the cache through a mocked public fetch; no network is used.
    def fake_fetch(url: str) -> str:
        return "# Requests Docs\nUse timeouts=(3, 10) for connection and read timeouts.\n"

    cs = versioned_docs_tools.docs_fetch_versioned.__wrapped__  # type: ignore[attr-defined]
    assert callable(cs)
    # The decorated tool calls _fetch_public_text inside the module.
    import bridge.tools.versioned_docs_tools as vdt

    original = vdt._fetch_public_text
    vdt._fetch_public_text = fake_fetch
    try:
        fetched = versioned_docs_tools.docs_fetch_versioned(
            "requests", "timeouts", version="2.32.3", max_chars=500
        )
        assert fetched["ok"] is True, fetched
        assert fetched["data"]["found"] is True
        assert fetched["data"]["cached"] is False
        assert "timeouts" in fetched["data"]["content"]
        cached = versioned_docs_tools.docs_fetch_versioned(
            "requests", "timeouts", version="2.32.3", cache_only=True, max_chars=500
        )
        assert cached["ok"] is True
        assert cached["data"]["cached"] is True
        assert "timeouts" in cached["data"]["content"]
    finally:
        vdt._fetch_public_text = original

    for bad in ("http://127.0.0.1/docs", "http://169.254.169.254/latest", "file:///etc/passwd", "https://user:pass@example.com/x"):
        with pytest.raises(versioned_docs_tools.ToolError):
            versioned_docs_tools._validate_public_doc_url(bad)
    unresolved = versioned_docs_tools.docs_resolve_library("not-pinned-anywhere", ".")
    assert unresolved["ok"] is True
    assert unresolved["data"]["resolved"] is False
    escaped = versioned_docs_tools.docs_resolve_library("requests", "../outside")
    assert escaped["ok"] is False


def test_json_repair_edge_cases(ws: Path):
    fenced = resilience_tools.json_repair(
        '```json\n{"a": True, "b": [1, 2,], "c": \'text\',}\n```', mode="json"
    )
    assert fenced["ok"] is True
    assert fenced["data"]["parsed"] == {"a": True, "b": [1, 2], "c": "text"}
    assert fenced["data"]["repairs"]

    truncated = resilience_tools.json_repair('{"outer": {"inner": "cut off', mode="json")
    assert truncated["ok"] is True
    assert truncated["data"]["parsed"]["outer"]["inner"] == "cut off"

    unquoted = resilience_tools.json_repair("{key: 'value', flag: False, missing: None}", mode="json")
    assert unquoted["ok"] is True
    assert unquoted["data"]["parsed"] == {"key": "value", "flag": False, "missing": None}

    mixed = resilience_tools.json_repair(
        '2026-01-01 INFO start\n{"a": 1,}\nplain log line\n{"b": [2, 3]}\n', mode="jsonl"
    )
    assert mixed["ok"] is True
    assert mixed["data"]["count"] == 2
    assert len(mixed["data"]["skipped_lines"]) == 2

    auto = resilience_tools.json_repair('log: {"x": "https://example.com/a//b"}\n', mode="auto")
    assert auto["ok"] is True
    assert auto["data"]["parsed"] == [{"x": "https://example.com/a//b"}]

    empty = resilience_tools.json_repair("   ")
    assert empty["ok"] is False
    bad = resilience_tools.json_repair('{"a": 1}', mode="bogus")
    assert bad["ok"] is False
