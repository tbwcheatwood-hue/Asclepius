# Gemini Connected Apps over MCP — feasibility, configuration, verification

Status: **working locally, verified end to end against a real MCP client flow.
Not yet connected to Google**, because that step needs a public HTTPS origin and
a Google account that satisfies Google's rollout gates.

## Verdict

The bridge *can* be reached from Gemini Web and the Gemini mobile app, but not
in its current form and not through the desktop app.

| Surface | Can it use this MCP server? |
| --- | --- |
| Gemini CLI | Yes — unchanged, over stdio (already working) |
| Gemini Web / mobile, as a **Custom Connected App** | Yes, via a second, read-only HTTP surface plus OAuth 2.1 (built here) |
| `gemini-desktop` (third-party Electron wrapper) | **Not natively.** It has no MCP support at all. It renders `gemini.google.com` in an iframe, so an account-level connection made on the web is the only way it could ever be used, and the OAuth consent redirect (`oauth-redirect.googleusercontent.com`) is not in the wrapper's allowed-navigation list, so consent must be completed in a real browser. |

## 1. What the existing bridge is

`src/bridge/server.py` — MCP over **stdio only**:

* Transport: JSON-RPC over stdin/stdout, spawned as a child process.
* Endpoint: none. It opens no socket and never listens (`grep` for
  `listen|serve|0.0.0.0` finds nothing in `src/bridge/`).
* Tools: 13 read-only (`bridge_health`, `bridge_capabilities`, `system_status`,
  `ide_status`, `ide_list_projects`, `ide_list_files`, `ide_read_file`,
  `ide_list_tasks`, `ide_git_status`, `ide_git_diff`, `ide_read_output`,
  `service_status`, `lm_studio_models`) and 4 write/execute
  (`ide_write_file`, `ide_run_task`, `ide_start_server`, `ide_stop_server`).
* Policy: `BRIDGE_READ_ONLY=true` by default, `BRIDGE_WRITE_ALLOW` limits writes,
  everything is scoped to `BRIDGE_WORKSPACE`, and every call is audited to
  `data/bridge_audit.jsonl`.
* Client config: `~/.gemini/settings.json` spawns `scripts/run_bridge.sh`.

Because there is no endpoint and no HTTP transport, **Google cannot connect to
it as-is**. That is the first hard blocker, and it is what this change solves.

## 2. What Google requires

From the Connected Apps Platform docs (MCP server guide, OAuth 2.1 guide, and
Gemini Apps Developer Mode guide, all updated Sept–Oct 2026):

* **Transport:** Streamable HTTP, a single endpoint that accepts `POST` for all
  JSON-RPC calls, spec revision **2025-03-26 or later**. The legacy HTTP+SSE
  transport is not supported. A stateless server may answer optional `GET`
  requests with `405`.
* **Reachability:** a public **HTTPS** endpoint (port 443).
* **Authentication:** if the server is not public, OAuth **2.1 authorization
  code + PKCE (S256)**. Discovery document at
  `/.well-known/oauth-authorization-server` (falling back to
  `/.well-known/openid-configuration`), which must return **HTTP 200** and
  contain `authorization_endpoint`, `token_endpoint`, `response_types_supported`
  containing `"code"`, and a **`registration_endpoint`**.
* **Dynamic Client Registration (RFC 7591)** is the default path; if the server
  has no DCR, the Client ID/Secret can be entered by hand in the console UI
  instead.
* **Redirect URIs** must be one of
  `https://oauth-redirect.googleusercontent.com/{r,a}/*`,
  `https://oauth-redirect-sandbox.googleusercontent.com/{r,a}/*`, or
  `https://oauth-redirect-test.googleusercontent.com/{r,a}/*`.
* **Refresh tokens** are strongly recommended and should not rotate on refresh
  (Persistent Linking); a `/revoke` endpoint is optional but recommended.
* **Tool annotations** (`readOnlyHint`, `destructiveHint`) should be declared.
* **Account gates:** 18+, **in the US**, **personal** Google account (work and
  school accounts are excluded), **Keep Activity on**, English only, and the app
  must be added from the **Gemini web app** (it then appears in mobile).

Two integration paths exist:

1. **Gemini Apps Developer Mode** — `gemini.google.com/devmode`. Paste any
   deployed public HTTPS MCP URL, no console registration. Intended for
   testing your own server.
2. **Google Connected Console** — `connected.google.com/console`. Requires an
   access request, app metadata (512×512 icon, description, ≥3 capabilities,
   ≥3 example prompts), **domain ownership verification**, then review before
   publishing.

## 3. What was built

A second, deliberately separate surface. The stdio bridge is unchanged.

| File | Purpose |
| --- | --- |
| `src/bridge/http_readonly.py` | Read-only Streamable HTTP MCP endpoint (`/mcp`) plus an OAuth 2.1 authorization server (DCR, PKCE, refresh, revoke) |
| `scripts/run_bridge_http.sh` | Launcher; forces `BRIDGE_READ_ONLY=true` |
| `src/bridge/server.py` | Additive: `include_write_tools`, `transport_label`, `server_options`; explicit `ToolAnnotations` |

Design choices, all in service of the constraints:

* **Read-only by construction.** The HTTP surface builds the server with
  `include_write_tools=False`; the four write/execute tools are never
  registered, so they cannot be listed or called. `BRIDGE_READ_ONLY=true` is
  also forced in the launcher. No shell, no task execution, no file writes.
* **No unauthenticated endpoint.** Every `/mcp` request needs a live bearer
  token; there is no bootstrap or health route without auth. Anonymous requests
  get `401` with `WWW-Authenticate: Bearer resource_metadata="…"`.
* **Consent needs the owner secret.** `/authorize` shows an approval page that
  requires `BRIDGE_HTTP_OWNER_SECRET`; without it the server refuses to start.
* **Redirect allowlist.** DCR rejects any `redirect_uri` that is not a Google
  account-linking host (loopback is allowed for local testing only).
* **Tokens are hashed at rest** (SHA-256) in `data/bridge_oauth.json`, mode
  `0600`, already ignored by the root `.gitignore`.
* **Binds to `127.0.0.1`** by default; exposure is a separate, deliberate step.

## 4. Verified locally (17/17 checks)

Run against a live server with a real HTTP client:

| Check | Result |
| --- | --- |
| DCR registers a client with a Google redirect URI | 201 |
| DCR rejects a non-Google redirect URI | 400 |
| `/authorize` serves the consent page | 200 |
| Wrong owner passphrase does not authorize | no redirect |
| Correct passphrase issues a code | 302 + `code` |
| Token exchange with PKCE | 200, access + refresh |
| Authorization code replay | 400 |
| PKCE verifier mismatch | 400 |
| `refresh_token` grant | 200, new access token |
| `/mcp` without a bearer token | 401 |
| `initialize` | 200, `tim-mcp-bridge 1.0.0` |
| `tools/list` | 13 tools, all read-only |
| Write/execute tools advertised | none |
| `readOnlyHint` annotation on every tool | true |
| `tools/call bridge_capabilities` | 200, `"transport": "streamable-http"` |
| `tools/call ide_write_file` | `Unknown tool`, `isError: true`, no file created |
| `/revoke` | 200 |
| Existing stdio contract tests | 14 passed |
| Real stdio MCP handshake (`scripts/mcp_probe.py`) | handshake, discovery and all calls succeeded |

## 5. Connecting it to Gemini

### Step 1 — start the read-only HTTP surface

```bash
cd /home/livingroom/JAWBS
export BRIDGE_HTTP_OWNER_SECRET="$(head -c 32 /dev/urandom | base64)"   # save this
./scripts/run_bridge_http.sh
```

It listens on `127.0.0.1:8790`. `scripts/run_bridge_http.sh --selftest` prints
the surface without starting a listener.

### Step 2 — give it a public HTTPS origin

Google needs `https://`, so the loopback listener must be tunnelled. Nothing is
exposed until you do this yourself:

```bash
# Preferred: a named tunnel on a domain you own (stable URL, own DNS)
cloudflared tunnel create gemini-tim-bridge
cloudflared tunnel route dns gemini-tim-bridge bridge.example.com
cloudflared tunnel run --url http://127.0.0.1:8790 gemini-tim-bridge

# Quick test only: throwaway URL that changes on every restart
cloudflared tunnel --url http://127.0.0.1:8790
```

Then restart the server with the public origin, so the discovery document
advertises the URLs Google must call:

```bash
BRIDGE_HTTP_ISSUER="https://bridge.example.com" \
BRIDGE_HTTP_OWNER_SECRET="…" ./scripts/run_bridge_http.sh
```

Check it from outside before touching Gemini:

```bash
curl -s https://bridge.example.com/.well-known/oauth-authorization-server | python3 -m json.tool
curl -s -o /dev/null -w '%{http_code}\n' https://bridge.example.com/mcp   # expect 401
```

A `401` here is correct: it proves the endpoint is reachable *and* refusing
anonymous calls.

### Step 3 — add it in Gemini

1. Open <https://gemini.google.com/devmode> (Settings → Gemini Apps Developer
   Mode), signed in with a personal account that meets the gates in §2.
2. **Choose an app → + Create new.**
3. **MCP Server URL:** `https://bridge.example.com/mcp`.
4. Leave OAuth Client ID/Secret blank — the server supports Dynamic Client
   Registration, so Gemini negotiates credentials itself.
5. Accept the security dialog → **Connect**.
6. A consent page opens. Enter the `BRIDGE_HTTP_OWNER_SECRET` value and approve.
7. Back in Gemini, the **Tool Schemas** tab should list 13 read-only tools with
   `Read-only` badges. **Available actions** confirms discovery.
8. Try `@tim-bridge list my projects` or "what's the git status of copper-eq?"
   and watch the **Event Log**.

For a permanent, published integration, register the same endpoint in the
Connected Console instead (`connected.google.com/console`), verify domain
ownership, and either keep DCR or paste a Client ID/Secret there.

### Step 4 — disconnect

Revoke from Gemini's **Connected Apps** page (Google also POSTs to `/revoke`),
or delete individual tokens by removing their entries from
`data/bridge_oauth.json` and restarting the server.

## 6. Preserving the Gemini CLI connection

* `~/.gemini/settings.json` was **not modified**. A timestamped backup was taken
  before any work: `~/.gemini/settings.json.bak-*`.
* The CLI still spawns `scripts/run_bridge.sh` (stdio) and still sees all 17
  tools; `scripts/mcp_probe.py` re-verified the handshake after the change.
* The HTTP surface is a different process with a different launcher, so it
  cannot affect the CLI's config, policy or transport.

## 7. What is not verified, and what still prevents a live Google connection

1. **Public HTTPS exposure is not set up.** No tunnel was started and no public
   ingress was opened, because that publishes a route to this machine and needs
   your explicit go-ahead.
2. **Google's rollout gates cannot be verified from here.** Custom apps need a
   personal Google account, 18+, located in the US, with Keep Activity on and
   the UI in English. If any of those is false, the "Custom apps" section will
   not offer an MCP URL field at all — that is a product gate, not a fault in
   this server.
3. **Whether Developer Mode accepts a tunnel hostname is untested.** Google
   documents "your server's public HTTPS endpoint" for Developer Mode and
   requires domain verification only for the Connected Console path, but this
   has not been confirmed against a live account.
4. **Gemini desktop is not a supported MCP surface.** No native MCP support
   exists in the `gemini-desktop` wrapper (no `mcp` reference anywhere in its
   `src/`). Connected Apps live in the account, so if a connection is made on
   the web it should appear in the wrapper's embedded web app — untested, and
   consent cannot be completed inside the wrapper because
   `oauth-redirect.googleusercontent.com` is not in its allowed-navigation list.
