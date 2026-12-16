"""Regression tests for defects found in the workspace and OAuth audit.

Each test pins one confirmed defect:

* ``ide_search`` read through a file symlink that escaped the workspace root.
* ``ide_read_file`` reported a SHA256 of the first 256 KiB, not the file.
* ``ide_git_diff`` passed a workspace-relative pathspec to a git process whose
  working directory was the project, so a scoped diff was always empty.
* The OAuth token store (clear-text client secrets) was readable as a normal
  workspace file.
* The ``refresh_token`` grant did not check that the token belonged to the
  presenting client.
* HTTP probes followed redirects off loopback, bypassing the loopback policy.
* The authorization redirect echoed ``state`` without URL-encoding it.
"""

from __future__ import annotations

import base64
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bridge.workspace import (  # noqa: E402
    BridgeError,
    Workspace,
    _LoopbackOnlyRedirects,
)

GIT = shutil.which("git")
needs_git = pytest.mark.skipif(GIT is None, reason="git is not installed")


def _workspace(root: Path) -> Workspace:
    app = root / "app"
    (app / "tests").mkdir(parents=True, exist_ok=True)
    (app / "tests" / "test_ok.py").write_text("def test_ok():\n    assert True\n")
    (app / "main.py").write_text("print('one')\n")
    (app / "pyproject.toml").write_text('[project]\nname = "app"\nversion = "0.0.0"\n')
    (root / "readme.md").write_text("# ws\n")
    return Workspace(root=root, read_only=True, kill_switch=False, write_allow=("app",))


# ------------------------------------------------------------------ search --


def test_search_does_not_read_through_a_file_symlink(tmp_path: Path):
    root = tmp_path / "ws"
    root.mkdir()
    ws = _workspace(root)
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("MARKER_ESCAPE 123\n")
    (root / "inside.txt").write_text("MARKER_ESCAPE inside\n")
    try:
        (root / "linked.txt").symlink_to(outside)
    except OSError:  # pragma: no cover - platform without symlink support
        pytest.skip("symlinks are not supported here")

    result = ws.search("MARKER_ESCAPE")

    paths = {match["path"] for match in result["matches"]}
    assert paths == {"inside.txt"}, result


def test_list_files_does_not_follow_directory_symlinks(tmp_path: Path):
    root = tmp_path / "ws"
    root.mkdir()
    ws = _workspace(root)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "leak.txt").write_text("hidden\n", encoding="utf-8")
    link = root / "app" / "linked_dir"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:  # pragma: no cover - platform without symlink support
        pytest.skip("symlinks are not supported here")

    result = ws.list_files("app", depth=2)
    entries = {entry["path"]: entry for entry in result["entries"]}
    assert entries["app/linked_dir"]["skipped"] is True
    assert not any(path.startswith("app/linked_dir/") for path in entries)


def test_write_toggle_script_updates_antigravity_config():
    script = Path(__file__).resolve().parents[2] / "scripts" / "mcp_write_toggle.sh"
    text = script.read_text(encoding="utf-8")
    assert "ANTIGRAVITY=\"$HOME/.gemini/config/mcp_config.json\"" in text
    assert "for path in (gem, agents, antigravity):" in text


# ---------------------------------------------------------------- read_file --


def test_read_file_sha256_covers_the_whole_file(tmp_path: Path):
    root = tmp_path / "ws"
    root.mkdir()
    ws = _workspace(root)
    payload = ("0123456789abcdef" * 20_000).encode("utf-8")  # ~320 KiB
    (root / "big.txt").write_bytes(payload)

    result = ws.read_file("big.txt")

    assert result["truncated"] is True
    assert result["bytes"] == len(payload)
    assert result["sha256"] == hashlib.sha256(payload).hexdigest()


# ---------------------------------------------------------------- git_diff --


def _commit_repo(path: Path) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
    subprocess.run([GIT, "init", "-q"], cwd=path, check=True, env=env)
    subprocess.run([GIT, "add", "-A"], cwd=path, check=True, env=env)
    subprocess.run([GIT, "commit", "-qm", "init"], cwd=path, check=True, env=env)


@needs_git
def test_git_diff_scoped_path_is_relative_to_the_project(tmp_path: Path):
    root = tmp_path / "ws"
    root.mkdir()
    ws = _workspace(root)
    _commit_repo(root / "app")
    (root / "app" / "main.py").write_text("print('two')\n")

    diff = ws.git_diff("app", "main.py")

    assert diff["bytes"] > 0, diff
    assert "print('two')" in diff["diff"]
    assert "app/main.py" not in diff["diff"]

    with pytest.raises(BridgeError) as excinfo:
        ws.git_diff("app", "../readme.md")
    assert excinfo.value.code == "PATH_DENIED"


# ------------------------------------------------------------- oauth store --


def test_oauth_token_store_is_not_a_readable_workspace_file(tmp_path: Path):
    root = tmp_path / "ws"
    root.mkdir()
    ws = _workspace(root)
    store = root / "data" / "bridge_oauth.json"
    store.parent.mkdir(parents=True, exist_ok=True)  # Workspace already creates data/
    store.write_text('{"clients": {"x": {"client_secret": "s3cret"}}}', encoding="utf-8")
    secrets_dir = root / ".secrets"
    secrets_dir.mkdir()
    (secrets_dir / "bridge-http.env").write_text("BRIDGE_HTTP_OWNER_SECRET=oops\n", encoding="utf-8")

    for protected in ("data/bridge_oauth.json", ".secrets/bridge-http.env"):
        with pytest.raises(BridgeError) as excinfo:
            ws.read_file(protected)
        assert excinfo.value.code == "PATH_DENIED"
    assert not any("s3cret" in match["text"] for match in ws.search("s3cret")["matches"])
    assert not any("oops" in match["text"] for match in ws.search("oops")["matches"])


# ------------------------------------------------------- loopback redirects --


def test_http_probes_refuse_redirects_off_loopback():
    handler = _LoopbackOnlyRedirects()
    request = Request("http://127.0.0.1:9/start", method="GET")

    with pytest.raises(URLError) as excinfo:
        handler.redirect_request(
            request, None, 302, "Found", {}, "http://169.254.169.254/latest/meta-data"
        )
    assert "loopback" in str(excinfo.value)

    followed = handler.redirect_request(request, None, 302, "Found", {}, "http://127.0.0.1:9000/next")
    assert followed.full_url == "http://127.0.0.1:9000/next"


# --------------------------------------------------- OAuth token endpoint ---


def _pkce_pair() -> tuple[str, str]:
    verifier = "a" * 48
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _register(client, name: str) -> dict:
    response = client.post(
        "/register",
        json={"redirect_uris": ["http://127.0.0.1:9999/callback"], "client_name": name},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _authorize(client, registration: dict, verifier_challenge: str, state: str = "xyz") -> str:
    response = client.post(
        "/authorize",
        data={
            "client_id": registration["client_id"],
            "response_type": "code",
            "redirect_uri": registration["redirect_uris"][0],
            "code_challenge": verifier_challenge,
            "state": state,
            "owner_secret": "owner-passphrase",
        },
        follow_redirects=False,
    )
    assert response.status_code == 302, response.text
    location = response.headers["location"]
    assert "code=" in location
    return location


@pytest.fixture()
def oauth_client(tmp_path: Path):
    from starlette.testclient import TestClient

    from bridge.http_readonly import Config, create_app

    root = tmp_path / "ws"
    root.mkdir()
    ws = _workspace(root)
    config = Config(
        issuer="http://127.0.0.1:8790",
        owner_secret="owner-passphrase",
        store_path=root / "data" / "bridge_oauth.json",
    )
    return TestClient(create_app(config, ws))


def test_refresh_token_grant_is_bound_to_its_client(oauth_client):
    verifier, challenge = _pkce_pair()
    client_a = _register(oauth_client, "Client A")
    location = _authorize(oauth_client, client_a, challenge, state="a&b=c#d")
    assert "state=a%26b%3Dc%23d" in location, location
    assert "#d" not in location, location
    code = location.split("code=", 1)[1].split("&", 1)[0]

    tokens = oauth_client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "client_id": client_a["client_id"],
            "client_secret": client_a["client_secret"],
            "code": code,
            "redirect_uri": client_a["redirect_uris"][0],
            "code_verifier": verifier,
        },
    )
    assert tokens.status_code == 200, tokens.text
    refresh = tokens.json()["refresh_token"]

    client_b = _register(oauth_client, "Client B")
    stolen = oauth_client.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "client_id": client_b["client_id"],
            "client_secret": client_b["client_secret"],
            "refresh_token": refresh,
        },
    )
    assert stolen.status_code == 400, stolen.text
    assert stolen.json()["error"] == "invalid_grant"

    renewed = oauth_client.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "client_id": client_a["client_id"],
            "client_secret": client_a["client_secret"],
            "refresh_token": refresh,
        },
    )
    assert renewed.status_code == 200, renewed.text
    assert renewed.json()["access_token"]
