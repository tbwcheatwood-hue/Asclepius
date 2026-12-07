#!/usr/bin/env python3
"""Diff Copper EQ's analytical biquads against a live PipeWire filter-chain.

The script loads a throw-away ``libpipewire-module-filter-chain`` through
``pw-cli`` (the module disappears again when the client exits), reads the
``b0``..``a2`` control ports back out of ``pw-dump`` and compares them with the
sections produced by :mod:`copper_eq.dsp.biquad`.

Run it after touching the DSP math::

    .venv/bin/python scripts/verify_coefficients.py
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from copper_eq.dsp import biquad  # noqa: E402

RATE = 48_000

# (node name, pw label, copper-eq section factory, controls)
CASES: list[tuple[str, str, str, float, float, float]] = [
    ("c0", "bq_peaking", "peaking", 1000.0, 6.0, 1.0),
    ("c1", "bq_peaking", "peaking", 120.0, -9.0, 0.7),
    ("c2", "bq_lowshelf", "low_shelf", 200.0, 6.0, 0.707),
    ("c3", "bq_lowshelf", "low_shelf", 200.0, 6.0, 1.5),
    ("c4", "bq_highshelf", "high_shelf", 6000.0, -8.0, 1.0),
    ("c5", "bq_lowpass", "lowpass", 500.0, 0.0, 0.707),
    ("c6", "bq_highpass", "highpass", 80.0, 0.0, 1.2),
    ("c7", "bq_notch", "notch", 1000.0, 0.0, 4.0),
    ("c8", "bq_bandpass", "bandpass", 1000.0, 0.0, 2.0),
]


def controls_for(label: str, freq: float, gain: float, q: float) -> dict[str, float]:
    control: dict[str, float] = {"Freq": freq, "Q": q}
    if label in ("bq_peaking", "bq_lowshelf", "bq_highshelf"):
        control["Gain"] = gain
    return control


def design(factory: str, freq: float, gain: float, q: float):
    """Build the analytical section for one case."""
    if factory in ("low_shelf", "high_shelf", "peaking"):
        return getattr(biquad, factory)(freq, gain, q, RATE)
    return getattr(biquad, factory)(freq, q, RATE)


def spa_object(args: str) -> str:
    return "{ " + args + " }"


def build_module_args() -> str:
    nodes = []
    links = []
    for index, (name, label, _fac, freq, gain, q) in enumerate(CASES):
        control = " ".join(f'"{key}" = {value}' for key, value in controls_for(label, freq, gain, q).items())
        nodes.append(f'{{ type = builtin name = {name} label = {label} control = {{ {control} }} }}')
        if index:
            links.append(f'{{ output = "c{index - 1}:Out" input = "{name}:In" }}')
    return spa_object(
        'node.description = "COPPER-VERIFY" '
        "filter.graph = { nodes = [ " + " ".join(nodes) + " ] links = [ " + " ".join(links) + " ] } "
        f"audio.channels = 2 audio.position = [ FL FR ] audio.rate = {RATE} "
        'capture.props = { node.name = "copper_verify.sink" media.class = Audio/Sink } '
        'playback.props = { node.name = "copper_verify.playback" }'
    )


def read_control_values(node_name: str) -> dict[str, float]:
    dump = subprocess.run(
        ["pw-dump"], capture_output=True, text=True, timeout=20, check=False
    ).stdout
    data = json.loads(dump or "[]")
    for obj in data:
        if obj.get("type") != "PipeWire:Interface:Node":
            continue
        props = obj.get("info", {}).get("props") or {}
        if props.get("node.name") != node_name:
            continue
        values: dict[str, float] = {}
        for entry in (obj.get("info", {}).get("params") or {}).get("Props", []):
            params = entry.get("params") or []
            for key, value in zip(params[0::2], params[1::2], strict=False):
                if isinstance(key, str) and isinstance(value, (int, float)):
                    values[key] = float(value)
        return values
    raise RuntimeError(f"node {node_name!r} not found in pw-dump output")


def main() -> int:
    client = subprocess.Popen(
        ["pw-cli"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    assert client.stdin is not None
    failures = 0
    try:
        client.stdin.write(f"load-module libpipewire-module-filter-chain {build_module_args()}\n")
        client.stdin.flush()
        values: dict[str, float] = {}
        for _ in range(40):
            time.sleep(0.25)
            try:
                values = read_control_values("copper_verify.sink")
            except (RuntimeError, json.JSONDecodeError, subprocess.TimeoutExpired):
                continue
            if "c0:b0" in values:
                break
        if not values:
            print("FAIL: filter-chain never appeared in pw-dump", file=sys.stderr)
            return 1

        print(f"{'node':4} {'param':8} {'pipewire':>12} {'copper-eq':>12}  delta")
        for name, _label, factory, freq, gain, q in CASES:
            section = design(factory, freq, gain, q)
            expected = dict(zip(("b0", "b1", "b2", "a0", "a1", "a2"), section.coefficients(), strict=False))
            for key, want in expected.items():
                got = values.get(f"{name}:{key}")
                if got is None:
                    print(f"{name:4} {key:8} {'<missing>':>12} {want:12.6f}  MISSING")
                    failures += 1
                    continue
                delta = abs(got - want)
                flag = "" if delta <= 1e-4 else "  <-- MISMATCH"
                if delta > 1e-4:
                    failures += 1
                print(f"{name:4} {key:8} {got:12.6f} {want:12.6f}  {delta:.2e}{flag}")
    finally:
        client.terminate()
        try:
            client.wait(timeout=5)
        except subprocess.TimeoutExpired:  # pragma: no cover
            client.kill()

    print()
    print("PASS: coefficients match PipeWire" if not failures else f"FAIL: {failures} mismatches")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
