"""Contract tests for the modular tool suites (unit + integration, no network)."""

from __future__ import annotations

import json
import os
import shutil
import socket
import sqlite3
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bridge.server import READ_ONLY_TOOLS, SUPPORTED_TOOLS, WRITE_TOOLS, build_server  # noqa: E402
from bridge.tools import (  # noqa: E402
    TOOL_SPECS,
    TOOL_TIERS,
    get_tool_manifest,
    register_all_tools,
)
from bridge.tools import code_intel, data_web_tools, exec_tools, git_tools, swarm_tools, sys_tools  # noqa: E402
from bridge.tools._common import (  # noqa: E402
    ToolError,
    resolve_workspace_path,
    run_command,
    tool_policy,
)
from bridge.workspace import BridgeError, Workspace  # noqa: E402

GIT = shutil.which("git")


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    app = ws / "app"
    (app / "tests").mkdir(parents=True)
    (app / "main.py").write_text(
        "class Greeter:\n"
        "    def greet(self, name: str) -> str:\n"
        "        return f'hi {name}'\n\n"
        "def add(a: int, b: int) -> int:\n"
        "    return a + b\n",
        encoding="utf-8",
    )
    (app / "tests" / "test_ok.py").write_text(
        "def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8"
    )
    (app / "script.js").write_text(
        "class Widget {\n  render(x) {\n    return x;\n  }\n}\n"
        "function helper(a) {\n  return a;\n}\nconst arrow = (x) => x + 1;\n",
        encoding="utf-8",
    )
    (app / "index.html").write_text(
        "<!doctype html><html><body><h1>Title</h1>"
        "<script>function boot(){ return 1; }</script></body></html>\n",
        encoding="utf-8",
    )
    (ws / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("outside\n", encoding="utf-8")
    return ws


def _env(root: Path, *, read_only: bool) -> dict[str, str]:
    return {
        "BRIDGE_WORKSPACE": str(root),
        "BRIDGE_READ_ONLY": "true" if read_only else "false",
        "BRIDGE_KILL_SWITCH": "false",
        "BRIDGE_DATA_DIR": str(root / "data"),
    }


@pytest.fixture()
def unlocked(root: Path, monkeypatch: pytest.MonkeyPatch):
    for key, value in _env(root, read_only=False).items():
        monkeypatch.setenv(key, value)
    return root


@pytest.fixture()
def locked(root: Path, monkeypatch: pytest.MonkeyPatch):
    for key, value in _env(root, read_only=True).items():
        monkeypatch.setenv(key, value)
    return root


def _git(repo: Path, *args: str) -> str:
    import subprocess

    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
    result = subprocess.run(
        [GIT or "git", *args], cwd=repo, env=env, capture_output=True, text=True, check=True
    )
    return result.stdout


@pytest.fixture()
def repo(root: Path) -> Path:
    if not GIT:
        pytest.skip("git is not installed")
    repo_dir = root / "repo"
    repo_dir.mkdir()
    (repo_dir / "a.txt").write_text("one\n", encoding="utf-8")
    _git(repo_dir, "init", "-q")
    _git(repo_dir, "add", "a.txt")
    _git(repo_dir, "commit", "-qm", "init")
    return repo_dir


class _Handler(BaseHTTPRequestHandler):
    routes: dict[str, tuple[int, str, bytes]] = {}

    def do_GET(self):  # noqa: N802
        status, content_type, body = self.routes.get(self.path, (404, "text/plain", b"no"))
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self.server.received = json.loads(body.decode("utf-8"))  # type: ignore[attr-defined]
        status, content_type, reply = self.routes.get(self.path, (404, "text/plain", b"no"))
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *args):  # noqa: ANN002
        pass


@pytest.fixture()
def http_server():
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


# -- manifest / registration / response envelope -----------------------------


def test_manifest_covers_every_required_tool_and_tier():
    expected = {
        "git_status": "read",
        "git_diff": "read",
        "git_log": "read",
        "git_blame": "read",
        "git_branch_create": "write",
        "git_worktree_add": "write",
        "git_worktree_remove": "write",
        "git_stage_and_commit": "write",
        "git_show": "read",
        "git_stash_or_restore": "write",
        "run_pytest": "exec",
        "run_linter": "exec",
        "run_allowlisted_cmd": "exec",
        "run_tests": "exec",
        "run_linter_and_typecheck": "exec",
        "run_build": "exec",
        "ripgrep_search": "read",
        "ast_outline": "read",
        "patch_file": "write",
        "find_files": "read",
        "find_symbol_references": "read",
        "dependency_map": "read",
        "gpu_telemetry": "read",
        "tailscale_status": "read",
        "port_and_process_check": "read",
        "read_process_logs": "read",
        "start_background_process": "exec",
        "stop_background_process": "exec",
        "list_local_models": "read",
        "delegate_to_worker": "exec",
        "memory_search": "read",
        "sqlite_query": "read",
        "fetch_url_markdown": "read",
        "memory_upsert": "write",
        "scratchpad_search": "read",
        "sqlite_inspect": "read",
        "scratchpad_upsert": "write",
        "read_file_lines": "read",
        "replace_exact_block": "write",
        "patch_line_range": "write",
        "apply_unified_diff": "write",
        "create_or_overwrite_file": "write",
        "move_or_delete_file": "write",
        "browser_screenshot": "write",
        "browser_dom_snapshot": "read",
        "browser_console_and_network_audit": "exec",
        "mcp_list_upstream_servers": "read",
        "mcp_search_and_call": "exec",
        "doc_index_build": "write",
        "doc_search": "read",
        "service_status_and_logs": "read",
        "service_restart_allowlisted": "exec",
        "remote_peer_probe": "read",
        "remote_workspace_sync": "write",
        "env_and_toolchain_audit": "read",
        "dependency_tree_and_outdated": "read",
        "inspect_asset_metadata": "read",
        "serial_and_usb_devices": "read",
    }
    # Legacy tools keep their original tiers; the manifest also covers newer suites.
    assert expected.items() <= TOOL_TIERS.items()
    manifest_path = Path(__file__).resolve().parents[1] / "src" / "bridge" / "tools" / "manifest.json"
    manifest = get_tool_manifest()
    assert manifest == json.loads(manifest_path.read_text(encoding="utf-8"))
    assert len(manifest) == len(TOOL_TIERS)
    assert len(manifest) >= 104
    assert {item["name"] for item in manifest} == set(TOOL_TIERS)
    for item in manifest:
        assert item["module"] and item["description"]
    for spec in TOOL_SPECS:
        assert spec.fn.__bridge_tier__ == spec.tier


def test_new_tools_are_part_of_server_surface():
    for name, tier in TOOL_TIERS.items():
        assert name in SUPPORTED_TOOLS
        if tier == "read":
            assert name in READ_ONLY_TOOLS
            assert name not in WRITE_TOOLS
        else:
            assert name in WRITE_TOOLS
            assert name not in READ_ONLY_TOOLS


def test_read_only_server_registers_no_write_or_exec_tools(
    root: Path, monkeypatch: pytest.MonkeyPatch
):
    import asyncio

    monkeypatch.setenv("MCP_TOOL_EXPOSURE_MODE", "full")
    ws = Workspace(root=root, read_only=True, kill_switch=False, write_allow=("app",))
    server = build_server(ws, include_write_tools=False)
    names = {tool.name for tool in asyncio.run(server.list_tools())}
    for name, tier in TOOL_TIERS.items():
        if tier == "read":
            assert name in names
        else:
            assert name not in names


def test_structured_envelope_shape(unlocked: Path):
    result = sys_tools.port_and_process_check(1)
    assert set(result) == {"ok", "data", "error", "truncated", "duration_ms"}
    assert result["ok"] is True
    assert isinstance(result["duration_ms"], int)
    assert result["error"] is None
    assert result["truncated"] is False


@pytest.mark.parametrize(
    "name,tier",
    [(spec.name, spec.tier) for spec in TOOL_SPECS if spec.tier in {"write", "exec"}],
)
def test_write_and_exec_tools_fail_closed_in_read_only_mode(locked: Path, name: str, tier: str):
    fn = next(spec.fn for spec in TOOL_SPECS if spec.name == name)
    result = fn()
    assert result["ok"] is False
    assert "read-only" in (result["error"] or "").lower()
    assert tier in {"write", "exec"}


def test_kill_switch_blocks_every_tool(root: Path, monkeypatch: pytest.MonkeyPatch):
    for key, value in _env(root, read_only=False).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("BRIDGE_KILL_SWITCH", "true")
    for spec in TOOL_SPECS:
        result = spec.fn()
        assert result["ok"] is False, spec.name
        assert "kill switch" in (result["error"] or "").lower(), spec.name


@pytest.mark.parametrize(
    "name,tier",
    [(spec.name, spec.tier) for spec in TOOL_SPECS if spec.tier in {"write", "exec"}],
)
def test_modular_write_and_exec_tools_require_approval(unlocked: Path, name: str, tier: str):
    fn = next(spec.fn for spec in TOOL_SPECS if spec.name == name)
    result = fn()
    assert result["ok"] is False, result
    assert "approve=true" in (result["error"] or "").lower(), result


def test_secret_directories_and_private_key_files_are_denied(unlocked: Path):
    secrets_dir = unlocked / ".secrets"
    secrets_dir.mkdir()
    (secrets_dir / "bridge-http.env").write_text("BRIDGE_HTTP_OWNER_SECRET=x\n", encoding="utf-8")
    (unlocked / "data").mkdir(exist_ok=True)
    (unlocked / "data" / "bridge_oauth.json").write_text("{}", encoding="utf-8")
    ws = Workspace(root=unlocked, read_only=True, kill_switch=False, write_allow=("app",))
    for path in (".secrets/bridge-http.env", "data/bridge_oauth.json"):
        with pytest.raises(BridgeError) as excinfo:
            ws.read_file(path)
        assert excinfo.value.code == "PATH_DENIED"
    with tool_policy(root=unlocked, read_only=True, kill_switch=False):
        with pytest.raises(ToolError):
            resolve_workspace_path(".secrets/bridge-http.env", must_exist=True)


# -- git tools ---------------------------------------------------------------


def test_git_read_tools(unlocked: Path, repo: Path):
    status = git_tools.git_status("repo")
    assert status["ok"] is True, status
    assert status["data"]["clean"] is True
    assert status["data"]["branch"]

    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    diff = git_tools.git_diff("repo", path="a.txt", max_lines=10)
    assert diff["ok"] is True
    assert "-one" in diff["data"]["diff"] and "+two" in diff["data"]["diff"]

    log = git_tools.git_log("repo", limit=5)
    assert log["ok"] is True
    assert log["data"]["entries"][0]["subject"] == "init"

    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-qm", "two")
    blame = git_tools.git_blame("repo", "a.txt", 1, 1)
    assert blame["ok"] is True, blame
    assert blame["data"]["entries"][0]["content"] == "two"
    assert blame["data"]["entries"][0]["author"] == "Test"


def test_git_write_tools(unlocked: Path, repo: Path):
    created = git_tools.git_branch_create("repo", "feature-a", checkout=False, approve=True)
    assert created["ok"] is True, created

    wt = git_tools.git_worktree_add("repo", "wt-one", "feature-b", create_branch=True, approve=True)
    assert wt["ok"] is True, wt
    assert (unlocked / "wt-one").is_dir()

    removed = git_tools.git_worktree_remove("repo", "wt-one", force=True, approve=True)
    assert removed["ok"] is True, removed

    (repo / "b.txt").write_text("new\n", encoding="utf-8")
    committed = git_tools.git_stage_and_commit("repo", ["b.txt"], "add b", approve=True)
    assert committed["ok"] is True, committed
    assert committed["data"]["paths"] == ["b.txt"]
    assert len(committed["data"]["commit"]) == 40
    assert git_tools.git_status("repo")["data"]["clean"] is True


def test_git_stage_and_commit_rejects_empty_or_escaping_paths(unlocked: Path, repo: Path):
    assert git_tools.git_stage_and_commit("repo", [], "msg", approve=True)["ok"] is False
    assert git_tools.git_stage_and_commit("repo", ["a.txt"], "", approve=True)["ok"] is False
    assert git_tools.git_stage_and_commit("repo", ["../outside.txt"], "msg", approve=True)["ok"] is False
    assert git_tools.git_stage_and_commit("repo", ["missing.txt"], "msg", approve=True)["ok"] is False


def test_git_path_traversal_is_rejected(unlocked: Path, repo: Path):
    result = git_tools.git_status("../outside")
    assert result["ok"] is False
    assert "workspace" in (result["error"] or "").lower()


# -- code intelligence -------------------------------------------------------


def test_ripgrep_search_python_fallback(unlocked: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(code_intel.shutil, "which", lambda name: None)
    result = code_intel.ripgrep_search("return a \\+ b", glob="*.py", max_results=10)
    assert result["ok"] is True, result
    assert result["data"]["engine"] == "python"
    assert result["data"]["count"] == 1
    assert result["data"]["matches"][0]["path"] == "app/main.py"
    assert result["data"]["matches"][0]["line"] == 6


def test_ripgrep_search_invalid_regex_and_empty_pattern(unlocked: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(code_intel.shutil, "which", lambda name: None)
    assert code_intel.ripgrep_search("")["ok"] is False
    bad = code_intel.ripgrep_search("(")
    assert bad["ok"] is False
    assert "regular expression" in (bad["error"] or "").lower()


def test_ripgrep_search_rg_filters_protected_paths(unlocked: Path, monkeypatch: pytest.MonkeyPatch):
    events = [
        {"type": "match", "data": {"path": {"text": ".env"}, "line_number": 1, "lines": {"text": "SECRET=1\n"}}},
        {"type": "match", "data": {"path": {"text": ".secrets/bridge-http.env"}, "line_number": 1, "lines": {"text": "SECRET=2\n"}}},
        {"type": "match", "data": {"path": {"text": "app/main.py"}, "line_number": 1, "lines": {"text": "print(1)\n"}}},
    ]
    monkeypatch.setattr(code_intel.shutil, "which", lambda name: "/usr/bin/rg")
    monkeypatch.setattr(
        code_intel,
        "run_command",
        lambda *a, **k: {
            "exit_code": 0,
            "stdout": "\n".join(json.dumps(event) for event in events),
            "stderr": "",
            "truncated": False,
            "timed_out": False,
            "missing": False,
        },
    )
    result = code_intel.ripgrep_search("SECRET")
    assert result["ok"] is True, result
    assert [match["path"] for match in result["data"]["matches"]] == ["app/main.py"]


def test_ast_outline_python_js_html(unlocked: Path):
    py = code_intel.ast_outline("app/main.py")
    assert py["ok"] is True, py
    symbols = {(item["type"], item["name"]) for item in py["data"]["symbols"]}
    assert ("class", "Greeter") in symbols
    assert ("method", "greet") in symbols
    assert ("function", "add") in symbols
    add = next(item for item in py["data"]["symbols"] if item["name"] == "add")
    assert add["signature"].startswith("(a: int, b: int)")
    assert add["start_line"] <= add["end_line"]

    js = code_intel.ast_outline("app/script.js")
    assert js["ok"] is True
    js_names = {item["name"] for item in js["data"]["symbols"]}
    assert {"Widget", "render", "helper", "arrow"} <= js_names

    html = code_intel.ast_outline("app/index.html")
    assert html["ok"] is True
    assert any(item["type"] == "heading" and item["name"] == "Title" for item in html["data"]["symbols"])

    bad = code_intel.ast_outline("app/missing.py")
    assert bad["ok"] is False


def test_patch_file_atomic_and_bounds(unlocked: Path):
    result = code_intel.patch_file("app/main.py", 2, 2, "    def greet(self, who: str) -> str:\n", approve=True)
    assert result["ok"] is True, result
    text = (unlocked / "app/main.py").read_text(encoding="utf-8")
    assert "def greet(self, who: str)" in text
    assert "who" in text
    assert "-" in result["data"]["diff"] and "+" in result["data"]["diff"]
    assert len(result["data"]["sha256"]) == 64

    assert code_intel.patch_file("app/main.py", 0, 1, "x", approve=True)["ok"] is False
    assert code_intel.patch_file("app/main.py", 2, 999, "x", approve=True)["ok"] is False
    assert code_intel.patch_file("../outside.txt", 1, 1, "x", approve=True)["ok"] is False


def test_write_allow_scope_and_protected_dirs(unlocked: Path, monkeypatch: pytest.MonkeyPatch):
    other = unlocked / "other"
    other.mkdir()
    (other / "b.txt").write_text("b\n", encoding="utf-8")
    monkeypatch.setenv("BRIDGE_WRITE_ALLOW", "app")
    allowed = code_intel.patch_file("app/main.py", 1, 1, "# changed\n", approve=True)
    assert allowed["ok"] is True, allowed
    blocked = code_intel.patch_file("other/b.txt", 1, 1, "changed\n", approve=True)
    assert blocked["ok"] is False
    assert "limited to" in (blocked["error"] or "")
    assert (other / "b.txt").read_text(encoding="utf-8") == "b\n"

    monkeypatch.delenv("BRIDGE_WRITE_ALLOW")
    git_dir = unlocked / ".git"
    git_dir.mkdir()
    (git_dir / "config").write_text("[core]\n", encoding="utf-8")
    protected = code_intel.patch_file(".git/config", 1, 1, "bad\n", approve=True)
    assert protected["ok"] is False
    assert "protected" in (protected["error"] or "")
    assert (git_dir / "config").read_text(encoding="utf-8") == "[core]\n"


def test_patch_file_deletes_line_range(unlocked: Path):
    before = (unlocked / "app/main.py").read_text(encoding="utf-8")
    lines = before.splitlines()
    result = code_intel.patch_file("app/main.py", 1, 1, "", approve=True)
    assert result["ok"] is True, result
    after = (unlocked / "app/main.py").read_text(encoding="utf-8")
    assert after.splitlines() == lines[1:]


# -- exec tools --------------------------------------------------------------


def test_run_pytest_parses_counts(unlocked: Path):
    result = exec_tools.run_pytest("app", args=["-q"], timeout_sec=60, approve=True)
    assert result["ok"] is True, result
    assert result["data"]["exit_code"] == 0
    assert result["data"]["passed"] >= 1
    assert result["data"]["failed"] == 0


def test_run_linter_missing_degrades(unlocked: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(exec_tools.shutil, "which", lambda name: None)
    result = exec_tools.run_linter("app", "auto", approve=True)
    assert result["ok"] is True
    assert result["data"]["available"] is False
    assert result["data"]["diagnostics"] == []


def test_run_linter_ruff_parses_json(unlocked: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(exec_tools.shutil, "which", lambda name: f"/usr/bin/{name}")
    ruff_json = json.dumps(
        [
            {
                "code": "F401",
                "message": "unused import",
                "filename": str(unlocked / "app/main.py"),
                "location": {"row": 1, "column": 1},
                "end_location": {"row": 1, "column": 2},
            }
        ]
    )

    def fake_run(argv: list[str], **kwargs: Any) -> dict[str, Any]:
        assert argv[0].endswith("ruff")
        assert "json" in argv
        return {
            "argv": argv,
            "cwd": str(unlocked),
            "exit_code": 1,
            "stdout": ruff_json,
            "stderr": "",
            "truncated": False,
            "timed_out": False,
            "missing": False,
            "duration_ms": 1,
        }

    monkeypatch.setattr(exec_tools, "run_command", fake_run)
    result = exec_tools.run_linter("app", "ruff", approve=True)
    assert result["ok"] is True, result
    assert result["data"]["available"] is True
    assert result["data"]["count"] == 1
    assert result["data"]["diagnostics"][0]["code"] == "F401"


def test_run_allowlisted_cmd_runs_and_blocks(unlocked: Path):
    ok_result = exec_tools.run_allowlisted_cmd("python3", ["-c", "print('hello')"], timeout_sec=20, approve=True)
    assert ok_result["ok"] is True, ok_result
    assert ok_result["data"]["exit_code"] == 0
    assert "hello" in ok_result["data"]["stdout"]

    blocked = exec_tools.run_allowlisted_cmd("rm", ["-rf", "/tmp/nope"], approve=True)
    assert blocked["ok"] is False
    assert "allowlist" in (blocked["error"] or "").lower()

    path_cmd = exec_tools.run_allowlisted_cmd("/bin/sh", ["-c", "id"], approve=True)
    assert path_cmd["ok"] is False

    bad_cwd = exec_tools.run_allowlisted_cmd("python3", ["-c", "print(1)"], cwd="../", approve=True)
    assert bad_cwd["ok"] is False


def test_run_allowlisted_cmd_honours_configured_allowlist(
    unlocked: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("BRIDGE_EXEC_ALLOWLIST", "python3")
    assert exec_tools.run_allowlisted_cmd("git", ["--version"], approve=True)["ok"] is False
    assert exec_tools.run_allowlisted_cmd("python3", ["--version"], approve=True)["ok"] is True


# -- system tools ------------------------------------------------------------


def test_gpu_telemetry_happy_path_and_degradation(monkeypatch: pytest.MonkeyPatch):
    responses = iter(
        [
            {
                "exit_code": 0,
                "stdout": "Tesla K80, 2048, 11441, 55, 61\n",
                "stderr": "",
                "truncated": False,
                "timed_out": False,
                "missing": False,
            },
            {
                "exit_code": 0,
                "stdout": "4242, python, 1024\n",
                "stderr": "",
                "truncated": False,
                "timed_out": False,
                "missing": False,
            },
        ]
    )

    def fake_run(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return next(responses)

    monkeypatch.setattr(sys_tools, "run_command", fake_run)
    result = sys_tools.gpu_telemetry()
    assert result["ok"] is True, result
    gpu = result["data"]["gpus"][0]
    assert gpu["name"] == "Tesla K80"
    assert gpu["vram_used_mb"] == 2048
    assert gpu["vram_total_mb"] == 11441
    assert gpu["utilization_percent"] == 55.0
    assert gpu["temperature_c"] == 61.0
    assert gpu["pids"] == [4242]

    monkeypatch.setattr(
        sys_tools,
        "run_command",
        lambda *a, **k: {
            "exit_code": None,
            "stdout": "",
            "stderr": "",
            "truncated": False,
            "timed_out": False,
            "missing": True,
        },
    )
    degraded = sys_tools.gpu_telemetry()
    assert degraded["ok"] is True
    assert degraded["data"]["available"] is False
    assert "nvidia-smi" in degraded["data"]["reason"]


def test_tailscale_status_happy_path_and_degradation(monkeypatch: pytest.MonkeyPatch):
    payload = {
        "Self": {
            "HostName": "alpha",
            "TailscaleIPs": ["100.64.0.1"],
            "OS": "linux",
            "Online": True,
        },
        "Peer": {
            "k1": {
                "HostName": "beta",
                "TailscaleIPs": ["100.64.0.2"],
                "OS": "windows",
                "Online": False,
            }
        },
    }
    monkeypatch.setattr(
        sys_tools,
        "run_command",
        lambda *a, **k: {
            "exit_code": 0,
            "stdout": json.dumps(payload),
            "stderr": "",
            "truncated": False,
            "timed_out": False,
            "missing": False,
        },
    )
    result = sys_tools.tailscale_status()
    assert result["ok"] is True, result
    assert result["data"]["self"]["hostname"] == "alpha"
    assert result["data"]["self"]["tailscale_ip"] == "100.64.0.1"
    assert result["data"]["peers"][0]["hostname"] == "beta"
    assert result["data"]["peers"][0]["online"] is False

    monkeypatch.setattr(
        sys_tools,
        "run_command",
        lambda *a, **k: {
            "exit_code": None,
            "stdout": "",
            "stderr": "",
            "truncated": False,
            "timed_out": False,
            "missing": True,
        },
    )
    degraded = sys_tools.tailscale_status()
    assert degraded["ok"] is True
    assert degraded["data"]["available"] is False


def test_port_and_process_check(unlocked: Path):
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        port = sock.getsockname()[1]
        result = sys_tools.port_and_process_check(port)
        assert result["ok"] is True, result
        assert result["data"]["bound"] is True

    closed = sys_tools.port_and_process_check(1)
    assert closed["ok"] is True
    assert closed["data"]["bound"] is False
    assert sys_tools.port_and_process_check(0)["ok"] is False
    assert sys_tools.port_and_process_check(70000)["ok"] is False


# -- swarm tools -------------------------------------------------------------


def test_swarm_tools_happy_path(unlocked: Path, http_server: HTTPServer):
    port = http_server.server_port
    _Handler.routes = {
        "/v1/models": (200, "application/json", b'{"data":[{"id":"local-a"},{"id":"local-b"}]}'),
        "/v1/chat/completions": (
            200,
            "application/json",
            json.dumps(
                {
                    "choices": [
                        {"message": {"content": "done"}, "finish_reason": "stop"}
                    ],
                    "usage": {"total_tokens": 7},
                }
            ).encode(),
        ),
    }
    listed = swarm_tools.list_local_models(f"http://127.0.0.1:{port}/v1")
    assert listed["ok"] is True, listed
    assert listed["data"]["models"] == ["local-a", "local-b"]

    delegated = swarm_tools.delegate_to_worker(
        f"http://127.0.0.1:{port}", "hello", "local-a", system_prompt="be brief", approve=True
    )
    assert delegated["ok"] is True, delegated
    assert delegated["data"]["content"] == "done"
    sent = getattr(http_server, "received", {})
    assert sent["model"] == "local-a"
    assert sent["messages"][0] == {"role": "system", "content": "be brief"}
    assert sent["messages"][1] == {"role": "user", "content": "hello"}


def test_swarm_tools_graceful_degradation(unlocked: Path):
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    result = swarm_tools.list_local_models(f"http://127.0.0.1:{port}/v1")
    assert result["ok"] is True
    assert result["data"]["available"] is False
    assert result["data"]["models"] == []


@pytest.mark.parametrize(
    "url",
    [
        "http://8.8.8.8/v1",
        "http://169.254.169.254/latest",
        "http://[fe80::1]/v1",
        "http://100.128.0.1/v1",
        "ftp://127.0.0.1/v1",
        "http://user:pass@127.0.0.1/v1",
    ],
)
def test_delegate_to_worker_ssrf_rejections(unlocked: Path, url: str):
    result = swarm_tools.delegate_to_worker(url, "prompt", "model", approve=True)
    assert result["ok"] is False
    assert "ssrf" in (result["error"] or "").lower() or "allowed" in (result["error"] or "").lower()


def test_allowed_cgnat_range_is_accepted():
    assert swarm_tools._ip_allowed(swarm_tools.ipaddress.ip_address("100.64.0.1"))
    assert swarm_tools._ip_allowed(swarm_tools.ipaddress.ip_address("100.127.255.254"))
    assert not swarm_tools._ip_allowed(swarm_tools.ipaddress.ip_address("100.128.0.1"))


def test_swarm_pins_the_validated_ip_against_dns_rebinding(unlocked, http_server, monkeypatch):
    _Handler.routes = {"/v1/models": (200, "application/json", b'{"data":[{"id":"pinned"}]}')}
    calls = {"count": 0}

    def fake_getaddrinfo(host, port, *args, **kwargs):
        if host == "pinned.test":
            calls["count"] += 1
            address = "127.0.0.1" if calls["count"] == 1 else "169.254.169.254"
        else:
            address = "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    monkeypatch.setattr(swarm_tools.socket, "getaddrinfo", fake_getaddrinfo)
    result = swarm_tools.list_local_models(f"http://pinned.test:{http_server.server_port}/v1")
    assert result["ok"] is True, result
    assert result["data"]["models"] == ["pinned"]
    assert calls["count"] == 1


# -- data/web tools ----------------------------------------------------------


def test_memory_upsert_and_search(unlocked: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = unlocked / "data" / "memory.db"
    monkeypatch.setenv("BRIDGE_MEMORY_DB", str(db_path))
    empty = data_web_tools.memory_search("anything")
    assert empty["ok"] is True
    assert empty["data"]["available"] is False

    created = data_web_tools.memory_upsert("project.note", "first", tags=["one"], approve=True)
    assert created["ok"] is True, created
    assert created["data"]["created"] is True

    updated = data_web_tools.memory_upsert("project.note", "second", approve=True)
    assert updated["ok"] is True, updated
    assert updated["data"]["updated"] is True

    found = data_web_tools.memory_search("project", limit=5)
    assert found["ok"] is True, found
    assert found["data"]["available"] is True
    match = next(record for record in found["data"]["records"] if record["key"] == "project.note")
    assert match["value"] == "second"
    assert match.get("tags") == []

    tagged = data_web_tools.memory_upsert("project.note", "third", tags=["alpha", "beta"], approve=True)
    assert tagged["ok"] is True, tagged
    found_tags = data_web_tools.memory_search("project", limit=5)
    match = next(
        record for record in found_tags["data"]["records"] if record["key"] == "project.note"
    )
    assert match.get("tags") == ["alpha", "beta"]


def test_sqlite_query_allows_select_and_blocks_writes(unlocked: Path):
    db_path = unlocked / "app" / "test.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("CREATE TABLE items (id INTEGER, name TEXT)")
        conn.execute("INSERT INTO items VALUES (1, 'alpha')")
        conn.commit()

    selected = data_web_tools.sqlite_query("app/test.db", "SELECT id, name FROM items", max_rows=10)
    assert selected["ok"] is True, selected
    assert selected["data"]["rows"] == [{"id": 1, "name": "alpha"}]
    assert selected["data"]["mode"] == "ro"

    pragma = data_web_tools.sqlite_query("app/test.db", "PRAGMA table_info(items)")
    assert pragma["ok"] is True

    for sql in (
        "INSERT INTO items VALUES (2, 'beta')",
        "UPDATE items SET name = 'x'",
        "DELETE FROM items",
        "DROP TABLE items",
        "SELECT 1; DROP TABLE items",
        "PRAGMA journal_mode = WAL",
        "-- comment\nDELETE FROM items",
        "PRAGMA writable_schema = ON",
    ):
        blocked = data_web_tools.sqlite_query("app/test.db", sql)
        assert blocked["ok"] is False, sql

    literal = data_web_tools.sqlite_query(
        "app/test.db",
        "SELECT 'update' AS word, ';' AS mark -- delete is only a comment\n",
    )
    assert literal["ok"] is True, literal
    assert literal["data"]["rows"] == [{"word": "update", "mark": ";"}]
    matched = data_web_tools.sqlite_query(
        "app/test.db", "SELECT name FROM items WHERE name LIKE '%alpha%' -- update delete\n"
    )
    assert matched["ok"] is True, matched
    assert matched["data"]["rows"] == [{"name": "alpha"}]

    escaped = data_web_tools.sqlite_query("../outside.db", "SELECT 1")
    assert escaped["ok"] is False
    with sqlite3.connect(str(db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1


def test_sqlite_query_truncates_rows(unlocked: Path):
    db_path = unlocked / "app" / "many.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("CREATE TABLE nums (n INTEGER)")
        conn.executemany("INSERT INTO nums VALUES (?)", [(i,) for i in range(5)])
        conn.commit()
    result = data_web_tools.sqlite_query("app/many.db", "SELECT n FROM nums", max_rows=2)
    assert result["ok"] is True, result
    assert result["truncated"] is True
    assert result["data"]["row_count"] == 2
    assert result["data"]["truncated"] is True


def test_fetch_url_markdown_cleans_html(
    unlocked: Path, http_server: HTTPServer, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(data_web_tools, "_validate_fetch_host", lambda host: None)
    html = (
        "<html><head><title>Hidden</title><style>.x{color:red}</style></head>"
        "<body><nav>menu</nav><h1>Heading</h1><script>alert('bad')</script>"
        "<p>Hello <strong>world</strong> <a href='https://example.com'>link</a></p>"
        "<ul><li>one</li><li>two</li></ul><footer>foot</footer></body></html>"
    ).encode()
    _Handler.routes = {"/page": (200, "text/html; charset=utf-8", html)}
    url = f"http://127.0.0.1:{http_server.server_port}/page"
    result = data_web_tools.fetch_url_markdown(url, max_chars=500)
    assert result["ok"] is True, result
    markdown = result["data"]["markdown"]
    assert "# Heading" in markdown
    assert "Hello" in markdown and "**world**" in markdown
    assert "https://example.com" in markdown
    assert "alert" not in markdown and "color:red" not in markdown
    assert "menu" not in markdown and "foot" not in markdown

    capped = data_web_tools.fetch_url_markdown(url, max_chars=10)
    assert capped["ok"] is True
    assert capped["truncated"] is True
    assert len(capped["data"]["markdown"]) <= 10

    assert data_web_tools.fetch_url_markdown("file:///etc/passwd")["ok"] is False
    assert data_web_tools.fetch_url_markdown("http://169.254.169.254/latest/meta-data")["ok"] is False


def test_fetch_url_markdown_refuses_private_hosts_and_redirects(unlocked: Path):
    for url in (
        "http://127.0.0.1/",
        "http://localhost/",
        "http://10.0.0.1/",
        "http://169.254.169.254/",
    ):
        result = data_web_tools.fetch_url_markdown(url)
        assert result["ok"] is False, url
        assert "SSRF" in (result["error"] or ""), result
    handler = data_web_tools._NoRedirect()
    with pytest.raises(ToolError) as excinfo:
        handler.redirect_request(None, None, 302, "Found", {}, "http://169.254.169.254/")
    assert "redirect" in str(excinfo.value).lower()


def test_run_command_caps_large_output(unlocked: Path):
    result = run_command(
        [sys.executable, "-c", "print('x' * 100000)"],
        timeout_sec=30,
        max_output_chars=50,
    )
    assert result["exit_code"] == 0
    assert result["truncated"] is True
    assert len(result["stdout"]) == 50


def test_audit_trail_records_allow_and_deny_once(unlocked: Path):
    root = unlocked
    # Allow
    ok_result = sys_tools.port_and_process_check(1)
    assert ok_result["ok"] is True
    audit_path = root / "data" / "bridge_audit.jsonl"
    lines = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
    assert any(item["tool"] == "port_and_process_check" and item["verdict"] == "ALLOW" for item in lines)

    # Deny (read-only context override) writes exactly one DENY record.
    with tool_policy(root=root, read_only=True, kill_switch=False, data_dir=root / "data"):
        denied = code_intel.patch_file("app/main.py", 1, 1, "x\n")
    assert denied["ok"] is False
    lines = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
    denials = [
        item
        for item in lines
        if item["tool"] == "patch_file"
        and item["verdict"] == "DENY"
        and item["details"].get("code") == "READ_ONLY"
    ]
    assert len(denials) == 1
