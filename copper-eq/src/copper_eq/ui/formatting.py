"""Number formatting and knob-position mapping shared by the UI panels.

The knobs for frequency and Q are logarithmic: the widget stores a 0..1000
position and the panel converts it to Hz or Q.  Keeping the conversions in one
place means the graph readout, the knobs and the tests always agree.
"""

from __future__ import annotations

import math

from ..model import Q_MAX, Q_MIN, clamp

__all__ = [
    "FREQ_KNOB_MAX",
    "Q_KNOB_MAX",
    "format_db",
    "format_hz",
    "format_ms",
    "format_q",
    "hz_to_knob",
    "knob_to_hz",
    "knob_to_q",
    "q_to_knob",
]

FREQ_KNOB_MAX = 1000.0
Q_KNOB_MAX = 1000.0


def hz_to_knob(hz: float) -> float:
    """Knob position for a frequency in Hz (20 Hz .. 20 kHz)."""
    ratio = max(hz, 20.0) / 20.0
    return clamp(FREQ_KNOB_MAX * math.log(ratio) / math.log(1000.0), 0.0, FREQ_KNOB_MAX)


def knob_to_hz(position: float) -> float:
    """Frequency in Hz for a knob position."""
    return clamp(20.0 * 1000.0 ** (position / FREQ_KNOB_MAX), 20.0, 20000.0)


def q_to_knob(q: float) -> float:
    """Knob position for a Q factor."""
    ratio = max(q, Q_MIN) / Q_MIN
    return clamp(Q_KNOB_MAX * math.log(ratio) / math.log(Q_MAX / Q_MIN), 0.0, Q_KNOB_MAX)


def knob_to_q(position: float) -> float:
    """Q factor for a knob position."""
    return clamp(Q_MIN * (Q_MAX / Q_MIN) ** (position / Q_KNOB_MAX), Q_MIN, Q_MAX)


def format_hz(hz: float) -> str:
    """Engineering notation for frequencies (``1.2 kHz``, ``240 Hz``)."""
    if hz >= 1000.0:
        value = hz / 1000.0
        return f"{value:.2f} kHz" if value < 10 else f"{value:.1f} kHz"
    return f"{hz:.0f} Hz"


def format_db(db: float) -> str:
    return f"{db:+.1f} dB"


def format_q(q: float) -> str:
    return f"Q {q:.2f}"


def format_ms(ms: float) -> str:
    return f"{ms:.2f} ms" if ms < 10 else f"{ms:.1f} ms"
