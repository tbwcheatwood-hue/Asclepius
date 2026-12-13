#!/usr/bin/env python3
"""Prove the delay, polarity, convolver and ISO 226 loudness stages on real PipeWire.

The script starts a throw-away ``libpipewire-module-filter-chain`` built from the
real :func:`copper_eq.dsp.filter_chain.render_conf` output, but with its own node
names (``coe_verify.*``) and its own null sink, so the user's audio graph keeps
running untouched.  It then

1. reads the live control ports back with ``pw-dump`` (the graph loaded),
2. pushes new delay/polarity/loudness values with ``pw-cli`` and reads them back
   (the zero-glitch path really is live), and
3. plays a test signal through the chain and records it from the null sink's
   monitor, measuring the delay, the polarity inversion, the convolver gain and
   the loudness shelf gain against the analytic biquad response.

Everything is removed again when the script exits.

Two PipeWire behaviours this script pins down, both found by running it:

* The builtin ``delay`` node needs a ``config`` section.  Without it the module
  logs ``delay: requires a config section``, the graph never activates and the
  whole chain is silent with every control reading 0 - not just a dead delay
  stage.  :func:`copper_eq.dsp.filter_chain.render_conf` always emits it now.
* ``pw-cat --target`` did not route to the throw-away sink at all (the stream
  went to the default output); a sink monitor and a filter-chain sink are both
  reachable by name through PipeWire's PulseAudio interface, so the script uses
  ``pacat --device=<sink>`` to feed the chain and ``parec --device=<sink>.monitor``
  to record it.  Monitor captures start with the sink's idle silence, so every
  measurement trims the silence first.

The control ports are only readable while the graph is running: an idle
filter-chain node reports the default ``0.0`` for every control.  The control
check therefore plays a tone while it reads.

    .venv/bin/python scripts/verify_stages.py
"""

from __future__ import annotations

import json
import math
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import numpy as np  # noqa: E402

from copper_eq.dsp import biquad, filter_chain  # noqa: E402
from copper_eq.model import (  # noqa: E402
    ChannelMode,
    ConvolverSettings,
    EQState,
    LoudnessCompensation,
)

RATE = 48_000
EQ_SINK = "coe_verify.eq"
PLAYBACK = "coe_verify.eq.playback"
NULL_SINK = "coe_verify.null"
NULL_DESCRIPTION = "Copper EQ verification sink"
TOOLS = ("pipewire", "pw-cli", "pw-dump", "pacat", "parec")
PACAT = ("pacat", f"--device={EQ_SINK}", "--format=s16le", f"--rate={RATE}", "--channels=2", "--file-format=wav")
DELAY_SECONDS = 0.020
TONE_HZ = 1000.0
LOW_HZ = 100.0


# --------------------------------------------------------------------------- #
# small process helpers
# --------------------------------------------------------------------------- #
def run(args: list[str], timeout: float = 20.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)


def dump_nodes() -> list[dict]:
    result = run(["pw-dump"], timeout=20)
    if result.returncode != 0:
        return []
    try:
        data = json.loads(result.stdout or "[]")
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


def find_node(name: str) -> dict | None:
    for obj in dump_nodes():
        if obj.get("type") != "PipeWire:Interface:Node":
            continue
        props = (obj.get("info") or {}).get("props") or {}
        if props.get("node.name") == name:
            return obj
    return None


def wait_for_node(name: str, timeout: float = 10.0) -> dict | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        node = find_node(name)
        if node is not None:
            return node
        time.sleep(0.2)
    return None


def controls(node: dict) -> dict[str, float]:
    """Control-port values of a node (``"dly:Delay (s)" -> 0.02``)."""
    values: dict[str, float] = {}
    for entry in ((node.get("info") or {}).get("params") or {}).get("Props", []):
        params = entry.get("params") or []
        for key, value in zip(params[0::2], params[1::2], strict=False):
            if isinstance(key, str) and isinstance(value, (int, float)):
                values[key] = float(value)
    return values


def set_controls(node_id: int, params: list[tuple[str, float]]) -> bool:
    body = " ".join(f'"{key}" {value:.9g}' for key, value in params)
    result = run(["pw-cli", "s", str(node_id), "Props", "{ params = [ " + body + " ] }"])
    return result.returncode == 0 and "Error" not in (result.stdout + result.stderr)


# --------------------------------------------------------------------------- #
# graph fixtures
# --------------------------------------------------------------------------- #
def write_impulse_ir(path: Path, amplitude: float = 0.5) -> None:
    """A single-sample impulse: the convolver output is ``amplitude * input``."""
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(struct.pack("<h", int(amplitude * 32767)))


def write_marker_tone(path: Path, seconds: float = 2.0, amplitude: float = 0.4) -> None:
    """A tone gated by a fixed pseudo-random pattern: an unambiguous delay marker.

    A plain tone cannot measure a delay between the two channels (20 ms at 1 kHz
    is exactly 20 periods), and a single click lets the sink fall asleep before
    it arrives, so the monitor records silence.  The pattern keeps the stream
    running and gives the cross-correlation one clear peak.
    """
    samples = int(RATE * seconds)
    time_axis = np.arange(samples) / RATE
    gate_samples = int(RATE * 0.04)
    blocks = max(samples // gate_samples, 1)
    rng = np.random.default_rng(20240607)
    gate = np.repeat(rng.integers(0, 2, blocks), gate_samples)[:samples]
    gate[: int(RATE * 0.4)] = 1  # let the sink wake up on real signal
    signal = amplitude * np.sin(2 * np.pi * TONE_HZ * time_axis) * gate
    frames = np.repeat((signal * 32767).astype(np.int16).reshape(-1, 1), 2, axis=1)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(frames.tobytes())


def write_tone(path: Path, freqs: list[float], seconds: float = 1.2) -> None:
    samples = int(RATE * seconds)
    time_axis = np.arange(samples) / RATE
    signal = sum(np.sin(2 * np.pi * freq * time_axis) for freq in freqs) / max(1, len(freqs))
    signal = 0.4 * signal
    frames = np.repeat((signal * 32767).astype(np.int16).reshape(-1, 1), 2, axis=1)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(frames.tobytes())


def instrumented_conf(state: EQState, conf_dir: Path) -> Path:
    """The generated fragment, made runnable on its own and renamed for the test."""
    text = filter_chain.render_conf(state, target_sink=NULL_SINK)
    problems = filter_chain.validate_conf_text(text)
    if problems:  # pragma: no cover - the unit tests cover this
        raise SystemExit("generated config is invalid: " + "; ".join(problems))
    # A filter fragment is loaded by the distro's filter-chain.conf, which brings
    # the protocol, client-node and adapter modules; a standalone run needs them.
    text = text.replace(
        "context.modules = [\n",
        "context.modules = [\n"
        "    { name = libpipewire-module-protocol-native }\n"
        "    { name = libpipewire-module-client-node }\n"
        "    { name = libpipewire-module-adapter }\n",
        1,
    )
    text = text.replace(f'node.name = "{filter_chain.SINK_NODE_NAME}"', f'node.name = "{EQ_SINK}"')
    text = text.replace(
        f'node.name = "{filter_chain.PLAYBACK_NODE_NAME}"', f'node.name = "{PLAYBACK}"'
    )
    text = text.replace(
        f'node.description = "{filter_chain.SINK_DESCRIPTION}"',
        'node.description = "Copper EQ verification"',
    )
    path = conf_dir / "verify-chain.conf"
    path.write_text(text, encoding="utf-8")
    return path


class Session:
    """A temporary null sink plus a filter chain that plays into it."""

    def __init__(self, work: Path) -> None:
        self.work = work
        self._null_cli: subprocess.Popen[str] | None = None
        self._chain: subprocess.Popen[bytes] | None = None
        self.ir = work / "ir.wav"
        self.tone = work / "tone.wav"
        self.dual = work / "dual.wav"
        self.hold = work / "hold.wav"
        self.marker = work / "marker.wav"
        write_impulse_ir(self.ir)
        # a 2 s tone: the null sink needs a moment to spin up, and a shorter
        # burst can finish before the monitor starts delivering audio
        write_tone(self.tone, [TONE_HZ], seconds=2.0)
        write_tone(self.dual, [LOW_HZ, TONE_HZ], seconds=2.0)
        write_tone(self.hold, [TONE_HZ], seconds=3.0)
        write_marker_tone(self.marker)

    # -- lifecycle ------------------------------------------------------ #
    def __enter__(self) -> Session:
        self._create_null_sink()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _create_null_sink(self) -> None:
        cli = subprocess.Popen(
            ["pw-cli"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True
        )
        assert cli.stdin is not None
        cli.stdin.write(
            "create-node adapter {"
            " factory.name = support.null-audio-sink"
            f' node.name = {NULL_SINK}'
            f' node.description = "{NULL_DESCRIPTION}"'
            " media.class = Audio/Sink"
            " object.linger = false"
            " audio.position = [ FL FR ]"
            " }\n"
        )
        cli.stdin.flush()
        self._null_cli = cli
        if wait_for_node(NULL_SINK, timeout=6.0) is None:
            raise SystemExit("cannot create the verification null sink")

    def close(self) -> None:
        if self._chain is not None:
            self._chain.terminate()
            try:
                self._chain.wait(timeout=5)
            except subprocess.TimeoutExpired:  # pragma: no cover
                self._chain.kill()
            self._chain = None
        if self._null_cli is not None:
            self._null_cli.terminate()
            try:
                self._null_cli.wait(timeout=5)
            except subprocess.TimeoutExpired:  # pragma: no cover
                self._null_cli.kill()
            self._null_cli = None

    # -- chain ---------------------------------------------------------- #
    def start_chain(self, state: EQState) -> dict:
        self.stop_chain()
        conf = instrumented_conf(state, self.work)
        log = (self.work / "chain.log").open("wb")
        self._chain = subprocess.Popen(
            ["pipewire", "-c", str(conf)], stdout=log, stderr=subprocess.STDOUT
        )
        node = wait_for_node(EQ_SINK, timeout=10.0)
        if node is None:
            log.close()
            tail = (self.work / "chain.log").read_text(errors="replace")[-800:]
            raise SystemExit("filter chain did not start:\n" + tail)
        return node

    def stop_chain(self) -> None:
        if self._chain is not None:
            self._chain.terminate()
            try:
                self._chain.wait(timeout=5)
            except subprocess.TimeoutExpired:  # pragma: no cover
                self._chain.kill()
            self._chain = None
        for name in (EQ_SINK, PLAYBACK):
            node = find_node(name)
            while node is not None:
                run(["pw-cli", "destroy", str(node.get("id"))])
                time.sleep(0.2)
                node = find_node(name)

    # -- audio ---------------------------------------------------------- #
    def capture(self, source: Path, seconds: float = 2.5) -> np.ndarray:
        """Play *source* into the chain and record what leaves it.

        A monitor capture can come back empty when the sink has not been woken
        yet, so an empty take is retried once instead of failing the check.
        """
        audio = np.zeros((0, 2))
        for _attempt in range(2):
            audio = self._capture_once(source, seconds)
            if audio.size:
                break
        return audio

    def _capture_once(self, source: Path, seconds: float) -> np.ndarray:
        out = self.work / "capture.wav"
        recorder = subprocess.Popen(
            [
                "parec",
                # long options must be joined with '=': parec treats a separate
                # argument as a positional one and exits with "Too many arguments"
                f"--device={NULL_SINK}.monitor",
                "--format=s16le", f"--rate={RATE}", "--channels=2",
                "--file-format=wav",
                str(out),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        # the monitor stream must be fully up before the tone starts: at 0.5 s
        # the recorder occasionally misses the whole take
        time.sleep(1.0)
        try:
            run([*PACAT, str(source)], timeout=seconds + 10)
            time.sleep(0.3)
        finally:
            if recorder.poll() is None:
                recorder.send_signal(signal.SIGINT)
            try:
                recorder.wait(timeout=8)
            except subprocess.TimeoutExpired:  # pragma: no cover
                recorder.kill()
        return read_wav(out) if out.is_file() else np.zeros((0, 2))

    def play_in_background(self, source: Path) -> subprocess.Popen[bytes]:
        """Feed the chain so its graph runs and its controls can be read."""
        return subprocess.Popen(
            [*PACAT, str(source)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )


def read_wav(path: Path) -> np.ndarray:
    """Read a 16-bit WAV as ``(frames, channels)`` floats in [-1, 1]."""
    with wave.open(str(path), "rb") as handle:
        raw = handle.readframes(handle.getnframes())
        channels = handle.getnchannels()
    data = np.frombuffer(raw, dtype="<i2").astype(float) / 32768.0
    return data.reshape(-1, channels) if channels > 1 else data.reshape(-1, 1)


# --------------------------------------------------------------------------- #
# measurements
# --------------------------------------------------------------------------- #
def tone_amplitude(samples: np.ndarray, freq: float, rate: int = RATE) -> float:
    """Amplitude of a single frequency bin (Hann-windowed Goertzel)."""
    if samples.size == 0:
        return 0.0
    window = np.hanning(samples.size)
    phase = np.exp(-2j * np.pi * freq * np.arange(samples.size) / rate)
    spectrum = np.sum(samples * window * phase)
    return float(2.0 * abs(spectrum) / max(window.sum(), 1e-9))


def best_lag(a: np.ndarray, b: np.ndarray, max_lag: int = 4000) -> tuple[int, float]:
    """Lag (samples) and normalised correlation of *a* against *b*."""
    if a.size == 0 or b.size == 0:
        return 0, 0.0
    n = 1 << math.ceil(math.log2(a.size + b.size))
    spectrum = np.fft.rfft(a, n) * np.conj(np.fft.rfft(b, n))
    correlation = np.fft.irfft(spectrum, n)
    window = np.concatenate((correlation[-max_lag:], correlation[: max_lag + 1]))
    lags = np.arange(-max_lag, max_lag + 1)
    index = int(np.argmax(np.abs(window)))
    energy = math.sqrt(float(np.sum(a * a) * np.sum(b * b))) or 1.0
    return int(lags[index]), float(window[index] / energy)


def envelope(samples: np.ndarray, width: int = 480) -> np.ndarray:
    """Smoothed magnitude, so a gated pattern correlates on its gate edges."""
    if samples.size == 0:
        return samples
    return np.convolve(np.abs(samples), np.ones(width) / width, mode="same")


def steady(samples: np.ndarray) -> np.ndarray:
    """The loud part of a capture, away from the play/record edges.

    A monitor capture begins with the sink's idle silence, so the quiet head
    and tail are trimmed before the measurement (a fixed middle window would
    otherwise land on silence as soon as the recorder starts first).
    """
    if samples.size == 0:
        return samples
    mono = np.abs(samples.mean(axis=1)) if samples.ndim > 1 else np.abs(samples)
    peak = float(mono.max())
    if peak <= 0.0:
        return samples
    loud = np.flatnonzero(mono > 0.1 * peak)
    inner = samples[int(loud[0]) : int(loud[-1]) + 1]
    margin = max(inner.shape[0] // 10, 1)
    return inner[margin:-margin] if inner.shape[0] > 3 * margin else inner


def base_state() -> EQState:
    # per-channel roles, so the delay and polarity stages of one side differ
    state = EQState(name="verify", auto_gain=False, channel_mode=ChannelMode.LEFT_RIGHT)
    state.add_band(freq=1000.0, gain=0.0, q=0.7)
    return state


# --------------------------------------------------------------------------- #
# checks
# --------------------------------------------------------------------------- #
def check_controls(session: Session) -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []
    state = base_state()
    state.delay_l_ms = DELAY_SECONDS * 1000.0
    state.polarity_l = True
    state.convolver = ConvolverSettings(enabled=True, ir_path=str(session.ir), wet=1.0)
    state.loudness = LoudnessCompensation(enabled=True, volume_percent=50.0)
    node = session.start_chain(state)
    # an idle filter chain reports the default 0.0 for every control, so keep a
    # stream running while the values are read
    player = session.play_in_background(session.hold)
    try:
        time.sleep(0.8)
        values = controls(find_node(EQ_SINK) or node)
    finally:
        player.terminate()
        player.wait(timeout=8)
    expected = {
        f"dly_L:{filter_chain.DELAY_CONTROL}": DELAY_SECONDS,
        "pol_L:Gain 1": 0.0,
        "pol_L:Gain 2": 1.0,
        "lc_ls_L:Gain": state.loudness_gains()[0],
        "lc_hs_L:Gain": state.loudness_gains()[1],
        "lim_L:Max": filter_chain.LIMITER_OPEN,
        "cv_L:Gain 1": 1.0,
    }
    for key, want in expected.items():
        got = values.get(key)
        ok = got is not None and abs(got - want) < 1e-6
        results.append(("control " + key, ok, f"pipewire={got} copper-eq={want}"))

    # live writes: 20 ms -> 35 ms, polarity flip, loudness off
    new_params = [
        (f"dly_L:{filter_chain.DELAY_CONTROL}", 0.035),
        ("pol_L:Gain 1", 1.0),
        ("pol_L:Gain 2", 0.0),
        ("lc_ls_L:Gain", 0.0),
        ("lc_hs_L:Gain", 0.0),
    ]
    player = session.play_in_background(session.hold)
    try:
        time.sleep(0.5)
        ok = set_controls(int(node["id"]), new_params)
        time.sleep(0.4)
        updated = controls(find_node(EQ_SINK) or {})
    finally:
        player.terminate()
        player.wait(timeout=8)
    live_ok = ok and all(
        abs(updated.get(key, 1e9) - value) < 1e-6 for key, value in new_params
    )
    results.append(
        ("live control write", live_ok, f"delay={updated.get('dly_L:Delay (s)')} pol=({updated.get('pol_L:Gain 1')}, {updated.get('pol_L:Gain 2')})")
    )
    session.stop_chain()
    return results


def check_delay(session: Session) -> list[tuple[str, bool, str]]:
    state = base_state()
    state.delay_l_ms = DELAY_SECONDS * 1000.0  # left delayed, right not
    session.start_chain(state)
    audio = session.capture(session.marker)
    # compare the envelopes: the delay shifts the gated pattern, not the phase
    lag, correlation = best_lag(envelope(audio[:, 0]), envelope(audio[:, 1]))
    expected = round(DELAY_SECONDS * RATE)
    ok = correlation > 0.5 and abs(abs(lag) - expected) <= 2
    session.stop_chain()
    return [("delay 20 ms (left vs right)", ok, f"lag={lag} samples, expected ±{expected}, corr={correlation:.3f}")]


def check_polarity(session: Session) -> list[tuple[str, bool, str]]:
    state = base_state()
    state.polarity_l = True
    session.start_chain(state)
    audio = session.capture(session.tone)
    lag, correlation = best_lag(steady(audio[:, 0]), steady(audio[:, 1]))
    ok = abs(lag) <= 2 and correlation < -0.9
    session.stop_chain()
    return [("polarity inverted (left vs right)", ok, f"corr={correlation:.3f} (want <= -0.9)")]


def check_convolver(session: Session) -> list[tuple[str, bool, str]]:
    dry = base_state()
    session.start_chain(dry)
    reference = tone_amplitude(steady(session.capture(session.tone)[:, 0]), TONE_HZ)
    session.stop_chain()

    wet = base_state()
    wet.convolver = ConvolverSettings(enabled=True, ir_path=str(session.ir), wet=1.0)
    session.start_chain(wet)
    measured = tone_amplitude(steady(session.capture(session.tone)[:, 0]), TONE_HZ)
    session.stop_chain()

    ratio = measured / reference if reference > 0 else 0.0
    ok = abs(ratio - 0.5) <= 0.05
    return [
        (
            "convolver -6 dB impulse",
            ok,
            f"level ratio={ratio:.3f} (want 0.5), dry={reference:.4f} wet={measured:.4f}",
        )
    ]


def check_loudness(session: Session) -> list[tuple[str, bool, str]]:
    off = base_state()
    session.start_chain(off)
    audio = session.capture(session.dual)
    off_low = tone_amplitude(steady(audio[:, 0]), LOW_HZ)
    off_high = tone_amplitude(steady(audio[:, 0]), TONE_HZ)
    session.stop_chain()

    on = base_state()
    on.loudness = LoudnessCompensation(enabled=True, volume_percent=50.0, reference_spl=80.0)
    low_gain, high_gain = on.loudness_gains()
    session.start_chain(on)
    audio = session.capture(session.dual)
    on_low = tone_amplitude(steady(audio[:, 0]), LOW_HZ)
    on_high = tone_amplitude(steady(audio[:, 0]), TONE_HZ)
    session.stop_chain()

    measured = 20 * math.log10(max(on_low, 1e-9) / max(off_low, 1e-9)) - 20 * math.log10(
        max(on_high, 1e-9) / max(off_high, 1e-9)
    )
    shelf = {
        LOW_HZ: biquad.low_shelf(on.loudness.low_shelf_hz, low_gain, 0.707),
        TONE_HZ: biquad.high_shelf(on.loudness.high_shelf_hz, high_gain, 0.707),
    }
    expected = float(
        shelf[LOW_HZ].magnitude_db(np.array([LOW_HZ]))[0]
        - shelf[TONE_HZ].magnitude_db(np.array([TONE_HZ]))[0]
    )
    ok = abs(measured - expected) <= 1.0 and measured > 0.5
    return [
        (
            "ISO 226 low shelf (100 Hz vs 1 kHz)",
            ok,
            f"measured={measured:+.2f} dB, analytic={expected:+.2f} dB "
            f"(copper-eq gains low={low_gain:+.2f} high={high_gain:+.2f})",
        )
    ]


def main() -> int:
    missing = [tool for tool in TOOLS if shutil.which(tool) is None]
    if missing:
        print("SKIP: missing " + ", ".join(missing))
        return 0
    if not dump_nodes():
        print("SKIP: no running PipeWire session")
        return 0

    results: list[tuple[str, bool, str]] = []
    work = Path(tempfile.mkdtemp(prefix="copper-eq-verify-"))
    try:
        with Session(work) as session:
            for check in (check_controls, check_delay, check_polarity, check_convolver, check_loudness):
                try:
                    results.extend(check(session))
                except SystemExit as exc:  # pragma: no cover - startup failure
                    results.append((check.__name__, False, str(exc)))
                finally:
                    session.stop_chain()
    finally:
        shutil.rmtree(work, ignore_errors=True)

    print(f"{'check':44} {'result':6} detail")
    failures = 0
    for name, ok, detail in results:
        failures += 0 if ok else 1
        print(f"{name:44} {'PASS' if ok else 'FAIL':6} {detail}")
    print()
    print("PASS: real PipeWire matches the generated stages" if not failures else f"FAIL: {failures} check(s)")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
