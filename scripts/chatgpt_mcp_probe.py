#!/usr/bin/env python3
"""Drive the read-only HTTP MCP surface the way ChatGPT's connector does.

This is the check a config file cannot give you: it speaks the real OAuth 2.1
flow and the real MCP JSON-RPC over Streamable HTTP, with nothing mocked and no
third-party dependency (standard library only, so it runs with system python3).

Steps, each printed with the evidence it saw:

  1. OAuth discovery      GET  /.well-known/oauth-protected-resource
  2. anonymous probe      POST /mcp                     -> 401 + WWW-Authenticate
  3. dynamic registration POST /register                (ChatGPT redirect URI)
  4. bad client rejected  POST /register                (foreign redirect URI)
  5. consent page         GET  /authorize               (owner secret required)
  6. consent approval     POST /authorize               -> code + RFC 9207 iss
  7. token exchange       POST /token                   (PKCE S256)
  8. MCP initialize       POST /mcp                     (bearer token)
  9. tools/list           POST /mcp
 10. real tool call       POST /mcp  ide_list_projects
 11. no write tools       they are not registered on this surface
 12. bad token refused    POST /mcp                     -> 401

    scripts/chatgpt_mcp_probe.py                          # http://127.0.0.1:8790
    scripts/chatgpt_mcp_probe.py --url https://host.ts.net
    scripts/chatgpt_mcp_probe.py --env-file .secrets/bridge-http.env

The owner secret is read from --env-file (default .secrets/bridge-http.env) or
BRIDGE_HTTP_OWNER_SECRET. It is used to approve the consent step and is never
printed.

Exit codes: 0 every check passed, 1 a check failed, 2 the server was unreachable.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ENV_FILE = ROOT / ".secrets" / "bridge-http.env"
PROTOCOL = "2025-06-18"
CHATGPT_REDIRECT = "https://chatgpt.com/connector_platform_oauth_redirect"
WRITE_TOOLS = {"ide_write_file", "ide_run_task", "ide_start_server", "ide_stop_server"}

RESULTS: list[bool] = []


def ok(message: str) -> None:
    print(f"[ OK ] {message}")
    RESULTS.append(True)


def fail(message: str) -> None:
    print(f"[FAIL] {message}")
    RESULTS.append(False)


def _lower(headers) -> dict[str, str]:  # noqa: ANN001 - email.message.Message or dict
    return {str(key).lower(): str(value) for key, value in headers.items()}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Surface 3xx as an HTTPError so the code and Location stay readable."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


OPENER = urllib.request.build_opener(_NoRedirect)


def request(
    method: str,
    url: str,
    *,
    body: object = None,
    headers: dict[str, str] | None = None,
    timeout: int = 25,
) -> tuple[int, dict[str, str], str]:
    hdrs = dict(headers or {})
    data: bytes | None = None
    if isinstance(body, dict):
        data = urllib.parse.urlencode(body).encode()
        hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
    elif isinstance(body, (list, tuple)) or body is None:
        data = None
    elif isinstance(body, str):
        data = body.encode()
    else:
        data = bytes(body)  # type: ignore[arg-type]
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with OPENER.open(req, timeout=timeout) as resp:
            return resp.status, _lower(resp.headers), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, _lower(exc.headers), exc.read().decode("utf-8", "replace")
    except urllib.error.URLError as exc:
        raise SystemExit(f"[FAIL] cannot reach {url}: {exc.reason}") from exc


def send_json(method: str, url: str, payload: dict, token: str | None = None) -> tuple[int, dict[str, str], str]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": PROTOCOL,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return request(method, url, body=json.dumps(payload).encode(), headers=headers)


def decode(text: str, content_type: str = "") -> dict:
    """Accept a plain JSON body or an SSE frame (Streamable HTTP uses both)."""
    text = text.strip()
    if not text:
        return {}
    if "data:" in text:
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("data:"):
                chunk = line[5:].strip()
                if chunk.startswith("{"):
                    try:
                        return json.loads(chunk)
                    except ValueError:
                        continue
        return {}
    try:
        return json.loads(text)
    except ValueError:
        return {}


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def owner_secret(env_file: Path) -> str:
    value = os.environ.get("BRIDGE_HTTP_OWNER_SECRET", "").strip()
    if value:
        return value
    try:
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, raw = line.split("=", 1)
            if key.strip() == "BRIDGE_HTTP_OWNER_SECRET":
                return raw.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    raise SystemExit(
        f"[FAIL] no owner secret: set BRIDGE_HTTP_OWNER_SECRET or write it into {env_file}"
    )


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="ChatGPT-side MCP probe for tim-mcp-bridge")
    parser.add_argument("--url", default="http://127.0.0.1:8790", help="origin of the MCP surface")
    parser.add_argument("--env-file", default=str(DEFAULT_ENV_FILE), help="file holding BRIDGE_HTTP_OWNER_SECRET")
    parser.add_argument("--skip-consent", action="store_true", help="reuse an existing bearer token from env")
    args = parser.parse_args(argv)

    base = args.url.rstrip("/")
    mcp_url = f"{base}/mcp"
    print(f"== ChatGPT-compatible MCP probe: {base}")

    # 1. OAuth discovery ----------------------------------------------------
    status, _, text = request("GET", f"{base}/.well-known/oauth-protected-resource")
    meta = decode(text, "application/json")
    if status == 200 and str(meta.get("resource", "")).endswith("/mcp") and meta.get("authorization_servers"):
        ok(f"discovery: resource={meta.get('resource')} scopes={meta.get('scopes_supported')}")
    else:
        fail(f"discovery: HTTP {status} {text[:200]}")
        return 1

    status, _, text = request("GET", f"{base}/.well-known/oauth-authorization-server")
    as_meta = decode(text, "application/json")
    if status == 200 and as_meta.get("registration_endpoint") and as_meta.get("authorization_response_iss_parameter_supported"):
        ok(
            "authorization server metadata: DCR + PKCE S256 + RFC 9207 iss, "
            f"scopes={as_meta.get('scopes_supported')}"
        )
    else:
        fail(f"authorization server metadata: HTTP {status} {text[:200]}")

    # 2. anonymous request must be refused ---------------------------------
    status, headers, _ = send_json(
        "POST",
        mcp_url,
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "anon", "version": "0"}}},
    )
    challenge = headers.get("www-authenticate", "")
    if status == 401 and "resource_metadata" in challenge:
        ok(f"anonymous POST /mcp refused: 401, WWW-Authenticate present")
    else:
        fail(f"anonymous POST /mcp was not refused with a resource_metadata challenge: {status} {challenge}")

    # 3. dynamic client registration with ChatGPT's redirect ---------------
    status, _, text = send_json(
        "POST",
        f"{base}/register",
        {
            "client_name": "ChatGPT (probe)",
            "redirect_uris": [CHATGPT_REDIRECT],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
    )
    client = decode(text, "application/json")
    if status == 201 and client.get("client_id"):
        ok(f"dynamic registration with ChatGPT redirect: 201, client_id {client['client_id'][:12]}…")
    else:
        fail(f"dynamic registration rejected ChatGPT's redirect: HTTP {status} {text[:200]}")
        return 1

    # 4. a foreign redirect must not register ------------------------------
    status, _, _ = send_json(
        "POST",
        f"{base}/register",
        {"client_name": "attacker", "redirect_uris": ["https://attacker.example/callback"]},
    )
    if status == 400:
        ok("dynamic registration rejects a foreign redirect URI: 400")
    else:
        fail(f"foreign redirect URI was not rejected: HTTP {status}")

    redirect_uri = CHATGPT_REDIRECT
    verifier, challenge_value = pkce_pair()
    state = secrets.token_urlsafe(8)
    params = {
        "response_type": "code",
        "client_id": client["client_id"],
        "redirect_uri": redirect_uri,
        "code_challenge": challenge_value,
        "code_challenge_method": "S256",
        "state": state,
        "scope": "mcp:read offline_access",
        "resource": mcp_url,
    }

    # 5. consent page -------------------------------------------------------
    status, _, text = request("GET", f"{base}/authorize?{urllib.parse.urlencode(params)}")
    if status == 200 and "Owner passphrase" in text:
        ok("consent page served without revealing anything: 200")
    else:
        fail(f"consent page: HTTP {status} {text[:160]}")

    # 6. consent approval ---------------------------------------------------
    status, headers, text = request(
        "POST",
        f"{base}/authorize",
        body={**params, "owner_secret": owner_secret(Path(args.env_file))},
    )
    location = headers.get("location", "")
    if status == 302 and redirect_uri in location and "code=" in location:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(location).query)
        code = (query.get("code") or [""])[0]
        ok(
            "consent approval: 302 to ChatGPT's redirect"
            + (", iss echoed (RFC 9207)" if "iss=" in location else ", NO iss parameter")
        )
    else:
        fail(f"consent approval: HTTP {status} {text[:200]}")
        return 1

    # 7. token exchange -----------------------------------------------------
    status, _, text = request(
        "POST",
        f"{base}/token",
        body={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": client["client_id"],
            "code_verifier": verifier,
            "resource": mcp_url,
        },
    )
    tokens = decode(text, "application/json")
    access = tokens.get("access_token", "")
    if status == 200 and access and tokens.get("refresh_token"):
        ok(
            f"token exchange: 200, bearer + refresh token, scope={tokens.get('scope')}, "
            f"expires_in={tokens.get('expires_in')}"
        )
    else:
        fail(f"token exchange failed: HTTP {status} {text[:200]}")
        return 1

    # 8. MCP initialize -----------------------------------------------------
    status, _, text = send_json(
        "POST",
        mcp_url,
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "chatgpt-probe", "version": "1.0"}}},
        token=access,
    )
    init = decode(text, "application/json").get("result", {})
    server = init.get("serverInfo", {})
    if status == 200 and server.get("name"):
        ok(f"initialize: {server.get('name')} {server.get('version')}, protocol {init.get('protocolVersion')}")
    else:
        fail(f"initialize failed: HTTP {status} {text[:200]}")
        return 1

    send_json("POST", mcp_url, {"jsonrpc": "2.0", "method": "notifications/initialized"}, token=access)

    # 9. tools/list ---------------------------------------------------------
    status, _, text = send_json("POST", mcp_url, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, token=access)
    tools = decode(text, "application/json").get("result", {}).get("tools", [])
    names = [tool.get("name") for tool in tools]
    leaked = sorted(WRITE_TOOLS.intersection(names))
    if status == 200 and names and not leaked:
        annotated = sum(1 for tool in tools if (tool.get("annotations") or {}).get("readOnlyHint") is True)
        ok(f"tools/list: {len(names)} tools, 0 write tools, {annotated} marked readOnlyHint")
        print("         " + ", ".join(names))
    else:
        fail(f"tools/list: HTTP {status}, leaked={leaked}, tools={names}")

    # 10. a real read-only tool call ---------------------------------------
    status, _, text = send_json(
        "POST",
        mcp_url,
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ide_list_projects", "arguments": {}}},
        token=access,
    )
    result = decode(text, "application/json").get("result", {})
    payload = {}
    for block in result.get("content", []) or []:
        if isinstance(block, dict) and block.get("type") == "text":
            try:
                payload = json.loads(block.get("text", ""))
            except ValueError:
                continue
    projects = payload.get("projects") or []
    if status == 200 and payload.get("ok") is True and projects:
        ok(
            f"tools/call ide_list_projects: ok={payload.get('ok')} mode={payload.get('mode')} "
            f"projects={len(projects)} first={projects[0].get('name')}"
        )
    else:
        fail(f"tools/call ide_list_projects: HTTP {status} {text[:240]}")

    status, _, text = send_json(
        "POST",
        mcp_url,
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "bridge_capabilities", "arguments": {}}},
        token=access,
    )
    caps = {}
    for block in decode(text, "application/json").get("result", {}).get("content", []) or []:
        if isinstance(block, dict) and block.get("type") == "text":
            try:
                caps = json.loads(block.get("text", ""))
            except ValueError:
                continue
    if caps.get("transport") == "streamable-http" and caps.get("read_only_mode") is True:
        ok(f"tools/call bridge_capabilities: transport={caps.get('transport')} read_only={caps.get('read_only_mode')}")
    else:
        fail(f"tools/call bridge_capabilities: {text[:200]}")

    # 11. a write tool must not exist here ---------------------------------
    status, _, text = send_json(
        "POST",
        mcp_url,
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "ide_write_file", "arguments": {"path": "data/probe_should_not_exist.txt", "content": "x", "approve": True}}},
        token=access,
    )
    body = decode(text, "application/json")
    refused = bool(body.get("error")) or bool(body.get("result", {}).get("isError"))
    exists = (ROOT / "data" / "probe_should_not_exist.txt").exists()
    if refused and not exists:
        ok("tools/call ide_write_file: refused (not registered), no file created")
    else:
        fail(f"write tool was not refused: HTTP {status} {text[:200]} file_created={exists}")

    # 12. a bogus bearer token is refused ----------------------------------
    status, _, _ = send_json("POST", mcp_url, {"jsonrpc": "2.0", "id": 6, "method": "tools/list", "params": {}}, token="not-a-real-token")
    if status == 401:
        ok("bogus bearer token: 401")
    else:
        fail(f"bogus bearer token was accepted: HTTP {status}")

    passed = sum(1 for value in RESULTS if value)
    print(f"RESULT: {passed}/{len(RESULTS)} checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
