"""Import and export AutoEQ / EqualizerAPO ``.txt`` profiles.

Two formats are understood:

Parametric (the AutoEQ ``ParametricEQ.txt`` layout)::

    Preamp: -6.0 dB
    Filter 1: ON PK Fc 105 Hz Gain 5.5 dB Q 0.70

Graphic (the AutoEQ ``GraphicEQ.txt`` layout)::

    GraphicEQ: 20 -3.0; 25 -3.1; 31.5 -3.2

Export can emit either format; the parametric export is what AutoEQ and
EqualizerAPO read back.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from .model import (
    GAIN_MAX,
    GAIN_MIN,
    Q_MAX,
    Q_MIN,
    Band,
    EQState,
    FilterType,
    clamp,
    graphic_q,
)

__all__ = [
    "AutoEqResult",
    "guess_name",
    "parse_autoeq",
    "to_autoeq",
]

_PREAMP_RE = re.compile(r"^\s*Preamp\s*:\s*(?P<gain>[-+]?\d*\.?\d+)\s*dB", re.IGNORECASE)
_FILTER_RE = re.compile(
    r"^\s*Filter\s*(?P<index>\d+)?\s*:\s*(?P<on>ON|OFF)\s+(?P<type>[A-Za-z]+)"
    r"(?:\s+Fc\s+(?P<freq>[-+]?\d*\.?\d+)\s*Hz)?"
    r"(?:\s+Gain\s+(?P<gain>[-+]?\d*\.?\d+)\s*dB)?"
    r"(?:\s+Q\s+(?P<q>[-+]?\d*\.?\d+))?"
    r"(?:\s+BW\s+Oct\s+(?P<bw>[-+]?\d*\.?\d+))?",
    re.IGNORECASE,
)
_GRAPHIC_RE = re.compile(r"^\s*GraphicEQ\s*:\s*(?P<body>.+)$", re.IGNORECASE)
_COMMENT_RE = re.compile(r"^\s*(#|;|//)")

_TYPE_CODES = {
    FilterType.PEAKING: "PK",
    FilterType.LOW_SHELF: "LSC",
    FilterType.HIGH_SHELF: "HSC",
    FilterType.LOW_PASS: "LPQ",
    FilterType.HIGH_PASS: "HPQ",
    FilterType.NOTCH: "NO",
    FilterType.BAND_PASS: "BP",
}


@dataclass
class AutoEqResult:
    """Outcome of parsing an AutoEQ profile."""

    state: EQState
    preamp: float | None = None
    graphic: bool = False
    comments: list[str] = field(default_factory=list)
    skipped: int = 0


def guess_name(path_or_text: str) -> str:
    """A preset name from a filename or the first comment line."""
    text = path_or_text.strip()
    if text and "\n" not in text and len(text) < 200:
        stem = text.rsplit("/", 1)[-1]
        for suffix in (".txt", ".csv", ".json"):
            if stem.lower().endswith(suffix):
                stem = stem[: -len(suffix)]
        return stem or "Imported"
    for line in text.splitlines():
        cleaned = line.strip().lstrip("#;/ ").strip()
        if cleaned:
            return cleaned[:60]
    return "Imported"


def _q_from_bandwidth(octaves: float) -> float:
    if octaves <= 0:
        return 1.0
    bw = 2.0**octaves
    return math.sqrt(bw) / (bw - 1.0)


def parse_autoeq(
    text: str,
    *,
    name: str = "Imported",
    default_q: float = 1.0,
) -> AutoEqResult:
    """Parse an AutoEQ / EqualizerAPO profile into an :class:`EQState`."""
    state = EQState(name=name, auto_gain=False)
    result = AutoEqResult(state=state)
    graphic_points: list[tuple[float, float]] = []

    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if _COMMENT_RE.match(line):
            comment = line.lstrip("#;/ ").strip()
            if comment:
                result.comments.append(comment)
            continue

        preamp_match = _PREAMP_RE.match(line)
        if preamp_match:
            gain = float(preamp_match.group("gain"))
            result.preamp = gain
            state.preamp = clamp(gain, GAIN_MIN, GAIN_MAX)
            continue

        graphic_match = _GRAPHIC_RE.match(line)
        if graphic_match:
            for chunk in graphic_match.group("body").split(";"):
                payload = chunk.strip().split()
                if len(payload) < 2:
                    continue
                try:
                    frequency = float(payload[0])
                    gain = float(payload[1])
                except ValueError:
                    result.skipped += 1
                    continue
                graphic_points.append((frequency, gain))
            result.graphic = True
            continue

        filter_match = _FILTER_RE.match(line)
        if not filter_match:
            result.skipped += 1
            continue
        try:
            kind = FilterType.from_short(filter_match.group("type") or "")
        except KeyError:
            result.skipped += 1
            continue
        if filter_match.group("on").upper() != "ON":
            continue
        freq_text = filter_match.group("freq")
        if freq_text is None:
            result.skipped += 1
            continue
        q_text = filter_match.group("q")
        bw_text = filter_match.group("bw")
        if q_text is not None:
            q = float(q_text)
        elif bw_text is not None:
            q = _q_from_bandwidth(float(bw_text))
        else:
            q = default_q
        gain_text = filter_match.group("gain")
        band = Band(
            type=kind,
            freq=float(freq_text),
            gain=float(gain_text) if gain_text is not None else 0.0,
            q=clamp(q, Q_MIN, Q_MAX),
        )
        if len(state.bands) < 32:
            state.bands.append(band)
        else:
            result.skipped += 1

    if graphic_points:
        _append_graphic_bands(state, graphic_points)

    result.graphic = result.graphic or bool(graphic_points)
    return result


def _append_graphic_bands(state: EQState, points: list[tuple[float, float]]) -> None:
    """Turn ``GraphicEQ`` points into peaking bands with matching Q."""
    points = sorted((f, g) for f, g in points if f > 0)
    if not points:
        return
    bandwidth = None
    if len(points) > 2:
        ratios = [points[i + 1][0] / points[i][0] for i in range(len(points) - 1)]
        ratios = [r for r in ratios if r > 1.0]
        if ratios:
            bandwidth = sorted(ratios)[len(ratios) // 2]
    q = clamp(_q_from_bandwidth(math.log2(bandwidth)) if bandwidth else 1.41, Q_MIN, Q_MAX)
    for frequency, gain in points:
        if len(state.bands) >= 32:
            break
        state.bands.append(
            Band(
                type=FilterType.PEAKING,
                freq=clamp(frequency, 20.0, 20000.0),
                gain=clamp(gain, GAIN_MIN, GAIN_MAX),
                q=q,
            )
        )


def to_autoeq(state: EQState, *, format: str = "parametric", role: str = "linked") -> str:
    """Render *state* as an AutoEQ / EqualizerAPO text profile."""
    lines: list[str] = []
    preamp = state.preamp
    if abs(preamp) >= 0.05 or state.auto_gain:
        lines.append(f"Preamp: {preamp:+.1f} dB")

    if format == "graphic":
        points = "; ".join(
            f"{band.freq:g} {band.gain_for(role):+.1f}" for band in state.sorted_bands()
        )
        if points:
            lines.append(f"GraphicEQ: {points}")
        return "\n".join(lines) + "\n"

    index = 0
    for band in state.sorted_bands():
        index += 1
        if not band.enabled:
            continue
        code = _TYPE_CODES.get(band.type, "PK")
        gain = band.gain_for(role)
        parts = [f"Filter {index}: ON {code}", f"Fc {band.freq:g} Hz"]
        if band.type.uses_gain:
            parts.append(f"Gain {gain:+.1f} dB")
        parts.append(f"Q {band.q:.2f}")
        lines.append(" ".join(parts))
    return "\n".join(lines) + "\n"


def graphic_q_for(count: int) -> float:  # pragma: no cover - convenience for the UI
    return graphic_q(count)
