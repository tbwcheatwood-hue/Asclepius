# tim-mcp-bridge

A stdio [MCP](https://modelcontextprotocol.io) server that gives AI assistants
(Gemini CLI, Freebuff) real access to the JAWBS workspace: project listing, file
reads, git status/diffs, task discovery and execution, and dev-server control.

It does not have a UI, a database or a network listener. Clients spawn it as a
child process and speak JSON-RPC over stdin/stdout.

## Layout

| Path | Purpose |
| --- | --- |
| `src/bridge/server.py` | MCP tool surface (core + modular suites) |
| `src/bridge/tools/` | Modular tool suites (58 tools, tiered read/write/exec) |
| `src/bridge/workspace.py` | Path scoping, policy, audit, task execution |
| `scripts/run_bridge.sh` (repo root) | Launcher every client is configured to spawn |
| `tests/` | Contract tests: real files, real subprocesses |

## Setup

```bash
cd tim-mcp-bridge
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
```

## Test

```bash
cd tim-mcp-bridge
./.venv/bin/python -m pytest tests -q
```

## Run

Normally a client spawns it. To inspect the tool surface by hand:

```bash
../scripts/run_bridge.sh --selftest   # prints tools and policy as JSON
../scripts/run_bridge.sh              # speaks MCP on stdin/stdout
```

## Why this is not built on `mcp-lite`

[fiberplane/mcp-lite](https://github.com/fiberplane/mcp-lite) is a TypeScript,
fetch-first MCP server framework. It was evaluated and not adopted, because
replacing this server with it would lose working integration:

- **Transport.** mcp-lite documents an HTTP + SSE transport built on the Fetch
  API; it does not offer a stdio transport. Gemini CLI and Freebuff on this
  machine spawn `run_bridge.sh` and speak JSON-RPC over stdin/stdout. That is
  the integration that works today and is what `tests/` and `scripts/mcp_probe.py`
  exercise.
- **Protocol version.** mcp-lite negotiates `2025-06-18` and `2025-03-26`. The
  official Python SDK used here negotiates `2025-11-25`, the version the
  installed Gemini CLI (0.72.1) actually speaks; `scripts/mcp_probe.py` prints it
  on every run.
- **Runtime.** The tools operate on a Python workspace layer, the Python IDE
  backend and Python task runner (`workspace.py`, 14 contract tests). A
  TypeScript core would add a second runtime and a rewrite of that policy code
  without adding a protocol feature we need.

The HTTP surface Google Connected Apps needs already exists in
`src/bridge/http_readonly.py` and is read-only by construction, so there is no
remaining gap a fetch-style framework would close.

## Remote read-only surface (Gemini Connected Apps)

Gemini Web and the Gemini mobile app can only reach an MCP server over public
HTTPS with Streamable HTTP and OAuth 2.1, which this stdio bridge is not. A
separate, read-only surface covers that case without touching the CLI setup:

```bash
BRIDGE_HTTP_OWNER_SECRET="…" ../scripts/run_bridge_http.sh   # 127.0.0.1:8790/mcp
../scripts/run_bridge_http.sh --selftest                      # print the surface
```

It registers only the read-only tools (the four write/execute tools do not
exist on that server), requires a bearer token on every request, and needs the
owner secret to approve consent. Setup, tunnel options and what is still blocked are in [docs/GEMINI_CONNECTED_APPS.md](docs/GEMINI_CONNECTED_APPS.md).

ChatGPT custom MCP servers use the same read-only surface: the OAuth server also
accepts ChatGPT's connector callbacks, advertises RFC 9207 issuer identification
and `offline_access`, and serves the path-suffixed resource metadata. Endpoint,
account requirements, persistence and the probe are in
[docs/CHATGPT_PLUGIN.md](docs/CHATGPT_PLUGIN.md).

## Tools

Read-only (always available):

`bridge_health`, `bridge_capabilities`, `system_status`, `ide_status`,
`ide_list_projects`, `ide_detect_languages`, `ide_search`, `ide_list_files`,
`ide_read_file`, `ide_list_tasks`,
`ide_git_status`, `ide_git_diff`, `ide_read_output`, `service_status`,
`lm_studio_models`

`ide_detect_languages` reports languages found in source files, project markers,
and available local runtimes. `ide_list_tasks` discovers manifest scripts and
native test/build tasks for Python, JavaScript/TypeScript, Rust, Go, C/C++, PHP,
Ruby, Java/Kotlin, .NET, Swift, Dart, Elixir, Julia, and Haskell projects.
`ide_search` searches workspace text files while skipping protected and build
directories.

Write/execute (need `approve=true` **and** `BRIDGE_READ_ONLY=false`):

`ide_write_file`, `ide_run_task`, `ide_start_server`, `ide_stop_server`

## Modular tool suites

The tools in `src/bridge/tools/` share one response envelope (`ok`, `data`,
`error`, `truncated`, `duration_ms`) and an explicit permission tier.
`src/bridge/tools/manifest.json` is the single source of truth for tool names,
modules, tiers and descriptions; the bridge and IDE server both load it. Tools in
the `write` and `exec` tiers are not registered on the remote read-only surface
and are blocked by write-mode (`BRIDGE_READ_ONLY`) on the stdio and IDE
surfaces.

| Tool | Module | Tier | Description |
| --- | --- | --- | --- |
| `git_status` | `git_tools` | read | Branch, ahead/behind, staged, unstaged and untracked files. |
| `git_diff` | `git_tools` | read | Unified diff with optional staged mode, path filter and line cap. |
| `git_log` | `git_tools` | read | Compact recent commit history. |
| `git_blame` | `git_tools` | read | Line-scoped blame for one file. |
| `git_branch_create` | `git_tools` | write | Create a branch, optionally checking it out. |
| `git_worktree_add` | `git_tools` | write | Add a worktree inside the workspace. |
| `git_worktree_remove` | `git_tools` | write | Remove a workspace worktree. |
| `git_stage_and_commit` | `git_tools` | write | Stage explicit paths only and commit. |
| `git_show` | `git_tools` | read | Commit metadata and a line-capped patch for one revision. |
| `git_stash_or_restore` | `git_tools` | write | Stash changes, pop a stash or restore explicit paths. |
| `run_pytest` | `exec_tools` | exec | Run pytest and return parsed counts and tracebacks. |
| `run_linter` | `exec_tools` | exec | Run ruff, flake8 or eslint with structured diagnostics. |
| `run_allowlisted_cmd` | `build_test_tools` | exec | Run an allowlisted binary with `shell=False` and a timeout. |
| `run_tests` | `build_test_tools` | exec | Auto-detect and run pytest, npm, vitest, jest or cargo tests. |
| `run_linter_and_typecheck` | `build_test_tools` | exec | Run available linters and typecheckers with normalized diagnostics. |
| `run_build` | `build_test_tools` | exec | Auto-detect and run npm, cargo, Python or make builds. |
| `ripgrep_search` | `code_intel` | read | Regex workspace search via `rg` or Python fallback. |
| `ast_outline` | `code_intel` | read | Classes, structs, functions and methods for Python, JS/TS, Rust, C/C++ and HTML. |
| `patch_file` | `code_intel` | write | Atomic line-range replacement with unified diff. |
| `find_files` | `code_intel` | read | Discover workspace files matching a glob. |
| `find_symbol_references` | `code_intel` | read | Find symbol definitions and call-site references. |
| `dependency_map` | `code_intel` | read | Declared dependencies and scripts from project manifests. |
| `gpu_telemetry` | `sys_tools` | read | GPU VRAM, utilization, temperature and compute PIDs. |
| `tailscale_status` | `sys_tools` | read | Local Tailscale node and peer list. |
| `port_and_process_check` | `runtime_tools` | read | Check a local TCP port and report the listener PID/process. |
| `read_process_logs` | `runtime_tools` | read | Tail stdout/stderr and status for a tracked background process. |
| `start_background_process` | `runtime_tools` | exec | Start a named, allowlisted background process with ring-buffered logs. |
| `stop_background_process` | `runtime_tools` | exec | Terminate a tracked background process cleanly. |
| `list_local_models` | `swarm_tools` | read | List models on an OpenAI-compatible local/LAN worker. |
| `delegate_to_worker` | `swarm_tools` | exec | Send a bounded completion request to a local/LAN/Tailscale worker. |
| `memory_search` | `data_web_tools` | read | Search persistent shared project memory. |
| `sqlite_query` | `data_web_tools` | read | Read-only SQLite SELECT/PRAGMA/EXPLAIN query. |
| `fetch_url_markdown` | `data_web_tools` | read | Fetch an HTTP(S) page and convert it to clean Markdown. |
| `memory_upsert` | `data_web_tools` | write | Create or update a persistent project memory record. |
| `scratchpad_search` | `context_tools` | read | Search persistent workspace scratchpad notes and decisions. |
| `sqlite_inspect` | `context_tools` | read | Read-only SQLite SELECT/EXPLAIN inspection. |
| `scratchpad_upsert` | `context_tools` | write | Create or update a persistent scratchpad note with tags. |
| `read_file_lines` | `file_edit_tools` | read | Read a 1-indexed line window with line numbers. |
| `replace_exact_block` | `file_edit_tools` | write | Replace an exact text block with uniqueness checking. |
| `patch_line_range` | `file_edit_tools` | write | Atomically replace an inclusive line range. |
| `apply_unified_diff` | `file_edit_tools` | write | Apply a multi-file unified diff atomically with rollback. |
| `create_or_overwrite_file` | `file_edit_tools` | write | Create or overwrite a workspace file. |
| `move_or_delete_file` | `file_edit_tools` | write | Move, rename or delete one workspace file. |
| `browser_screenshot` | `browser_tools` | write | Headless Chromium screenshot saved inside the workspace. |
| `browser_dom_snapshot` | `browser_tools` | read | Truncated visible-text DOM snapshot for a selector. |
| `browser_console_and_network_audit` | `browser_tools` | exec | Run bounded UI actions and report errors, warnings and failed requests. |
| `mcp_list_upstream_servers` | `mcp_proxy_tools` | read | List configured child MCP servers and their tool filters. |
| `mcp_search_and_call` | `mcp_proxy_tools` | exec | List or call a tool on an allowlisted child MCP server. |
| `doc_index_build` | `doc_index_tools` | write | Build a SQLite FTS5 documentation index with optional embeddings. |
| `doc_search` | `doc_index_tools` | read | Search indexed documentation with hybrid vector and BM25 ranking. |
| `service_status_and_logs` | `service_tools` | read | Inspect a systemd, Windows or Docker service and tail its logs. |
| `service_restart_allowlisted` | `service_tools` | exec | Restart a service only when explicitly allowlisted. |
| `remote_peer_probe` | `mesh_sync_tools` | read | Probe a private or Tailscale peer for health, load, disk and GPU stats. |
| `remote_workspace_sync` | `mesh_sync_tools` | write | Sync workspace artifacts with a private or Tailscale peer. |
| `env_and_toolchain_audit` | `env_diag_tools` | read | Audit toolchain versions and compare .env key names only. |
| `dependency_tree_and_outdated` | `env_diag_tools` | read | Report outdated packages or dependency trees for Python, Node or Rust. |
| `inspect_asset_metadata` | `hardware_asset_tools` | read | Inspect 3D, audio and image asset headers without raw dumps. |
| `serial_and_usb_devices` | `hardware_asset_tools` | read | Enumerate serial interfaces and USB devices with VID/PID details. |

### Browser tool safety

All browser tools validate the target URL against the local/mesh policy and
install a request guard before page navigation. The guard allows local/mesh
HTTP(S) origins plus `about:`, `data:`, and `blob:` URLs. It aborts page
requests and redirects to public, cloud metadata, and `file:` origins. The final
page URL is checked again after navigation and after each audit action.

## Policy

| Variable | Default | Effect |
| --- | --- | --- |
| `BRIDGE_READ_ONLY` | `true` | blocks every write/execute tool |
| `BRIDGE_KILL_SWITCH` | `false` | refuses every tool except `bridge_health` |
| `BRIDGE_WRITE_ALLOW` | `mcp-integration-test` | comma-separated top-level projects writes may touch |
| `BRIDGE_WORKSPACE` | repo root | the only tree the bridge can see |
| `BRIDGE_IDE_URL` | `http://127.0.0.1:8787` | IDE backend probed by `ide_status` |

Every allow and deny is appended to `data/bridge_audit.jsonl`; task results are
kept in `data/bridge_runs.jsonl`. `.env`, `.git`, `.venv`, `node_modules` and key
material are never readable, and `service_status` only probes loopback.

A refusal is a normal result, never an exception the model has to guess at:

```json
{"ok": false, "tool": "ide_write_file", "error": {"code": "APPROVAL_REQUIRED", "message": "..."}}
```
