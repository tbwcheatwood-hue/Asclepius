# tim-mcp-bridge

A stdio [MCP](https://modelcontextprotocol.io) server that gives AI assistants
(Freebuff and other stdio MCP clients) real access to the JAWBS workspace: project listing, file
reads, git status/diffs, task discovery and execution, and dev-server control.

It does not have a UI, a database or a network listener. Clients spawn it as a
child process and speak JSON-RPC over stdin/stdout.

## Layout

| Path | Purpose |
| --- | --- |
| `src/bridge/server.py` | MCP tool surface (core + modular suites) |
| `src/bridge/tools/` | Modular tool suites (104 tools, tiered read/write/exec) |
| `src/bridge/protocol/` | MCP Tasks, Apps (`ui`), Skills and extension helpers |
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
  API; it does not offer a stdio transport. Freebuff and other clients on this
  machine spawn `run_bridge.sh` and speak JSON-RPC over stdin/stdout. That is
  the integration that works today and is what `tests/` and `scripts/mcp_probe.py`
  exercise.
- **Protocol version.** mcp-lite negotiates `2025-06-18` and `2025-03-26`. The
  official Python SDK used here negotiates `2025-11-25`; `scripts/mcp_probe.py`
  prints it on every run.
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
owner secret to approve consent. Dynamic discovery on that surface also hides
write/exec tools from `tool_search` and `tool_describe`. Setup, tunnel options
and what is still blocked are in [docs/GEMINI_CONNECTED_APPS.md](docs/GEMINI_CONNECTED_APPS.md).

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

### Next-generation suites

Dynamic exposure keeps model context small: when more than 25 tools are
registered, the server exposes discovery and orchestration tools first.
`tool_search` finds tools by BM25/regex, `tool_describe` loads full schemas on
demand, and `call_discovered_tool` dispatches a searched tool through the same
tier gate and audit log. `run_code_mode` runs a sandboxed Python orchestration
script with a `tools` namespace; every proxied call keeps the normal write gate
and audit. Set `MCP_TOOL_EXPOSURE_MODE=full` to register every tool directly.

| Suite | Tools | Tiers | Notes |
| --- | --- | --- | --- |
| Dynamic discovery / Code Mode | `tool_search`, `tool_describe`, `run_code_mode`, `call_discovered_tool` | read, exec | BM25 search, on-demand schemas, AST-validated sandbox |
| MCP protocol extensions | `task_submit`, `task_status`, `task_result`, `task_cancel`, `ui_emit_widget`, `skills_list`, `skills_read` | read, exec | Durable SQLite tasks, sanitized `ui` widgets, workspace `.mcp_skills/` |
| LSP navigation | `lsp_find_symbol`, `lsp_references`, `lsp_rename_symbol`, `lsp_replace_symbol_body` | read, write | pyright/pylsp, rust-analyzer, typescript-language-server, clangd; Python AST fallback |
| Persistent code graph | `codegraph_build`, `codegraph_explore`, `codegraph_callers`, `codegraph_impact`, `codegraph_import_cycles` | read, write | SQLite `.mcp_state/codegraph.db`, incremental builds, Tarjan import cycles |
| DAP debugger | `dap_launch`, `dap_set_breakpoint`, `dap_step`, `dap_eval`, `dap_inspect_vars`, `dap_terminate` | read, exec | debugpy, codelldb/gdb, Node inspector; max 2 sessions |
| Security scanners | `sast_scan`, `secret_scan`, `dependency_cve_scan` | read | SARIF-normalized semgrep/bandit, redacting pure-Python secret scan, trivy/pip-audit/npm/cargo |
| Isolated Wayland GUI | `gui_launch`, `gui_click`, `gui_type`, `gui_close`, `gui_screenshot` | read, exec | Private `dbus-run-session` + headless kwin/weston virtual compositor |
| CDP + Blender | `cdp_perf_trace`, `cdp_heap_snapshot`, `cdp_css_inspect`, `blender_inspect_scene`, `blender_run_bpy` | read, exec | Loopback/mesh CDP only, stdlib WebSocket fallback; headless `blender --background` |
| Knowledge graph / docs / repair | `graph_add_entity`, `graph_link`, `graph_query_neighbors`, `graph_find_path`, `docs_resolve_library`, `docs_fetch_versioned`, `json_repair` | read, write | SQLite FTS5 graph, lockfile-pinned docs cache, zero-dependency JSON/JSONL repair |

Optional binaries degrade with structured `available: false` or actionable
errors when absent: language servers, DAP adapters, `semgrep`, `bandit`,
`gitleaks`, `trivy`, `pip-audit`, `kwin_wayland`, `weston`, `dbus-run-session`,
`blender`, and Python `websockets`. Daemon sessions (LSP, DAP, Wayland, tasks)
are cleaned up by `atexit`, signal handlers and timeout eviction.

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
| `BRIDGE_WRITE_ALLOW` | `mcp-integration-test` | comma-separated top-level projects writes may touch; ignored when `BRIDGE_PROJECT_CONFIG` is set |
| `BRIDGE_WORKSPACE` | repo root | the only tree the bridge can see; in project-config mode it must contain `project_root` |
| `BRIDGE_PROJECT_CONFIG` | unset | operator JSON selecting one project root and approved named tasks |
| `BRIDGE_IDE_URL` | `http://127.0.0.1:8787` | IDE backend probed by `ide_status` |
| `MCP_TOOL_EXPOSURE_MODE` | `dynamic` (>25 tools) | `dynamic` discovery surface or `full` direct registration |
| `MCP_ALLOWED_HOSTS` | empty | comma-separated public hosts explicitly allowed for external fetches |
| `MCP_ALLOWED_SERVICES` | empty | comma-separated service names allowed for restart/log tools |
| `BRIDGE_LSP_TIMEOUT_SEC` | `20` | per-request LSP timeout |
| `BRIDGE_LSP_IDLE_TTL_SEC` | `300` | idle LSP client eviction time |

Every allow and deny is appended to `data/bridge_audit.jsonl`; task results are
kept in `data/bridge_runs.jsonl`. `.env`, `.git`, `.venv`, `node_modules` and key
material are never readable, and `service_status` only probes loopback.

## Project-scoped chess workflow

For an authorized local client, set `BRIDGE_PROJECT_CONFIG` to an operator-owned
JSON file. The client still spawns `/home/livingroom/JAWBS/scripts/run_bridge.sh`;
the launcher keeps ownership of `PYTHONPATH`, the read-only default and the other
bridge variables. The operator supplies the project root, the approved tasks and
the write switch.

Example config at `/path/to/chess-parent/bridge-config.json`:

```json
{
  "project_root": "chess",
  "tasks": {
    "build": {
      "argv": ["/home/livingroom/JAWBS/tim-mcp-bridge/.venv/bin/python", "-m", "compileall", "-q", "src"],
      "cwd": ".",
      "timeout_seconds": 60
    },
    "typecheck": {
      "argv": ["/home/livingroom/JAWBS/tim-mcp-bridge/.venv/bin/python", "-m", "compileall", "-q", "src", "tests"],
      "cwd": ".",
      "timeout_seconds": 60
    },
    "test": {
      "argv": ["/home/livingroom/JAWBS/tim-mcp-bridge/.venv/bin/python", "-m", "pytest", "-q"],
      "cwd": ".",
      "timeout_seconds": 120
    }
  }
}
```

`project_root` is absolute, or relative to the config file. It must resolve
inside `BRIDGE_WORKSPACE` and is the only tree file and task operations can
touch. The config file itself is protected from writes. `BRIDGE_WRITE_ALLOW` is
not used in this mode: the selected project root is the write scope. Keep the
config file outside the project root when possible, and use `BRIDGE_DATA_DIR` to
put audit and run records outside the project.

```bash
BRIDGE_WORKSPACE=/path/to/chess-parent \
BRIDGE_PROJECT_CONFIG=/path/to/chess-parent/bridge-config.json \
BRIDGE_READ_ONLY=false \
BRIDGE_DATA_DIR=/path/to/chess-parent/data \
/home/livingroom/JAWBS/scripts/run_bridge.sh
```

The tool contract for tasks is fixed by the operator config: each task has an
`argv` list, a `cwd` inside `project_root`, and a finite timeout. Command
strings, shell fragments, executable overrides and environment maps are
rejected. The bridge returns the task name, exit status, captured stdout/stderr,
`timed_out` and `truncated` fields, and a failed task returns `ok: false` while
keeping the nonzero exit status and output. Approval of a task approves executing
the current project code that the task runs, such as tests. Use absolute trusted
executables in `argv`; package installation must be a separate approved task.

First calls from the local MCP client:

1. Read-only: `bridge_health` and `ide_list_tasks` with `{"project": "."}`.
2. Write-enabled: `ide_write_file` with `{"path": "src/chess_engine.py", "content": "...", "approve": true}`.
3. Approved task: `ide_run_task` with `{"project": ".", "task": "test", "approve": true, "timeout_seconds": 120}`.

This project config does not declare a preview server; the chess fixture is
exercised offline by its build and test tasks. The existing preview tools keep
their current behavior.

A refusal is a normal result, never an exception the model has to guess at:

```json
{"ok": false, "tool": "ide_write_file", "error": {"code": "APPROVAL_REQUIRED", "message": "..."}}
```
