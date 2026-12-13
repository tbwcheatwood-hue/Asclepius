"""Analytical biquad design and magnitude response.

The coefficients are the RBJ audio-EQ-cookbook designs, evaluated identically to
PipeWire's builtin ``bq_*`` filters (``spa/plugins/audioconvert/biquad.c``), so
the curve plotted in the UI is the response the filter chain really applies.
This is verified in ``tests/test_biquad.py`` against coefficient values read
back from a live filter-chain node.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from ..model import (
    DEFAULT_SAMPLE_RATE,
    Band,
    EQState,
    FilterType,
    clamp,
)

__all__ = [
    "Biquad",
    "band_response_db",
    "band_sections",
    "band_stability",
    "bandpass",
    "combined_response_db",
    "composite_max_gain_db",
    "composite_response",
    "composite_response_db",
    "first_order_highpass",
    "first_order_lowpass",
    "group_delay_ms",
    "high_shelf",
    "highpass",
    "is_stable",
    "low_shelf",
    "lowpass",
    "notch",
    "peaking",
    "phase_response_deg",
    "pole_radius",
    "response_grid",
    "validate_section",
]


@dataclass(frozen=True)
class Biquad:
    """A normalised second order section::

        H(z) = (b0 + b1 z^-1 + b2 z^-2) / (1 + a1 z^-1 + a2 z^-2)
    """

    b0: float = 1.0
    b1: float = 0.0
    b2: float = 0.0
    a0: float = 1.0
    a1: float = 0.0
    a2: float = 0.0

    def coefficients(self) -> tuple[float, float, float, float, float, float]:
        """``(b0, b1, b2, a0, a1, a2)`` as written into a ``bq_raw`` node."""
        return (self.b0, self.b1, self.b2, self.a0, self.a1, self.a2)

    def complex_response(
        self, freqs: np.ndarray | float, rate: int = DEFAULT_SAMPLE_RATE
    ) -> np.ndarray:
        """Complex frequency response ``H(e^{jw})`` for *freqs* in Hz."""
        f = np.asarray(freqs, dtype=float)
        w = 2.0 * np.pi * f / float(rate)
        z1 = np.exp(-1j * w)
        z2 = z1 * z1
        num = self.b0 + self.b1 * z1 + self.b2 * z2
        den = self.a0 + self.a1 * z1 + self.a2 * z2
        with np.errstate(divide="ignore", invalid="ignore"):
            return num / den

    def magnitude_db(
        self, freqs: np.ndarray | float, rate: int = DEFAULT_SAMPLE_RATE
    ) -> np.ndarray:
        """Magnitude response in dB."""
        mag = np.abs(self.complex_response(freqs, rate))
        return 20.0 * np.log10(np.maximum(mag, 1e-12))


#: A pole this close to the unit circle is treated as marginally stable.
STABILITY_EPS = 1e-9


def pole_radius(section: Biquad) -> float:
    """Largest pole magnitude of a normalised section (``< 1`` means stable)."""
    a1, a2 = section.a1, section.a2
    disc = a1 * a1 - 4.0 * a2
    if disc >= 0.0:
        root = math.sqrt(disc)
        return max(abs((-a1 + root) / 2.0), abs((-a1 - root) / 2.0))
    return math.sqrt(max(abs(a2), 0.0))


def is_stable(section: Biquad) -> bool:
    """True when every coefficient is finite and both poles are inside the unit circle."""
    if not all(math.isfinite(value) for value in section.coefficients()):
        return False
    if section.a0 == 0.0:
        return False
    return pole_radius(section) < 1.0 - STABILITY_EPS


def validate_section(section: Biquad) -> list[str]:
    """Problems that would make a section unusable or unstable (empty is good)."""
    problems: list[str] = []
    if not all(math.isfinite(value) for value in section.coefficients()):
        problems.append("non-finite coefficient")
    if section.a0 == 0.0:
        problems.append("a0 is zero")
    radius = pole_radius(section)
    if radius >= 1.0 - STABILITY_EPS:
        problems.append(f"unstable filter (pole radius {radius:.5f})")
    return problems


def band_stability(band: Band, rate: int = DEFAULT_SAMPLE_RATE) -> list[str]:
    """Validation messages for every section a band expands to."""
    problems: list[str] = []
    for index, section in enumerate(band_sections(band, rate=rate)):
        for problem in validate_section(section):
            problems.append(f"section {index}: {problem}")
    return problems


def _normalise(b0: float, b1: float, b2: float, a0: float, a1: float, a2: float) -> Biquad:
    if a0 == 0.0:  # pragma: no cover - defensive
        a0 = 1.0
    return Biquad(b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0)


def _freq(freq: float, rate: int) -> float:
    """Clamp the design frequency below Nyquist."""
    nyquist = 0.49 * float(rate)
    return clamp(float(freq), 1.0, nyquist)


def peaking(freq: float, gain_db: float, q: float, rate: int = DEFAULT_SAMPLE_RATE) -> Biquad:
    """RBJ peaking (bell) filter."""
    f = _freq(freq, rate)
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * f / rate
    cos_w0 = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * max(q, 1e-3))
    b0 = 1.0 + alpha * a
    b1 = -2.0 * cos_w0
    b2 = 1.0 - alpha * a
    a0 = 1.0 + alpha / a
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha / a
    return _normalise(b0, b1, b2, a0, a1, a2)


def low_shelf(
    freq: float, gain_db: float, q: float = 0.707, rate: int = DEFAULT_SAMPLE_RATE
) -> Biquad:
    """RBJ low shelf.  ``q`` drives the shelf slope (larger = steeper)."""
    f = _freq(freq, rate)
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * f / rate
    cos_w0 = math.cos(w0)
    sin_w0 = math.sin(w0)
    alpha = sin_w0 / (2.0 * max(q, 1e-3))
    two_sqrt_a_alpha = 2.0 * math.sqrt(a) * alpha
    b0 = a * ((a + 1.0) - (a - 1.0) * cos_w0 + two_sqrt_a_alpha)
    b1 = 2.0 * a * ((a - 1.0) - (a + 1.0) * cos_w0)
    b2 = a * ((a + 1.0) - (a - 1.0) * cos_w0 - two_sqrt_a_alpha)
    a0 = (a + 1.0) + (a - 1.0) * cos_w0 + two_sqrt_a_alpha
    a1 = -2.0 * ((a - 1.0) + (a + 1.0) * cos_w0)
    a2 = (a + 1.0) + (a - 1.0) * cos_w0 - two_sqrt_a_alpha
    return _normalise(b0, b1, b2, a0, a1, a2)


def high_shelf(
    freq: float, gain_db: float, q: float = 0.707, rate: int = DEFAULT_SAMPLE_RATE
) -> Biquad:
    """RBJ high shelf.  ``q`` drives the shelf slope."""
    f = _freq(freq, rate)
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * f / rate
    cos_w0 = math.cos(w0)
    sin_w0 = math.sin(w0)
    alpha = sin_w0 / (2.0 * max(q, 1e-3))
    two_sqrt_a_alpha = 2.0 * math.sqrt(a) * alpha
    b0 = a * ((a + 1.0) + (a - 1.0) * cos_w0 + two_sqrt_a_alpha)
    b1 = -2.0 * a * ((a - 1.0) + (a + 1.0) * cos_w0)
    b2 = a * ((a + 1.0) + (a - 1.0) * cos_w0 - two_sqrt_a_alpha)
    a0 = (a + 1.0) - (a - 1.0) * cos_w0 + two_sqrt_a_alpha
    a1 = 2.0 * ((a - 1.0) - (a + 1.0) * cos_w0)
    a2 = (a + 1.0) - (a - 1.0) * cos_w0 - two_sqrt_a_alpha
    return _normalise(b0, b1, b2, a0, a1, a2)


def lowpass(
    freq: float, q: float = 0.707, rate: int = DEFAULT_SAMPLE_RATE, gain_db: float = 0.0
) -> Biquad:
    """RBJ 12 dB/octave low pass."""
    f = _freq(freq, rate)
    w0 = 2.0 * math.pi * f / rate
    cos_w0 = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * max(q, 1e-3))
    b0 = (1.0 - cos_w0) / 2.0
    b1 = 1.0 - cos_w0
    b2 = b0
    a0 = 1.0 + alpha
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha
    return _normalise(b0, b1, b2, a0, a1, a2)


def highpass(
    freq: float, q: float = 0.707, rate: int = DEFAULT_SAMPLE_RATE, gain_db: float = 0.0
) -> Biquad:
    """RBJ 12 dB/octave high pass."""
    f = _freq(freq, rate)
    w0 = 2.0 * math.pi * f / rate
    cos_w0 = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * max(q, 1e-3))
    b0 = (1.0 + cos_w0) / 2.0
    b1 = -(1.0 + cos_w0)
    b2 = b0
    a0 = 1.0 + alpha
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha
    return _normalise(b0, b1, b2, a0, a1, a2)


def notch(freq: float, q: float = 1.0, rate: int = DEFAULT_SAMPLE_RATE) -> Biquad:
    """RBJ notch filter."""
    f = _freq(freq, rate)
    w0 = 2.0 * math.pi * f / rate
    cos_w0 = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * max(q, 1e-3))
    a0 = 1.0 + alpha
    return _normalise(1.0, -2.0 * cos_w0, 1.0, a0, -2.0 * cos_w0, 1.0 - alpha)


def bandpass(freq: float, q: float = 1.0, rate: int = DEFAULT_SAMPLE_RATE) -> Biquad:
    """RBJ band pass with constant 0 dB peak gain."""
    f = _freq(freq, rate)
    w0 = 2.0 * math.pi * f / rate
    cos_w0 = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * max(q, 1e-3))
    a0 = 1.0 + alpha
    return _normalise(alpha, 0.0, -alpha, a0, -2.0 * cos_w0, 1.0 - alpha)


def first_order_lowpass(freq: float, rate: int = DEFAULT_SAMPLE_RATE) -> Biquad:
    """True 6 dB/octave low pass (bilinear transform of 1/(s+1))."""
    f = _freq(freq, rate)
    k = math.tan(math.pi * f / rate)
    norm = 1.0 / (1.0 + k)
    return Biquad(k * norm, k * norm, 0.0, 1.0, (k - 1.0) * norm, 0.0)


def first_order_highpass(freq: float, rate: int = DEFAULT_SAMPLE_RATE) -> Biquad:
    """True 6 dB/octave high pass."""
    f = _freq(freq, rate)
    k = math.tan(math.pi * f / rate)
    norm = 1.0 / (1.0 + k)
    return Biquad(norm, -norm, 0.0, 1.0, (k - 1.0) * norm, 0.0)


# --------------------------------------------------------------------------- #
# Band -> sections
# --------------------------------------------------------------------------- #


def band_sections(band: Band, gain_db: float | None = None, rate: int = DEFAULT_SAMPLE_RATE) -> list[Biquad]:
    """The biquad sections that realise *band* at *gain_db*.

    Low/high pass use one first order section for 6 dB/oct, one second order
    section for 12 dB/oct and two cascaded second order sections for 24 dB/oct
    (matching the two ``bq_*`` nodes the generator emits).
    """
    gain = band.gain if gain_db is None else gain_db
    rate = int(rate)
    kind = band.type
    if kind is FilterType.PEAKING:
        return [peaking(band.freq, gain, band.q, rate)]
    if kind is FilterType.LOW_SHELF:
        return [low_shelf(band.freq, gain, band.q, rate)]
    if kind is FilterType.HIGH_SHELF:
        return [high_shelf(band.freq, gain, band.q, rate)]
    if kind is FilterType.NOTCH:
        return [notch(band.freq, band.q, rate)]
    if kind is FilterType.BAND_PASS:
        return [bandpass(band.freq, band.q, rate)]
    if kind is FilterType.LOW_PASS:
        if band.slope == 6:
            return [first_order_lowpass(band.freq, rate)]
        sections = [lowpass(band.freq, band.q, rate)]
        return sections * 2 if band.slope == 24 else sections
    if kind is FilterType.HIGH_PASS:
        if band.slope == 6:
            return [first_order_highpass(band.freq, rate)]
        sections = [highpass(band.freq, band.q, rate)]
        return sections * 2 if band.slope == 24 else sections
    raise ValueError(f"unsupported filter type: {kind}")  # pragma: no cover


def stage_labels(band: Band) -> list[str]:
    """``bq_*`` labels for each section of *band* (mirrors ``band_sections``)."""
    if not band.type.uses_slope or band.slope != 6:
        count = 2 if band.type.uses_slope and band.slope == 24 else 1
        return [band.type.pw_label] * count
    return ["bq_raw"]


def band_response_db(
    band: Band,
    freqs: np.ndarray,
    gain_db: float | None = None,
    rate: int = DEFAULT_SAMPLE_RATE,
) -> np.ndarray:
    """Magnitude response of a single band in dB."""
    total = np.zeros_like(np.asarray(freqs, dtype=float))
    for section in band_sections(band, gain_db, rate):
        total = total + section.magnitude_db(freqs, rate)
    return total


def combined_response_db(
    state: EQState,
    freqs: np.ndarray,
    role: str = "linked",
    rate: int = DEFAULT_SAMPLE_RATE,
) -> np.ndarray:
    """Full EQ curve (preamp included) for one channel role."""
    total = np.full_like(np.asarray(freqs, dtype=float), state.effective_preamp())
    if state.bypass:
        return np.zeros_like(total)
    for band in state.sorted_bands():
        if not band.enabled:
            continue
        total = total + band_response_db(band, freqs, band.gain_for(role), rate)
    return total


# --------------------------------------------------------------------------- #
# Composite (whole chain) response, phase and group delay
# --------------------------------------------------------------------------- #

#: Points used when a peak or slope is searched over the whole audio band.
GRID_POINTS = 1024


def response_grid(rate: int = DEFAULT_SAMPLE_RATE, points: int = GRID_POINTS) -> np.ndarray:
    """Logarithmic frequency grid from 20 Hz to just below Nyquist."""
    top = min(20000.0, 0.49 * float(rate))
    return np.geomspace(20.0, max(top, 21.0), max(8, int(points)))


def composite_response(
    state: EQState,
    freqs: np.ndarray | float,
    role: str = "linked",
    rate: int = DEFAULT_SAMPLE_RATE,
) -> np.ndarray:
    """Complex response of preamp + every enabled band for one role."""
    f = np.asarray(freqs, dtype=float)
    if state.bypass:
        return np.ones_like(f, dtype=complex)
    response = np.full_like(f, 10.0 ** (state.effective_preamp() / 20.0), dtype=complex)
    for band in state.sorted_bands():
        if not band.enabled:
            continue
        for section in band_sections(band, band.gain_for(role), rate):
            response = response * section.complex_response(f, rate)
    return response


def composite_response_db(
    state: EQState,
    freqs: np.ndarray | float,
    role: str = "linked",
    rate: int = DEFAULT_SAMPLE_RATE,
) -> np.ndarray:
    """Magnitude of :func:`composite_response` in dB."""
    magnitude = np.abs(composite_response(state, freqs, role, rate))
    return 20.0 * np.log10(np.maximum(magnitude, 1e-12))


def composite_max_gain_db(state: EQState, rate: int = DEFAULT_SAMPLE_RATE) -> float:
    """Highest point of the summed EQ curve (preamp deliberately excluded).

    Overlapping boosts add up, so this is what :meth:`EQState.auto_preamp`
    compensates: the peak of the composite response, not the biggest single
    band.  The result is always finite and is 0.0 for an empty or bypassed
    state, which keeps the preamp honest for a flat curve.
    """
    if state.bypass:
        return 0.0
    freqs = response_grid(rate)
    peak = 0.0
    for role in state.roles:
        response = np.ones_like(freqs, dtype=complex)
        for band in state.sorted_bands():
            if not band.enabled:
                continue
            for section in band_sections(band, band.gain_for(role), rate):
                response = response * section.complex_response(freqs, rate)
        with np.errstate(divide="ignore", invalid="ignore"):
            curve = 20.0 * np.log10(np.maximum(np.abs(response), 1e-12))
        curve = np.nan_to_num(curve, nan=-120.0, posinf=120.0, neginf=-120.0)
        if curve.size:
            peak = max(peak, float(np.max(curve)))
    return peak if math.isfinite(peak) else 0.0


def phase_response_deg(
    state: EQState,
    freqs: np.ndarray | float,
    role: str = "linked",
    rate: int = DEFAULT_SAMPLE_RATE,
    *,
    unwrap: bool = True,
) -> np.ndarray:
    """Composite phase response in degrees (wrapped to ±180 or unwrapped)."""
    response = composite_response(state, freqs, role, rate)
    phase = np.angle(response, deg=True)
    if unwrap:
        phase = np.degrees(np.unwrap(np.radians(phase)))
    return phase


def group_delay_ms(
    state: EQState,
    freqs: np.ndarray | float,
    role: str = "linked",
    rate: int = DEFAULT_SAMPLE_RATE,
) -> np.ndarray:
    """Composite group delay in milliseconds (``-dphase/domega``)."""
    targets = np.atleast_1d(np.asarray(freqs, dtype=float))
    dense = response_grid(rate, points=max(GRID_POINTS, 2048))
    phase = np.unwrap(np.angle(composite_response(state, dense, role, rate)))
    omega = 2.0 * np.pi * dense / float(rate)
    delay = -np.gradient(phase, omega)  # seconds
    delay = np.nan_to_num(delay, nan=0.0, posinf=0.0, neginf=0.0)
    samples = np.interp(targets, dense, delay, left=delay[0], right=delay[-1])
    return samples * 1000.0
