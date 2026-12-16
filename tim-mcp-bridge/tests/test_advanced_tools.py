"""Tests for advanced runtime, federation, RAG, mesh and hardware tools."""

from __future__ import annotations

import contextlib
import json
import struct
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bridge.tools import (  # noqa: E402
    browser_tools,
    doc_index_tools,
    env_diag_tools,
    hardware_asset_tools,
    mcp_proxy_tools,
    mesh_sync_tools,
    service_tools,
)
from bridge.tools._common import ToolError  # noqa: E402


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    app = ws / "app"
    app.mkdir(parents=True)
    (app / "guide.md").write_text(
        "# Battery Guide\n\n"
        "The battery calibration procedure uses three discharge cycles.\n"
        "Record voltage and temperature after every cycle.\n",
        encoding="utf-8",
    )
    (app / "notes.txt").write_text("General maintenance notes.\n", encoding="utf-8")
    (ws / ".env").write_text(
        "# secrets\nAPI_TOKEN=supersecretvalue\nEXTRA_FLAG=1\nexport EXPORTED=value\n",
        encoding="utf-8",
    )
    (ws / ".env.example").write_text(
        "API_TOKEN=\nMISSING_KEY=\nEXTRA_FLAG=\n", encoding="utf-8"
    )
    (tmp_path / "outside.txt").write_text("outside\n", encoding="utf-8")
    return ws


@pytest.fixture()
def unlocked(root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("BRIDGE_WORKSPACE", str(root))
    monkeypatch.setenv("BRIDGE_READ_ONLY", "false")
    monkeypatch.setenv("BRIDGE_KILL_SWITCH", "false")
    monkeypatch.setenv("BRIDGE_DATA_DIR", str(root / "data"))
    monkeypatch.delenv("BRIDGE_WRITE_ALLOW", raising=False)
    monkeypatch.delenv("MCP_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("MCP_ALLOWED_SERVICES", raising=False)
    return root


# -- browser tools -----------------------------------------------------------


class _FakeLocator:
    def __init__(self, text: str) -> None:
        self._text = text

    def aria_snapshot(self, timeout: int | None = None) -> str:
        return self._text

    def inner_text(self, timeout: int | None = None) -> str:
        return self._text


class _FakeRoute:
    def __init__(self, url: str) -> None:
        self.request = SimpleNamespace(url=url)
        self.continued = False
        self.aborted = False

    def continue_(self) -> None:
        self.continued = True

    def abort(self) -> None:
        self.aborted = True


class _FakePage:
    instances: list["_FakePage"] = []

    def __init__(self, *, fire_events: bool = False) -> None:
        self.handlers: dict[str, list[Any]] = {}
        self.fire_events = fire_events
        self.clicks: list[str] = []
        self.fills: list[tuple[str, str]] = []
        self.waits: list[int] = []
        self.waited_selector: str | None = None
        self.url: str | None = None
        self.route_handler: Any = None
        _FakePage.instances.append(self)

    def on(self, event: str, callback: Any) -> None:
        self.handlers.setdefault(event, []).append(callback)

    def route(self, pattern: str, handler: Any) -> None:
        self.route_handler = handler

    def goto(self, url: str, **kwargs: Any) -> None:
        self.url = url
        if not self.fire_events:
            return
        for callback in self.handlers.get("pageerror", []):
            callback("page exploded")
        for callback in self.handlers.get("console", []):
            callback(SimpleNamespace(type="error", text="console boom"))
            callback(SimpleNamespace(type="warning", text="console warn"))
        for callback in self.handlers.get("response", []):
            callback(
                SimpleNamespace(
                    url="http://127.0.0.1/fail",
                    status=500,
                    request=SimpleNamespace(method="GET"),
                )
            )

    def wait_for_selector(self, selector: str, **kwargs: Any) -> None:
        self.waited_selector = selector

    def title(self) -> str:
        return "Test Page"

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(f"Visible DOM for {selector} " + "x" * 300)

    def screenshot(self, path: str, type: str | None = None) -> None:
        Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)

    def click(self, selector: str, **kwargs: Any) -> None:
        self.clicks.append(selector)

    def fill(self, selector: str, value: str, **kwargs: Any) -> None:
        self.fills.append((selector, value))

    def wait_for_timeout(self, milliseconds: int) -> None:
        self.waits.append(milliseconds)


class _FakeBrowser:
    def __init__(self, pages: list[_FakePage], *, fire_events: bool = False) -> None:
        self.pages = pages
        self.fire_events = fire_events

    def new_page(self, **kwargs: Any) -> _FakePage:
        page = _FakePage(fire_events=self.fire_events)
        self.pages.append(page)
        return page

    def close(self) -> None:
        pass


def _fake_playwright_factory(*, fire_events: bool = False):
    pages: list[_FakePage] = []

    class _Chromium:
        def launch(self, headless: bool = True) -> _FakeBrowser:
            return _FakeBrowser(pages, fire_events=fire_events)

    class _Playwright:
        chromium = _Chromium()

    @contextlib.contextmanager
    def fake_sync_playwright():
        yield _Playwright()

    return fake_sync_playwright, pages


def test_browser_tools_happy_path_with_fake_playwright(
    unlocked: Path, monkeypatch: pytest.MonkeyPatch
):
    fake, pages = _fake_playwright_factory(fire_events=True)
    monkeypatch.setattr(browser_tools, "_load_playwright", lambda: fake)

    shot = browser_tools.browser_screenshot(
        "http://127.0.0.1:8765/page",
        viewport="800x600",
        wait_for_selector="#ready",
        approve=True,
    )
    assert shot["ok"] is True, shot
    assert shot["data"]["available"] is True
    assert shot["data"]["width"] == 800 and shot["data"]["height"] == 600
    assert shot["data"]["path"].startswith(".mcp_artifacts/screenshots/")
    assert shot["data"]["title"] == "Test Page"
    assert (unlocked / shot["data"]["path"]).is_file()
    assert pages[-1].waited_selector == "#ready"
    assert pages[-1].route_handler is not None

    for blocked_url in (
        "http://8.8.8.8/latest",
        "http://169.254.169.254/latest/meta-data/",
        "https://example.com/redirected",
        "file:///etc/passwd",
    ):
        route = _FakeRoute(blocked_url)
        pages[-1].route_handler(route)
        assert route.aborted is True, blocked_url
        assert route.continued is False, blocked_url
    for allowed_url in (
        "http://127.0.0.1:8765/app.js",
        "http://192.168.1.20/api",
        "data:image/png;base64,AA==",
        "about:blank",
    ):
        route = _FakeRoute(allowed_url)
        pages[-1].route_handler(route)
        assert route.continued is True, allowed_url
        assert route.aborted is False, allowed_url

    snapshot = browser_tools.browser_dom_snapshot(
        "http://127.0.0.1:8765/page", selector="#main", max_chars=120
    )
    assert snapshot["ok"] is True, snapshot
    assert snapshot["data"]["available"] is True
    assert snapshot["data"]["truncated"] is True
    assert len(snapshot["data"]["text"]) == 120
    assert "Visible DOM for #main" in snapshot["data"]["text"]

    audit = browser_tools.browser_console_and_network_audit(
        "http://127.0.0.1:8765/page",
        actions=[
            {"type": "click", "selector": "button"},
            {"type": "fill", "selector": "input", "value": "abc"},
            {"type": "wait", "value": 10},
        ],
        approve=True,
    )
    assert audit["ok"] is True, audit
    data = audit["data"]
    assert data["available"] is True
    assert data["actions_executed"] == 3
    assert data["exceptions"] == ["page exploded"]
    assert "console boom" in data["console_errors"]
    assert "console warn" in data["console_warnings"]
    assert data["failed_requests"][0]["status"] == 500
    assert pages[-1].clicks == ["button"]
    assert pages[-1].fills == [("input", "abc")]
    assert pages[-1].waits == [10]


def test_browser_tools_degrade_and_enforce_security(
    unlocked: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(browser_tools, "_load_playwright", lambda: None)
    missing = browser_tools.browser_screenshot("http://127.0.0.1:8765/", approve=True)
    assert missing["ok"] is True and missing["data"]["available"] is False
    missing_dom = browser_tools.browser_dom_snapshot("http://127.0.0.1:8765/")
    assert missing_dom["ok"] is True and missing_dom["data"]["available"] is False
    missing_audit = browser_tools.browser_console_and_network_audit(
        "http://127.0.0.1:8765/", approve=True
    )
    assert missing_audit["ok"] is True and missing_audit["data"]["available"] is False

    for url in ("http://8.8.8.8/", "http://169.254.169.254/latest", "file:///etc/passwd"):
        blocked = browser_tools.browser_screenshot(url, approve=True)
        assert blocked["ok"] is False, url
    escape = browser_tools.browser_screenshot(
        "http://127.0.0.1:8765/", out_path="../outside.png", approve=True
    )
    assert escape["ok"] is False
    assert browser_tools.browser_screenshot(
        "http://127.0.0.1:8765/"
    )["ok"] is False
    assert browser_tools.browser_console_and_network_audit(
        "http://127.0.0.1:8765/", approve=False
    )["ok"] is False


# -- MCP proxy tools ---------------------------------------------------------


def _write_fake_mcp_server(root: Path) -> Path:
    script = root / "fake_mcp_server.py"
    script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    line = line.strip()\n"
        "    if not line:\n"
        "        continue\n"
        "    msg = json.loads(line)\n"
        "    method = msg.get('method')\n"
        "    if method == 'initialize':\n"
        "        result = {'protocolVersion': '2024-11-05', 'capabilities': {'tools': {}},\n"
        "                  'serverInfo': {'name': 'fake', 'version': '0.1'}}\n"
        "    elif method == 'tools/list':\n"
        "        result = {'tools': [\n"
        "            {'name': 'echo', 'description': 'Echo text', 'inputSchema': {'type': 'object'}},\n"
        "            {'name': 'blocked', 'description': 'Blocked tool', 'inputSchema': {}},\n"
        "            {'name': 'secret_tool', 'description': 'Hidden tool', 'inputSchema': {}},\n"
        "        ]}\n"
        "    elif method == 'tools/call':\n"
        "        params = msg.get('params') or {}\n"
        "        result = {'content': [{'type': 'text', 'text': 'echo:' +\n"
        "                  json.dumps(params.get('arguments') or {})}]}\n"
        "    else:\n"
        "        continue\n"
        "    if 'id' in msg:\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': result}), flush=True)\n",
        encoding="utf-8",
    )
    return script


def _write_mcp_config(root: Path) -> Path:
    server = _write_fake_mcp_server(root)
    config = {
        "servers": {
            "local": {
                "transport": "stdio",
                "command": sys.executable,
                "args": [str(server), "--api-key", "supersecretargvalue"],
                "enabled": True,
                "env": {"API_TOKEN": "supersecretvalue"},
                "allowed_tools": ["echo", "blocked"],
                "blocked_tools": ["blocked"],
            },
            "remote": {
                "transport": "http",
                "url": "http://127.0.0.1:9999/mcp?api_key=supersecreturlvalue",
                "enabled": True,
            },
            "public": {
                "transport": "http",
                "url": "http://8.8.8.8/mcp",
                "enabled": True,
            },
            "off": {
                "transport": "http",
                "url": "http://127.0.0.1:9999/mcp",
                "enabled": False,
            },
        }
    }
    path = root / "mcp_servers.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def test_mcp_proxy_list_and_stdio_federation(
    unlocked: Path, monkeypatch: pytest.MonkeyPatch
):
    _write_mcp_config(unlocked)
    listed = mcp_proxy_tools.mcp_list_upstream_servers("mcp_servers.json")
    assert listed["ok"] is True, listed
    assert listed["data"]["available"] is True
    assert listed["data"]["count"] == 4
    by_name = {item["name"]: item for item in listed["data"]["servers"]}
    assert by_name["local"]["transport"] == "stdio"
    assert by_name["local"]["env_keys"] == ["API_TOKEN"]
    assert "args" not in by_name["local"]
    assert by_name["local"]["args_count"] == 3
    assert by_name["remote"]["url"] == "http://127.0.0.1:9999/mcp"
    assert "supersecretvalue" not in json.dumps(listed)
    assert "supersecreturlvalue" not in json.dumps(listed)
    assert by_name["off"]["enabled"] is False

    missing = mcp_proxy_tools.mcp_list_upstream_servers("missing.json")
    assert missing["ok"] is True and missing["data"]["available"] is False

    search = mcp_proxy_tools.mcp_search_and_call(
        "local",
        tool_name=None,
        query="echo",
        config_path="mcp_servers.json",
        timeout_sec=15,
        approve=True,
    )
    assert search["ok"] is True, search
    assert search["data"]["available"] is True
    assert [item["name"] for item in search["data"]["tools"]] == ["echo"]

    called = mcp_proxy_tools.mcp_search_and_call(
        "local",
        tool_name="echo",
        arguments={"text": "hello"},
        config_path="mcp_servers.json",
        timeout_sec=15,
        approve=True,
    )
    assert called["ok"] is True, called
    assert "echo:" in json.dumps(called["data"]["result"])
    assert "supersecretvalue" not in json.dumps(called)

    blocked = mcp_proxy_tools.mcp_search_and_call(
        "local",
        tool_name="blocked",
        config_path="mcp_servers.json",
        approve=True,
    )
    assert blocked["ok"] is False
    assert "blocked" in (blocked["error"] or "").lower()

    not_allowed = mcp_proxy_tools.mcp_search_and_call(
        "local",
        tool_name="secret_tool",
        config_path="mcp_servers.json",
        approve=True,
    )
    assert not_allowed["ok"] is False
    assert "allowed_tools" in (not_allowed["error"] or "")

    disabled = mcp_proxy_tools.mcp_search_and_call("off", approve=True)
    assert disabled["ok"] is False
    assert "disabled" in (disabled["error"] or "").lower()

    missing_server = mcp_proxy_tools.mcp_search_and_call("nope", approve=True)
    assert missing_server["ok"] is False
    (unlocked / "missing_command.json").write_text(
        json.dumps(
            {
                "servers": {
                    "missing": {
                        "command": "definitely-not-a-real-mcp-binary-xyz",
                        "args": [],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    missing_command = mcp_proxy_tools.mcp_search_and_call(
        "missing", config_path="missing_command.json", approve=True
    )
    assert missing_command["ok"] is True, missing_command
    assert missing_command["data"]["available"] is False
    escape = mcp_proxy_tools.mcp_list_upstream_servers("../mcp_servers.json")
    assert escape["ok"] is False
    assert mcp_proxy_tools.mcp_search_and_call(
        "local", approve=False
    )["ok"] is False


def test_mcp_proxy_http_and_ssrf(
    unlocked: Path, monkeypatch: pytest.MonkeyPatch
):
    _write_mcp_config(unlocked)

    def fake_http_rpc(url: str, headers: dict[str, str], method: str, params: dict[str, Any], **kwargs: Any) -> Any:
        if kwargs.get("notification"):
            return None
        if method == "tools/list":
            return {"tools": [{"name": "web_lookup", "description": "Lookup", "inputSchema": {}}]}
        if method == "tools/call":
            return {"content": [{"type": "text", "text": "ok"}]}
        return {}

    monkeypatch.setattr(mcp_proxy_tools, "_http_rpc", fake_http_rpc)
    listed = mcp_proxy_tools.mcp_search_and_call("remote", approve=True)
    assert listed["ok"] is True, listed
    assert listed["data"]["transport"] == "http"
    assert listed["data"]["tools"][0]["name"] == "web_lookup"
    called = mcp_proxy_tools.mcp_search_and_call(
        "remote", tool_name="web_lookup", arguments={"q": "x"}, approve=True
    )
    assert called["ok"] is True, called
    assert called["data"]["tool"] == "web_lookup"

    ssrf = mcp_proxy_tools.mcp_search_and_call("public", approve=True)
    assert ssrf["ok"] is False
    assert "ssrf" in (ssrf["error"] or "").lower()


# -- document RAG ------------------------------------------------------------


class _EmbeddingHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        inputs = payload.get("input") or []
        data = []
        for index, text in enumerate(inputs):
            lowered = str(text).lower()
            vector = [
                1.0 if "battery" in lowered else 0.0,
                1.0 if "calibration" in lowered else 0.0,
                float(len(lowered) % 7),
                float(index % 3),
            ]
            data.append({"index": index, "embedding": vector})
        body = json.dumps({"data": data}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


@contextlib.contextmanager
def _embedding_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _EmbeddingHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        server.server_close()


class _RedirectHandler(BaseHTTPRequestHandler):
    def _redirect(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self.send_response(302)
        self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        self._redirect()

    def do_POST(self) -> None:  # noqa: N802
        self._redirect()

    def log_message(self, *args: Any) -> None:
        pass


@contextlib.contextmanager
def _redirect_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _RedirectHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def test_http_redirects_are_not_followed(unlocked: Path):
    with _redirect_server() as base:
        payload, error, truncated = mesh_sync_tools._fetch_json(f"{base}/health", 2)
        assert payload is None
        assert truncated is False
        assert error and (
            "redirect" in error.lower() or "ssrf" in error.lower()
        ), error

        with pytest.raises(ToolError) as excinfo:
            mcp_proxy_tools._http_rpc(
                f"{base}/mcp",
                {"Content-Type": "application/json"},
                "tools/list",
                {},
                timeout=3,
                secrets=[],
            )
        assert "redirect" in str(excinfo.value).lower() or "ssrf" in str(excinfo.value).lower()

        built = doc_index_tools.doc_index_build(
            "app",
            collection="redirect",
            embed_endpoint=f"{base}/v1",
            approve=True,
        )
        assert built["ok"] is True, built
        assert built["data"]["embeddings_indexed"] == 0
        assert built["data"]["embedding_error"]
        assert (
            "redirect" in built["data"]["embedding_error"].lower()
            or "ssrf" in built["data"]["embedding_error"].lower()
        )


def test_artifact_writes_allowed_under_write_scope(
    unlocked: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("BRIDGE_WRITE_ALLOW", "other")
    built = doc_index_tools.doc_index_build("app", approve=True)
    assert built["ok"] is True, built
    assert (unlocked / ".mcp_artifacts" / "doc_index.sqlite3").is_file()

    fake, _ = _fake_playwright_factory()
    monkeypatch.setattr(browser_tools, "_load_playwright", lambda: fake)
    blocked = browser_tools.browser_screenshot(
        "http://127.0.0.1:8765/", out_path="app/shot.png", approve=True
    )
    assert blocked["ok"] is False
    assert "limited to" in (blocked["error"] or "").lower()


def test_doc_index_skips_symlink_to_protected_file(unlocked: Path):
    leak = unlocked / "app" / "leak.md"
    leak.symlink_to(unlocked / ".env")
    built = doc_index_tools.doc_index_build(
        "app", collection="symlink", approve=True
    )
    assert built["ok"] is True, built
    assert ".env" not in built["data"]["files"]
    assert "supersecretvalue" not in json.dumps(built)
    found = doc_index_tools.doc_search("API_TOKEN", collection="symlink")
    assert found["ok"] is True, found
    assert found["data"]["count"] == 0


def test_doc_index_build_and_search_fts_and_hybrid(unlocked: Path):
    built = doc_index_tools.doc_index_build(
        "app", collection="docs", approve=True
    )
    assert built["ok"] is True, built
    assert built["data"]["files_indexed"] >= 2
    assert built["data"]["chunks_indexed"] >= 2
    assert built["data"]["embeddings_indexed"] == 0
    assert (unlocked / ".mcp_artifacts" / "doc_index.sqlite3").is_file()

    found = doc_index_tools.doc_search(
        "battery calibration", collection="docs", top_k=3
    )
    assert found["ok"] is True, found
    assert found["data"]["available"] is True
    assert found["data"]["mode"] == "fts5"
    first = found["data"]["results"][0]
    assert first["file_path"] == "app/guide.md"
    assert first["start_line"] >= 1 and first["end_line"] >= first["start_line"]
    assert isinstance(first["score"], (int, float))
    assert "snippet" in first

    with _embedding_server() as endpoint:
        hybrid_build = doc_index_tools.doc_index_build(
            "app",
            collection="hybrid",
            embed_endpoint=endpoint,
            embed_model="test-model",
            approve=True,
        )
        assert hybrid_build["ok"] is True, hybrid_build
        assert hybrid_build["data"]["embeddings_indexed"] == hybrid_build["data"]["chunks_indexed"]
        hybrid = doc_index_tools.doc_search(
            "battery calibration",
            collection="hybrid",
            top_k=3,
            embed_endpoint=endpoint,
            embed_model="test-model",
        )
        assert hybrid["ok"] is True, hybrid
        assert hybrid["data"]["mode"] == "hybrid"
        assert hybrid["data"]["results"]

    offline = doc_index_tools.doc_index_build(
        "app",
        collection="offline",
        embed_endpoint="http://127.0.0.1:1/v1",
        embed_model="test-model",
        approve=True,
    )
    assert offline["ok"] is True, offline
    assert offline["data"]["embeddings_indexed"] == 0
    assert offline["data"]["embedding_error"]
    offline_search = doc_index_tools.doc_search(
        "battery", collection="offline", embed_endpoint="http://127.0.0.1:1/v1"
    )
    assert offline_search["ok"] is True
    assert offline_search["data"]["mode"] == "fts5"
    assert offline_search["data"]["embedding_error"]

    assert doc_index_tools.doc_index_build("../outside", approve=True)["ok"] is False
    assert doc_index_tools.doc_index_build(".env", approve=True)["ok"] is False
    assert doc_index_tools.doc_index_build("app", approve=False)["ok"] is False
    assert doc_index_tools.doc_search("")["ok"] is False


# -- service tools -----------------------------------------------------------


def _run_result(
    *,
    exit_code: int | None = 0,
    stdout: str = "",
    stderr: str = "",
    missing: bool = False,
    timed_out: bool = False,
) -> dict[str, Any]:
    return {
        "exit_code": exit_code,
        "stdout": stdout,
        "stderr": stderr,
        "missing": missing,
        "timed_out": timed_out,
        "truncated": False,
    }


def test_service_status_systemd_docker_windows(
    unlocked: Path, monkeypatch: pytest.MonkeyPatch
):
    def fake_systemd(argv: list[str], **kwargs: Any) -> dict[str, Any]:
        if argv[0] == "systemctl":
            return _run_result(
                stdout=(
                    "LoadState=loaded\nActiveState=active\nSubState=running\n"
                    "MainPID=123\nExecMainStartTimestamp=2026-12-16 10:00:00 UTC\n"
                )
            )
        if argv[0] == "journalctl":
            return _run_result(stdout="log-1\nlog-2\nlog-3\n")
        return _run_result(missing=True)

    monkeypatch.setattr(service_tools, "run_command", fake_systemd)
    status = service_tools.service_status_and_logs(
        "tim-mcp-ide.service", source="systemd", tail_lines=2
    )
    assert status["ok"] is True, status
    data = status["data"]
    assert data["available"] is True and data["found"] is True
    assert data["active"] is True and data["pid"] == 123
    assert data["state"] == "running"
    assert "log-3" in data["logs"] and "log-1" not in data["logs"]

    def fake_docker(argv: list[str], **kwargs: Any) -> dict[str, Any]:
        if argv[:2] == ["docker", "inspect"]:
            return _run_result(
                stdout=json.dumps(
                    [
                        {
                            "Name": "/web",
                            "State": {
                                "Status": "running",
                                "Running": True,
                                "Pid": 456,
                                "StartedAt": "2026-12-16T10:00:00Z",
                                "ExitCode": 0,
                            },
                            "Config": {"Image": "nginx:latest"},
                        }
                    ]
                )
            )
        if argv[:2] == ["docker", "logs"]:
            return _run_result(stdout="docker-1\ndocker-2\n")
        return _run_result(missing=True)

    monkeypatch.setattr(service_tools, "run_command", fake_docker)
    docker = service_tools.service_status_and_logs("web", source="docker", tail_lines=2)
    assert docker["ok"] is True, docker
    assert docker["data"]["found"] is True and docker["data"]["active"] is True
    assert docker["data"]["container_name"] == "web"
    assert "docker-2" in docker["data"]["logs"]

    monkeypatch.setattr(
        service_tools,
        "run_command",
        lambda argv, **kwargs: _run_result(stdout="STATE : 4 RUNNING\n"),
    )
    windows = service_tools.service_status_and_logs("spooler", source="windows")
    assert windows["ok"] is True, windows
    assert windows["data"]["active"] is True

    monkeypatch.setattr(
        service_tools,
        "run_command",
        lambda argv, **kwargs: _run_result(missing=True),
    )
    missing = service_tools.service_status_and_logs("web", source="docker")
    assert missing["ok"] is True
    assert missing["data"]["available"] is False

    assert service_tools.service_status_and_logs("bad;name")["ok"] is False
    assert service_tools.service_status_and_logs("web", source="bogus")["ok"] is False


def test_service_restart_allowlisted(unlocked: Path, monkeypatch: pytest.MonkeyPatch):
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> dict[str, Any]:
        calls.append(argv)
        return _run_result(stdout="restarted")

    monkeypatch.setattr(service_tools, "run_command", fake_run)
    denied = service_tools.service_restart_allowlisted(
        "evil.service", source="systemd", approve=True
    )
    assert denied["ok"] is False
    assert "allowlist" in (denied["error"] or "").lower()
    assert calls == []

    monkeypatch.setenv("MCP_ALLOWED_SERVICES", "tim-mcp-ide.service, web")
    ok_result = service_tools.service_restart_allowlisted(
        "tim-mcp-ide.service", source="systemd", approve=True
    )
    assert ok_result["ok"] is True, ok_result
    assert ok_result["data"]["restarted"] is True
    assert ok_result["data"]["command"] == [
        "systemctl",
        "--user",
        "restart",
        "tim-mcp-ide.service",
    ]

    (unlocked / "mcp_services.json").write_text(
        json.dumps({"allowed_services": ["docker-app"]}), encoding="utf-8"
    )
    docker = service_tools.service_restart_allowlisted(
        "docker-app", source="docker", approve=True
    )
    assert docker["ok"] is True, docker
    assert docker["data"]["command"] == ["docker", "restart", "docker-app"]

    assert service_tools.service_restart_allowlisted(
        "tim-mcp-ide.service", source="systemd", approve=False
    )["ok"] is False
    assert service_tools.service_restart_allowlisted("bad;name", approve=True)["ok"] is False


# -- mesh / sync tools -------------------------------------------------------


def test_remote_peer_probe_http_ssh_and_ssrf(
    unlocked: Path, monkeypatch: pytest.MonkeyPatch
):
    for host in ("8.8.8.8", "169.254.169.254", "example.com"):
        blocked = mesh_sync_tools.remote_peer_probe(host)
        assert blocked["ok"] is False, host
        assert "ssrf" in (blocked["error"] or "").lower()

    monkeypatch.setattr(
        mesh_sync_tools,
        "_fetch_json",
        lambda url, timeout: (
            {"load": {"cpu": 0.5}, "disk": [{"mount": "/"}], "gpu": [{"name": "K80"}]},
            None,
            False,
        ),
    )
    http_probe = mesh_sync_tools.remote_peer_probe("127.0.0.1")
    assert http_probe["ok"] is True, http_probe
    assert http_probe["data"]["reachable"] is True
    assert http_probe["data"]["source"] == "http"
    assert http_probe["data"]["endpoint"] == "/health"
    assert http_probe["data"]["gpu"][0]["name"] == "K80"

    monkeypatch.setattr(
        mesh_sync_tools, "_fetch_json", lambda url, timeout: (None, "down", False)
    )
    monkeypatch.setattr(
        mesh_sync_tools.shutil,
        "which",
        lambda name: "/usr/bin/ssh" if name == "ssh" else None,
    )

    def fake_ssh(argv: list[str], **kwargs: Any) -> dict[str, Any]:
        joined = " ".join(argv)
        if "uptime" in joined:
            return _run_result(stdout=" 10:00:00 up 1 day, load average: 0.10, 0.20, 0.30\n")
        if "df" in joined:
            return _run_result(stdout="Filesystem Size Used Avail Use% Mounted on\n/dev/sda1 100G 40G 60G 40% /\n")
        if "nvidia-smi" in joined:
            return _run_result(stdout="Tesla K80, 25, 2048, 11441, 55\n")
        return _run_result(missing=True)

    monkeypatch.setattr(mesh_sync_tools, "run_command", fake_ssh)
    ssh_probe = mesh_sync_tools.remote_peer_probe("127.0.0.1")
    assert ssh_probe["ok"] is True, ssh_probe
    assert ssh_probe["data"]["reachable"] is True
    assert ssh_probe["data"]["source"] == "ssh"
    assert ssh_probe["data"]["load"] is not None
    assert ssh_probe["data"]["disk"][0]["use_percent"] == "40%"
    assert ssh_probe["data"]["gpu"][0]["name"] == "Tesla K80"

    monkeypatch.setattr(mesh_sync_tools.shutil, "which", lambda name: None)
    unreachable = mesh_sync_tools.remote_peer_probe("127.0.0.1")
    assert unreachable["ok"] is True
    assert unreachable["data"]["reachable"] is False
    assert mesh_sync_tools.remote_peer_probe("127.0.0.1", health_port=0)["ok"] is False


def test_remote_peer_probe_pins_resolved_address(
    monkeypatch: pytest.MonkeyPatch,
):
    seen: list[str] = []
    monkeypatch.setattr(
        mesh_sync_tools, "validate_mesh_host", lambda host: ("peer.test", ["127.0.0.1"])
    )

    def fake_fetch(url: str, timeout: float):
        seen.append(url)
        return {"load": 0.1}, None, False

    monkeypatch.setattr(mesh_sync_tools, "_fetch_json", fake_fetch)
    probe = mesh_sync_tools.remote_peer_probe("peer.test", health_port=9123)
    assert probe["ok"] is True, probe
    assert probe["data"]["peer_host"] == "peer.test"
    assert seen == ["http://127.0.0.1:9123/health"]


def test_remote_workspace_sync_security_and_fallback(
    unlocked: Path, monkeypatch: pytest.MonkeyPatch
):
    (unlocked / "app" / "artifact.txt").write_text("data\n", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> dict[str, Any]:
        calls.append(argv)
        return {**_run_result(stdout="sent"), "truncated": False}

    monkeypatch.setattr(
        mesh_sync_tools.shutil,
        "which",
        lambda name: "/usr/bin/rsync" if name == "rsync" else None,
    )
    monkeypatch.setattr(mesh_sync_tools, "run_command", fake_run)
    synced = mesh_sync_tools.remote_workspace_sync(
        "app/artifact.txt", "127.0.0.1", "/srv/app/artifact.txt", approve=True
    )
    assert synced["ok"] is True, synced
    assert synced["data"]["available"] is True and synced["data"]["executed"] is True
    assert synced["data"]["copy_tool"] == "rsync"
    assert calls and calls[0][0].endswith("rsync")
    assert "-az" in calls[0]

    dry = mesh_sync_tools.remote_workspace_sync(
        "app/artifact.txt", "127.0.0.1", "/srv/app/artifact.txt",
        dry_run=True, approve=True,
    )
    assert dry["ok"] is True, dry
    assert "--dry-run" in dry["data"]["command"]

    for local, host, remote in (
        ("../outside.txt", "127.0.0.1", "/srv/x"),
        ("app/artifact.txt", "8.8.8.8", "/srv/x"),
        ("app/artifact.txt", "127.0.0.1", "relative/path"),
        ("app/artifact.txt", "127.0.0.1", "/srv/../etc/passwd"),
        ("app/artifact.txt", "127.0.0.1", "/srv/x;rm -rf /"),
        ("app/artifact.txt", "127.0.0.1", "/srv/x$(id)"),
    ):
        blocked = mesh_sync_tools.remote_workspace_sync(
            local, host, remote, approve=True
        )
        assert blocked["ok"] is False, (local, host, remote)

    assert mesh_sync_tools.remote_workspace_sync(
        "app/artifact.txt", "127.0.0.1", "/srv/x", approve=False
    )["ok"] is False
    assert mesh_sync_tools.remote_workspace_sync(
        "app/artifact.txt", "127.0.0.1", "/srv/x", direction="sideways", approve=True
    )["ok"] is False

    monkeypatch.setattr(
        mesh_sync_tools.shutil,
        "which",
        lambda name: "/usr/bin/scp" if name == "scp" else None,
    )
    scp_dry = mesh_sync_tools.remote_workspace_sync(
        "app/artifact.txt", "127.0.0.1", "/srv/x", dry_run=True, approve=True
    )
    assert scp_dry["ok"] is True, scp_dry
    assert scp_dry["data"]["copy_tool"] == "scp"
    assert scp_dry["data"]["executed"] is False

    monkeypatch.setattr(mesh_sync_tools.shutil, "which", lambda name: None)
    missing = mesh_sync_tools.remote_workspace_sync(
        "app/artifact.txt", "127.0.0.1", "/srv/x", approve=True
    )
    assert missing["ok"] is True
    assert missing["data"]["available"] is False


# -- environment / dependency diagnostics ------------------------------------


def test_env_and_toolchain_audit_keys_only(
    unlocked: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        env_diag_tools,
        "_toolchain_report",
        lambda: {"python": {"available": True, "version": "3.12.0"}},
    )
    result = env_diag_tools.env_and_toolchain_audit()
    assert result["ok"] is True, result
    data = result["data"]
    assert data["env_exists"] is True and data["example_exists"] is True
    assert "API_TOKEN" in data["present_in_env"]
    assert "EXTRA_FLAG" in data["present_in_env"]
    assert "MISSING_KEY" in data["missing_from_env"]
    assert "EXPORTED" in data["extra_in_env"]
    serialized = json.dumps(result)
    assert "supersecretvalue" not in serialized
    assert "API_TOKEN" in serialized
    assert env_diag_tools.env_and_toolchain_audit(env_file="../outside.env")["ok"] is False

    monkeypatch.setattr(
        env_diag_tools,
        "_toolchain_report",
        lambda: {"python": {"available": True, "executable": sys.executable}},
    )
    result2 = env_diag_tools.env_and_toolchain_audit(
        env_file="missing.env", example_file="missing.example"
    )
    assert result2["ok"] is True, result2
    assert result2["data"]["env_exists"] is False
    assert result2["data"]["present_in_env"] == []


def test_dependency_tree_and_outdated(
    unlocked: Path, monkeypatch: pytest.MonkeyPatch
):
    (unlocked / "app" / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    (unlocked / "app" / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
    (unlocked / "app" / "Cargo.toml").write_text("[package]\nname='demo'\n", encoding="utf-8")

    def fake_run(argv: list[str], **kwargs: Any) -> dict[str, Any]:
        if "pip" in argv:
            return _run_result(
                stdout=json.dumps(
                    [{"name": "requests", "version": "1.0", "latest_version": "2.0"}]
                )
            )
        if argv[0] == "npm":
            return _run_result(
                exit_code=1,
                stdout=json.dumps(
                    {"react": {"current": "17", "wanted": "18", "latest": "18"}}
                ),
            )
        if argv[0] == "cargo":
            return _run_result(
                stdout="demo v0.1\n├── serde v1.0\n│   └── serde_derive v1.0 (*)\n"
            )
        return _run_result(missing=True)

    monkeypatch.setattr(env_diag_tools, "run_command", fake_run)
    python = env_diag_tools.dependency_tree_and_outdated(
        ecosystem="python", path="app"
    )
    assert python["ok"] is True, python
    assert python["data"]["available"] is True
    assert python["data"]["outdated"][0]["name"] == "requests"
    assert python["data"]["outdated"][0]["latest_version"] == "2.0"

    filtered = env_diag_tools.dependency_tree_and_outdated(
        ecosystem="python", package="other", path="app"
    )
    assert filtered["ok"] is True and filtered["data"]["outdated"] == []

    node = env_diag_tools.dependency_tree_and_outdated(ecosystem="node", path="app")
    assert node["ok"] is True, node
    assert node["data"]["outdated"][0]["name"] == "react"
    auto = env_diag_tools.dependency_tree_and_outdated(ecosystem="auto", path="app")
    assert auto["ok"] is True and auto["data"]["ecosystem"] == "python"

    rust = env_diag_tools.dependency_tree_and_outdated(
        ecosystem="rust", package="serde", path="app"
    )
    assert rust["ok"] is True, rust
    assert rust["data"]["available"] is True
    assert rust["data"]["conflicts"]

    monkeypatch.setattr(
        env_diag_tools,
        "run_command",
        lambda argv, **kwargs: _run_result(missing=True),
    )
    missing = env_diag_tools.dependency_tree_and_outdated(ecosystem="node", path="app")
    assert missing["ok"] is True and missing["data"]["available"] is False

    assert env_diag_tools.dependency_tree_and_outdated(ecosystem="bogus")["ok"] is False
    assert env_diag_tools.dependency_tree_and_outdated(path="../")["ok"] is False


# -- hardware / asset tools --------------------------------------------------


def _png_bytes(width: int = 320, height: int = 240) -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
        + b"\x00" * 4
    )


def _wav_bytes() -> bytes:
    fmt = struct.pack("<HHIIHH", 1, 2, 44100, 176400, 4, 16)
    data = b"\x00" * 8000
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(data)) + data
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _glb_bytes() -> bytes:
    document = {
        "asset": {"version": "2.0", "generator": "pytest"},
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
        "nodes": [{"name": "root"}],
        "materials": [{"name": "mat"}],
        "accessors": [{"count": 6, "min": [-1, -2, -3], "max": [1, 2, 3]}],
    }
    payload = json.dumps(document).encode("utf-8")
    total = 12 + 8 + len(payload)
    return (
        struct.pack("<4sII", b"glTF", 2, total)
        + struct.pack("<I4s", len(payload), b"JSON")
        + payload
    )


def _jpeg_bytes() -> bytes:
    return b"\xff\xd8\xff\xc0\x00\x11" + struct.pack(">BHHB", 8, 200, 300, 3) + b"\x00" * 8


def _webp_bytes(width: int = 640, height: int = 480) -> bytes:
    return (
        b"RIFF"
        + struct.pack("<I", 22)
        + b"WEBP"
        + b"VP8X"
        + struct.pack("<I", 10)
        + b"\x00" * 4
        + (width - 1).to_bytes(3, "little")
        + (height - 1).to_bytes(3, "little")
    )


def test_inspect_asset_metadata_formats(
    unlocked: Path, monkeypatch: pytest.MonkeyPatch
):
    assets = unlocked / "assets"
    assets.mkdir()
    (assets / "pic.png").write_bytes(_png_bytes())
    (assets / "sound.wav").write_bytes(_wav_bytes())
    (assets / "model.glb").write_bytes(_glb_bytes())
    (assets / "mesh.obj").write_text(
        "mtllib test.mtl\n"
        "o Cube\n"
        "v 0 0 0\nv 1 0 0\nv 0 1 0\n"
        "vt 0 0\nvn 0 0 1\n"
        "usemtl MatA\nf 1 2 3\n",
        encoding="utf-8",
    )
    (assets / "photo.jpg").write_bytes(_jpeg_bytes())
    (assets / "image.webp").write_bytes(_webp_bytes())
    (assets / "blob.bin").write_bytes(b"\x00\x01\x02\x03")

    monkeypatch.setattr(
        hardware_asset_tools.shutil,
        "which",
        lambda name: None,
    )
    png = hardware_asset_tools.inspect_asset_metadata("assets/pic.png")
    assert png["ok"] is True, png
    assert png["data"]["format"] == "png"
    assert png["data"]["width"] == 320 and png["data"]["height"] == 240
    assert png["data"]["color_type_name"] == "rgba"

    wav = hardware_asset_tools.inspect_asset_metadata("assets/sound.wav")
    assert wav["ok"] is True, wav
    assert wav["data"]["format"] == "wav"
    assert wav["data"]["channels"] == 2
    assert wav["data"]["sample_rate"] == 44100
    assert wav["data"]["bit_depth"] == 16
    assert wav["data"]["duration_seconds"] > 0

    glb = hardware_asset_tools.inspect_asset_metadata("assets/model.glb")
    assert glb["ok"] is True, glb
    assert glb["data"]["format"] == "glb"
    assert glb["data"]["mesh_count"] == 1
    assert glb["data"]["vertex_estimate"] == 6
    assert glb["data"]["triangle_estimate"] == 2
    assert glb["data"]["bounding_box"] == {"min": [-1.0, -2.0, -3.0], "max": [1.0, 2.0, 3.0]}

    obj = hardware_asset_tools.inspect_asset_metadata("assets/mesh.obj")
    assert obj["ok"] is True, obj
    assert obj["data"]["format"] == "obj"
    assert obj["data"]["vertex_count"] == 3
    assert obj["data"]["triangle_estimate"] == 1
    assert "MatA" in json.dumps(obj["data"])

    jpeg = hardware_asset_tools.inspect_asset_metadata("assets/photo.jpg")
    assert jpeg["ok"] is True, jpeg
    assert jpeg["data"]["width"] == 300 and jpeg["data"]["height"] == 200

    webp = hardware_asset_tools.inspect_asset_metadata("assets/image.webp")
    assert webp["ok"] is True, webp
    assert webp["data"]["width"] == 640 and webp["data"]["height"] == 480

    assert hardware_asset_tools.inspect_asset_metadata("assets/blob.bin")["ok"] is False
    assert hardware_asset_tools.inspect_asset_metadata("../outside.png")["ok"] is False


def test_serial_and_usb_devices_sysfs(
    unlocked: Path, monkeypatch: pytest.MonkeyPatch
):
    fake_dev = unlocked / "fake_dev"
    fake_by_id = fake_dev / "serial" / "by-id"
    fake_tty = unlocked / "fake_tty"
    fake_usb = unlocked / "fake_usb"
    fake_by_id.mkdir(parents=True)
    (fake_dev / "ttyUSB0").write_text("", encoding="utf-8")
    tty_device = fake_tty / "ttyUSB0" / "device"
    tty_device.mkdir(parents=True)
    (tty_device / "idVendor").write_text("10c4\n", encoding="utf-8")
    (tty_device / "idProduct").write_text("ea60\n", encoding="utf-8")
    (tty_device / "manufacturer").write_text("Silicon Labs\n", encoding="utf-8")
    (tty_device / "product").write_text("CP2102 UART\n", encoding="utf-8")
    (fake_by_id / "usb-Silicon_Labs_CP2102-if00-port0").symlink_to(fake_dev / "ttyUSB0")
    usb_dir = fake_usb / "1-1"
    usb_dir.mkdir(parents=True)
    (usb_dir / "idVendor").write_text("046d\n", encoding="utf-8")
    (usb_dir / "idProduct").write_text("c52b\n", encoding="utf-8")
    (usb_dir / "manufacturer").write_text("Logitech\n", encoding="utf-8")
    (usb_dir / "product").write_text("Unifying Receiver\n", encoding="utf-8")

    monkeypatch.setattr(hardware_asset_tools, "DEV_ROOT", fake_dev)
    monkeypatch.setattr(hardware_asset_tools, "SERIAL_BY_ID_DIR", fake_by_id)
    monkeypatch.setattr(hardware_asset_tools, "SYS_TTY_ROOT", fake_tty)
    monkeypatch.setattr(hardware_asset_tools, "SYS_USB_DEVICES", fake_usb)
    monkeypatch.setattr(hardware_asset_tools, "_pyserial_ports", lambda: None)
    monkeypatch.setattr(hardware_asset_tools.sys, "platform", "linux")

    result = hardware_asset_tools.serial_and_usb_devices()
    assert result["ok"] is True, result
    data = result["data"]
    assert data["available"] is True
    assert data["count"] == 1
    port = data["serial_ports"][0]
    assert port["device"] == str(fake_dev / "ttyUSB0")
    assert port["vid"] == "10c4" and port["pid"] == "ea60"
    assert port["manufacturer"] == "Silicon Labs"
    assert port["product"] == "CP2102 UART"
    assert port["by_id"] == "usb-Silicon_Labs_CP2102-if00-port0"
    assert data["usb_devices"][0]["vid"] == "046d"
    assert data["usb_devices"][0]["product"] == "Unifying Receiver"

    # Graceful degradation when nothing is present.
    empty = unlocked / "empty"
    empty.mkdir()
    monkeypatch.setattr(hardware_asset_tools, "DEV_ROOT", empty / "dev")
    monkeypatch.setattr(hardware_asset_tools, "SERIAL_BY_ID_DIR", empty / "by-id")
    monkeypatch.setattr(hardware_asset_tools, "SYS_TTY_ROOT", empty / "tty")
    monkeypatch.setattr(hardware_asset_tools, "SYS_USB_DEVICES", empty / "usb")
    degraded = hardware_asset_tools.serial_and_usb_devices()
    assert degraded["ok"] is True, degraded
    assert degraded["data"]["serial_ports"] == []
    assert degraded["data"]["usb_devices"] == []
    assert degraded["data"]["available"] is False
