#!/usr/bin/env python3
"""Prove the generated 5.1 chain really runs in PipeWire and routes per speaker.

The script builds the real :func:`copper_eq.dsp.filter_chain.render_conf` output
for a 5.1 state, loads it into a throw-away filter-chain with its own six-channel
null sink, plays a file with a different tone on every speaker and records what
leaves the chain.  It then checks that

1. the six-channel graph loads and passes audio,
2. a band targeted at ``CENTER`` changes only the 800 Hz speaker tone, and
3. bass management's high pass removes the bass from a small speaker.

The capture goes through the PulseAudio compatibility layer, which may reorder
or merge a six-channel monitor stream.  The checks therefore look at the energy
of each tone summed over every captured channel: every speaker plays its own
frequency, so a tone's level is measurable whatever order the capture arrives
in.  Nothing here touches the running audio graph: the null sink and the chain
use ``coe_surround.*`` names and both are removed when the script exits.

    .venv/bin/python scripts/verify_surround.py
"""

from __future__ import annotations

import math
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import numpy as np  # noqa: E402
import verify_stages as vs  # noqa: E402

from copper_eq.dsp import filter_chain  # noqa: E402
from copper_eq.model import (  # noqa: E402
    SURROUND_CHANNELS,
    BassManagementConfig,
    ChannelLayout,
    EQState,
    FilterType,
)

RATE = 48_000
EQ_SINK = "coe_surround.eq"
PLAYBACK = "coe_surround.eq.playback"
NULL_SINK = "coe_surround.null"
CHANNELS = 6
AMPLITUDE = 0.15
#: One tone per speaker, far enough apart for a clean FFT peak.
TONES: dict[str, float] = {
    "FL": 400.0,
    "FR": 520.0,
    "FC": 800.0,
    "LFE": 1200.0,
    "RL": 1600.0,
    "RR": 2600.0,
}
BASS_HZ = 55.0


def write_tone(path: Path, tones: dict[str, float], seconds: float = 2.5) -> None:
    """A WAV with one sine per speaker or silence, in canonical order."""
    frames = int(RATE * seconds)
    t = np.arange(frames) / RATE
    data = np.zeros((frames, CHANNELS), dtype=np.float64)
    for index, channel in enumerate(SURROUND_CHANNELS):
        freq = float(tones.get(channel, 0.0) or 0.0)
        if freq > 0.0:
            data[:, index] = AMPLITUDE * np.sin(2 * np.pi * freq * t)
    pcm = np.clip(data, -1.0, 1.0) * 32767.0
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(CHANNELS)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(pcm.astype("<i2").tobytes())


def base_state() -> EQState:
    """A flat 5.1 state with automatic preamp off, so a test band is measurable."""
    return EQState(name="Verify 5.1", channel_layout=ChannelLayout.SURROUND, auto_gain=False)


def instrumented_conf(state: EQState, work: Path) -> Path:
    text = filter_chain.render_conf(state, target_sink=NULL_SINK)
    problems = filter_chain.validate_conf_text(text)
    if problems:
        raise SystemExit("generated config is invalid: " + "; ".join(problems))
    text = text.replace(
        "context.modules = [\n",
        "context.modules = [\n"
        "    { name = libpipewire-module-protocol-native }\n"
        "    { name = libpipewire-module-client-node }\n"
        "    { name = libpipewire-module-adapter }\n",
        1,
    )
    text = text.replace(f'node.name = "{filter_chain.SINK_NODE_NAME}"', f'node.name = "{EQ_SINK}"')
    text = text.replace(f'node.name = "{filter_chain.PLAYBACK_NODE_NAME}"', f'node.name = "{PLAYBACK}"')
    text = text.replace(
        f'node.description = "{filter_chain.SINK_DESCRIPTION}"',
        'node.description = "Copper EQ 5.1 verification"',
    )
    path = work / "surround-chain.conf"
    path.write_text(text, encoding="utf-8")
    return path


class SixChannelSession:
    """A temporary six-channel null sink plus a 5.1 filter chain."""

    def __init__(self, work: Path) -> None:
        self.work = work
        self.tone = work / "surround-tone.wav"
        self.bass_tone = work / "surround-bass.wav"
        self._null: subprocess.Popen[str] | None = None
        self._chain: subprocess.Popen[bytes] | None = None
        write_tone(self.tone, TONES)
        write_tone(self.bass_tone, {"FL": BASS_HZ})

    def __enter__(self) -> SixChannelSession:
        cli = subprocess.Popen(
            ["pw-cli"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        assert cli.stdin is not None
        cli.stdin.write(
            "create-node adapter {"
            " factory.name = support.null-audio-sink"
            f" node.name = {NULL_SINK}"
            ' node.description = "Copper EQ 5.1 verification sink"'
            " media.class = Audio/Sink"
            " object.linger = false"
            f" audio.channels = {CHANNELS}"
            " audio.position = [ FL FR FC LFE RL RR ]"
            " }\n"
        )
        cli.stdin.flush()
        self._null = cli
        if vs.wait_for_node(NULL_SINK, timeout=6.0) is None:
            raise SystemExit("cannot create the six-channel verification sink")
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- chain ---------------------------------------------------------- #
    def start_chain(self, state: EQState) -> dict:
        self.stop_chain()
        conf = instrumented_conf(state, self.work)
        log = (self.work / "surround-chain.log").open("wb")
        self._chain = subprocess.Popen(
            ["pipewire", "-c", str(conf)], stdout=log, stderr=subprocess.STDOUT
        )
        node = vs.wait_for_node(EQ_SINK, timeout=10.0)
        if node is None:
            log.close()
            tail = (self.work / "surround-chain.log").read_text(errors="replace")[-1200:]
            raise SystemExit("5.1 filter chain did not start:\n" + tail)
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
            node = vs.find_node(name)
            while node is not None:
                vs.run(["pw-cli", "destroy", str(node.get("id"))])
                time.sleep(0.2)
                node = vs.find_node(name)

    def close(self) -> None:
        self.stop_chain()
        if self._null is not None:
            self._null.terminate()
            try:
                self._null.wait(timeout=5)
            except subprocess.TimeoutExpired:  # pragma: no cover
                self._null.kill()
            self._null = None

    # -- audio ---------------------------------------------------------- #
    def capture(self, source: Path | None = None, seconds: float = 3.0) -> np.ndarray:
        """Play *source* into the chain and record the six-channel monitor."""
        tone = self.tone if source is None else source
        for _attempt in range(2):
            audio = self._capture_once(tone, seconds)
            if audio.size:
                return audio
        return np.zeros((0, CHANNELS))

    def _capture_once(self, source: Path, seconds: float) -> np.ndarray:
        raw_path = self.work / "surround-capture.raw"
        with raw_path.open("wb") as sink:
            recorder = subprocess.Popen(
                [
                    "parec",
                    f"--device={NULL_SINK}.monitor",
                    "--format=s16le",
                    f"--rate={RATE}",
                    f"--channels={CHANNELS}",
                    "--raw",
                ],
                stdout=sink,
                stderr=subprocess.DEVNULL,
            )
            time.sleep(0.5)
            vs.run(
                [
                    "pacat",
                    f"--device={EQ_SINK}",
                    "--format=s16le",
                    f"--rate={RATE}",
                    f"--channels={CHANNELS}",
                    "--file-format=wav",
                    str(source),
                ],
                timeout=float(seconds) + 10.0,
            )
            time.sleep(0.4)
            recorder.terminate()
            try:
                recorder.wait(timeout=5)
            except subprocess.TimeoutExpired:  # pragma: no cover
                recorder.kill()
        data = np.fromfile(raw_path, dtype="<i2")
        frames = data.size // CHANNELS
        if frames <= 0:
            return np.zeros((0, CHANNELS))
        return data[: frames * CHANNELS].reshape(-1, CHANNELS).astype(np.float64) / 32768.0


def tone_level(audio: np.ndarray, freq: float) -> float:
    """Peak amplitude of *freq*, summed in power over every captured channel."""
    if audio.size == 0:
        return 0.0
    total = 0.0
    for index in range(audio.shape[1]):
        column = vs.steady(audio[:, index])
        if column.size:
            level = vs.tone_amplitude(column, freq)
            total += level * level
    return math.sqrt(total)


def check_graph_loads(session: SixChannelSession) -> list[tuple[str, bool, str]]:
    node = session.start_chain(base_state())
    props = (node.get("info") or {}).get("props") or {}
    audio = session.capture()
    session.stop_chain()
    frames = audio.shape[0] if audio.size else 0
    channels = str(props.get("audio.channels", "?"))
    audible = tone_level(audio, TONES["FC"]) > 0.01
    ok = frames > 0 and audible and channels in ("6", "?")
    return [
        (
            "5.1 graph loads and passes audio",
            ok,
            f"channels={channels} frames={frames} FC level={tone_level(audio, TONES['FC']):.3f}",
        )
    ]


def check_centre_target(session: SixChannelSession) -> list[tuple[str, bool, str]]:
    reference_state = base_state()
    session.start_chain(reference_state)
    reference = session.capture()
    session.stop_chain()

    boosted_state = base_state()
    boosted_state.add_band(
        type=FilterType.PEAKING, freq=TONES["FC"], gain=6.0, q=2.0, target="CENTER"
    )
    session.start_chain(boosted_state)
    boosted = session.capture()
    session.stop_chain()
    if reference.size == 0 or boosted.size == 0:
        return [("centre band reaches only FC", False, "no audio captured from the chain")]

    centre_ref = tone_level(reference, TONES["FC"])
    centre_boost = tone_level(boosted, TONES["FC"])
    front_ref = tone_level(reference, TONES["FL"])
    front_boost = tone_level(boosted, TONES["FL"])
    centre_db = 20 * math.log10(max(centre_boost, 1e-9) / max(centre_ref, 1e-9))
    front_db = 20 * math.log10(max(front_boost, 1e-9) / max(front_ref, 1e-9))
    ok = abs(centre_db - 6.0) <= 1.5 and abs(front_db) <= 0.5
    return [
        (
            "centre band reaches only FC",
            ok,
            f"FC={centre_db:+.2f} dB (want +6), FL={front_db:+.2f} dB (want 0)",
        )
    ]


def check_bass_management(session: SixChannelSession) -> list[tuple[str, bool, str]]:
    """The fronts lose their bass, and the LFE picks the redirected bass up."""

    def measure(state: EQState) -> float:
        session.start_chain(state)
        audio = session.capture(session.bass_tone)
        session.stop_chain()
        return tone_level(audio, BASS_HZ)

    reference = measure(base_state())

    muted_state = base_state()
    muted_state.bass_management = BassManagementConfig(enabled=True, crossover_hz=80.0)
    muted_state.channels["LFE"].mute = True
    muted = measure(muted_state)

    open_state = base_state()
    open_state.bass_management = BassManagementConfig(enabled=True, crossover_hz=80.0)
    redirected = measure(open_state)
    if reference <= 0.0 or muted <= 0.0 or redirected <= 0.0:
        return [("bass management splits the bass", False, "no audio captured")]

    drop = 20 * math.log10(max(reference, 1e-9) / max(muted, 1e-9))
    redirect = 20 * math.log10(max(redirected, 1e-9) / max(muted, 1e-9))
    # The 80 Hz Linkwitz-Riley 24 dB/oct high pass removes most of 55 Hz, and
    # the one small speaker in the test file sends a fifth of its bass to the LFE.
    ok = drop > 6.0 and redirect > 0.4
    return [
        (
            "bass management splits the bass",
            ok,
            f"mains {drop:+.1f} dB at 55 Hz, LFE redirect {redirect:+.1f} dB",
        )
    ]


def main() -> int:
    missing = [
        tool
        for tool in ("pipewire", "pw-cli", "pw-dump", "pacat", "parec")
        if shutil.which(tool) is None
    ]
    if missing:
        print("SKIP: missing " + ", ".join(missing))
        return 0
    if not vs.dump_nodes():
        print("SKIP: no running PipeWire session")
        return 0

    results: list[tuple[str, bool, str]] = []
    work = Path(tempfile.mkdtemp(prefix="copper-eq-surround-"))
    try:
        with SixChannelSession(work) as session:
            for check in (check_graph_loads, check_centre_target, check_bass_management):
                try:
                    results.extend(check(session))
                except SystemExit as exc:  # pragma: no cover - startup failure
                    results.append((check.__name__, False, str(exc)))
                except Exception as exc:  # pragma: no cover - defensive
                    results.append((check.__name__, False, f"error: {exc}"))
                finally:
                    session.stop_chain()
    finally:
        shutil.rmtree(work, ignore_errors=True)

    print(f"{'check':40} {'result':6} detail")
    failures = 0
    for name, ok, detail in results:
        failures += 0 if ok else 1
        print(f"{name:40} {'PASS' if ok else 'FAIL':6} {detail}")
    print()
    print("PASS: the 5.1 chain runs on PipeWire" if not failures else f"FAIL: {failures} check(s)")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
