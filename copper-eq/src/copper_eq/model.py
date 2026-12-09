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
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from enum import StrEnum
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


def linear_to_db(linear: float) -> float:
    """Convert a linear gain factor to decibels (``-inf`` becomes a floor)."""
    return float(20.0 * math.log10(max(linear, 1e-12)))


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

    @classmethod
    def from_short(cls, short: str) -> FilterType:
        """Parse an AutoEQ / EqualizerAPO filter keyword (``PK``, ``LSC``...)."""
        return _SHORT_TYPES[short.strip().upper()]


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

    def __post_init__(self) -> None:
        if isinstance(self.type, str):
            try:
                self.type = FilterType(self.type)
            except ValueError:
                self.type = FilterType.PEAKING
        self.id = str(self.id) or uuid.uuid4().hex[:8]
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

    def bands_for(self, role: str) -> Iterable[Band]:
        return (band for band in self.sorted_bands() if band.enabled)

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

    def auto_preamp(self) -> float:
        """Compensation that keeps the boosted curve below 0 dBFS."""
        return clamp(-self.max_positive_gain(), PREAMP_MIN, PREAMP_MAX)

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
