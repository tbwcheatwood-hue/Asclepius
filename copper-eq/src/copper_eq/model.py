"""Pure-python data model for Copper EQ.

The model is the single source of truth that both the Qt UI and the PipeWire
filter-chain generator work from.  It deliberately has no Qt or PipeWire
imports so it can be exercised in headless unit tests.

Terminology
-----------
band        one filter in the parametric chain (``bq_peaking`` & friends)
role        one processing channel: ``"linked"`` (stereo linked), ``"L"``,
            ``"R"`` (independent left/right), ``"M"``, ``"S"`` (mid/side)
graphic     the ISO view of a fixed set of peaking bands (10 / 15 / 31)
"""

from __future__ import annotations

import math
import uuid
import wave
from dataclasses import dataclass, field, replace
from enum import StrEnum
from itertools import pairwise
from pathlib import Path
from typing import Any

# --------------------------------------------------------------------------- #
# Ranges shared by UI widgets, validation and the DSP layer
# --------------------------------------------------------------------------- #

FREQ_MIN = 20.0
FREQ_MAX = 20_000.0
GAIN_MIN = -24.0
GAIN_MAX = 24.0
Q_MIN = 0.1
Q_MAX = 20.0
PREAMP_MIN = -24.0
PREAMP_MAX = 12.0
#: Limiter ceiling in dBFS (0.0 = brickwall at full scale).
LIMITER_DB_MIN = -24.0
LIMITER_DB_MAX = 0.0
#: Default true-peak style ceiling: a little headroom below full scale.
DEFAULT_LIMITER_CEILING = -0.3
#: Per-channel delay range in milliseconds.
DELAY_MS_MIN = 0.0
DELAY_MS_MAX = 100.0
#: Speed of sound used to convert milliseconds of delay to a distance in mm.
SPEED_OF_SOUND_M_PER_S = 343.0
#: Listening-level range (dB SPL) for the ISO 226 loudness stage.
LOUDNESS_REFERENCE_MIN = 60.0
LOUDNESS_REFERENCE_MAX = 100.0
LOUDNESS_REFERENCE_DEFAULT = 80.0
#: Sink volume range the loudness stage reacts to (percent of nominal).
VOLUME_PERCENT_MIN = 0.0
VOLUME_PERCENT_MAX = 150.0
#: Frequency snap resolution (divisions per octave, anchored at 1 kHz).
SNAP_DIVISIONS = 24
MAX_BANDS = 32
DEFAULT_SAMPLE_RATE = 48_000
SLOPES: tuple[int, ...] = (6, 12, 24)
GRAPHIC_SIZES: tuple[int, ...] = (10, 15, 31)
STATE_VERSION = 1

#: Roles that make up each channel mode, in graph order.
ROLE_LINKED = "linked"
ROLE_LEFT = "L"
ROLE_RIGHT = "R"
ROLE_MID = "M"
ROLE_SIDE = "S"


def clamp(value: float, low: float, high: float) -> float:
    """Clamp *value* into the inclusive ``[low, high]`` range."""
    if value != value:  # NaN
        return low
    return low if value < low else high if value > high else value


def db_to_linear(db: float) -> float:
    """Convert a decibel value to a linear gain factor."""
    return float(10.0 ** (db / 20.0))


def ms_to_mm(milliseconds: float) -> float:
    """Distance a sound wave travels in *milliseconds* (at room temperature)."""
    return float(max(0.0, milliseconds)) * SPEED_OF_SOUND_M_PER_S


def mm_to_ms(millimetres: float) -> float:
    """Delay in milliseconds that matches a path length of *millimetres*."""
    return float(max(0.0, millimetres)) / SPEED_OF_SOUND_M_PER_S


def snap_frequency(freq: float, divisions: int = SNAP_DIVISIONS) -> float:
    """Snap *freq* to a musical (equal-tempered) grid anchored at 1 kHz."""
    if freq <= 0 or not math.isfinite(freq):
        return FREQ_MIN
    octaves = math.log2(freq / 1000.0)
    snapped = 1000.0 * (2.0 ** (round(octaves * divisions) / divisions))
    return clamp(snapped, FREQ_MIN, FREQ_MAX)


# --------------------------------------------------------------------------- #
# Filter types
# --------------------------------------------------------------------------- #


class FilterType(StrEnum):
    """Filter shapes supported by the PipeWire builtin biquad nodes."""

    PEAKING = "peaking"
    LOW_SHELF = "lowshelf"
    HIGH_SHELF = "highshelf"
    LOW_PASS = "lowpass"
    HIGH_PASS = "highpass"
    NOTCH = "notch"
    BAND_PASS = "bandpass"

    @property
    def display_name(self) -> str:
        return _FILTER_LABELS[self]

    @property
    def uses_gain(self) -> bool:
        """Whether the ``Gain`` control has an audible meaning."""
        return self in (FilterType.PEAKING, FilterType.LOW_SHELF, FilterType.HIGH_SHELF)

    @property
    def uses_slope(self) -> bool:
        """Whether 6/12/24 dB/oct slope selection applies."""
        return self in (FilterType.LOW_PASS, FilterType.HIGH_PASS)

    @property
    def pw_label(self) -> str:
        """The ``filter.graph`` node label used for this type."""
        return _PW_LABELS[self]

_FILTER_LABELS = {
    FilterType.PEAKING: "Peaking",
    FilterType.LOW_SHELF: "Low Shelf",
    FilterType.HIGH_SHELF: "High Shelf",
    FilterType.LOW_PASS: "Low Pass",
    FilterType.HIGH_PASS: "High Pass",
    FilterType.NOTCH: "Notch",
    FilterType.BAND_PASS: "Band Pass",
}

_PW_LABELS = {
    FilterType.PEAKING: "bq_peaking",
    FilterType.LOW_SHELF: "bq_lowshelf",
    FilterType.HIGH_SHELF: "bq_highshelf",
    FilterType.LOW_PASS: "bq_lowpass",
    FilterType.HIGH_PASS: "bq_highpass",
    FilterType.NOTCH: "bq_notch",
    FilterType.BAND_PASS: "bq_bandpass",
}

_SHORT_TYPES = {
    "PK": FilterType.PEAKING,
    "PEQ": FilterType.PEAKING,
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


class ChannelMode(StrEnum):
    """How the equalizer maps to the two audio channels."""

    STEREO = "stereo"
    LEFT_RIGHT = "left_right"
    MID_SIDE = "mid_side"

    @property
    def roles(self) -> tuple[str, ...]:
        if self is ChannelMode.LEFT_RIGHT:
            return (ROLE_LEFT, ROLE_RIGHT)
        if self is ChannelMode.MID_SIDE:
            return (ROLE_MID, ROLE_SIDE)
        return (ROLE_LINKED,)

    @property
    def display_name(self) -> str:
        return {
            ChannelMode.STEREO: "Stereo",
            ChannelMode.LEFT_RIGHT: "L / R",
            ChannelMode.MID_SIDE: "Mid / Side",
        }[self]


# --------------------------------------------------------------------------- #
# Surround (5.1)
# --------------------------------------------------------------------------- #

#: Canonical 5.1 channel order used by HDMI LPCM, ALSA and PipeWire.
SURROUND_CHANNELS: tuple[str, ...] = ("FL", "FR", "FC", "LFE", "RL", "RR")
#: Band targets: a speaker group or one single channel.
TARGET_ALL = "ALL"
TARGET_FRONTS = "FRONTS"
TARGET_CENTER = "CENTER"
TARGET_LFE = "LFE"
TARGET_SURROUNDS = "SURROUNDS"

CHANNEL_GROUPS: dict[str, tuple[str, ...]] = {
    TARGET_ALL: SURROUND_CHANNELS,
    TARGET_FRONTS: ("FL", "FR"),
    TARGET_CENTER: ("FC",),
    TARGET_LFE: ("LFE",),
    TARGET_SURROUNDS: ("RL", "RR"),
    **{channel: (channel,) for channel in SURROUND_CHANNELS},
}
CHANNEL_TARGETS: tuple[str, ...] = tuple(CHANNEL_GROUPS)
CHANNEL_TARGET_LABELS: dict[str, str] = {
    TARGET_ALL: "All",
    TARGET_FRONTS: "Fronts",
    TARGET_CENTER: "Center",
    TARGET_LFE: "LFE",
    TARGET_SURROUNDS: "Surrounds",
}
#: Per-channel trim range in dB.
TRIM_DB_MIN = -12.0
TRIM_DB_MAX = 12.0
#: Per-channel delay range in milliseconds (5.1 alignment).
SURROUND_DELAY_MS_MAX = 30.0
#: Bass-management crossover choices in Hz (Linkwitz-Riley 24 dB/oct).
CROSSOVER_CHOICES: tuple[float, ...] = (60.0, 80.0, 100.0, 120.0)
#: LFE subsonic high-pass choices in Hz (0.0 = off).
LFE_HPF_CHOICES: tuple[float, ...] = (0.0, 20.0, 25.0, 30.0)
FEET_PER_METRE = 3.280839895
SPEED_OF_SOUND_FT_PER_S = SPEED_OF_SOUND_M_PER_S * FEET_PER_METRE


def normalize_target(value: Any) -> str:
    """Map a band target name onto one of :data:`CHANNEL_TARGETS`."""
    text = str(value or TARGET_ALL).strip().upper().replace(" ", "")
    aliases = {
        "FRONT": TARGET_FRONTS,
        "L/R": TARGET_FRONTS,
        "LR": TARGET_FRONTS,
        "CENTRE": TARGET_CENTER,
        "SURROUND": TARGET_SURROUNDS,
        "REAR": TARGET_SURROUNDS,
        "REARS": TARGET_SURROUNDS,
        "SUB": TARGET_LFE,
        "SUBWOOFER": TARGET_LFE,
        "SW": TARGET_LFE,
    }
    text = aliases.get(text, text)
    return text if text in CHANNEL_GROUPS else TARGET_ALL


def channels_for_target(target: str) -> tuple[str, ...]:
    """Channels a band target drives, in canonical order."""
    return CHANNEL_GROUPS[normalize_target(target)]


def _coerce_channels(raw: Any) -> dict[str, ChannelParams]:
    """Fill the six channel slots from stored JSON or live objects."""
    channels = {name: ChannelParams() for name in SURROUND_CHANNELS}
    if isinstance(raw, dict):
        for name in SURROUND_CHANNELS:
            value = raw.get(name)
            if isinstance(value, ChannelParams):
                channels[name] = value
            elif isinstance(value, dict):
                channels[name] = ChannelParams.from_dict(value)
    return channels


def ms_to_feet(milliseconds: float) -> float:
    """Path length in feet for a delay in milliseconds."""
    return ms_to_mm(milliseconds) / 1000.0 * FEET_PER_METRE


def feet_to_ms(feet: float) -> float:
    """Delay in milliseconds for a path length in feet."""
    return max(0.0, float(feet)) / FEET_PER_METRE / SPEED_OF_SOUND_M_PER_S * 1000.0


def ms_to_metres(milliseconds: float) -> float:
    """Path length in metres for a delay in milliseconds."""
    return ms_to_mm(milliseconds) / 1000.0


def metres_to_ms(metres: float) -> float:
    """Delay in milliseconds for a path length in metres."""
    return mm_to_ms(max(0.0, float(metres)) * 1000.0)


class ChannelLayout(StrEnum):
    """How many channels the chain processes."""

    STEREO = "2.0"
    SURROUND = "5.1"
    AUTO = "auto"

    @property
    def display_name(self) -> str:
        return {ChannelLayout.STEREO: "2.0", ChannelLayout.SURROUND: "5.1"}.get(
            self, "Auto"
        )

    @property
    def channels(self) -> int:
        """Channel count of a fixed layout; 0 for ``auto``."""
        return {ChannelLayout.STEREO: 2, ChannelLayout.SURROUND: 6}.get(self, 0)

    @classmethod
    def parse(cls, value: Any) -> ChannelLayout:
        """Lenient parser for settings, presets and the command line."""
        text = str(value or "").strip().lower()
        if text in ("5.1", "51", "surround"):
            return cls.SURROUND
        if text == "auto":
            return cls.AUTO
        return cls.STEREO


class UpmixMode(StrEnum):
    """What the virtual sink does with stereo input in 5.1 mode."""

    OFF = "off"
    SIMPLE = "simple"
    PROLOGIC = "prologic_like"

    @property
    def display_name(self) -> str:
        return {
            UpmixMode.OFF: "Off (pure 2.0 on fronts)",
            UpmixMode.SIMPLE: "Simple",
            UpmixMode.PROLOGIC: "Pro Logic-like",
        }[self]

    @classmethod
    def parse(cls, value: Any) -> UpmixMode:
        text = str(value or "").strip().lower()
        if text in ("simple", "on", "true"):
            return cls.SIMPLE
        if text in ("prologic_like", "prologic", "pro-logic", "psd"):
            return cls.PROLOGIC
        return cls.OFF


@dataclass
class ChannelParams:
    """Per-speaker alignment and level for one 5.1 channel."""

    trim_db: float = 0.0
    delay_ms: float = 0.0
    invert_polarity: bool = False
    mute: bool = False
    solo: bool = False
    #: ``True`` when the speaker is small and its bass goes to the LFE.
    small: bool = True

    def __post_init__(self) -> None:
        self.trim_db = clamp(float(self.trim_db), TRIM_DB_MIN, TRIM_DB_MAX)
        self.delay_ms = clamp(float(self.delay_ms), DELAY_MS_MIN, SURROUND_DELAY_MS_MAX)
        self.invert_polarity = bool(self.invert_polarity)
        self.mute = bool(self.mute)
        self.solo = bool(self.solo)
        self.small = bool(self.small)

    def delay_distance(self, unit: str = "ms") -> float:
        """Delay expressed in ``ms``, ``ft`` or ``m``."""
        if unit == "ft":
            return ms_to_feet(self.delay_ms)
        if unit == "m":
            return ms_to_metres(self.delay_ms)
        return self.delay_ms

    def set_delay_distance(self, value: float, unit: str = "ms") -> None:
        if unit == "ft":
            millis = feet_to_ms(value)
        elif unit == "m":
            millis = metres_to_ms(value)
        else:
            millis = float(value)
        self.delay_ms = clamp(millis, DELAY_MS_MIN, SURROUND_DELAY_MS_MAX)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trim_db": round(float(self.trim_db), 3),
            "delay_ms": round(float(self.delay_ms), 3),
            "invert_polarity": bool(self.invert_polarity),
            "mute": bool(self.mute),
            "solo": bool(self.solo),
            "small": bool(self.small),
        }

    @classmethod
    def from_dict(cls, data: Any) -> ChannelParams:
        if not isinstance(data, dict):
            return cls()
        return cls(
            trim_db=data.get("trim_db", 0.0) or 0.0,
            delay_ms=data.get("delay_ms", 0.0) or 0.0,
            invert_polarity=bool(data.get("invert_polarity", False)),
            mute=bool(data.get("mute", False)),
            solo=bool(data.get("solo", False)),
            small=bool(data.get("small", True)),
        )


@dataclass
class BassManagementConfig:
    """Optional software bass management (off by default).

    A receiver such as the Sony STR-DH590 does its own crossover, so run this
    only when the speakers are fed directly (or the receiver is in a mode that
    sends full range audio to every channel).
    """

    enabled: bool = False
    crossover_hz: float = 80.0
    lfe_gain_db: float = 0.0
    lfe_hpf_hz: float = 0.0

    def __post_init__(self) -> None:
        self.enabled = bool(self.enabled)
        self.crossover_hz = min(CROSSOVER_CHOICES, key=lambda hz: abs(hz - float(self.crossover_hz)))
        self.lfe_gain_db = clamp(float(self.lfe_gain_db), -12.0, 10.0)
        hpf = float(self.lfe_hpf_hz)
        # any value in the subsonic range is kept; the UI offers 0/20/25/30 Hz
        self.lfe_hpf_hz = 0.0 if hpf <= 0.0 else clamp(hpf, 10.0, 40.0)

    @property
    def lfe_hpf_active(self) -> bool:
        return self.lfe_hpf_hz > 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "crossover_hz": float(self.crossover_hz),
            "lfe_gain_db": round(float(self.lfe_gain_db), 3),
            "lfe_hpf_hz": float(self.lfe_hpf_hz),
        }

    @classmethod
    def from_dict(cls, data: Any) -> BassManagementConfig:
        if not isinstance(data, dict):
            return cls()
        return cls(
            enabled=bool(data.get("enabled", False)),
            crossover_hz=data.get("crossover_hz", 80.0) or 80.0,
            lfe_gain_db=data.get("lfe_gain_db", 0.0) or 0.0,
            lfe_hpf_hz=data.get("lfe_hpf_hz", 0.0) or 0.0,
        )


class ViewMode(StrEnum):
    """Parametric free-form bands vs. a fixed ISO graphic layout."""

    PARAMETRIC = "parametric"
    GRAPHIC = "graphic"

    @property
    def display_name(self) -> str:
        return {"parametric": "Parametric", "graphic": "Graphic"}[self.value]


# --------------------------------------------------------------------------- #
# ISO centre frequencies for the graphic EQ
# --------------------------------------------------------------------------- #

_ISO_10 = (31.5, 63.0, 125.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0, 16_000.0)
_ISO_15 = (
    25.0, 40.0, 63.0, 100.0, 160.0, 250.0, 400.0, 630.0, 1000.0,
    1600.0, 2500.0, 4000.0, 6300.0, 10_000.0, 16_000.0,
)
_ISO_31 = (
    20.0, 25.0, 31.5, 40.0, 50.0, 63.0, 80.0, 100.0, 125.0, 160.0,
    200.0, 250.0, 315.0, 400.0, 500.0, 630.0, 800.0, 1000.0, 1250.0, 1600.0,
    2000.0, 2500.0, 3150.0, 4000.0, 5000.0, 6300.0, 8000.0, 10_000.0,
    12_500.0, 16_000.0, 20_000.0,
)

_ISO_CENTERS: dict[int, tuple[float, ...]] = {10: _ISO_10, 15: _ISO_15, 31: _ISO_31}


def graphic_centers(size: int) -> tuple[float, ...]:
    """ISO centre frequencies for a 10 / 15 / 31 band graphic equalizer."""
    try:
        return _ISO_CENTERS[size]
    except KeyError:  # pragma: no cover - guarded by the UI
        raise ValueError(f"unsupported graphic band count: {size}") from None


def graphic_q(size: int) -> float:
    """Q for a peaking band whose -3 dB bandwidth is one graphic slot.

    The slots of an N-band graphic equalizer are ``2 ** (1 / bands_per_octave)``
    wide; the RBJ peaking filter with that bandwidth has
    ``Q = sqrt(bw) / (bw - 1)``.
    """
    if size not in _ISO_CENTERS:
        raise ValueError(f"unsupported graphic band count: {size}")
    bands_per_octave = {10: 1.0, 15: 1.5, 31: 3.0}[size]
    bw = 2.0 ** (1.0 / bands_per_octave)
    return math.sqrt(bw) / (bw - 1.0)


# --------------------------------------------------------------------------- #
# Convolver slot
# --------------------------------------------------------------------------- #

#: Impulse responses are plain RIFF/WAVE files; anything else is rejected.
IR_SUFFIXES: tuple[str, ...] = (".wav", ".wave")


@dataclass(frozen=True)
class IrInfo:
    """What a loaded impulse-response file turned out to be."""

    path: str
    rate: int
    channels: int
    frames: int

    @property
    def duration(self) -> float:
        return self.frames / float(self.rate) if self.rate else 0.0

    @property
    def display(self) -> str:
        return f"{Path(self.path).name} - {self.rate} Hz, {self.channels} ch, {self.duration:.2f} s"


def inspect_ir_file(path: str | Path) -> IrInfo:
    """Read the header of an impulse response; raise ``ValueError`` when unusable."""
    candidate = Path(path)
    if candidate.suffix.lower() not in IR_SUFFIXES:
        raise ValueError(f"not a .wav impulse response: {candidate.name}")
    if not candidate.is_file():
        raise ValueError(f"file not found: {candidate}")
    try:
        with wave.open(str(candidate), "rb") as handle:
            rate = int(handle.getframerate())
            channels = int(handle.getnchannels())
            frames = int(handle.getnframes())
            width = int(handle.getsampwidth())
    except (wave.Error, OSError, EOFError) as exc:
        raise ValueError(f"cannot read {candidate.name}: {exc}") from None
    if rate <= 0 or frames <= 0 or channels <= 0 or width <= 0:
        raise ValueError(f"{candidate.name} has no audio samples")
    return IrInfo(path=str(candidate), rate=rate, channels=channels, frames=frames)


@dataclass
class ConvolverSettings:
    """The optional impulse-response (convolver) slot after the EQ bands."""

    enabled: bool = False
    ir_path: str = ""
    gain_db: float = 0.0
    wet: float = 1.0

    def __post_init__(self) -> None:
        self.ir_path = str(self.ir_path or "")
        self.gain_db = clamp(float(self.gain_db), GAIN_MIN, GAIN_MAX)
        self.wet = clamp(float(self.wet), 0.0, 1.0)

    @property
    def name(self) -> str:
        return Path(self.ir_path).name if self.ir_path else ""

    def validate(self) -> list[str]:
        """Problems that stop the convolver from running (empty list is good)."""
        if not self.enabled:
            return []
        if not self.ir_path:
            return ["no impulse response selected"]
        try:
            inspect_ir_file(self.ir_path)
        except ValueError as exc:
            return [str(exc)]
        return []

    def usable(self) -> bool:
        return not self.validate()

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "ir_path": self.ir_path,
            "gain_db": round(float(self.gain_db), 3),
            "wet": round(float(self.wet), 3),
        }

    @classmethod
    def from_dict(cls, data: Any) -> ConvolverSettings:
        if not isinstance(data, dict):
            return cls()
        return cls(
            enabled=bool(data.get("enabled", False)),
            ir_path=str(data.get("ir_path") or ""),
            gain_db=float(data.get("gain_db", 0.0) or 0.0),
            wet=float(data.get("wet", 1.0) if data.get("wet") is not None else 1.0),
        )


# --------------------------------------------------------------------------- #
# ISO 226 loudness compensation
# --------------------------------------------------------------------------- #

#: ISO 226 equal-loudness contours, level in dB above the 1 kHz level for each
#: phon step: ``(phon, 63 Hz, 125 Hz, 250 Hz, 8 kHz)``.  The contours flatten
#: as the level rises, so the difference between a reference contour and the
#: current one is exactly the bass/treble lift a loudness control applies.
ISO226_CONTOURS: tuple[tuple[float, float, float, float, float], ...] = (
    (20.0, 34.0, 20.0, 9.0, 8.0),
    (40.0, 20.0, 12.0, 5.0, 4.0),
    (60.0, 11.0, 7.0, 3.0, 2.0),
    (80.0, 4.0, 2.5, 1.0, 0.5),
    (100.0, 0.0, 0.0, 0.0, 0.0),
)


def iso226_contour(phon: float, index: int) -> float:
    """Interpolate one column of :data:`ISO226_CONTOURS` at *phon*."""
    points = [(row[0], row[index]) for row in ISO226_CONTOURS]
    level = clamp(float(phon), points[0][0], points[-1][0])
    for (x0, y0), (x1, y1) in pairwise(points):
        if x0 <= level <= x1:
            span = x1 - x0
            weight = 0.0 if span == 0.0 else (level - x0) / span
            return y0 + (y1 - y0) * weight
    return points[-1][1]


def iso226_compensation(level_db: float, reference_db: float) -> tuple[float, float]:
    """Bass/treble lift that restores the reference balance at *level_db*.

    Returns ``(low_shelf_db, high_shelf_db)``: how much the low (below 63-250 Hz)
    and high (above 8 kHz) ends need to rise when listening quieter than
    *reference_db*.  Both values are <= 0 when listening louder than reference.
    """
    low = iso226_contour(level_db, 1) - iso226_contour(reference_db, 1)
    high = iso226_contour(level_db, 4) - iso226_contour(reference_db, 4)
    return low, high


@dataclass
class LoudnessCompensation:
    """Volume-aware ISO 226 equal-loudness correction."""

    enabled: bool = False
    reference_spl: float = LOUDNESS_REFERENCE_DEFAULT
    amount: float = 1.0
    volume_percent: float = 100.0
    low_shelf_hz: float = 105.0
    high_shelf_hz: float = 3500.0
    max_boost_db: float = 12.0

    def __post_init__(self) -> None:
        self.reference_spl = clamp(
            float(self.reference_spl), LOUDNESS_REFERENCE_MIN, LOUDNESS_REFERENCE_MAX
        )
        self.amount = clamp(float(self.amount), 0.0, 1.0)
        self.volume_percent = clamp(
            float(self.volume_percent), VOLUME_PERCENT_MIN, VOLUME_PERCENT_MAX
        )
        self.low_shelf_hz = clamp(float(self.low_shelf_hz), FREQ_MIN, FREQ_MAX)
        self.high_shelf_hz = clamp(float(self.high_shelf_hz), FREQ_MIN, FREQ_MAX)
        self.max_boost_db = clamp(float(self.max_boost_db), 0.0, GAIN_MAX)

    def level_for_volume(self, volume_percent: float | None = None) -> float:
        """Listening level in dB SPL for a sink volume percentage."""
        volume = self.volume_percent if volume_percent is None else volume_percent
        fraction = max(0.01, clamp(float(volume), VOLUME_PERCENT_MIN, VOLUME_PERCENT_MAX) / 100.0)
        return self.reference_spl + 20.0 * math.log10(fraction)

    def gains(self, volume_percent: float | None = None) -> tuple[float, float]:
        """``(low_shelf_db, high_shelf_db)`` for the current listening level."""
        if not self.enabled or self.amount <= 0.0:
            return 0.0, 0.0
        level = self.level_for_volume(volume_percent)
        low, high = iso226_compensation(level, self.reference_spl)
        low = clamp(low * self.amount, -self.max_boost_db, self.max_boost_db)
        high = clamp(high * self.amount, -self.max_boost_db, self.max_boost_db)
        return low, high

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "reference_spl": round(float(self.reference_spl), 2),
            "amount": round(float(self.amount), 3),
            "volume_percent": round(float(self.volume_percent), 1),
            "low_shelf_hz": round(float(self.low_shelf_hz), 2),
            "high_shelf_hz": round(float(self.high_shelf_hz), 2),
            "max_boost_db": round(float(self.max_boost_db), 2),
        }

    @classmethod
    def from_dict(cls, data: Any) -> LoudnessCompensation:
        if not isinstance(data, dict):
            return cls()
        return cls(
            enabled=bool(data.get("enabled", False)),
            reference_spl=data.get("reference_spl", LOUDNESS_REFERENCE_DEFAULT),
            amount=data.get("amount", 1.0),
            volume_percent=data.get("volume_percent", 100.0),
            low_shelf_hz=data.get("low_shelf_hz", 105.0),
            high_shelf_hz=data.get("high_shelf_hz", 3500.0),
            max_boost_db=data.get("max_boost_db", 12.0),
        )


# --------------------------------------------------------------------------- #
# Band
# --------------------------------------------------------------------------- #


@dataclass
class Band:
    """A single parametric filter.

    ``gain`` is the linked gain used in stereo mode.  In independent or
    mid/side modes ``gain_l`` / ``gain_r`` / ``gain_m`` / ``gain_s`` act as
    per-role overrides; ``None`` means "follow the linked gain".
    """

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    type: FilterType = FilterType.PEAKING
    freq: float = 1000.0
    gain: float = 0.0
    q: float = 1.0
    slope: int = 12
    enabled: bool = True
    gain_l: float | None = None
    gain_r: float | None = None
    gain_m: float | None = None
    gain_s: float | None = None
    #: 5.1 routing target: ``ALL``, ``FRONTS``, ``CENTER``, ``LFE``,
    #: ``SURROUNDS`` or one single channel name.  Ignored in 2.0.
    target: str = TARGET_ALL

    def __post_init__(self) -> None:
        if isinstance(self.type, str):
            try:
                self.type = FilterType(self.type)
            except ValueError:
                self.type = FilterType.PEAKING
        self.id = str(self.id) or uuid.uuid4().hex[:8]
        self.target = normalize_target(self.target)
        self.freq = clamp(float(self.freq), FREQ_MIN, FREQ_MAX)
        self.gain = clamp(float(self.gain), GAIN_MIN, GAIN_MAX)
        self.q = clamp(float(self.q), Q_MIN, Q_MAX)
        self.slope = int(self.slope) if int(self.slope) in SLOPES else 12
        for role in ("l", "r", "m", "s"):
            value = getattr(self, f"gain_{role}")
            if value is not None:
                setattr(self, f"gain_{role}", clamp(float(value), GAIN_MIN, GAIN_MAX))

    # -- per-role gain ----------------------------------------------------- #
    def gain_for(self, role: str) -> float:
        """Gain for *role* (``linked``/``L``/``R``/``M``/``S``)."""
        if role == ROLE_LINKED:
            return self.gain
        value = getattr(self, f"gain_{role.lower()}", None)
        return self.gain if value is None else float(value)

    def set_gain_for(self, role: str, value: float) -> None:
        value = clamp(float(value), GAIN_MIN, GAIN_MAX)
        if role == ROLE_LINKED:
            self.gain = value
        else:
            setattr(self, f"gain_{role.lower()}", value)

    def clear_overrides(self) -> None:
        self.gain_l = self.gain_r = self.gain_m = self.gain_s = None

    def reset(self, *, freq: float = 1000.0) -> None:
        """Restore neutral settings for this band, keeping its type and id."""
        self.freq = clamp(float(freq), FREQ_MIN, FREQ_MAX)
        self.gain = 0.0
        self.q = 1.0 if self.type.uses_gain else 0.707
        self.clear_overrides()

    # -- helpers ----------------------------------------------------------- #
    def copy(self) -> Band:
        return replace(self)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "type": self.type.value,
            "freq": round(self.freq, 4),
            "gain": round(self.gain, 4),
            "q": round(self.q, 4),
            "enabled": bool(self.enabled),
        }
        if self.type.uses_slope:
            data["slope"] = self.slope
        for role in ("l", "r", "m", "s"):
            value = getattr(self, f"gain_{role}")
            if value is not None:
                data[f"gain_{role}"] = round(float(value), 4)
        if self.target != TARGET_ALL:
            data["target"] = self.target
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Band:
        """Build a band from preset JSON, ignoring unknown/absent keys."""
        kwargs: dict[str, Any] = {
            "id": data.get("id") or uuid.uuid4().hex[:8],
            "type": data.get("type", FilterType.PEAKING.value),
            "freq": data.get("freq", 1000.0),
            "gain": data.get("gain", 0.0),
            "q": data.get("q", 1.0),
            "slope": data.get("slope", 12),
            "enabled": data.get("enabled", True),
            "target": data.get("target", TARGET_ALL),
        }
        for role in ("l", "r", "m", "s"):
            key = f"gain_{role}"
            if data.get(key) is not None:
                kwargs[key] = data[key]
        return cls(**kwargs)


# --------------------------------------------------------------------------- #
# Equalizer state
# --------------------------------------------------------------------------- #


@dataclass
class EQState:
    """The complete editable state of the equalizer."""

    name: str = "Untitled"
    bands: list[Band] = field(default_factory=list)
    preamp: float = 0.0
    auto_gain: bool = True
    limiter: bool = False
    limiter_threshold: float = 0.0
    bypass: bool = False
    channel_mode: ChannelMode = ChannelMode.STEREO
    view: ViewMode = ViewMode.PARAMETRIC
    graphic_size: int = 10
    # -- per-channel alignment ---------------------------------------- #
    delay_l_ms: float = 0.0
    delay_r_ms: float = 0.0
    polarity_l: bool = False
    polarity_r: bool = False
    # -- optional stages --------------------------------------------- #
    convolver: ConvolverSettings = field(default_factory=ConvolverSettings)
    loudness: LoudnessCompensation = field(default_factory=LoudnessCompensation)
    # -- surround (5.1) ---------------------------------------------- #
    channel_layout: ChannelLayout = ChannelLayout.STEREO
    channels: dict[str, ChannelParams] = field(
        default_factory=lambda: {name: ChannelParams() for name in SURROUND_CHANNELS}
    )
    bass_management: BassManagementConfig = field(default_factory=BassManagementConfig)
    upmix: UpmixMode = UpmixMode.OFF
    auto_preamp_lock: bool = False
    preamp_locked_at: float | None = None
    #: Level trim applied to the bypass path (loudness-matched A/B).
    bypass_match_db: float = 0.0

    def __post_init__(self) -> None:
        if isinstance(self.channel_mode, str):
            try:
                self.channel_mode = ChannelMode(self.channel_mode)
            except ValueError:
                self.channel_mode = ChannelMode.STEREO
        if isinstance(self.view, str):
            try:
                self.view = ViewMode(self.view)
            except ValueError:
                self.view = ViewMode.PARAMETRIC
        self.preamp = clamp(float(self.preamp), PREAMP_MIN, PREAMP_MAX)
        self.limiter_threshold = clamp(
            float(self.limiter_threshold), LIMITER_DB_MIN, LIMITER_DB_MAX
        )
        if self.graphic_size not in GRAPHIC_SIZES:
            self.graphic_size = 10
        self.delay_l_ms = clamp(float(self.delay_l_ms), DELAY_MS_MIN, DELAY_MS_MAX)
        self.delay_r_ms = clamp(float(self.delay_r_ms), DELAY_MS_MIN, DELAY_MS_MAX)
        self.polarity_l = bool(self.polarity_l)
        self.polarity_r = bool(self.polarity_r)
        if isinstance(self.convolver, dict):
            self.convolver = ConvolverSettings.from_dict(self.convolver)
        if isinstance(self.loudness, dict):
            self.loudness = LoudnessCompensation.from_dict(self.loudness)
        if isinstance(self.channel_layout, str):
            self.channel_layout = ChannelLayout.parse(self.channel_layout)
        if isinstance(self.upmix, str):
            self.upmix = UpmixMode.parse(self.upmix)
        if isinstance(self.bass_management, dict):
            self.bass_management = BassManagementConfig.from_dict(self.bass_management)
        self.channels = _coerce_channels(self.channels)
        if self.preamp_locked_at is not None:
            self.preamp_locked_at = clamp(
                float(self.preamp_locked_at), PREAMP_MIN, PREAMP_MAX
            )
        self.bypass_match_db = clamp(float(self.bypass_match_db), GAIN_MIN, GAIN_MAX)

    # -- band management --------------------------------------------------- #
    def add_band(
        self,
        *,
        type: FilterType | str = FilterType.PEAKING,
        freq: float = 1000.0,
        gain: float = 0.0,
        q: float = 1.0,
        slope: int = 12,
        enabled: bool = True,
        band_id: str | None = None,
        target: str = TARGET_ALL,
    ) -> Band | None:
        """Append a band; returns ``None`` when the 32 band limit is reached."""
        if len(self.bands) >= MAX_BANDS:
            return None
        band = Band(
            id=band_id or uuid.uuid4().hex[:8],
            type=FilterType(type) if isinstance(type, str) else type,
            freq=freq,
            gain=gain,
            q=q,
            slope=slope,
            enabled=enabled,
            target=target,
        )
        self.bands.append(band)
        return band

    def remove_band(self, band_id: str) -> bool:
        for index, band in enumerate(self.bands):
            if band.id == band_id:
                del self.bands[index]
                return True
        return False

    def band(self, band_id: str) -> Band | None:
        for band in self.bands:
            if band.id == band_id:
                return band
        return None

    def sorted_bands(self) -> list[Band]:
        """Bands ordered by frequency (the order they are chained in)."""
        return sorted(self.bands, key=lambda band: band.freq)

    def clear(self) -> None:
        self.bands.clear()

    @property
    def roles(self) -> tuple[str, ...]:
        return self.channel_mode.roles

    # -- channel layout ---------------------------------------------------- #
    def resolved_layout(self, sink_channels: int | None = None) -> ChannelLayout:
        """The layout that really runs, resolving ``auto`` from the sink."""
        if self.channel_layout is not ChannelLayout.AUTO:
            return self.channel_layout
        try:
            count = int(sink_channels or 0)
        except (TypeError, ValueError):
            count = 0
        return ChannelLayout.SURROUND if count >= 6 else ChannelLayout.STEREO

    def surround_active(self, sink_channels: int | None = None) -> bool:
        return self.resolved_layout(sink_channels) is ChannelLayout.SURROUND

    def graph_channels(self, sink_channels: int | None = None) -> tuple[str, ...]:
        """Role names the generated graph processes, in output order."""
        if self.surround_active(sink_channels):
            return SURROUND_CHANNELS
        return self.channel_mode.roles

    def channel_count(self, sink_channels: int | None = None) -> int:
        """Speaker channels of the resolved layout: 2 in stereo, 6 in 5.1."""
        return 6 if self.surround_active(sink_channels) else 2

    def channel_params(self, channel: str) -> ChannelParams:
        """Alignment parameters for *channel* (defaults when unknown)."""
        params = self.channels.get(channel)
        return params if params is not None else ChannelParams()

    def band_channels(self, band: Band) -> tuple[str, ...]:
        """Channels *band* filters: its target group in 5.1, every role in 2.0."""
        if self.surround_active():
            return channels_for_target(band.target)
        return self.channel_mode.roles

    def band_applies_to(self, band: Band, channel: str) -> bool:
        return channel in self.band_channels(band)

    def solo_active(self) -> bool:
        return self.surround_active() and any(
            params.solo for params in self.channels.values()
        )

    def channel_audible(self, channel: str) -> bool:
        """False when *channel* is muted, or another channel is soloed."""
        if not self.surround_active():
            return True
        params = self.channel_params(channel)
        if params.mute:
            return False
        return not (self.solo_active() and not params.solo)

    def trim_db_for(self, channel: str) -> float:
        """Per-channel level trim (0.0 in 2.0)."""
        if not self.surround_active() or channel not in SURROUND_CHANNELS:
            return 0.0
        trim = self.channel_params(channel).trim_db
        if channel == TARGET_LFE and self.bass_management.enabled:
            trim += self.bass_management.lfe_gain_db
        return trim

    def max_channel_boost_db(self) -> float:
        """Largest positive trim that the preamp has to leave room for."""
        if not self.surround_active():
            return 0.0
        return max(0.0, max((self.trim_db_for(name) for name in SURROUND_CHANNELS), default=0.0))

    def upmix_props(self) -> dict[str, Any]:
        """PipeWire ``channelmix.*`` properties for the virtual sink."""
        if self.upmix is UpmixMode.OFF or not self.surround_active():
            return {}
        props: dict[str, Any] = {
            "channelmix.upmix": True,
            "channelmix.upmix-method": (
                "psd" if self.upmix is UpmixMode.PROLOGIC else "simple"
            ),
            "channelmix.lfe-cutoff": 120.0,
            "channelmix.fc-cutoff": 6000.0,
        }
        if self.upmix is UpmixMode.PROLOGIC:
            props["channelmix.rear-delay"] = 15.0
        return props

    # -- per-channel alignment -------------------------------------------- #
    def delay_ms_for(self, role: str) -> float:
        """Configured delay in milliseconds for *role*."""
        if role in SURROUND_CHANNELS:
            return self.channel_params(role).delay_ms
        if role == ROLE_RIGHT:
            return self.delay_r_ms
        return self.delay_l_ms

    def delay_seconds_for(self, role: str) -> float:
        """Delay in seconds (PipeWire's ``Delay (s)`` control unit)."""
        return self.delay_ms_for(role) / 1000.0

    def set_delay(self, role: str, value: float, *, unit: str = "ms") -> None:
        millis = mm_to_ms(value) if unit == "mm" else float(value)
        if role in SURROUND_CHANNELS:
            params = self.channel_params(role)
            params.delay_ms = clamp(millis, DELAY_MS_MIN, SURROUND_DELAY_MS_MAX)
            return
        millis = clamp(millis, DELAY_MS_MIN, DELAY_MS_MAX)
        if role == ROLE_RIGHT:
            self.delay_r_ms = millis
        else:
            self.delay_l_ms = millis

    def polarity_for(self, role: str) -> bool:
        """True when *role* is inverted."""
        if role in SURROUND_CHANNELS:
            return self.channel_params(role).invert_polarity
        if role == ROLE_RIGHT:
            return self.polarity_r
        return self.polarity_l

    def set_polarity(self, role: str, inverted: bool) -> None:
        if role in SURROUND_CHANNELS:
            self.channel_params(role).invert_polarity = bool(inverted)
        elif role == ROLE_RIGHT:
            self.polarity_r = bool(inverted)
        else:
            self.polarity_l = bool(inverted)

    # -- gain staging ------------------------------------------------------ #
    def max_positive_gain(self) -> float:
        """Largest boost any enabled band applies (0.0 when there is none)."""
        peak = 0.0
        for band in self.bands:
            if not band.enabled or not band.type.uses_gain:
                continue
            for role in self.roles:
                peak = max(peak, band.gain_for(role))
        return max(0.0, peak)

    def max_composite_gain_db(self, rate: int = DEFAULT_SAMPLE_RATE) -> float:
        """Exact peak of the summed biquad response over the audio band.

        Overlapping boosts add up, so the true peak of the composite curve is
        what the preamp has to compensate - not the largest single band.
        """
        if self.bypass:
            return 0.0
        from .dsp.biquad import composite_max_gain_db

        return composite_max_gain_db(self, rate=rate)

    def auto_preamp(self, rate: int = DEFAULT_SAMPLE_RATE) -> float:
        """Compensation that keeps the boosted curve below 0 dBFS."""
        if self.auto_preamp_lock and self.preamp_locked_at is not None:
            return clamp(self.preamp_locked_at, PREAMP_MIN, PREAMP_MAX)
        peak = max(
            self.max_positive_gain(),
            self.max_composite_gain_db(rate),
            self.max_channel_boost_db(),
        )
        return clamp(-peak, PREAMP_MIN, PREAMP_MAX)

    def lock_auto_preamp(self) -> float:
        """Freeze the current auto-preamp value (1-click lock)."""
        self.preamp_locked_at = self.auto_preamp()
        self.auto_preamp_lock = True
        return self.preamp_locked_at

    def unlock_auto_preamp(self) -> None:
        self.auto_preamp_lock = False
        self.preamp_locked_at = None

    def loudness_gains(self) -> tuple[float, float]:
        """``(low, high)`` shelf gains of the ISO 226 stage for this state."""
        return self.loudness.gains()

    def effective_preamp(self) -> float:
        """Preamp actually applied to the chain, auto-gain included."""
        compensation = self.auto_preamp() if self.auto_gain else 0.0
        return clamp(self.preamp + compensation, PREAMP_MIN, PREAMP_MAX)

    # -- graphic view ------------------------------------------------------ #
    def apply_graphic(self, size: int) -> None:
        """Replace the bands with a fixed ISO layout, keeping nearby gains."""
        if size not in GRAPHIC_SIZES:
            raise ValueError(f"unsupported graphic band count: {size}")
        previous = self.sorted_bands()
        q = graphic_q(size)
        bands: list[Band] = []
        for center in graphic_centers(size):
            nearest = min(previous, key=lambda b: abs(math.log(b.freq / center)), default=None)
            gain = nearest.gain if nearest is not None else 0.0
            bands.append(
                Band(
                    type=FilterType.PEAKING,
                    freq=center,
                    gain=gain,
                    q=q,
                )
            )
        self.bands = bands
        self.view = ViewMode.GRAPHIC
        self.graphic_size = size

    # -- serialisation ----------------------------------------------------- #
    def to_dict(self) -> dict[str, Any]:
        return {
            "version": STATE_VERSION,
            "name": self.name,
            "bands": [band.to_dict() for band in self.bands],
            "preamp": round(self.preamp, 4),
            "auto_gain": bool(self.auto_gain),
            "limiter": bool(self.limiter),
            "limiter_threshold": round(
                clamp(float(self.limiter_threshold), LIMITER_DB_MIN, LIMITER_DB_MAX), 3
            ),
            "bypass": bool(self.bypass),
            "channel_mode": self.channel_mode.value,
            "view": self.view.value,
            "graphic_size": int(self.graphic_size),
            "delay_l_ms": round(float(self.delay_l_ms), 3),
            "delay_r_ms": round(float(self.delay_r_ms), 3),
            "polarity_l": bool(self.polarity_l),
            "polarity_r": bool(self.polarity_r),
            "convolver": self.convolver.to_dict(),
            "loudness": self.loudness.to_dict(),
            "channel_layout": self.channel_layout.value,
            "channels": {
                name: params.to_dict() for name, params in self.channels.items()
            },
            "bass_management": self.bass_management.to_dict(),
            "upmix": self.upmix.value,
            "auto_preamp_lock": bool(self.auto_preamp_lock),
            "bypass_match_db": round(float(self.bypass_match_db), 3),
            "preamp_locked_at": (
                None
                if self.preamp_locked_at is None
                else round(float(self.preamp_locked_at), 3)
            ),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EQState:
        """Rebuild a state from preset JSON; unknown keys are ignored."""
        state = cls(
            name=str(data.get("name", "Untitled")),
            preamp=float(data.get("preamp", 0.0)),
            auto_gain=bool(data.get("auto_gain", True)),
            limiter=bool(data.get("limiter", False)),
            limiter_threshold=float(data.get("limiter_threshold", 0.0) or 0.0),
            bypass=bool(data.get("bypass", False)),
            channel_mode=data.get("channel_mode", ChannelMode.STEREO.value),
            view=data.get("view", ViewMode.PARAMETRIC.value),
            graphic_size=int(data.get("graphic_size", 10) or 10),
            delay_l_ms=data.get("delay_l_ms", 0.0) or 0.0,
            delay_r_ms=data.get("delay_r_ms", 0.0) or 0.0,
            polarity_l=bool(data.get("polarity_l", False)),
            polarity_r=bool(data.get("polarity_r", False)),
            convolver=ConvolverSettings.from_dict(data.get("convolver")),
            loudness=LoudnessCompensation.from_dict(data.get("loudness")),
            channel_layout=data.get("channel_layout", ChannelLayout.STEREO.value),
            channels=data.get("channels"),
            bass_management=BassManagementConfig.from_dict(data.get("bass_management")),
            upmix=data.get("upmix", UpmixMode.OFF.value),
            auto_preamp_lock=bool(data.get("auto_preamp_lock", False)),
            preamp_locked_at=data.get("preamp_locked_at"),
            bypass_match_db=data.get("bypass_match_db", 0.0) or 0.0,
        )
        bands: list[Band] = []
        for entry in data.get("bands") or []:
            if not isinstance(entry, dict):
                continue
            try:
                bands.append(Band.from_dict(entry))
            except (TypeError, ValueError):
                continue
        state.bands = bands[:MAX_BANDS]
        return state

    def copy(self) -> EQState:
        return EQState.from_dict(self.to_dict())
