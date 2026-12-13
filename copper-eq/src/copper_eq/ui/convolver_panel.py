"""Impulse-response (convolver) slot: .wav loader, wet/dry mix and output trim."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QWidget

from ..model import GAIN_MAX, GAIN_MIN, ConvolverSettings
from .widgets import Knob, SectionCard, ToggleSwitch, ValueDisplay

__all__ = ["ConvolverPanel"]

#: Wet knob runs 0..100 %, so mixing is a single comfortable control.
WET_MAX = 100.0


class ConvolverPanel(SectionCard):
    """Room-correction or headphone IR convolution after the EQ bands."""

    enabledChanged = Signal(bool)
    loadRequested = Signal()
    clearRequested = Signal()
    gainChanged = Signal(float)
    wetChanged = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Convolver", parent)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.enable_switch = ToggleSwitch("On")
        self.enable_switch.setToolTip("Insert the impulse response after the EQ bands")
        self.enable_switch.toggled.connect(self.enabledChanged.emit)
        row.addWidget(self.enable_switch)
        self.load_button = QPushButton("Load IR...")
        self.load_button.setToolTip("Load a .wav impulse response (REW / headphone IR)")
        self.load_button.clicked.connect(self.loadRequested.emit)
        row.addWidget(self.load_button)
        self.clear_button = QPushButton("Clear")
        self.clear_button.clicked.connect(self.clearRequested.emit)
        row.addWidget(self.clear_button)
        row.addStretch(1)
        self.body_layout().addLayout(row)

        self.file_label = ValueDisplay("no impulse response")
        self.file_label.setWordWrap(True)
        self.body_layout().addWidget(self.file_label)

        self.info_label = ValueDisplay("")
        self.info_label.setWordWrap(True)
        self.body_layout().addWidget(self.info_label)

        knobs = QHBoxLayout()
        knobs.setSpacing(8)
        self.gain_knob = Knob(
            "Gain", GAIN_MIN, GAIN_MAX, 0.0, " dB", decimals=1, default_value=0.0
        )
        self.gain_knob.setToolTip("Output trim of the convolved signal")
        self.gain_knob.valueChanged.connect(self.gainChanged.emit)
        knobs.addWidget(self.gain_knob, 0, Qt.AlignmentFlag.AlignHCenter)
        self.wet_knob = Knob(
            "Wet", 0.0, WET_MAX, WET_MAX, " %", decimals=0, default_value=WET_MAX
        )
        self.wet_knob.setToolTip("Wet / dry mix of the convolver stage")
        self.wet_knob.valueChanged.connect(
            lambda value: self.wetChanged.emit(float(value) / 100.0)
        )
        knobs.addWidget(self.wet_knob, 0, Qt.AlignmentFlag.AlignHCenter)
        knobs.addStretch(1)
        self.body_layout().addLayout(knobs)

    # ------------------------------------------------------------------ #
    def sync(self, settings: ConvolverSettings, *, info: str = "") -> None:
        """Fill the panel from *settings* (signals blocked)."""
        blocked = [
            self.enable_switch,
            self.gain_knob,
            self.wet_knob,
        ]
        states = [widget.blockSignals(True) for widget in blocked]
        try:
            self.enable_switch.setChecked(bool(settings.enabled))
            self.gain_knob.set_value(float(settings.gain_db))
            self.wet_knob.set_value(float(settings.wet) * 100.0)
        finally:
            for widget, previous in zip(blocked, states, strict=True):
                widget.blockSignals(previous)
        self.file_label.set_value(settings.name or "no impulse response")
        self.file_label.setToolTip(settings.ir_path or "no impulse response loaded")
        problems = settings.validate()
        if problems:
            self.info_label.set_value("; ".join(problems))
        else:
            self.info_label.set_value(info)

    def set_info(self, text: str) -> None:
        self.info_label.set_value(text)
