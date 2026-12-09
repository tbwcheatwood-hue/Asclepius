# Living Atlas

A native desktop app: a GPU-rendered world atlas, a museum gallery with a 3D
stage, and a cultural-evolution lab. Four region packs ship with it: the
Pacific, the Silk Road, the Bronze Age Mediterranean and the Andes. Everything
works with the internet and every model server off.

- Engine: **Godot 4.7.2-stable**, typed GDScript, Forward+ renderer.
- Platform verified here: **Linux** (X11/Wayland), NVIDIA RTX 3050 and an AMD
  Radeon integrated GPU.
- Tests: **465 checks, 0 failures** (`docs/test-results.txt`).
- No web view, no browser, no network call at start.

![The globe](docs/shots/globe.png)

*The globe at 1600x900, Cinematic preset. The dashed line is a schematic of the
regions named in the language study. It is not a route.*

## Quick start

```bash
git clone https://github.com/tbwcheatwood-hue/living-atlas.git
cd living-atlas
./tools/fetch_engine.sh     # Godot 4.7.2 into .tools/ (74 MB, git-ignored)
./tools/launch.sh           # start the app
./tools/make-launcher.sh    # optional: desktop icon and menu entry
```

No sudo, no system packages, no account, no network call at start. The engine
download is the only large file; the two media files are already in `assets/`.

## Contents

1. [What is in this build](#1-what-is-in-this-build)
2. [Screenshots](#2-screenshots)
3. [Install and run](#3-install-and-run-linux)
4. [Controls](#4-controls)
5. [Evidence rules](#5-evidence-rules)
6. [Research anchors](#6-research-anchors)
7. [The lab](#7-the-lab)
8. [Guide and providers](#8-guide-and-providers)
9. [Content pipeline and how to add an exhibit](#9-content-pipeline-and-how-to-add-an-exhibit)
10. [Data, licences and attribution](#10-data-licences-and-attribution)
11. [Tests and verification](#11-tests-and-verification)
12. [Known limitations](#12-known-limitations)
13. [Layout](#13-layout)
14. [Troubleshooting](#14-troubleshooting)
15. [Repository](#15-repository)

---

## 1. What is in this build

| Part | What it does | Where |
| --- | --- | --- |
| Globe | Earth with relief, clouds, day/night and atmosphere shaders, great-circle route arcs, fly-to, search, clustered markers, scrubbable BCE/CE timeline, filters, and a synced 2D flat map | `src/globe/` |
| Gallery | 3D stage (a `.glb` model when a pack has one, a procedural plinth when not), turntable, hotspots, image carousel, provenance drawer, scale bar, side-by-side comparison | `src/museum/` |
| Lab | Three deterministic models, seed control and baseline, a threaded seed sweep with min/mean/max bands, presets, CSV and JSON export, chart PNG | `src/lab/` |
| Guide | LM Studio, Ollama and OpenAI behind one interface, streaming, cancel, timeout, citation guard, offline BM25 index, validated tool calls, local or system voices, branchable tour with captions and pause-and-ask | `src/guide/` |
| Content | Four versioned packs with sources, locators, confidence, competing views and gaps, cross-pack links, a pack manager and a validator | `content/`, `src/core/`, `src/ui/pack_manager.gd` |
| Shell | ID-based router, typed app state, local layout state, command palette, quality presets, performance HUD | `src/app/`, `src/core/`, `src/ui/` |

The exhibit is *Pulses and pauses: languages across the Pacific*. It moves from
the globe, to the language tree, to a Marshallese stick chart collected in 1884,
to the iterated-learning model, and back to the globe with the same claim, year
and camera view.

## 2. Screenshots

| | |
| --- | --- |
| ![Boot screen](docs/shots/boot.png) | ![Gallery](docs/shots/gallery.png) |
| Boot: content validation, renderer, GPU, controls. | Gallery: the object, three hotspots, credit and rights. |
| ![Lab](docs/shots/lab.png) | ![Guide offline](docs/shots/guide-offline.png) |
| Lab: one run with its baseline, metrics and assumptions. | Guide with no model server: the offline path, and the tour still available. |
| ![Compatibility](docs/shots/compatibility.png) | ![Installed copy](docs/shots/installed-gallery.png) |
| Compatibility renderer, OpenGL 4.6 on the AMD iGPU. | The installed copy (`tools/install-linux.sh`), first GPU frame. |

All screenshots are real captures of this build, taken with
`--shot=<path> --shot-view=<view>` (see §11). No mock screens.

## 3. Install and run (Linux)

Requirements: Linux with a desktop session, `bash`, `curl`, `unzip`, and a
working GPU driver for Vulkan 1.0 (Forward+) or OpenGL 3.3 (Compatibility).
Python 3 with Pillow is needed only to re-fetch or re-prepare media.

```bash
cd living-atlas
./tools/fetch_engine.sh          # downloads Godot 4.7.2 into .tools/ (74 MB)
./tools/launch.sh                # start the app
```

Install for the current user (no sudo, no system packages):

```bash
./tools/install-linux.sh                 # ~/.local/share/living-atlas-app + menu entry + desktop shortcut
./tools/install-linux.sh --no-shortcut   # skip the desktop shortcut
./tools/install-linux.sh --prefix /opt/living-atlas
./tools/uninstall-linux.sh               # remove the app; keep settings and exports
./tools/uninstall-linux.sh --purge       # remove the app and the learner data
```

The install lives in `living-atlas-app`. Settings, saved state and exports live
in `living-atlas`, so an uninstall keeps them. Uninstall refuses a directory
that has no install marker unless you pass `--force`.

### Desktop launcher

`tools/make-launcher.sh` writes a clickable icon on the desktop and an entry in
the application menu, both with the app icon (`assets/icon.svg`). It installs
the app first if it is not installed yet.

```bash
./tools/make-launcher.sh              # install if needed, then write the launcher
./tools/make-launcher.sh --no-install # only rewrite the launcher files
./tools/make-launcher.sh --remove     # remove the icon and both entries
```

It writes three files and nothing else:

| File | Purpose |
| --- | --- |
| `~/.local/share/applications/living-atlas.desktop` | menu entry |
| `~/Desktop/living-atlas.desktop` | desktop icon, marked trusted for GNOME |
| `~/.local/share/icons/hicolor/scalable/apps/living-atlas.svg` | the icon |

The launcher runs `~/.local/share/living-atlas-app/living-atlas`, which starts
Forward+ and falls back to Compatibility if the first start fails. If your
desktop asks whether to trust the file, choose **Allow launching** once.

The installer copies the project, copies the engine as `godot-bin`, builds the
import cache once (this is required: a copy without `.godot/` cannot resolve
`class_name` globals), writes a launcher, and writes
`~/.local/share/applications/living-atlas.desktop`. It also writes a marker
file, so uninstall can tell its own install from an unrelated directory.

### Windows 11

The app uses no platform-specific code. The PowerShell scripts mirror the Linux
ones and look for the engine in `.tools` or on `PATH`:

```powershell
tools\install-windows.ps1     # copy to %LOCALAPPDATA%\living-atlas, Desktop and Start Menu shortcut
tools\launch-windows.ps1      # start the app, Forward+ then Compatibility
tools\run-tests.ps1           # headless suite, same runner as Linux
tools\uninstall-windows.ps1   # remove the app; keep learner data
```

The Windows uninstaller keeps `%APPDATA%\Godot\app_userdata\Living Atlas`
unless you pass `-Purge`, and refuses a folder without the install marker
unless you pass `-Force`.

These scripts were not run here: this machine has no PowerShell. Treat them as
untested on Windows until `tools\run-tests.ps1` passes there.

### Renderer and recovery

`tools/launch.sh` starts Forward+. If the process dies in its first six seconds
it logs the failure to `~/.local/state/living-atlas/launch.log` and starts again
with `--rendering-method gl_compatibility`. The app detects the Compatibility
renderer at boot and switches to the Compatibility quality profile by itself.

```bash
./tools/launch.sh --compatibility     # start straight in Compatibility
```

Quality presets (top bar, or `settings.json`):

| Preset | Render scale | MSAA | TAA | What it turns off |
| --- | --- | --- | --- | --- |
| Cinematic | 1.00 | 4x | on | nothing |
| Balanced | 0.90 | 2x | off | temporal anti-aliasing |
| Performance | 0.75 | off | off | TAA, MSAA, debanding, half the stars, coarser globe mesh |
| Compatibility | 0.75 | off | off | the Forward+ feature set (SDFGI, volumetric fog, clustered lights), TAA, MSAA, the atmosphere pass, globe mesh detail |

The Compatibility *renderer* needs a relaunch; the preset alone only reduces
settings. `tools/launch.sh` and the installed launcher do the relaunch for you.

## 4. Controls

| Where | Input | Action |
| --- | --- | --- |
| Globe | drag, wheel | orbit, zoom |
| Globe | arrow keys, `+`/`-`, `R` | orbit, zoom, reset view |
| Globe | click a marker | fly to it; an exhibit marker opens the gallery |
| Globe | `Space` (with Play focused) | play or pause the timeline |
| Gallery | drag, wheel, arrows, `R` | orbit the object, zoom, reset |
| Gallery | `1` `2` `3` | select a hotspot |
| Anywhere | `Tab` | move between controls (every button and list is focusable) |
| Globe | Map button | 2D flat map, same markers, arcs and timeline |
| Globe | `O`, or the Sim field button | simulation overlay: the cached water-cost grid the diffusion model reads |
| Anywhere | `G` | open the guide |
| Anywhere | `Ctrl+K` | command palette: every site, object, route, preset and command |
| Anywhere | `F3` | performance HUD: frame time, draw calls, VRAM, shader tier, packs |
| Anywhere | `Esc` | close the palette, the guide, or a panel |

Region and Topic filter the markers, the search list and the claim list. They do
not change the basemap.

## 5. Evidence rules

Every claim carries a type, a confidence, a date window with its basis, a source
id and a locator. The five types are shown with the same colour everywhere,
including during a tour:

- **Documented object** — an object or record that exists in a collection.
- **Observation** — something seen, with where and when.
- **Reconstruction** — built from evidence; the app states what was inferred.
- **Scholarly interpretation** — an argument in a publication.
- **Model output** — a result of a simulation, never a past event.

The globe uses the same distinction: solid amber for documented, a dashed blue
line for inferred, violet for model output. The legend says so on screen.

What the exhibit does **not** claim is listed in the gallery under "What this
exhibit does not cover": no first-arrival dates, no identity claims, no account
of how the object was used, no recorded voyage.

## 6. Research anchors

| Source | Used for | What it does not establish |
| --- | --- | --- |
| Gray, Drummond & Greenhill (2009), *Science* 323(5913):479–483, doi:10.1126/science.1166858 | The language tree, the Taiwan origin estimate (~5,200 BP), pulses and pauses | Not a route, not a landing date, not a substitute for archaeology or community history |
| Greenhill, Drummond & Gray (2010), *PLOS ONE* 5(3):e9573, doi:10.1371/journal.pone.0009573 | Robustness of the tree and the date estimates | Compares trees to linguistic classifications, not to archaeological or genetic data |
| Kirby et al. (2016), *PLOS ONE* 11(7):e0158391, doi:10.1371/journal.pone.0158391 | D-PLACE: 1,400+ societies, dated and sourced descriptions | Not a census; most descriptions are pre-1950 ethnography; absence is not evidence of absence |
| Kirby, Cornish & Smith (2008), *PNAS* 105(31):10681–10686, doi:10.1073/pnas.0707835105 | The iterated-learning mechanism behind the lab | A laboratory task with an invented vocabulary, not the history of any language |
| Etnografiska museet, Stockholm — stick chart, Marshall Islands, collected 1884 (photograph by Daderot, CC0, via Wikimedia Commons) | The documented object | The record does not say what the shells mark or how the chart was used |

Each study is presented in the app as **What they asked / What they measured /
What they concluded / What this doesn't establish**.

## 7. The lab

Three models, all deterministic for a given seed, all labelled *Model, not
history* on the panel:

1. **Iterated learning** (after Kirby, Cornish & Smith 2008). Twelve invented
   meanings (three shapes × four motions). A learner sees a bottleneck of
   meanings, copies with error, and produces each meaning from a systematic
   shape+motion pattern with probability `pressure`. Metrics: expressivity,
   transmission accuracy, structural regularity.
2. **Contact diffusion**. A variant spreads over a ring network with extra
   links; people copy a contact or invent a variant. People sit at seeded
   positions, and a contact over open water is damped by `ocean_barrier`.
3. **Cumulative innovation**. A toolkit is copied with imperfect fidelity and
   may gain one new element per generation.

Each model states what its three chart lines measure, because the names are
shared but the measures are not. The comparison run is computed on the same
worker thread as the run, so the window stays responsive.

**Sweep seeds** runs the same model once per seed (2 to 100 seeds) on
`WorkerThreadPool`; the chart then draws the mean with faint min and max lines.
It is a spread over seeds, not a confidence interval. **Load a preset** takes
one from the active packs, and **Simulate this exhibit** in the gallery opens
the lab on that exhibit's preset. Every run reports its model id, model version,
seed and parameters.

- **Export CSV + JSON** writes `model, model_version, seed, parameters,
  generation, expressivity, transmission_accuracy, structural_regularity` and the
  full run snapshot to `~/.local/share/living-atlas/exports/`.
- **Export chart PNG** saves the chart as it is drawn.
- Runs happen on a worker thread; **Cancel** stops at the next generation.

**Water cost.** `OceanCostGrid` samples `assets/earth_ocean_mask.png`
(1024×512) once into a cached 96×48 grid of ocean fractions. The contact
diffusion model reads that grid: the midpoint of a contact pair decides whether
the crossing is over water, and `ocean_barrier` sets how much a water crossing
is damped. **Sim field** on the globe (or `O`) draws the same grid as an
overlay, so the field on the map is the field in the model. Only the diffusion
model has geography; iterated learning and cumulative innovation do not.

Stated assumptions (also on the lab panel): a fixed invented vocabulary, a
learner who sees only part of it, and — for iterated learning — a learner that
keeps the model's form for a feature it never saw. Without that last assumption
structure does not build up; it is a choice of this implementation, not a
finding. The diffusion model also assumes that people sit at seeded positions
on a sphere; that placement is a working assumption, not a claim about where a
population lived. The models omit real speakers, borrowing, population change and
history. Different parameters give different plausible outcomes; none is proof
that an event happened.

## 8. Guide and providers

| Provider | Default endpoint | Key | Notes |
| --- | --- | --- | --- |
| LM Studio | `http://127.0.0.1:1234` | none | start the local server in LM Studio |
| Ollama | `http://127.0.0.1:11434` | none | `ollama serve` |
| OpenAI API | `https://api.openai.com` | `OPENAI_API_KEY` or paste a key | opt-in, cloud |

- **Find models** asks the provider for its model list. **Test** sends a real
  request (`"Reply with the single word: ready"`) and reports the result.
- Answers stream token by token. **Cancel** stops the request. A 45 s idle
  timeout ends a stalled stream with a message.
- The key is kept in memory for the session, or read from `OPENAI_API_KEY`. It
  is never written to `settings.json`; `Persistence.save_settings` drops any
  field whose name contains `key`, `secret` or `token`. There is no OS keyring
  integration in this build.
- OpenAI **API billing is separate from a ChatGPT subscription**. This app does
  not automate the ChatGPT website and does not reuse a ChatGPT login.
- The guide sees only the current exhibit: its summary, the selected claims and
  at most five curator-approved passages. It is told to cite `[src:ID]`.
  `CitationGuard` removes every citation id that was not in the prompt and
  reports how many it removed. An answer with no valid citation is marked
  "unsourced".
- The guide may ask for seven actions: `fly_to`, `set_year`, `set_era_window`,
  `open_artifact`, `compare_artifacts`, `run_lab_preset` and `toggle_map_mode`.
  `ToolProtocol` checks every call against the loaded packs. An invented id, an
  unknown tool or a bad year is refused and shown in the transcript, never run.
  An accepted action appears as a short line: "Flew to Nan Madol". The guide
  cannot write content or change settings.
- Offline: `LocalRetriever` builds a BM25 index over every active pack. Its
  results are added to the prompt as grounding snippets. With no model
  connected, the same index answers as a list of clickable records, so the guide
  works with the network and every server off.
- Speech has three local back ends, tried in this order: an OpenAI-compatible
  `/v1/audio/speech` server on loopback, a local `piper` binary with an `.onnx`
  voice, then the operating system voice (`DisplayServer.tts_*`). Set them in
  the Guide panel. Streamed answers are split into sentences and queued, so
  speech starts on the first sentence. Captions are always on screen.
- The tour has pauses and branches. A question asked mid-tour pauses the timer;
  **Resume tour** continues from the same stop. A stop can offer branch buttons,
  and the validator checks that every branch names a step in the same script.

## 9. Content pipeline and how to add an exhibit

Packs live in `content/*.json`; every file is loaded and validated at boot. The
boot screen shows the result and refuses to open the atlas if there is an error.

Four packs ship: `content/pacific.v1.json`, `content/silk_road.v1.json`,
`content/mediterranean_bronze.v1.json` and `content/andean_networks.v1.json`.
The **Packs** dialog turns a pack on or off, shows its diagnostics, reloads the
packs live, and imports an outside `.json` pack into `user://packs/`. Only
active packs are indexed, and a validation error still blocks the boot screen.

Validator rules (errors block, warnings do not):

- unique lowercase snake_case ids for sources, studies, places, exhibits,
  claims, evidence, media and hotspots;
- every claim has at least one source id that exists, a valid claim type, a
  valid confidence, and a date range that is ordered and inside 12000 BCE–2100 CE
  (year 0 is refused);
- every media item has a catalogue id, credit, rights, source URL and a file
  that exists; hotspots sit inside 0..1;
- every study has all four sections; every exhibit states its boundary note;
- every tour step has a route (`globe`, `museum`, `lab`) and a caption, and
  every branch target names another step in the same tour;
- pack metadata is present and `schema_version` is supported; lab presets name a
  real model and keep their parameters in range; related ids resolve.
- every approved passage points at a real source.

To add an exhibit:

1. Copy `content/pacific.v1.json` to `content/<region>.v2.json` and change
   `pack_id` and `pack_version`.
2. Add `sources` with `id`, `title`, `year`, `license`, `url`, `reuse`.
3. Add `claims` with `claim_type`, `confidence`, `date_range` (with `basis`),
   `source_ids`, `locator` (page, figure, table or record id) and `competing`.
4. Add `media` with `catalog_id`, `credit`, `rights`, `source_url`, `file` and
   three hotspots. Use `tools/fetch_assets.py` so the rights record is written
   to `assets/provenance.json`.
5. Add a `study` with the four sections, and a `tour` with fixed steps.
6. Run `./tools/run_tests.sh` (the content suite validates the shipped pack) and
   start the app to see the boot report.
7. Add the sub-project's new commands to `AGENTS.md` if the toolchain changes.

## 10. Data, licences and attribution

| Asset | Source | Licence | Credit shown in the app |
| --- | --- | --- | --- |
| `assets/earth_albedo.jpg` (and the ocean mask derived from it) | NASA Blue Marble / Visible Earth, via Wikimedia Commons | Public domain | Yes, in `assets/provenance.json` and the README |
| `assets/object_stick_chart.jpg` | Etnografiska museet, Stockholm; photograph by Daderot | CC0 1.0 | Yes, in the gallery card |
| Papers | see §6 | Cited, not reproduced | Yes, with DOI links |

- Item-level rights are recorded per asset in `assets/provenance.json`, with the
  Commons page, the licence, the credit line, the retrieval date and a SHA256.
- No full-text article, figure or table is reproduced. Quotations are short,
  exact and carry a locator.
- No human remains, restricted material or protected site locations are used.
- **Local Contexts**: no Traditional Knowledge or Biocultural label is attached
  to the object record. The gallery says so, and says that a community-facing
  reuse needs the originating community's and the museum's terms first.
- The basemap is a satellite mosaic, not a historical map. Modern coastlines are
  not shown as historical boundaries, and the app draws no borders at all.

## 11. Tests and verification

```bash
./tools/run_tests.sh
# or
./.tools/Godot_v4.7.2-stable_linux.x86_64 --headless --path . --script res://src/tests/test_runner.gd
```

Result on this machine: **465 checks, 0 failures**
([`docs/test-results.txt`](docs/test-results.txt)).
The suite covers dates without a year zero, the antimeridian, the poles,
timeline mapping, the content validator (one broken pack per rule), routing and
context round trips, state and settings persistence (including that a key is
never written), model reproducibility, metric bounds, extreme inputs,
cancellation, CSV contents, citation validation, stream parsing for both
provider formats, prompt scoping, the tour, marker clustering, multi-pack
discovery and cross-pack links, great-circle arcs and projection, the worker
pool sweep summary, the BM25 retriever, the tool protocol and its refusals, the
sentence chunker, branch targets, the command palette match, the ocean cost
grid and its overlay, the diffusion model's water barrier, timeline playback at
several frame rates, the region and topic filters, and the lab baseline run.
The last run is in `docs/test-results.txt`.

The guide's HTTP path has its own loopback check, because a unit test cannot
prove that a request leaves the app:

```bash
./tools/run_guide_loopback.sh
```

It starts a local fixture, sends a real streamed request through `GuideService`,
and fails unless the fixture logs the POST and the app receives the text.

Screenshots and frame timing come from the same path:

```bash
./.tools/Godot_v4.7.2-stable_linux.x86_64 --path . --rendering-method forward_plus \
  --resolution 1600x900 -- --shot=/tmp/globe.png --shot-view=globe
```

`--shot-view` accepts `boot`, `globe`, `map`, `museum`, `gallery`, `lab`, `guide`,
`palette` and `overlay`. The run prints the renderer, GPU, window size, quality
and frame timing, then quits.

### Measured on this machine

| Run | Renderer | GPU | Window | Frame time |
| --- | --- | --- | --- | --- |
| Globe, Cinematic | Forward+ (Vulkan 1.4.329) | NVIDIA RTX 3050 6 GB | 1600x900 | 5.96 ms avg, 4.56 ms p95, 168 fps |
| Gallery, Cinematic | Forward+ | NVIDIA RTX 3050 | 1600x900 | 5.76 ms avg, 4.01 ms p95, 173 fps |
| Lab, Cinematic | Forward+ | NVIDIA RTX 3050 | 1600x900 | 6.03 ms avg, 4.17 ms p95, 166 fps |
| Installed copy, gallery | Forward+ | NVIDIA RTX 3050 | 1600x900 | 5.78 ms avg, 3.70 ms p95, 173 fps |
| Globe, Compatibility | Compatibility (OpenGL 4.6, Mesa 26.2.4) | AMD Radeon iGPU (radeonsi) | 1600x900 | 8.37 ms avg, 6.67 ms p95, 119 fps |

Frame times are the average and 95th percentile of the last 180 frames with
vsync off, so they include the first frames after the scene loads. These are
measurements of this build on this hardware, not a benchmark of the app in
general.

### What was not verified

- **Windows and macOS**: no export templates were installed and no export was
  made. The project is plain Godot 4.7 with no platform-specific code, but that
  is an expectation, not a result. Do not treat this build as tested there.
- **Live model providers**: no LM Studio, Ollama or OpenAI endpoint was
  available here. The request path is covered by a loopback fixture
  (`tools/run_guide_loopback.sh`); a real provider was not run.
- **System speech**: `Speech.available()` returns false on this machine (no
  speech-dispatcher voice is installed), so narration falls back to captions.
  The speech path itself was therefore not exercised.
- **Software OpenGL** (llvmpipe): not run. The Compatibility run above used the
  AMD GPU, which is hardware acceleration.
- **A packaged `.deb`/AppImage**: not built. The installer is a user-level copy
  with a menu entry.

## 12. Known limitations

- Four packs, each a first pass. The schema supports more, and a user pack can
  be imported, but no region is filled to the depth of a full catalog.
- No shipped pack has a `.glb` model. The 3D stage builds a plinth and plaque
  instead, and the panel says the object is a photograph, not a 3D scan.
- The globe uses one 4096×2048 basemap, not level-of-detail tiles. Zooming past a
  regional view shows the texture resolution limit. Markers cluster by a lat/lon
  grid, not by screen-space distance.
- The globe overlay draws the water-cost grid, not per-site model output. Only
  the contact diffusion model reads the grid; the other two models have no
  geography, so the overlay says nothing about their results.
- Neural speech and model tool calling were tested with fixtures only: no local
  TTS server, no `piper` binary and no model server were available here.
- The timeline shows claim windows, not a continuous record; it is a filter, not
  a chronology of events. Region and Topic filter the markers, the search list
  and the claim list; they do not change the basemap.
- The guide's citation guard removes invented ids but cannot check that a
  sentence is a fair reading of a source. Read the linked source.
- `settings.json` and `state.json` are plain JSON in the user data directory;
  there is no encryption and no keyring.

## 13. Layout

```
living-atlas/
  project.godot            Godot 4.7 project (Forward+, 1600x900 base)
  content/*.json           four packs: Pacific, Silk Road, Bronze Age Mediterranean, Andes
  assets/                  basemap, ocean mask, object photo, provenance.json
  src/app/                 main scene, router wiring, screenshots
  src/core/                context, router, content db, validator, persistence, quality, diagnostics
  src/globe/               mesh, shaders, camera, markers, clustering
  src/museum/              inspection station
  src/lab/                 three models, runner, CSV
  src/guide/               providers, streaming, prompt builder, citation guard, retriever, tools, speech, tour
  src/ui/                  theme, panels, timeline, graph
  src/tests/               headless suite and runner
  tools/                   engine fetch, asset fetch/prep, launch, install, launcher, tests
  docs/                    engine version, test results, screenshots
```

Engine details: `docs/ENGINE_VERSION.md`.

## 14. Troubleshooting

| Symptom | Cause | What to do |
| --- | --- | --- |
| `No Godot binary at .tools/...` | engine not fetched | run `./tools/fetch_engine.sh` |
| Window opens black, then closes | no working Vulkan driver | run `./tools/launch.sh --compatibility`; the log is `~/.local/state/living-atlas/launch.log` |
| Boot screen says "Content needs fixing" | the pack failed validation | the screen lists each error with its path; fix the pack, or restore `content/pacific.v1.json` |
| `class_name` errors after a manual copy | the copy has no import cache | run `godot-bin --headless --path <copy>/app --import` once |
| Guide says "No model server" | no provider is running | start LM Studio or `ollama serve`, then **Find models**; the tour works without a model |
| Guide answers are marked "unsourced" | the model cited no valid source id | ask again, or read the linked source; the guard removes invented ids on purpose |
| No narration | no system voice installed | captions are always on; install `speech-dispatcher` with a voice for audio |
| Desktop icon does nothing | the desktop file is not trusted | right-click, **Allow launching**; or run `~/.local/share/living-atlas-app/living-atlas` |
| Frame time is high | integrated GPU or a large window | pick **Performance** in the top bar, or start with `--compatibility` |

Logs and state live in `~/.local/state/living-atlas/` (launch log) and
`~/.local/share/living-atlas/` (`state.json`, `settings.json`, `exports/`).
Delete `state.json` to start from the boot screen again.

## 15. Repository

- Source: <https://github.com/tbwcheatwood-hue/living-atlas>
- Default branch: `main`. The project is self-contained: it does not read from
  any other directory.
- The engine binary, the import cache and `assets/raw/` are git-ignored. Clone,
  then run `./tools/fetch_engine.sh` once.
- Issues and pull requests are welcome. A content change needs a source with a
  locator; a code change needs `./tools/run_tests.sh` to pass.
- Licence: there is no `LICENSE` file. That means the code is published for
  reading and review only, and no permission is granted to copy, modify or
  redistribute it. The media keep their own licences (see §10), and the papers
  are cited, not reproduced.
- What a clone contains: 128 files of source, content, docs and screenshots.
  Godot itself is not included; `./tools/fetch_engine.sh` adds it.
