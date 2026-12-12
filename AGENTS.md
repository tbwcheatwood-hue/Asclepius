# AGENTS.md — working in JAWBS

`JAWBS` is a monorepo of separate, unrelated sub-projects that happen to share a
checkout. Nothing here is a single build: each sub-project has its own language,
toolchain and entry point, and is built and tested on its own terms.

The maintained sub-projects:

| Path | What it is | Toolchain |
| --- | --- | --- |
| `copper-eq/` | Copper EQ: Python DSP and audio UI (biquad filters, AutoEQ, controller, desktop app) | Python 3, pytest |
| `Orbitarium/` | Orbitarium: Tk universe atlas, J2000 orrery, N-body sandbox and OpenGL 3.3 deep-sky renderer | Python 3.10+, Tk, pyglet 2.1, unittest |
| `k80-investig/` | Tesla K80 / Linux GPU driver investigation: recorded diagnostic baselines and system-state logs | shell, gcc, markdown |
| `k80-investig-tools/` | Diagnostic tools that produce those baselines: CUDA/Vulkan/driver probes in C | gcc, CUDA, Vulkan |
| `evolutionary_tree_spiral/` | Evolutionary tree spiral: a self-contained HTML/JS canvas visualization | static HTML, no build |
| `tim-mcp-bridge/` | Local stdio MCP bridge exposing the workspace and IDE backend to Antigravity CLI, Freebuff and the retired Gemini CLI | Python 3, `mcp` SDK, pytest |
| `living-atlas/` | Living Atlas: native desktop world atlas, museum gallery and cultural-evolution lab (one Pacific exhibit) | Godot 4.7.2, typed GDScript |
| `afterbeat/` | AFTERBEAT Studio: native GPU lyric-video editor with real H.264/AAC export and a YouTube Watch companion | Rust 2021, egui/eframe + wgpu, FFmpeg CLI, GTK/WebKitGTK (watch player) |
| `Home-Support-Desk/` | Home Support Desk: local-first manual and diagnostic assistant (FastAPI web app, hybrid search, local GGUF/Ollama AI); renamed copy of Kayock Support Desk | Python 3.10+, FastAPI, pytest |
| `Home-Fleet-Monitor/` | Home Fleet Monitor: local system, GPU, AI-server and small-fleet cockpit (Flask + `home_fleet_monitor/` package, SQLite history, uPlot frontend, hub and headless `--agent` modes); renamed copy of Kayock Fleet Monitor | Python 3.10+, Flask, psutil, pytest, ruff |
| `prism-foundry/` | PRISM FOUNDRY: native GPU motion studio with a local AI Director — "The Glass Observatory" demo, typed Patch Bay, timeline, LM Studio/Ollama Director, ComfyUI lab | Rust 2021, eframe/egui 0.31 + wgpu 24, FFmpeg CLI |

Other top-level directories are further, independent experiments; do not assume
one sub-project's conventions apply to another.

## Build, test, run

### `copper-eq/`

```bash
pytest copper-eq/tests/
# or, without pytest:
python3 -m unittest discover -s copper-eq/tests
```

Run from the repository root. The tests are the contract for the audio and UI
components, so a change to `src/copper_eq/` is not finished until they pass.

### `k80-investig-tools/`

Each tool builds to a single binary next to its source:

```bash
cd k80-investig-tools
gcc -O2 -Wall -Wextra -o k80_driver_test k80_driver_test.c -ldl -lm
gcc -O2 -Wall -Wextra -o vulkan_test vulkan_test.c -lvulkan
gcc -O2 -Wall -Wextra -o vulkan_enum vulkan_enum.c -ldl
```

Warnings are part of the build: `-Wall -Wextra` clean is the bar for a change.
`k80_cuda_test.cu` is compiled with `nvcc`; the committed `k80_kernels.ptx` is a
build artifact that is checked in on purpose so a machine without `nvcc` can
still load a kernel.

### `Orbitarium/`

```sh
cd Orbitarium
./Launch-Orbitarium.sh --setup            # local .venv with pyglet + Pillow
./.venv/bin/python -m unittest -v         # all unit and GUI tests (GUI needs a display)
ORBIT_GL_TEST=1 ./.venv/bin/python -m unittest test_shaders -v   # real GL shader compile
./Launch-Orbitarium.sh                    # atlas; Open 3D view starts the renderer
```

Tests are `unittest` modules named `test_*.py` at the sub-project root. The
catalog, state, ephemeris, camera, N-body, scene and shader-source tests run
without a display; `test_atlas.test_native_window` needs one. The renderer
smoke mode is `./.venv/bin/python -m engine.renderer <scene.json> --smoke`.
`pyproject.toml` and `requirements.txt` pin `pyglet>=2.1,<3`; Pyglet is no
longer vendored. The atlas must keep working without pyglet, and the renderer
must degrade to direct rendering when the HDR float framebuffer is missing.

### `tim-mcp-bridge/`

```bash
cd tim-mcp-bridge
./.venv/bin/python -m pytest tests -q        # contract tests, real files/subprocesses
../scripts/run_bridge.sh --selftest         # print the tool surface and policy
../scripts/run_bridge_http.sh --selftest    # read-only Streamable HTTP surface (Gemini)
../scripts/mcp_probe.py                     # real MCP handshake + real tool calls
../scripts/mcp_doctor.sh                    # bridge, protocol, policy, IDE, clients
../scripts/start_stack.sh                   # start IDE backend if needed, then check
../scripts/chatgpt_mcp_probe.py             # real OAuth + MCP over the read-only HTTP surface
../scripts/antigravity-bridge -p "..."      # agy + tim-bridge, read-only tools pre-approved
```

`scripts/run_bridge_http.sh` is a separate, deliberately read-only process that
serves the same tools over Streamable HTTP behind OAuth 2.1, for Google Gemini
Connected Apps. It never registers the write/execute tools, refuses to start
without `BRIDGE_HTTP_OWNER_SECRET`, and binds to loopback. The stdio launcher
and `~/.gemini/settings.json` are untouched by it. See
`tim-mcp-bridge/docs/GEMINI_CONNECTED_APPS.md`.

Clients spawn `scripts/run_bridge.sh`, which sets `PYTHONPATH` and the
`BRIDGE_*` policy variables; never hard-code those in a client's MCP config
(Gemini blocks dangerous env overrides such as `PYTHONPATH`). The IDE backend in
`src/ide_server/` is served by the user unit `tim-mcp-ide.service` on
`127.0.0.1:8787`, and its suite runs with `.venv/bin/python -m pytest tests/ide_server`.

### `living-atlas/`

```bash
cd living-atlas
./tools/fetch_engine.sh     # downloads Godot 4.7.2 into .tools/ (git-ignored, 74 MB)
./tools/run_tests.sh        # headless suite: content, routing, lab, guide, tour
./tools/launch.sh           # native window; falls back to the Compatibility renderer
./tools/install-linux.sh    # user-level install with a menu entry
```

`GODOT=/path/to/godot` overrides the engine binary. The suite is a `SceneTree`
script (`src/tests/test_runner.gd`), not a plugin, so it needs no addon. Content
packs in `content/*.json` are validated at boot; an error blocks the app and is
reported on the boot screen. The engine version is pinned in
`living-atlas/docs/ENGINE_VERSION.md`.

### `afterbeat/`

```bash
cd afterbeat
cargo build                                  # debug binary in target/debug
cargo test                                   # model, DSP, lyrics, export, AI suites
./target/debug/afterbeat --selftest          # analysis + frame-digest determinism
./target/debug/afterbeat --export out.mp4 --seconds 12   # real encode, ffprobe-verified
./target/debug/afterbeat                     # opens the editor on the bundled demo
cd watch-player && cargo build --release     # separate crate: YouTube Watch player
cd watch-player && cargo test                # 4 tests: id, stdin commands, page
```

`ffmpeg` and `ffprobe` must be on `PATH`. `afterbeat/` is **also its own git
repository** (nested inside JAWBS): commit AFTERBEAT work there, and expect the
parent repo to treat the folder as untracked. The watch player is its own workspace
on purpose (GTK/WebKitGTK): it speaks JSON clock lines on stdout and never touches
the project model. `--export` runs headless and prints the ffprobe facts it verified,
so a rendering change is checked with a real encode, not a screenshot. Golden-run
assets live in `assets/demo/` (CC0); `tools/install-linux.sh` installs the user-level
binary, demo assets and `.desktop` entry.

### `Home-Support-Desk/`

```bash
cd Home-Support-Desk
./Start-Linux.sh                    # creates .venv, installs requirements, serves http://localhost:8765
.venv/bin/python -m pytest -q       # offline suite (fake model servers, no real AI)
.venv/bin/python doctor.py          # environment check; exit 0 = ready
.venv/bin/python scripts/smoke_test.py   # end-to-end: real server + fake model server
```

Python 3.10 or newer is required. The launcher installs Python packages but
never system packages. `llama-server`, Ollama and `tesseract-ocr` are optional:
the app runs without them and shows an honest "AI needs attention" state. All
user data lives under `data/` (`KAYOCK_DATA_DIR` overrides it).

### `Home-Fleet-Monitor/`

```bash
cd Home-Fleet-Monitor
./setup_linux.sh                    # local .venv with Flask + psutil
.venv/bin/python -m pytest -q       # offline suite (no real hardware required)
.venv/bin/python -m ruff check .    # lint gate used by CI
./start_linux.sh                    # cockpit at http://127.0.0.1:5000
.venv/bin/python -m home_fleet_monitor.main --agent --port 5001  # headless node
```

`home_fleet_monitor/` is the only implementation: collectors (`nvidia`, `amd`,
`intel`, system), one fleet registry, SQLite WAL history with 10 s/60 s
rollups, MCC VRAM-fit, diagnostics and the AI Lab registry, plus the cockpit UI
served at `/` from `home_fleet_monitor/web/`. `--agent` runs collectors and the
telemetry routes only (no UI, history, MCC or AI Lab) for secondary rigs.
`run_monitor.py` is a thin compatibility shim that forwards to this package.

The launcher picks the first free port from 5000. `--host 0.0.0.0` exposes it to
the LAN. v4 settings and history live in `~/.local/share/home-fleet-monitor`
(`HFM_DATA_DIR` overrides it); GPU and AI-server probes are optional, and every
missing tool shows an honest `unavailable` state.

### `prism-foundry/`

```bash
cd prism-foundry
cargo build --release                        # or -p prism-app for debug
cargo test --workspace                       # 160 tests; the GPU tests need no window
./target/debug/prism-foundry                 # the studio window
./target/debug/prism-foundry --selftest      # device, bake, patch, 3 frame digests
./target/debug/prism-foundry --export out/film.mp4 [--seconds N] [--vertical|--square]
./target/debug/prism-foundry --still out/frame.png --time 12
./target/debug/prism-foundry --dump-params --reroute bloom
./tests/verify_export.sh out/film.mp4        # independent ffprobe check
./install.sh                                 # user-level binary, icon, menu entry and desktop shortcut
```

`prism-foundry/` is **its own git repository** (like `afterbeat/`): commit its
work there, and the parent repo treats the folder as untracked. `install.sh`
writes only for the current user: the binary and icon under `~/.local`, the app
menu entry, and a shortcut at `~/Desktop/PRISM-FOUNDRY.desktop`. It needs no
`sudo`; `--uninstall` removes all of it again.

A Cargo workspace of eleven crates with one frozen contract crate,
`prism-core` (`CONTRACTS.md` lists the cross-crate API). `prism-render` owns the
`wgpu`/WGSL stage, `prism-patch` the typed Patch Bay evaluator, `prism-media`
the supervised ffmpeg pipe and export verification, `prism-audio` the bundled
synthesised score plus FFT/onset bake, `prism-director` the LM Studio and Ollama
providers, `prism-comfy`/`prism-downloads` the generation and download paths,
`prism-hw` GPU identity and VRAM, `prism-ui`/`prism-app` the window and CLI.
`ffmpeg`/`ffprobe` must be on `PATH` for export. `STATUS.md` is the verification
ledger: it lists what was physically tested, what only passed headless, and what
is unverified. Keep it current, and never add a control that does nothing —
label it unavailable instead.

### `evolutionary_tree_spiral/`

Static assets — `evolutionary_tree_spiral.html` is self-contained and opens
directly in a browser. To serve it instead:

```bash
cd evolutionary_tree_spiral
python3 -m http.server
```

There is no bundler, no `package.json` and no dependency to install; a change
must keep working when the file is opened from `file://`.

## Conventions

### C diagnostic tools

- Stay dependency-light: reach for `dlopen`/`dlsym` against the system libraries
  the driver actually ships, or the standard library, before adding a library
  dependency. A probe that needs a build system to answer "is this driver
  working?" is the wrong shape.
- Return standard status codes so a shell caller can branch on them:
  `0` success, `1` test failure (the feature is present but the result is wrong),
  `2` missing hardware or driver (nothing to test).
- Print facts a baseline can be diffed on: one line per observation, include the
  driver/library version you observed, and never exit `0` when a check did not
  actually run.

### Investigation records in `k80-investig/`

- Baselines are structured and **immutable once recorded**: add a new dated
  record instead of editing an old one, so history stays comparable.
- Ship the system state the record was taken on (driver, kernel, GPU model,
  library versions) alongside the measurement, with a SHA256 checksum so a later
  reader can tell the log was not rewritten.

### `copper-eq/` Python

- Keep test coverage for the audio and UI components; a new DSP path or UI
  behaviour comes with a test.
- Do not introduce external runtime dependencies for the tests — the suite runs
  on the standard library plus what `pyproject.toml` already declares, with
  fakes in `tests/fakes.py` standing in for hardware.

## When you add a sub-project

Add it to the table above with its build and test commands. If a toolchain or
test runner changes in an existing sub-project, update this file in the same
commit: this document is the only place that records how these projects are run.
