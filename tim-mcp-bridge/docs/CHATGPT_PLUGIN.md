# ChatGPT custom MCP server — endpoint, configuration, verification

Status: **read-only MCP surface verified end to end from a real OAuth 2.1 client
(S256 PKCE, dynamic client registration, bearer, `initialize`, `tools/list`,
`tools/call`).** The only step left is the public HTTPS face, which needs one
toggle in the Tailscale admin console, and the ChatGPT-side connector, which
needs a ChatGPT workspace that is allowed to create custom MCP servers.

## 1. What is being exposed

The existing bridge is unchanged. ChatGPT talks to the second, separate,
read-only HTTP surface that already existed for Gemini Connected Apps
(`src/bridge/http_readonly.py`). The stdio bridge that Antigravity, the Gemini
CLI and Freebuff spawn is a different process and is untouched.

| Property | Value |
| --- | --- |
| Transport | MCP Streamable HTTP (POST `/mcp`, stateless; MCP `2025-06-18`) |
| Local bind | `127.0.0.1:8790` (loopback only) |
| Public origin | `https://livingroom-ms-7e51.tail80d449.ts.net` |
| **MCP endpoint** | `https://livingroom-ms-7e51.tail80d449.ts.net/mcp` |
| Authentication | OAuth 2.1: authorization code + PKCE S256, DCR (RFC 7591), refresh tokens, `WWW-Authenticate` resource metadata, RFC 9207 `iss` |
| Anonymous access | none — `/mcp` returns `401` without a live bearer token |
| Consent | `/authorize` requires `BRIDGE_HTTP_OWNER_SECRET` (owner passphrase) |
| Tools | 13 read-only; `ide_write_file`, `ide_run_task`, `ide_start_server`, `ide_stop_server` are **not registered** |
| Audit | every call appends to `data/bridge_audit.jsonl` |
| Secrets | `.secrets/bridge-http.env` (mode 0600, gitignored), OAuth state in `data/bridge_oauth.json` (hashed tokens) |

The public face is a Tailscale Funnel route from `https://<host>.<tailnet>.ts.net:443`
to the loopback listener. Funnel is outbound-initiated by `tailscaled`; no port
is forwarded on the router and no inbound firewall rule is opened. Optional
OAuth-based alternative: OpenAI Secure MCP Tunnel (section 6), which keeps the
server entirely off the public internet but needs an OpenAI Platform
organization with tunnel permissions.

## 2. ChatGPT account requirements (checked against the current OpenAI docs)

From the OpenAI Help Center article *Connecting custom MCP servers in ChatGPT*
(updated 2026-12-08) and `developers.openai.com/plugins/deploy/connect-chatgpt`:

* Custom MCP server connections are documented for **ChatGPT Business and
  Enterprise/Edu on ChatGPT web**. On Business only admins/owners can create
  and publish; on Enterprise/Edu admins grant **Create plugins with MCPs** via
  RBAC.
* **No geo restrictions.** Mobile is not supported; the connection is made on
  `chatgpt.com`.
* Developer mode is **no longer required**: the flow is **Plugins → + → Add
  custom MCP server**.
* Supported transports: SSE and Streamable HTTP (Streamable HTTP recommended,
  normally at `/mcp`). Auth options: **OAuth**, **No authentication**, **OAuth
  or no authentication**. Use **OAuth** here; never "No authentication".
* If your plan does not offer *Add custom MCP server*, that is a product gate,
  not a fault in this server.

## 3. Enabling the public HTTPS endpoint (one time)

Funnel is not enabled on this tailnet yet. Enable it for this node:

<https://login.tailscale.com/f/funnel?node=n4VL1JddB611CNTRL>

Then apply it (it is also re-applied at every boot by
`tim-mcp-funnel.service`):

```bash
systemctl --user restart tim-mcp-funnel
tailscale funnel status          # expect https://livingroom-ms-7e51.tail80d449.ts.net -> 127.0.0.1:8790
```

Check it from outside your network before touching ChatGPT:

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://livingroom-ms-7e51.tail80d449.ts.net/mcp   # 401
curl -s https://livingroom-ms-7e51.tail80d449.ts.net/.well-known/oauth-protected-resource  # resource=…/mcp
```

`401` is the correct answer: reachable, and refusing anonymous callers.

## 4. Add it in ChatGPT

1. Sign in at <https://chatgpt.com> with a workspace allowed to create custom
   MCP servers (section 2), in a desktop browser on this machine so the consent
   page is reachable.
2. Open <https://chatgpt.com/plugins> → **+** → **Add custom MCP server**.
3. Name: `Tim Bridge`. Description: *Read-only access to Tim's JAWBS workspace
   and local IDE service.*
4. **Connection:** *Server URL* → `https://livingroom-ms-7e51.tail80d449.ts.net/mcp`
   (include `/mcp`; do not use a `Tunnel` selection here).
5. **Authentication:** **OAuth**. Leave Client ID / Client Secret empty — the
   server supports Dynamic Client Registration. (If ChatGPT shows the exact
   redirect URI it will use, it is
   `https://chatgpt.com/connector_platform_oauth_redirect`; it is already
   allowlisted.)
6. Tick **I understand and want to continue** → **Create as a plugin**.
7. ChatGPT redirects to the bridge's consent page. Enter the value of
   `BRIDGE_HTTP_OWNER_SECRET` from `.secrets/bridge-http.env`:

   ```bash
   grep BRIDGE_HTTP_OWNER_SECRET /home/livingroom/JAWBS/.secrets/bridge-http.env
   ```

   → **Approve access**.
8. ChatGPT returns with the connection created and lists the discovered tools:
   13 read-only tools, each marked read-only.
9. Install the plugin, start a **new** conversation, type `@`, select
   **Tim Bridge**, and ask something that forces a call, e.g.
   *"@Tim Bridge list my projects and the git status of copper-eq"*.

## 5. Persistence

| Unit | What it does | Enabled |
| --- | --- | --- |
| `tim-mcp-bridge-http.service` | runs `scripts/run_bridge_http.sh` on `127.0.0.1:8790`, `Restart=always` | yes |
| `tim-mcp-funnel.service` | one-shot that re-asserts `tailscale funnel --bg 8790` | yes |
| `tim-mcp-ide.service` | IDE backend on `127.0.0.1:8787` (pre-existing) | yes |
| `tailscaled.service` | system unit, Funnel/TLS host | enabled at boot |

```bash
systemctl --user status tim-mcp-bridge-http.service
journalctl --user -u tim-mcp-bridge-http -n 20
tail -20 /home/livingroom/JAWBS/data/bridge_http.log
```

Tailscale Funnel survives reboots on its own (the route is stored in
`tailscaled` state); the unit is belt-and-braces. User units only start at boot
when lingering is enabled for the account, otherwise they start at first login:
`loginctl enable-linger livingroom` (needs elevation) if this machine ever boots
to a login prompt rather than straight into the desktop.

## 6. Alternative: OpenAI Secure MCP Tunnel (no public endpoint)

Use this instead of Funnel if the bridge should never be reachable from the
internet. Requires an OpenAI **Platform organization** with **Tunnels Read +
Manage** (to create) and **Tunnels Read + Use** (to run the client and to
select the tunnel in ChatGPT), plus a runtime API key. The tunnel must be
associated with the target ChatGPT workspace, or it will not appear in the
Plugins dialog.

```bash
# 1. Download the client (no sudo): https://github.com/openai/tunnel-client/releases/latest
# 2. Create the tunnel at https://platform.openai.com/settings/organization/tunnels
export CONTROL_PLANE_API_KEY="$(cat ~/.config/tunnel-client/runtime.key)"
tunnel-client init --sample sample_mcp_http_local --profile tim-bridge \
  --tunnel-id tunnel_XXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX \
  --mcp-server-url http://127.0.0.1:8790/mcp
tunnel-client doctor --profile tim-bridge --explain
tunnel-client run --profile tim-bridge
```

Then in ChatGPT pick **Connection → Tunnel → `tunnel_…`** instead of the Server
URL. OAuth caveat from OpenAI's docs: authorization-server metadata can travel
through the tunnel, but the authorization server itself is not tunneled — point
`BRIDGE_HTTP_ISSUER` at whatever origin the browser can reach for `/authorize`,
or keep Funnel for the OAuth leg only.

For boot persistence, add a unit modelled on `tim-mcp-funnel.service`:
`ExecStart=/path/to/tunnel-client run --profile-file /home/livingroom/.config/tunnel-client/tim-bridge.yaml`,
`Restart=always`, API key via `EnvironmentFile` (never argv).

## 7. Verification

```bash
../scripts/chatgpt_mcp_probe.py                                     # loopback
../scripts/chatgpt_mcp_probe.py --url https://livingroom-ms-7e51.tail80d449.ts.net
```

The probe drives discovery, the anonymous `401`, DCR with ChatGPT's redirect,
a rejected foreign redirect, the consent page, PKCE token exchange,
`initialize`, `tools/list`, two real read-only tool calls, refusal of
`ide_write_file`, and a bogus-token `401`. It exits non-zero on any failure.

Last run against `http://127.0.0.1:8790`: **14/14 checks passed**
(`tim-mcp-bridge 1.0.0`, protocol `2025-06-18`, 13 tools, 0 write tools).
Unit and stdio suites: `pytest tim-mcp-bridge/tests -q` → 26 passed, and
`../scripts/mcp_probe.py` (the Antigravity/CLI path) still reports 17 tools.

## 8. What is not verified, and why

1. **The public HTTPS leg.** Tailscale Funnel is not enabled on the tailnet, so
   no request has crossed the internet yet. The probe has only been run against
   loopback; re-run it with `--url https://livingroom-ms-7e51.tail80d449.ts.net`
   after section 3.
2. **ChatGPT's own connection.** Requires a Business/Enterprise workspace (or a
   plan where the Plugins dialog offers custom MCP servers) signed in to
   `chatgpt.com`. The consent, tool discovery and a real `@Tim Bridge` call must
   be observed there.
3. **A tunnel-backed connection** (section 6) needs your Platform tunnel ID and
   runtime key; nothing was created on your OpenAI account.

## 9. Revoking access

* ChatGPT: remove the plugin (Settings → Plugins) — Google and ChatGPT also
  `POST /revoke`.
* Locally: delete the token entries in `data/bridge_oauth.json` and
  `systemctl --user restart tim-mcp-bridge-http`.
* Full stop: `systemctl --user disable --now tim-mcp-bridge-http tim-mcp-funnel`
  and `tailscale funnel reset`.
