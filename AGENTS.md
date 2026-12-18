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
| `living-atlas/` | Living Atlas: native desktop world atlas, museum gallery and cultural-evolution lab (one Pacific exhibit) | Godot 4.7.2, typed GDScript |
| `Home-Support-Desk/` | Home Support Desk: local-first manual and diagnostic assistant (FastAPI web app, hybrid search, local GGUF/Ollama AI); renamed copy of Kayock Support Desk | Python 3.10+, FastAPI, pytest |
| `Home-Fleet-Monitor/` | Home Fleet Monitor: local system, GPU, AI-server and small-fleet cockpit (Flask + `home_fleet_monitor/` package, SQLite history, uPlot frontend, hub and headless `--agent` modes); renamed copy of Kayock Fleet Monitor | Python 3.10+, Flask, psutil, pytest, ruff |
| `mental-health-check/` | Mental Health Check: offline screening library of 45 validated instruments (including PHQ-2 and GAD-2), adaptive triage and a DSM-5-TR reference workbench for adults (Tk desktop UI plus a UI-independent scoring core) | Python 3.10+, Tk, unittest |
| `universe-workbench/` | Universe Workbench: native OpenGL sky atlas, JPL ephemeris player, sourced five-stop tour and Schwarzschild black-hole lab | Python 3.10+, Pyglet 2.1, Pillow, unittest |
| `Black-Mirror-Ubuntu/` | Black Mirror Ubuntu edition: local LLM studio (model library, inference engines, server controller, compatibility and benchmark labs) | Node.js 24, Electron 45, npm, node test runner |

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
rollups, MCC VRAM-fit, diagnostics, the AI Lab registry, and an additive
topology map (canvas, discovery, racks, device docs, optional loopback MCP),
plus the cockpit UI served at `/` from `home_fleet_monitor/web/`. `--agent`
runs collectors and the telemetry routes only (no UI, history, MCC, AI Lab or
topology) for secondary rigs.
`run_monitor.py` is a thin compatibility shim that forwards to this package.

The launcher picks the first free port from 5000. `--host 0.0.0.0` exposes it to
the LAN. v4 settings, history and the topology map live in
`~/.local/share/home-fleet-monitor` (`HFM_DATA_DIR` overrides it); GPU and
AI-server probes are optional, and every missing tool shows an honest
`unavailable` state.

### `mental-health-check/`

```sh
cd mental-health-check
./run.sh                         # native Tk window; works from any directory
./run.sh --check                 # Python, Tk, and display readiness
python3 -m unittest discover -s tests -v   # core, UI, launcher, privacy; UI needs a display
```

`screening.py` and `instruments.py` are standard-library only, with no Tk,
file, network, or logging imports; answers live in memory only. There is no
dependency install step. A qualified clinician must review the wording, score
interpretation, and urgent-help flow before public release. See `README.md`,
`docs/SOURCES.md`, and `docs/PRIVACY_REVIEW.md`.

### `universe-workbench/`

```sh
cd universe-workbench
./setup.sh                                       # local .venv with Pyglet + Pillow
./.venv/bin/python -m unittest discover -s tests -v
./run.sh                                         # native window
./run.sh --start-stop 5                          # open in the black-hole lab
./run.py --smoke --screenshot /tmp/shot.png --delay 2   # needs a display
sh packaging/build-tarball.sh                    # dist/universe-workbench-0.1.0.tar.gz
```

A native Pyglet/OpenGL 3.3 app; no browser shell. The guided tour and all
evidence cards work without a language model. Optional local narration uses
LM Studio or Ollama on literal loopback only (`WORKBENCH_AI_PROVIDER`,
`WORKBENCH_AI_MODEL`, optional `WORKBENCH_AI_PORT`/`WORKBENCH_AI_TOKEN`).
Ephemeris coverage is 1800-2050 and the clock clamps rather than extrapolates.
Linux is verified; Windows and macOS are unverified. See
`universe-workbench/docs/VERIFICATION.md` before making performance claims.

### `Black-Mirror-Ubuntu/`

```bash
cd Black-Mirror-Ubuntu
npm ci --no-audit --no-fund
node node_modules/electron/install.js   # Electron 45 fetches its runtime binary on demand
npm test
npm start
./scripts/install-ubuntu.sh             # user launcher + application menu entry
```

`npm test` runs the full suite, including an Electron GUI boot test when a
display is available. On Ubuntu hosts with unprivileged user namespaces
restricted, `node_modules/electron/dist/chrome-sandbox` must be owned by root
with mode `4755` for the sandboxed Electron launch to work. The installer writes
`~/.local/bin/black-mirror`, `~/.local/share/applications/black-mirror.desktop`
and the icon; it does not enable autostart. User data lives in
`~/.local/share/black-mirror` and model files stay where the user keeps them.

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
