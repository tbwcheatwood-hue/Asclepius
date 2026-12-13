"""Parametric band controls: type, frequency, gain, Q, channel, delay, polarity.

The panel is a view: it builds the widgets, keeps them in sync with the model
and emits a signal for every user gesture.  :class:`~copper_eq.ui.main_window.MainWindow`
owns the state and decides what reaches PipeWire.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..model import (
    DELAY_MS_MAX,
    GAIN_MAX,
    GAIN_MIN,
    ChannelMode,
    FilterType,
    mm_to_ms,
    ms_to_mm,
)
from .formatting import (
    FREQ_KNOB_MAX,
    Q_KNOB_MAX,
    format_hz,
    format_ms,
    format_q,
    hz_to_knob,
    knob_to_hz,
    knob_to_q,
    q_to_knob,
)
from .widgets import Knob, SectionCard, SegmentedControl, ToggleSwitch, ValueDisplay

__all__ = ["DELAY_KNOB_MS_MAX", "ROLE_LABELS", "BandTable"]

#: Largest delay the alignment knob covers, in milliseconds.
DELAY_KNOB_MS_MAX = DELAY_MS_MAX

#: Short, unambiguous labels for the processing roles.
ROLE_LABELS: dict[str, str] = {
    "linked": "Link",
    "L": "L",
    "R": "R",
    "M": "Mid",
    "S": "Side",
}

_KM_PER_MM = 343.0  # mm per millisecond of delay (speed of sound)


class BandTable(QWidget):
    """The band editor, the channel selector and the alignment controls."""

    freqChanged = Signal(float)
    gainChanged = Signal(float)
    qChanged = Signal(float)
    typeChanged = Signal(object)
    enabledChanged = Signal(bool)
    addRequested = Signal()
    deleteRequested = Signal()
    duplicateRequested = Signal()
    resetRequested = Signal()
    channelModeChanged = Signal(str)
    roleSelected = Signal(str)
    delayChanged = Signal(str, float)
    delayUnitChanged = Signal(str)
    polarityChanged = Signal(str, bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._role = "linked"
        self._delay_unit = "ms"
        self._channel_mode = ChannelMode.STEREO

        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(10)
        column.addWidget(self._build_band_card())
        column.addWidget(self._build_channel_card())
        column.addWidget(self._build_alignment_card())
        self.set_channel_mode(ChannelMode.STEREO)

    # ------------------------------------------------------------------ #
    # construction
    # ------------------------------------------------------------------ #
    def _build_band_card(self) -> SectionCard:
        card = SectionCard("Band")
        self.band_title = ValueDisplay("no band selected")
        self.band_title.setToolTip(
            "Drag a node on the graph, double-click empty graph space to add a band, "
            "or press Add band"
        )
        card.body_layout().addWidget(self.band_title)

        self.type_combo = QComboBox()
        for kind in FilterType:
            self.type_combo.addItem(kind.display_name, kind.value)
        self.type_combo.currentIndexChanged.connect(self._on_type_index)
        card.body_layout().addWidget(self.type_combo)

        grid = QGridLayout()
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(4)
        self.freq_knob = Knob("Freq", 0.0, FREQ_KNOB_MAX, 0.0, "", decimals=0)
        self.freq_knob.set_value_formatter(lambda position: format_hz(knob_to_hz(position)))
        self.freq_knob.valueChanged.connect(self.freqChanged.emit)
        self.gain_knob = Knob(
            "Gain", GAIN_MIN, GAIN_MAX, 0.0, " dB", decimals=1, default_value=0.0
        )
        self.gain_knob.valueChanged.connect(self.gainChanged.emit)
        self.q_knob = Knob("Q", 0.0, Q_KNOB_MAX, 0.0, "", decimals=0)
        self.q_knob.set_value_formatter(lambda position: format_q(knob_to_q(position)))
        self.q_knob.valueChanged.connect(self.qChanged.emit)
        grid.addWidget(self.freq_knob, 0, 0)
        grid.addWidget(self.gain_knob, 0, 1)
        grid.addWidget(self.q_knob, 0, 2)
        card.body_layout().addLayout(grid)

        role_row = QHBoxLayout()
        role_row.setSpacing(8)
        role_row.addWidget(QLabel("Edit"))
        self.role_control = SegmentedControl([ROLE_LABELS["linked"]])
        self.role_control.setToolTip(
            "Which channel the gain knob edits: linked, left/right or mid/side"
        )
        self.role_control.changed.connect(self._on_role_label)
        role_row.addWidget(self.role_control, 1)
        card.body_layout().addLayout(role_row)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.enable_switch = ToggleSwitch("On")
        self.enable_switch.toggled.connect(self.enabledChanged.emit)
        actions.addWidget(self.enable_switch)
        self.add_button = QPushButton("Add")
        self.add_button.setToolTip("Add a band at 1 kHz (or double-click the graph)")
        self.add_button.clicked.connect(self.addRequested.emit)
        actions.addWidget(self.add_button)
        self.duplicate_button = QPushButton("Dup")
        self.duplicate_button.setToolTip("Duplicate the selected band")
        self.duplicate_button.clicked.connect(self.duplicateRequested.emit)
        actions.addWidget(self.duplicate_button)
        self.reset_button = QPushButton("Reset")
        self.reset_button.setToolTip("Reset the band to 0 dB, keeping its frequency")
        self.reset_button.clicked.connect(self.resetRequested.emit)
        actions.addWidget(self.reset_button)
        self.delete_button = QPushButton("Delete")
        self.delete_button.clicked.connect(self.deleteRequested.emit)
        actions.addWidget(self.delete_button)
        actions.addStretch(1)
        card.body_layout().addLayout(actions)
        return card

    def _build_channel_card(self) -> SectionCard:
        card = SectionCard("Channels")
        self.channel_control = SegmentedControl([mode.display_name for mode in ChannelMode])
        self.channel_control.changed.connect(self.channelModeChanged.emit)
        card.body_layout().addWidget(self.channel_control)
        self.channel_hint = ValueDisplay("stereo linked")
        self.channel_hint.setToolTip(
            "Stereo Linked: one curve for both channels. L / R: independent bands. "
            "Mid / Side: separate mid and side curves."
        )
        card.body_layout().addWidget(self.channel_hint)
        return card

    def _build_alignment_card(self) -> SectionCard:
        card = SectionCard("Alignment")
        self.delay_knob = Knob("Delay", 0.0, DELAY_KNOB_MS_MAX, 0.0, "", decimals=2)
        self.delay_knob.setToolTip("Per-channel delay: time-of-flight or driver alignment")
        self.delay_knob.valueChanged.connect(self._on_delay_knob)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.delay_knob, 0, Qt.AlignmentFlag.AlignHCenter)
        row.addStretch(1)
        card.body_layout().addLayout(row)

        unit_row = QHBoxLayout()
        unit_row.setSpacing(8)
        self.delay_unit_control = SegmentedControl(["ms", "mm"])
        self.delay_unit_control.setToolTip("Show and edit the delay in milliseconds or millimetres")
        self.delay_unit_control.changed.connect(self._on_delay_unit)
        unit_row.addWidget(self.delay_unit_control, 1)
        self.polarity_switch = ToggleSwitch("Invert")
        self.polarity_switch.setToolTip("Invert the polarity of the selected channel")
        self.polarity_switch.toggled.connect(
            lambda checked: self.polarityChanged.emit(self._role, bool(checked))
        )
        unit_row.addWidget(self.polarity_switch)
        card.body_layout().addLayout(unit_row)

        self.delay_readout = ValueDisplay("0.00 ms / 0 mm")
        card.body_layout().addWidget(self.delay_readout)
        return card

    # ------------------------------------------------------------------ #
    # state sync
    # ------------------------------------------------------------------ #
    def role(self) -> str:
        return self._role

    def delay_unit(self) -> str:
        return self._delay_unit

    def channel_mode(self) -> ChannelMode:
        return self._channel_mode

    def set_channel_mode(self, mode: ChannelMode) -> None:
        """Rebuild the role selector for *mode*."""
        self._channel_mode = mode
        roles = mode.roles
        self.role_control.set_options([ROLE_LABELS.get(role, role) for role in roles])
        self._role = roles[0]
        self.role_control.set_current(ROLE_LABELS.get(self._role, self._role))
        self.channel_control.set_current(mode.display_name)
        self.channel_hint.set_value(
            {
                ChannelMode.STEREO: "stereo linked",
                ChannelMode.LEFT_RIGHT: "dual mono - independent L / R bands",
                ChannelMode.MID_SIDE: "mid / side - independent M / S bands",
            }[mode]
        )
        self.roleSelected.emit(self._role)

    def set_band(self, band: object | None, role: str | None = None) -> None:
        """Fill the editor from *band* (``None`` disables everything)."""
        role = role or self._role
        self._role = role
        for widget in _editable_widgets(self):
            widget.setEnabled(band is not None)
        if band is None:
            self.band_title.set_value("no band selected")
            return
        kind = band.type  # type: ignore[attr-defined]
        gain = band.gain_for(role)  # type: ignore[attr-defined]
        self.gain_knob.setEnabled(bool(kind.uses_gain))
        self.band_title.set_value(f"{kind.display_name} - {format_hz(band.freq)}")  # type: ignore[attr-defined]
        blocked = [
            self.type_combo,
            self.freq_knob,
            self.gain_knob,
            self.q_knob,
            self.enable_switch,
        ]
        states = [widget.blockSignals(True) for widget in blocked]
        try:
            index = self.type_combo.findData(kind.value)
            if index >= 0:
                self.type_combo.setCurrentIndex(index)
            self.freq_knob.set_value(hz_to_knob(band.freq))  # type: ignore[attr-defined]
            self.gain_knob.set_value(gain)
            self.q_knob.set_value(q_to_knob(band.q))  # type: ignore[attr-defined]
            self.enable_switch.setChecked(bool(band.enabled))  # type: ignore[attr-defined]
        finally:
            for widget, previous in zip(blocked, states, strict=True):
                widget.blockSignals(previous)

    def set_alignment(self, delay_ms: float, inverted: bool) -> None:
        """Sync the delay knob and polarity switch (signals blocked)."""
        self._show_delay(delay_ms)
        blocked = [
            self.delay_knob,
            self.polarity_switch,
            self.delay_unit_control,
        ]
        states = [widget.blockSignals(True) for widget in blocked]
        try:
            self.delay_knob.set_value(self._to_unit(delay_ms))
            self.polarity_switch.setChecked(bool(inverted))
            self.delay_unit_control.set_current(self._delay_unit)
        finally:
            for widget, previous in zip(blocked, states, strict=True):
                widget.blockSignals(previous)

    def set_delay_unit(self, unit: str) -> None:
        self._delay_unit = "mm" if unit == "mm" else "ms"
        self.delay_unit_control.set_current(self._delay_unit)

    # ------------------------------------------------------------------ #
    # internal
    # ------------------------------------------------------------------ #
    def _to_unit(self, delay_ms: float) -> float:
        return ms_to_mm(delay_ms) if self._delay_unit == "mm" else float(delay_ms)

    def _from_unit(self, value: float) -> float:
        return mm_to_ms(value) if self._delay_unit == "mm" else float(value)

    def _show_delay(self, delay_ms: float) -> None:
        self.delay_readout.set_value(f"{format_ms(delay_ms)} / {ms_to_mm(delay_ms):.0f} mm")

    def _on_delay_knob(self, value: float) -> None:
        millis = self._from_unit(value)
        self._show_delay(millis)
        self.delayChanged.emit(self._role, millis)

    def _on_delay_unit(self, label: str) -> None:
        delay_ms = self._from_unit(self.delay_knob.value())
        self._delay_unit = "mm" if label == "mm" else "ms"
        self.delay_knob.blockSignals(True)
        self.delay_knob.set_value(self._to_unit(delay_ms))
        self.delay_knob.blockSignals(False)
        self._show_delay(delay_ms)
        self.delayUnitChanged.emit(self._delay_unit)

    def _on_role_label(self, label: str) -> None:
        for role, text in ROLE_LABELS.items():
            if text == label and role in self._channel_mode.roles:
                self._role = role
                self.roleSelected.emit(role)
                return

    def _on_type_index(self, index: int) -> None:
        value = self.type_combo.itemData(index)
        if value:
            self.typeChanged.emit(FilterType(value))


def _editable_widgets(panel: BandTable) -> list[QWidget]:
    """Every widget :meth:`BandTable.set_band` switches on or off."""
    return [
        panel.type_combo,
        panel.freq_knob,
        panel.gain_knob,
        panel.q_knob,
        panel.enable_switch,
        panel.delete_button,
        panel.duplicate_button,
        panel.reset_button,
    ]


EDITABLE_WIDGETS = _editable_widgets
