# Copper EQ

A system-wide parametric and graphic equalizer for PipeWire, with a dark,
hardware-inspired PySide6 interface and 60 FPS curve + spectrum plotting.

Copper EQ does not implement its own audio callback. All processing runs inside
PipeWire's `libpipewire-module-filter-chain`; the application generates the
chain configuration, keeps the chain alive through a `systemd --user` service and
tunes the running filters in place through `pw-cli`, so dragging a band never
restarts the audio graph.

## Features

- **Parametric EQ** — up to 32 bands, 20 Hz – 20 kHz, ±24 dB, Q 0.1 – 20.
- **Filter types** — peaking, low shelf, high shelf, low pass, high pass
  (6 / 12 / 24 dB per octave), notch and band pass.
- **Graphic EQ** — switchable 10, 15 and 31 band ISO layouts mapped onto the
  same filter-chain nodes as the parametric view.
- **Analytical response curve** — the curve is computed from the same RBJ
  biquad mathematics PipeWire uses, so it is correct before any audio plays.
- **Zero-glitch live tuning** — sliders are pushed to the running chain with
  `pw-cli set-param <node> Props`; only structural edits (adding bands,
  changing a filter type) regenerate the configuration and reload the chain.
- **Graph editing** — drag a node for frequency and gain, scroll for Q,
  double-click empty space to add a band, right-click for filter type, solo,
  duplicate, reset and delete. Optional 1/24-octave frequency snapping.
- **Undo / redo** — every edit is reversible with Ctrl+Z / Ctrl+Shift+Z (or the
  header buttons); drags are coalesced into one history entry.
- **Spectrum analyser** — pre-EQ, post-EQ or both, with adjustable smoothing.
- **Meters** — stereo input and output peak + RMS with peak hold and clip LEDs.
- **Gain staging** — preamp (−24 … +12 dB), automatic auto-gain compensation,
  and an optional brickwall limiter with an adjustable ceiling (0 … −24 dBFS).
- **Channel modes** — stereo linked, independent left/right, or mid/side.
- **Bypass** and **Panic / Restore Audio** — bypass crossfades to the dry
  signal without touching the chain; panic routes the default sink back to
  your hardware if anything goes wrong.
- **Device profiles** — an event-driven sink watcher switches presets when you
  move between HDMI/AVR, USB DAC, Bluetooth or speakers.
- **Presets** — JSON presets in `~/.config/copper-eq/presets/` plus native
  import/export of EqualizerAPO / AutoEQ `.txt` files (parametric and graphic).
  Rename, duplicate, favorite, categorize, search and delete presets, with an
  automatic timestamped backup (last 20 kept) before any overwrite or delete.
- **Diagnostics** — Help → Diagnostics reports the service unit, chain state,
  default sink and missing CLI tools; configuration is structurally validated
  before it is written, and repeated service restarts are rate-limited.
- **A/B comparison** and a system tray menu for preset switching, bypass and
  show/hide.

## Requirements

- Ubuntu 24.04 LTS or 26.04 LTS+ (any distribution with PipeWire 1.0+ and
  WirePlumber works)
- Python 3.11+
- PipeWire with `libpipewire-module-filter-chain` (`pipewire-bin`,
  `pipewire-pulse`), plus PySide6's usual Qt runtime libraries

## Install

```bash
./install.sh            # checks packages, builds a venv, adds the desktop entry
./install.sh --dry-run  # show what would happen
./uninstall.sh          # remove everything and restore the default sink
```

`install.sh` never runs `sudo`: if packages are missing it prints the exact
`sudo apt-get install …` line and exits. Everything it creates lives in user
directories:

| What | Where |
| --- | --- |
| Application venv | `~/.local/share/copper-eq/venv` |
| Launcher | `~/.local/bin/copper-eq` |
| Desktop entry / icon | `~/.local/share/applications`, `~/.local/share/icons` |
| Presets and settings | `~/.config/copper-eq/` |
| Generated chain fragment | `~/.config/pipewire/filter-chain.conf.d/eq-sink.conf` |

Then start it from the application menu or with `copper-eq`.

## How the audio path works

```
application ──► copper_eq.sink (Audio/Sink, virtual)
                     │
                     ▼
        libpipewire-module-filter-chain
        preamp ─► biquad bands ─► limiter ─► bypass crossfade
                     │
                     ▼
        copper_eq.playback (Stream/Output/Audio)
                     │  node.target = your hardware sink
                     ▼
             speakers / DAC / HDMI / Bluetooth
```

The chain is described in `~/.config/pipewire/filter-chain.conf.d/eq-sink.conf`
and hosted by `filter-chain.service` (`pipewire -c filter-chain.conf`). When the
distribution does not ship that unit, `install.sh` installs a fallback,
`copper-eq-chain.service`.

Because the graph nodes expose their controls as PipeWire `Props`, live edits
are a single parameter write. You can watch it happen:

```bash
pw-cli enum-params <sink-node-id> Props   # lists "<band>:Freq", "<band>:Gain", "<band>:Q"
pw-cli set-param  <sink-node-id> Props '{ params = [ "b3:Gain" -4.0 ] }'
```

## Presets and AutoEQ

Presets are plain JSON. AutoEQ and EqualizerAPO exports import directly —
parametric files (`Filter 1: ON PK Fc 105 Hz Gain 5.5 dB Q 0.70`) and graphic
files (a list of gains per band) both work, and the same text format is offered
on export so settings move between platforms.

## Troubleshooting

- **No sound after experimenting** — press **Panic / Restore Audio** in the
  app. It sets the default sink back to a physical device and moves every
  playing stream there. `./uninstall.sh` does the same and removes the chain.
- **Nothing is equalized** — make sure `copper_eq.sink` is the default sink
  (`pactl get-default-sink`) and that the chain is alive:
  `systemctl --user status filter-chain.service` and
  `pw-cli ls Node | grep copper_eq`.
- **Chain fails to start** — check `journalctl --user -u filter-chain -n 50`.
  A malformed filter type or an unsupported slope shows up there.
- **Bluetooth headset switches profile when EQ is enabled** — the audio path
  needs a stream with the same channel layout as the device; a stereo-only A2DP
  profile is required (HSP/HFP is mono and will bypass the sink).

## Development

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'

.venv/bin/python -m pytest
.venv/bin/python -m ruff check .
.venv/bin/python -m mypy
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest tests/   # headless GUI smoke tests too
```

`scripts/verify_coefficients.py` loads a throw-away filter chain, reads the
`b0`…`a2` coefficients back from PipeWire and diffs them against
`copper_eq.dsp.biquad`; run it after touching the DSP math.

## License

MIT — see [LICENSE](LICENSE).
