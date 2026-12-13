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

import json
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
    "TARGET_CURVES",
    "AutoEQEntry",
    "AutoEQIndex",
    "AutoEqError",
    "AutoEqResult",
    "graphic_q_for",
    "guess_name",
    "load_state",
    "morph_to_target",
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


# --------------------------------------------------------------------------- #
# Target curves and the built-in browser index
# --------------------------------------------------------------------------- #

#: Target curves the browser can morph a measurement onto.
TARGET_CURVES: tuple[str, ...] = ("Flat", "Harman", "Diffuse")

#: Shaping filters per target: ``(type code, frequency, gain dB, q)``.
_TARGET_SHAPES: dict[str, tuple[tuple[str, float, float, float], ...]] = {
    "Flat": (),
    "Harman": (
        ("LSC", 105.0, 4.0, 0.70),
        ("PK", 3000.0, 1.0, 1.20),
        ("HSC", 10000.0, 1.5, 0.70),
    ),
    "Diffuse": (
        ("LSC", 120.0, 2.5, 0.70),
        ("PK", 2500.0, -0.5, 1.00),
        ("HSC", 8000.0, -1.0, 0.70),
    ),
}


def _shape_band(code: str, freq: float, gain: float, q: float, band_id: str) -> Band:
    kind = _TYPE_CODES.get(code.upper(), FilterType.PEAKING)
    return Band(
        id=band_id,
        type=kind,
        freq=clamp(float(freq), FREQ_MIN, FREQ_MAX),
        gain=clamp(float(gain), GAIN_MIN, GAIN_MAX),
        q=clamp(float(q), Q_MIN, Q_MAX),
    )


def morph_to_target(state: EQState, target: str = "Flat") -> EQState:
    """Return a copy of *state* shaped toward the named target curve.

    ``Flat`` leaves the measured curve untouched, ``Harman`` adds the house
    bass shelf plus a presence lift and ``Diffuse`` applies a gentler in-room
    tilt.  The input state is never modified; the shaping bands carry stable
    ids so repeated calls produce identical output.
    """
    name = target if target in TARGET_CURVES else "Flat"
    morphed = state.copy()
    morphed.name = f"{state.name} ({name})" if state.name else name
    shapes = _TARGET_SHAPES[name]
    for index, (code, freq, gain, q) in enumerate(shapes):
        if len(morphed.bands) >= MAX_BANDS:
            break
        band_id = f"tgt{name.lower()}{index}"
        shapes_existing = next((b for b in morphed.bands if b.id == band_id), None)
        if shapes_existing is not None:
            shapes_existing.gain = clamp(float(gain), GAIN_MIN, GAIN_MAX)
            shapes_existing.freq = clamp(float(freq), FREQ_MIN, FREQ_MAX)
            shapes_existing.q = clamp(float(q), Q_MIN, Q_MAX)
            continue
        morphed.bands.append(_shape_band(code, freq, gain, q, band_id))
    return morphed


@dataclass
class AutoEQEntry:
    """One measurement in the local AutoEQ / Squiglink index."""

    key: str
    label: str
    title: str = ""
    source: str = "AutoEQ"
    author: str = ""
    raw_path: str = ""
    bands: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "label": self.label,
            "title": self.title or self.label,
            "source": self.source,
            "author": self.author,
            "raw_path": self.raw_path,
            "bands": int(self.bands),
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> AutoEQEntry | None:
        key = str(data.get("key") or "").strip()
        if not key:
            return None
        return cls(
            key=key,
            label=str(data.get("label") or data.get("title") or key),
            title=str(data.get("title") or data.get("label") or key),
            source=str(data.get("source") or "AutoEQ"),
            author=str(data.get("author") or ""),
            raw_path=str(data.get("raw_path") or ""),
            bands=int(data.get("bands") or 0),
        )


def _seed_slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


#: Built-in catalogue: ``title, author, ((freq, gain dB, q), ...)``.
#: The numbers are compact parametric fits, enough to audition a target curve
#: without any network access or downloaded file.
_SEED_CATALOGUE: tuple[tuple[str, str, tuple[tuple[float, float, float], ...]], ...] = (
    (
        "Sennheiser HD 600",
        "oratory1990",
        (
            (105.0, 4.0, 0.70),
            (1100.0, -0.5, 1.20),
            (1900.0, 1.5, 1.40),
            (3400.0, 0.8, 2.00),
            (6500.0, -1.2, 1.60),
            (9000.0, 2.0, 2.20),
            (13900.0, -1.8, 1.40),
        ),
    ),
    (
        "Sennheiser HD 650",
        "oratory1990",
        (
            (105.0, 3.5, 0.70),
            (1000.0, -0.6, 1.10),
            (1800.0, 1.0, 1.30),
            (3600.0, 1.2, 2.10),
            (7200.0, -1.5, 1.80),
            (10000.0, 1.4, 2.00),
            (14200.0, -2.0, 1.30),
        ),
    ),
    (
        "Sennheiser HD 560S",
        "oratory1990",
        (
            (105.0, 5.0, 0.70),
            (1300.0, -1.0, 1.20),
            (2400.0, 1.2, 1.50),
            (4600.0, -2.0, 2.40),
            (7200.0, 1.6, 2.20),
            (11500.0, -1.4, 1.80),
        ),
    ),
    (
        "Beyerdynamic DT 990 Pro",
        "oratory1990",
        (
            (105.0, 5.5, 0.70),
            (900.0, -1.5, 1.00),
            (1600.0, 0.8, 1.40),
            (5800.0, -3.0, 2.40),
            (8200.0, -6.5, 3.00),
            (11000.0, 1.0, 2.00),
        ),
    ),
    (
        "Beyerdynamic DT 770 Pro",
        "oratory1990",
        (
            (105.0, 4.5, 0.70),
            (1200.0, -1.2, 1.10),
            (3000.0, 1.4, 1.60),
            (6200.0, -2.2, 2.40),
            (9000.0, -3.5, 3.00),
        ),
    ),
    (
        "AKG K702",
        "oratory1990",
        (
            (105.0, 5.5, 0.70),
            (1100.0, -0.8, 1.20),
            (2000.0, 0.6, 1.80),
            (4200.0, 1.5, 2.20),
            (7400.0, -2.0, 2.00),
            (11000.0, -1.0, 1.60),
        ),
    ),
    (
        "Moondrop Aria",
        "crinacle",
        (
            (105.0, 3.0, 0.70),
            (1500.0, -1.0, 1.20),
            (2600.0, 1.0, 1.60),
            (5200.0, -1.8, 2.40),
            (8000.0, 2.0, 2.60),
            (12000.0, -2.5, 1.80),
        ),
    ),
    (
        "Sony WH-1000XM4",
        "oratory1990",
        (
            (60.0, 4.0, 0.70),
            (180.0, -2.5, 1.00),
            (1000.0, 0.5, 1.10),
            (2500.0, 2.0, 1.50),
            (6000.0, -2.0, 2.20),
            (9500.0, 2.5, 2.40),
        ),
    ),
    (
        "Apple AirPods Pro",
        "crinacle",
        (
            (105.0, 3.5, 0.70),
            (400.0, -0.8, 1.00),
            (2000.0, 1.2, 1.40),
            (4500.0, -1.0, 2.00),
            (7000.0, 1.8, 2.20),
            (11000.0, -2.2, 1.60),
        ),
    ),
)


def _seed_entries() -> list[AutoEQEntry]:
    return [
        AutoEQEntry(
            key=_seed_slug(title),
            label=f"{title} - {author}",
            title=title,
            source="AutoEQ",
            author=author,
            bands=len(filters),
        )
        for title, author, filters in _SEED_CATALOGUE
    ]


def _seed_state(key: str) -> EQState | None:
    for title, _author, filters in _SEED_CATALOGUE:
        if _seed_slug(title) != key:
            continue
        state = EQState(name=title, auto_gain=False)
        for index, (freq, gain, q) in enumerate(filters):
            if len(state.bands) >= MAX_BANDS:
                break
            state.add_band(
                type=FilterType.PEAKING,
                freq=freq,
                gain=gain,
                q=q,
                band_id=f"{key}{index}",
            )
        state.auto_gain = True
        return state
    return None


class AutoEQIndex:
    """Searchable, locally cached AutoEQ / Squiglink catalogue.

    The index lives in ``<cache>/autoeq-index.json`` and is built from the
    bundled seed catalogue plus any ``.txt`` profile the user drops into the
    cache directory, so searching and auditioning work with no network at all.
    """

    VERSION = 1

    def __init__(self, cache_dir: Path | str, index_file: Path | str | None = None) -> None:
        self.cache_dir = Path(cache_dir)
        self.index_file = (
            Path(index_file) if index_file is not None else self.cache_dir / "autoeq-index.json"
        )
        self._entries: list[AutoEQEntry] | None = None

    # ------------------------------------------------------------------ #
    # catalogue
    # ------------------------------------------------------------------ #
    @classmethod
    def target_curves(cls) -> tuple[str, ...]:
        return TARGET_CURVES

    def refresh(self) -> int:
        """Rebuild the index from the seeds and cached profiles; return its size."""
        entries: dict[str, AutoEQEntry] = {entry.key: entry for entry in _seed_entries()}
        for path in self._profile_paths():
            key = _seed_slug(path.stem)
            if not key or key in entries:
                continue
            band_count = 0
            try:
                result = parse_file(path)
                band_count = len(result.bands)
            except (OSError, ValueError):
                band_count = 0
            if band_count <= 0:
                continue
            entries[key] = AutoEQEntry(
                key=key,
                label=f"{path.stem} - local",
                title=path.stem,
                source="local",
                author="",
                raw_path=str(path),
                bands=band_count,
            )
        self._entries = list(entries.values())
        self._write(self._entries)
        return len(self._entries)

    def entries(self) -> list[AutoEQEntry]:
        """Every known measurement (reads the cache file once)."""
        if self._entries is None:
            self._entries = self._read() or _seed_entries()
        return list(self._entries)

    def search(self, text: str = "") -> list[AutoEQEntry]:
        """Case-insensitive substring search over title, source and author."""
        needle = (text or "").strip().lower()
        if not needle:
            return self.entries()
        words = [word for word in re.split(r"\s+", needle) if word]
        matches: list[AutoEQEntry] = []
        for entry in self.entries():
            haystack = f"{entry.title} {entry.label} {entry.source} {entry.author}".lower()
            if all(word in haystack for word in words):
                matches.append(entry)
        return matches

    def entry(self, key: str) -> AutoEQEntry | None:
        wanted = (key or "").strip()
        if not wanted:
            return None
        for entry in self.entries():
            if entry.key == wanted:
                return entry
        return None

    def state_for(self, key: str, target: str = "Flat") -> EQState:
        """A ready-to-load state for *key*, morphed onto *target*.

        Raises :class:`AutoEqError` when the measurement has no usable data.
        """
        entry = self.entry(key)
        if entry is None:
            raise AutoEqError(f"unknown measurement: {key}")
        base: EQState | None = None
        if entry.raw_path:
            try:
                result = parse_file(entry.raw_path, name=entry.title or entry.label)
            except (OSError, ValueError):
                result = None
            if result is not None and result.state.bands:
                base = result.state
        if base is None:
            base = _seed_state(entry.key)
        if base is None or not base.bands:
            raise AutoEqError(f"no usable measurement data for {entry.label}")
        return morph_to_target(base, target)

    # ------------------------------------------------------------------ #
    # cache IO
    # ------------------------------------------------------------------ #
    def _profile_paths(self) -> list[Path]:
        paths: list[Path] = []
        for folder in (self.cache_dir, self.cache_dir / "autoeq"):
            try:
                if not folder.is_dir():
                    continue
                paths.extend(sorted(path for path in folder.glob("*.txt") if path.is_file()))
            except OSError:  # pragma: no cover - unreadable cache
                continue
        return paths

    def _read(self) -> list[AutoEQEntry] | None:
        try:
            raw = json.loads(self.index_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        rows = raw.get("entries") if isinstance(raw, dict) else raw
        if not isinstance(rows, list):
            return None
        entries: list[AutoEQEntry] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            entry = AutoEQEntry.from_dict(row)
            if entry is not None:
                entries.append(entry)
        return entries or None

    def _write(self, entries: list[AutoEQEntry]) -> None:
        payload = {
            "version": self.VERSION,
            "entries": [entry.to_dict() for entry in entries],
        }
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.index_file.with_name(self.index_file.name + ".tmp")
            tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            tmp.replace(self.index_file)
        except OSError:  # pragma: no cover - read-only cache
            return
