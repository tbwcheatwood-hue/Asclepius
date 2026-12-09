"""Import and export AutoEQ / EqualizerAPO ``.txt`` profiles.

Two formats are understood:

Parametric (the AutoEQ ``ParametricEQ.txt`` layout)::

    Preamp: -6.0 dB
    Filter 1: ON PK Fc 105 Hz Gain 5.5 dB Q 0.70
    Filter 2: ON LSC Fc 105 Hz Gain 4.0 dB Q 0.70
    Filter 3: ON HPQ Fc 30 Hz Q 0.70

Graphic (the AutoEQ ``GraphicEQ.txt`` layout)::

    GraphicEQ: 20 -3.0; 25 -3.1; 31.5 -3.2

Parsing is deliberately tolerant about layout (CRLF, BOM, ``#``/``;``/``//``
comments, comma or semicolon separated graphic points, keyword order) but
strict about values: every rejected or adjusted line is reported with its
line number in :attr:`AutoEqResult.errors` / :attr:`AutoEqResult.warnings`.
Numeric values that are merely out of range are clamped and flagged, unless
``strict=True`` is passed, in which case the filter is dropped and the reason
is recorded as an error.

Slope information (6/12/24 dB per octave) has no representation in the
AutoEQ text format, so exports always emit the 12 dB/oct code and callers can
collect a note through the ``warnings`` out-parameter of :func:`to_autoeq`.
Imported content is treated as data only; nothing is ever executed.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

from .model import (
    FREQ_MAX,
    FREQ_MIN,
    GAIN_MAX,
    GAIN_MIN,
    MAX_BANDS,
    Q_MAX,
    Q_MIN,
    Band,
    EQState,
    FilterType,
    clamp,
    graphic_centers,
    graphic_q,
)

__all__ = [
    "AutoEqError",
    "AutoEqResult",
    "graphic_q_for",
    "guess_name",
    "load_state",
    "parse_autoeq",
    "parse_file",
    "state_from_text",
    "to_autoeq",
]

_PREAMP_RE = re.compile(
    r"^\s*Preamp\s*:\s*(?P<gain>[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s*dB", re.IGNORECASE
)
_FILTER_RE = re.compile(r"^\s*Filter\s*(?P<index>\d+)?\s*:\s*(?P<body>.+)$", re.IGNORECASE)
_GRAPHIC_RE = re.compile(r"^\s*GraphicEQ\s*:\s*(?P<body>.+)$", re.IGNORECASE)
_COMMENT_RE = re.compile(r"^\s*(#|;|//)")
_NUMBER_RE = re.compile(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?")

_TYPE_CODES = {
    FilterType.PEAKING: "PK",
    FilterType.LOW_SHELF: "LSC",
    FilterType.HIGH_SHELF: "HSC",
    FilterType.LOW_PASS: "LPQ",
    FilterType.HIGH_PASS: "HPQ",
    FilterType.NOTCH: "NO",
    FilterType.BAND_PASS: "BP",
}

_TYPE_ALIASES = {
    "PK": FilterType.PEAKING,
    "PEQ": FilterType.PEAKING,
    "PEAK": FilterType.PEAKING,
    "PEAKING": FilterType.PEAKING,
    "BELL": FilterType.PEAKING,
    "LS": FilterType.LOW_SHELF,
    "LSC": FilterType.LOW_SHELF,
    "LOWSHELF": FilterType.LOW_SHELF,
    "HS": FilterType.HIGH_SHELF,
    "HSC": FilterType.HIGH_SHELF,
    "HIGHSHELF": FilterType.HIGH_SHELF,
    "LP": FilterType.LOW_PASS,
    "LPQ": FilterType.LOW_PASS,
    "LOWPASS": FilterType.LOW_PASS,
    "HP": FilterType.HIGH_PASS,
    "HPQ": FilterType.HIGH_PASS,
    "HIGHPASS": FilterType.HIGH_PASS,
    "NO": FilterType.NOTCH,
    "NOTCH": FilterType.NOTCH,
    "BP": FilterType.BAND_PASS,
    "BANDPASS": FilterType.BAND_PASS,
}


class AutoEqError(ValueError):
    """Raised when a profile contains no usable filters."""


@dataclass
class AutoEqResult:
    """Outcome of parsing an AutoEQ profile.

    ``state`` is ready to load, ``warnings`` lists every adjustment that was
    made (with line numbers), and ``errors`` lists lines that produced no
    filter.  ``skipped`` counts the same rejected input for quick reporting.
    """

    state: EQState
    preamp: float | None = None
    graphic: bool = False
    comments: list[str] = field(default_factory=list)
    skipped: int = 0
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    source_format: str = "unknown"

    @property
    def bands(self) -> list[Band]:
        return list(self.state.bands)

    @property
    def ok(self) -> bool:
        """True when at least one filter (or a preamp) was understood."""
        return bool(self.state.bands) or self.preamp is not None

    def report(self) -> str:
        """One-line summary suitable for a status bar or dialog."""
        parts = [f"{len(self.state.bands)} band(s)"]
        if self.preamp is not None:
            parts.append(f"preamp {self.preamp:+.1f} dB")
        parts.append(self.source_format)
        if self.warnings:
            parts.append(f"{len(self.warnings)} warning(s)")
        if self.errors:
            parts.append(f"{len(self.errors)} error(s)")
        return ", ".join(parts)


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


def _number(token: str) -> float | None:
    """Parse a numeric token, tolerating trailing unit text (``5.5dB``)."""
    match = _NUMBER_RE.match(token.strip())
    if not match:
        return None
    try:
        value = float(match.group(0))
    except ValueError:  # pragma: no cover - regex guarantees a float
        return None
    return value if math.isfinite(value) else None


def _q_from_bandwidth(octaves: float) -> float:
    if octaves <= 0:
        return 1.0
    bw = 2.0**octaves
    return math.sqrt(bw) / (bw - 1.0)


def _q_from_shelf_slope(slope: float) -> float:
    """Approximate RBJ shelf ``S`` as a Q value (S=1 -> Butterworth 0.707)."""
    if slope <= 0:
        return 0.7071
    return math.sqrt(1.0 / slope) * 0.7071


def _range_check(
    value: float,
    low: float,
    high: float,
    label: str,
    line_no: int,
    result: AutoEqResult,
    *,
    strict: bool,
) -> float | None:
    """Clamp *value* into ``[low, high]`` and record what happened.

    Returns ``None`` when ``strict`` rejects the value, so the caller can drop
    the filter instead of silently applying something the user did not write.
    """
    if value < low or value > high:
        message = f"line {line_no}: {label} {value:g} is outside {low:g}..{high:g}"
        if strict:
            result.errors.append(f"{message} - filter dropped (strict mode)")
            return None
        adjusted = clamp(value, low, high)
        result.warnings.append(f"{message} - clamped to {adjusted:g}")
        return adjusted
    return value


def parse_autoeq(
    text: str,
    *,
    name: str = "Imported",
    default_q: float = 1.0,
    strict: bool = False,
    snap_to_iso: int | None = None,
) -> AutoEqResult:
    """Parse an AutoEQ / EqualizerAPO profile into an :class:`EQState`.

    ``snap_to_iso`` (10, 15 or 31) resamples a ``GraphicEQ`` curve onto that
    ISO layout instead of creating one band per measurement point.
    """
    state = EQState(name=name, auto_gain=False)
    result = AutoEqResult(state=state)
    graphic_points: list[tuple[float, float]] = []
    parameteric_filters = 0
    truncated = False

    lines = (text or "").lstrip("\ufeff").splitlines()
    for index, raw_line in enumerate(lines, start=1):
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
            gain = _number(preamp_match.group("gain"))
            if gain is None:
                result.errors.append(f"line {index}: unreadable preamp value")
                result.skipped += 1
                continue
            result.preamp = gain
            state.preamp = clamp(gain, GAIN_MIN, GAIN_MAX)
            if state.preamp != gain:
                result.warnings.append(
                    f"line {index}: preamp {gain:g} dB clamped to {state.preamp:g} dB"
                )
            continue

        graphic_match = _GRAPHIC_RE.match(line)
        if graphic_match:
            before = len(graphic_points)
            for chunk in re.split(r"[;,]", graphic_match.group("body")):
                payload = chunk.split()
                if not payload:
                    continue
                if len(payload) < 2:
                    result.errors.append(
                        f"line {index}: graphic point needs '<freq> <gain>', got {chunk.strip()!r}"
                    )
                    result.skipped += 1
                    continue
                frequency = _number(payload[0])
                gain = _number(payload[1])
                if frequency is None or gain is None:
                    result.errors.append(
                        f"line {index}: non-numeric graphic point {chunk.strip()!r}"
                    )
                    result.skipped += 1
                    continue
                if not (FREQ_MIN <= frequency <= FREQ_MAX):
                    result.warnings.append(
                        f"line {index}: graphic point {frequency:g} Hz outside "
                        f"{FREQ_MIN:g}..{FREQ_MAX:g} Hz - ignored"
                    )
                    continue
                graphic_points.append((frequency, clamp(gain, GAIN_MIN, GAIN_MAX)))
            if len(graphic_points) == before and before == 0:
                result.errors.append(f"line {index}: GraphicEQ line had no usable points")
            result.graphic = True
            continue

        filter_match = _FILTER_RE.match(line)
        if not filter_match:
            result.errors.append(f"line {index}: unrecognised line {line[:60]!r}")
            result.skipped += 1
            continue

        band, issue = _parse_filter_body(
            filter_match.group("body"),
            line_no=index,
            result=result,
            default_q=default_q,
            strict=strict,
        )
        if band is None:
            if issue == "off":
                continue
            result.skipped += 1
            continue
        if len(state.bands) >= MAX_BANDS:
            truncated = True
            continue
        state.bands.append(band)
        parameteric_filters += 1

    if graphic_points:
        _append_graphic_bands(
            state, graphic_points, result=result, snap_to_iso=snap_to_iso
        )

    if truncated:
        result.errors.append(f"only the first {MAX_BANDS} filters were kept")

    if parameteric_filters and graphic_points:
        result.source_format = "mixed"
    elif parameteric_filters:
        result.source_format = "parametric"
    elif graphic_points:
        result.source_format = "graphic"
    elif result.preamp is not None:
        result.source_format = "preamp"
    return result


def _parse_filter_body(
    body: str,
    *,
    line_no: int,
    result: AutoEqResult,
    default_q: float,
    strict: bool,
) -> tuple[Band | None, str]:
    """Build one band from a ``Filter N:`` body; returns ``(band, reason)``."""
    tokens = body.replace(",", " ").split()
    if len(tokens) < 2:
        result.errors.append(f"line {line_no}: filter needs an ON/OFF state and a type")
        return None, "malformed"

    switch = tokens[0].upper()
    if switch not in ("ON", "OFF"):
        result.errors.append(f"line {line_no}: expected ON or OFF, got {tokens[0]!r}")
        return None, "malformed"
    kind = _TYPE_ALIASES.get(tokens[1].upper())
    if kind is None:
        result.errors.append(f"line {line_no}: unsupported filter type {tokens[1]!r}")
        return None, "type"
    if switch == "OFF":
        result.warnings.append(f"line {line_no}: filter is OFF - skipped")
        return None, "off"

    fields: dict[str, float | None] = {}
    index = 2
    while index < len(tokens):
        key = tokens[index].upper()
        if key == "BW":
            cursor = index + 1
            if cursor < len(tokens) and tokens[cursor].upper() == "OCT":
                cursor += 1
            fields["BW"] = _number(tokens[cursor]) if cursor < len(tokens) else None
            index = cursor + 1
            continue
        if key in ("FC", "GAIN", "Q", "S") and index + 1 < len(tokens):
            fields[key] = _number(tokens[index + 1])
            index += 2
            continue
        index += 1

    frequency = fields.get("FC")
    if frequency is None:
        result.errors.append(f"line {line_no}: filter has no readable Fc")
        return None, "frequency"
    checked_freq = _range_check(
        frequency, FREQ_MIN, FREQ_MAX, "Fc", line_no, result, strict=strict
    )
    if checked_freq is None:
        return None, "frequency"

    gain = fields.get("GAIN") or 0.0
    checked_gain = _range_check(gain, GAIN_MIN, GAIN_MAX, "Gain", line_no, result, strict=strict)
    if checked_gain is None:
        return None, "gain"

    if kind.uses_slope:
        # Slope is carried by the model, not the text; 12 dB/oct is the default
        # that AutoEQ/EqualizerAPO's LPQ/HPQ codes describe.
        pass

    q_value = fields.get("Q")
    if q_value is not None:
        q = q_value
    elif fields.get("BW") is not None:
        q = _q_from_bandwidth(float(fields["BW"] or 0.0))
    elif fields.get("S") is not None:
        q = _q_from_shelf_slope(float(fields["S"] or 1.0))
        result.warnings.append(
            f"line {line_no}: shelf slope S={fields['S']:g} approximated as Q={q:.2f}"
        )
    else:
        q = default_q

    checked_q = _range_check(q, Q_MIN, Q_MAX, "Q", line_no, result, strict=strict)
    if checked_q is None:
        return None, "q"

    band = Band(type=kind, freq=checked_freq, gain=checked_gain, q=checked_q)
    if not kind.uses_gain and checked_gain != 0.0:
        result.warnings.append(
            f"line {line_no}: Gain is ignored for {kind.display_name} filters"
        )
        band.gain = 0.0
    return band, ""


def _append_graphic_bands(
    state: EQState,
    points: list[tuple[float, float]],
    *,
    result: AutoEqResult,
    snap_to_iso: int | None = None,
) -> None:
    """Turn ``GraphicEQ`` points into peaking bands with matching Q."""
    points = sorted((f, g) for f, g in points if f > 0)
    if not points:
        return

    if snap_to_iso is not None:
        try:
            centers = graphic_centers(snap_to_iso)
        except ValueError:
            result.warnings.append(
                f"unsupported ISO layout {snap_to_iso} - using the measured points"
            )
        else:
            q = clamp(graphic_q(snap_to_iso), Q_MIN, Q_MAX)
            for center in centers:
                if len(state.bands) >= MAX_BANDS:
                    result.errors.append(f"only the first {MAX_BANDS} filters were kept")
                    return
                gain = _interpolate_gain(points, center)
                state.bands.append(
                    Band(type=FilterType.PEAKING, freq=center, gain=gain, q=q)
                )
            result.warnings.append(
                f"graphic curve resampled to a {snap_to_iso}-band ISO layout"
            )
            return

    bandwidth = None
    if len(points) > 2:
        ratios = [points[i + 1][0] / points[i][0] for i in range(len(points) - 1)]
        ratios = [r for r in ratios if r > 1.0]
        if ratios:
            bandwidth = sorted(ratios)[len(ratios) // 2]
    q = clamp(_q_from_bandwidth(math.log2(bandwidth)) if bandwidth else 1.41, Q_MIN, Q_MAX)

    for frequency, gain in points:
        if len(state.bands) >= MAX_BANDS:
            result.errors.append(f"only the first {MAX_BANDS} filters were kept")
            break
        state.bands.append(
            Band(
                type=FilterType.PEAKING,
                freq=clamp(frequency, FREQ_MIN, FREQ_MAX),
                gain=clamp(gain, GAIN_MIN, GAIN_MAX),
                q=q,
            )
        )


def _interpolate_gain(points: list[tuple[float, float]], frequency: float) -> float:
    """Log-frequency linear interpolation of a measured curve (dB)."""
    if frequency <= points[0][0]:
        return clamp(points[0][1], GAIN_MIN, GAIN_MAX)
    if frequency >= points[-1][0]:
        return clamp(points[-1][1], GAIN_MIN, GAIN_MAX)
    for (low_freq, low_gain), (high_freq, high_gain) in pairwise(points):
        if low_freq <= frequency <= high_freq:
            span = math.log(high_freq / low_freq)
            if span <= 0:
                return clamp(low_gain, GAIN_MIN, GAIN_MAX)
            ratio = math.log(frequency / low_freq) / span
            return clamp(low_gain + (high_gain - low_gain) * ratio, GAIN_MIN, GAIN_MAX)
    return 0.0


def load_state(
    text: str,
    *,
    name: str = "Imported",
    strict: bool = False,
    snap_to_iso: int | None = None,
) -> EQState:
    """Parse *text* and return a ready-to-load state, or raise :class:`AutoEqError`."""
    result = parse_autoeq(
        text, name=name, strict=strict, snap_to_iso=snap_to_iso
    )
    if not result.state.bands:
        detail = "; ".join(result.errors[:3]) or "no Filter or GraphicEQ lines found"
        raise AutoEqError(f"{name}: {detail}")
    return result.state


state_from_text = load_state


def parse_file(
    path: Path | str,
    *,
    name: str | None = None,
    strict: bool = False,
    snap_to_iso: int | None = None,
) -> AutoEqResult:
    """Read *path* as text (invalid bytes replaced) and parse it."""
    raw = Path(path).read_bytes()
    text = raw.decode("utf-8-sig", errors="replace")
    return parse_autoeq(
        text,
        name=name or guess_name(str(path)),
        strict=strict,
        snap_to_iso=snap_to_iso,
    )


def to_autoeq(
    state: EQState,
    *,
    format: str = "parametric",
    role: str = "linked",
    warnings: list[str] | None = None,
    comment: str | None = None,
) -> str:
    """Render *state* as an AutoEQ / EqualizerAPO text profile.

    ``warnings`` collects notes about information the text format cannot
    carry (filter slopes, disabled bands); ``comment`` adds a header line.
    """
    lines: list[str] = []
    if comment:
        lines.append(f"# {comment.strip()}")
    preamp = state.preamp
    if abs(preamp) >= 0.05 or state.auto_gain:
        lines.append(f"Preamp: {preamp:+.1f} dB")

    enabled = [band for band in state.sorted_bands() if band.enabled]
    if len(enabled) != len(state.bands) and warnings is not None:
        warnings.append(
            f"{len(state.bands) - len(enabled)} disabled band(s) not exported"
        )

    if format == "graphic":
        points = "; ".join(f"{band.freq:g} {band.gain_for(role):+.1f}" for band in enabled)
        if points:
            lines.append(f"GraphicEQ: {points}")
        return "\n".join(lines) + "\n"

    if format != "parametric":
        raise ValueError(f"unsupported export format: {format!r}")

    for index, band in enumerate(enabled, start=1):
        code = _TYPE_CODES.get(band.type, "PK")
        if band.type.uses_slope and band.slope != 12 and warnings is not None:
            warnings.append(
                f"{band.type.display_name} at {band.freq:g} Hz exported at 12 dB/oct "
                f"(text format has no slope field)"
            )
        gain = band.gain_for(role)
        parts = [f"Filter {index}: ON {code}", f"Fc {band.freq:g} Hz"]
        if band.type.uses_gain:
            parts.append(f"Gain {gain:+.1f} dB")
        parts.append(f"Q {band.q:.2f}")
        lines.append(" ".join(parts))
    return "\n".join(lines) + "\n"


def graphic_q_for(count: int) -> float:  # pragma: no cover - convenience for the UI
    return graphic_q(count)
