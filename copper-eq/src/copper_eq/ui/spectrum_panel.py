"""RTA controls, LUFS/clipping telemetry and the ISO 226 loudness stage."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QWidget

from ..model import (
    LOUDNESS_REFERENCE_MAX,
    LOUDNESS_REFERENCE_MIN,
)
from .widgets import (
    GainReductionMeter,
    IconButton,
    Knob,
    SectionCard,
    SegmentedControl,
    StereoMeter,
    ToggleSwitch,
    ValueDisplay,
)

__all__ = ["SPECTRAL_TILTS", "SPECTRUM_MODES", "SpectrumPanel"]

#: RTA display modes, in the order the segmented control shows them.
SPECTRUM_MODES: tuple[str, ...] = ("Off", "Pre", "Post", "Both")
#: Spectral tilt choices in dB/octave (0 = flat display).
SPECTRAL_TILTS: tuple[float, ...] = (0.0, 3.0, 4.5)


class SpectrumPanel(QWidget):
    """Levels, RTA controls and loudness telemetry in one card stack."""

    spectrumModeChanged = Signal(str)
    tiltChanged = Signal(float)
    peakHoldToggled = Signal(bool)
    resetClipRequested = Signal()
    loudnessToggled = Signal(bool)
    loudnessReferenceChanged = Signal(float)
    loudnessAmountChanged = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        from PySide6.QtWidgets import QVBoxLayout

        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(10)
        column.addWidget(self._build_meter_card())
        column.addWidget(self._build_loudness_card())

    # ------------------------------------------------------------------ #
    # construction
    # ------------------------------------------------------------------ #
    def _build_meter_card(self) -> SectionCard:
        card = SectionCard("Levels")

        self.meter_in = StereoMeter("IN  pre-EQ")
        self.meter_in.set_orientation(True)
        self.meter_out = StereoMeter("OUT post-EQ")
        self.meter_out.set_orientation(True)
        meters = QHBoxLayout()
        meters.setSpacing(10)
        meters.addWidget(self.meter_in)
        meters.addWidget(self.meter_out)
        card.body_layout().addLayout(meters)

        self.gr_meter = GainReductionMeter("Over ceiling")
        self.gr_meter.setToolTip(
            "Output peak above the limiter ceiling (estimated from the output meter)"
        )
        card.body_layout().addWidget(self.gr_meter)

        self.peak_label = ValueDisplay("peak: -")
        card.body_layout().addWidget(self.peak_label)

        self.lufs_label = ValueDisplay("LUFS  M --.-   S --.-")
        self.lufs_label.setToolTip("EBU R128 loudness: momentary (400 ms) and short term (3 s)")
        card.body_layout().addWidget(self.lufs_label)

        self.true_peak_switch = ToggleSwitch("True-peak clip")
        self.true_peak_switch.setToolTip("Latching inter-sample clip indicator - click to clear")
        card.body_layout().addWidget(self.true_peak_switch)
        self.true_peak_switch.clicked.connect(self.resetClipRequested.emit)

        spectrum_row = QHBoxLayout()
        spectrum_row.setSpacing(6)
        self.spectrum_control = SegmentedControl(list(SPECTRUM_MODES))
        self.spectrum_control.changed.connect(self.spectrumModeChanged.emit)
        spectrum_row.addWidget(self.spectrum_control, 1)
        self.reset_clip_button = IconButton("Reset", "Clear the clip indicators")
        self.reset_clip_button.clicked.connect(self.resetClipRequested.emit)
        spectrum_row.addWidget(self.reset_clip_button)
        card.body_layout().addLayout(spectrum_row)

        tilt_row = QHBoxLayout()
        tilt_row.setSpacing(6)
        self.tilt_control = SegmentedControl([f"{tilt:g}" for tilt in SPECTRAL_TILTS])
        self.tilt_control.setToolTip("Spectral tilt of the RTA display in dB/octave")
        self.tilt_control.changed.connect(self._on_tilt)
        tilt_row.addWidget(self.tilt_control, 1)
        self.peak_hold_switch = ToggleSwitch("Hold")
        self.peak_hold_switch.setToolTip("Draw the decaying peak-hold trace")
        self.peak_hold_switch.toggled.connect(self.peakHoldToggled.emit)
        tilt_row.addWidget(self.peak_hold_switch)
        card.body_layout().addLayout(tilt_row)
        return card

    def _build_loudness_card(self) -> SectionCard:
        card = SectionCard("Loudness (ISO 226)")
        row = QHBoxLayout()
        row.setSpacing(8)
        self.loudness_switch = ToggleSwitch("Compensate")
        self.loudness_switch.setToolTip(
            "Boost bass and treble as the sink volume drops, following the ISO 226 contours"
        )
        self.loudness_switch.toggled.connect(self.loudnessToggled.emit)
        row.addWidget(self.loudness_switch)
        row.addStretch(1)
        card.body_layout().addLayout(row)

        knobs = QHBoxLayout()
        knobs.setSpacing(8)
        self.reference_knob = Knob(
            "Reference",
            LOUDNESS_REFERENCE_MIN,
            LOUDNESS_REFERENCE_MAX,
            LOUDNESS_REFERENCE_MAX - 20.0,
            " dB",
            decimals=0,
            default_value=80.0,
        )
        self.reference_knob.setToolTip("Listening level that already sounds correct (dB SPL)")
        self.reference_knob.valueChanged.connect(self.loudnessReferenceChanged.emit)
        knobs.addWidget(self.reference_knob, 0, Qt.AlignmentFlag.AlignHCenter)
        self.amount_knob = Knob("Amount", 0.0, 100.0, 100.0, " %", decimals=0, default_value=100.0)
        self.amount_knob.setToolTip("How much of the ISO 226 correction is applied")
        self.amount_knob.valueChanged.connect(
            lambda value: self.loudnessAmountChanged.emit(float(value) / 100.0)
        )
        knobs.addWidget(self.amount_knob, 0, Qt.AlignmentFlag.AlignHCenter)
        knobs.addStretch(1)
        card.body_layout().addLayout(knobs)

        self.loudness_readout = ValueDisplay("low +0.0 dB  high +0.0 dB")
        card.body_layout().addWidget(self.loudness_readout)
        return card

    # ------------------------------------------------------------------ #
    # sync
    # ------------------------------------------------------------------ #
    def set_levels(
        self,
        in_rms: tuple[float, float],
        in_peak: tuple[float, float],
        out_rms: tuple[float, float],
        out_peak: tuple[float, float],
    ) -> None:
        self.meter_in.set_levels(in_rms[0], in_rms[1], in_peak[0], in_peak[1])
        self.meter_out.set_levels(out_rms[0], out_rms[1], out_peak[0], out_peak[1])

    def set_true_peak_clip(self, clipped: bool) -> None:
        blocked = self.true_peak_switch.blockSignals(True)
        self.true_peak_switch.setChecked(bool(clipped))
        self.true_peak_switch.blockSignals(blocked)
        self.true_peak_switch.setToolTip(
            "Inter-sample true peak clipped - click to clear"
            if clipped
            else "Latching inter-sample clip indicator - click to clear"
        )

    def set_spectrum_mode(self, mode: str) -> None:
        label = mode.capitalize() if mode in ("off", "pre", "post", "both") else str(mode)
        self.spectrum_control.set_current(label)

    def set_tilt(self, tilt: float) -> None:
        self.tilt_control.set_current(f"{float(tilt):g}")

    def set_peak_hold(self, enabled: bool) -> None:
        blocked = self.peak_hold_switch.blockSignals(True)
        self.peak_hold_switch.setChecked(bool(enabled))
        self.peak_hold_switch.blockSignals(blocked)

    def set_loudness(self, enabled: bool, reference: float, amount: float) -> None:
        blocked = [self.loudness_switch, self.reference_knob, self.amount_knob]
        states = [widget.blockSignals(True) for widget in blocked]
        try:
            self.loudness_switch.setChecked(bool(enabled))
            self.reference_knob.set_value(float(reference))
            self.amount_knob.set_value(float(amount) * 100.0)
        finally:
            for widget, previous in zip(blocked, states, strict=True):
                widget.blockSignals(previous)

    def set_loudness_gains(self, low: float, high: float) -> None:
        self.loudness_readout.set_value(f"low {low:+.1f} dB  high {high:+.1f} dB")

    def reset_clip(self) -> None:
        self.meter_in.reset_clip()
        self.meter_out.reset_clip()
        self.set_true_peak_clip(False)

    def _on_tilt(self, label: str) -> None:
        try:
            value = float(label)
        except ValueError:
            return
        self.tiltChanged.emit(value)
