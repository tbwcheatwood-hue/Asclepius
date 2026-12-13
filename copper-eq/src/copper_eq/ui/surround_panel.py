"""The 5.1 speaker, calibration and bass-management panel.

The panel is a thin view over the live :class:`~copper_eq.model.EQState`: it
writes the per-speaker values straight into the state object it was given and
then emits :attr:`SurroundPanel.stateEdited`, so the window decides whether the
change is a live control-port write or a graph reload.  Nothing here talks to
PipeWire, and no widget emits a signal while ``load_state`` is filling it in.

The room buttons double as channel test buttons: a click asks the window to
play pink noise through that speaker (the window owns the tone generator).
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..model import (
    CROSSOVER_CHOICES,
    LFE_HPF_CHOICES,
    SURROUND_CHANNELS,
    TRIM_DB_MAX,
    TRIM_DB_MIN,
    ChannelParams,
    EQState,
    UpmixMode,
    feet_to_ms,
    metres_to_ms,
    ms_to_feet,
    ms_to_metres,
)
from .theme import COLORS
from .widgets import SectionCard, ToggleSwitch, ValueDisplay

__all__ = ["SURROUND_TEST_CHANNELS", "SpeakerButton", "SurroundPanel"]

#: The order the test generator and the room layout use.
SURROUND_TEST_CHANNELS: tuple[str, ...] = SURROUND_CHANNELS

#: Names shown on the room buttons.
SPEAKER_LABELS: dict[str, str] = {
    "FL": "Front L",
    "FR": "Front R",
    "FC": "Center",
    "LFE": "Sub",
    "RL": "Rear L",
    "RR": "Rear R",
}

DELAY_UNITS: tuple[str, ...] = ("ms", "ft", "m")


class SpeakerButton(QPushButton):
    """A room speaker that glows with its live level."""

    MIN_DB = -48.0

    def __init__(self, channel: str, parent: QWidget | None = None) -> None:
        super().__init__(SPEAKER_LABELS.get(channel, channel), parent)
        self.channel = channel
        self._level = 0.0
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumSize(74, 44)
        self.setToolTip(f"Play a pink-noise test on {channel}")
        self._apply_style()

    def set_level(self, level_db: float) -> None:
        try:
            value = float(level_db)
        except (TypeError, ValueError):
            value = self.MIN_DB
        if value != value:  # NaN
            value = self.MIN_DB
        fraction = 0.0 if value <= self.MIN_DB else min(1.0, (value - self.MIN_DB) / -self.MIN_DB)
        if abs(fraction - self._level) < 0.01:
            return
        self._level = fraction
        self._apply_style()

    def _apply_style(self) -> None:
        boost = round(self._level * 90)
        accent = COLORS["accent_bright"] if self._level > 0.05 else COLORS["border"]
        background = COLORS["surface_high"] if self._level > 0.05 else COLORS["surface_alt"]
        self.setStyleSheet(
            "QPushButton {"
            f" background-color: {background}; color: {COLORS['text']};"
            f" border: 1px solid {accent}; border-radius: 6px; padding: 3px 6px;"
            f" font-size: 8pt; font-weight: {600 if boost > 20 else 400};"
            f" min-height: 38px;"
            "}"
            f"QPushButton:checked {{ border-color: {COLORS['accent']}; background-color: {COLORS['accent_dim']}; }}"
        )


class SurroundPanel(SectionCard):
    """Speaker calibration, bass management and upmix controls."""

    #: ``True`` when the change alters the graph topology (needs a reload).
    stateEdited = Signal(bool)
    #: Channel to play pink noise on ("" stops the test).
    testRequested = Signal(str)
    #: HDMI profile switch asked for by the user.
    profileRequested = Signal()
    layoutChanged = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("5.1 speakers", parent)
        self._state: EQState | None = None
        self._loading = False
        self._unit = "ms"
        self._trim_sliders: dict[str, QSlider] = {}
        self._trim_labels: dict[str, QLabel] = {}
        self._delay_spins: dict[str, QDoubleSpinBox] = {}
        self._mute_buttons: dict[str, QToolButton] = {}
        self._solo_buttons: dict[str, QToolButton] = {}
        self._polarity_buttons: dict[str, QToolButton] = {}
        self._small_checks: dict[str, QCheckBox] = {}
        self._speakers: dict[str, SpeakerButton] = {}
        self._active_test = ""
        self._build()

    # ------------------------------------------------------------------ #
    # construction
    # ------------------------------------------------------------------ #
    def _build(self) -> None:
        room = QGridLayout()
        room.setSpacing(6)
        positions = {"FL": (0, 0), "FC": (0, 1), "FR": (0, 2), "RL": (1, 0), "LFE": (1, 1), "RR": (1, 2)}
        for channel, (row, column) in positions.items():
            button = SpeakerButton(channel)
            button.clicked.connect(lambda _checked=False, name=channel: self._on_test(name))
            room.addWidget(button, row, column)
            self._speakers[channel] = button
        self.body_layout().addLayout(room)

        self._level_label = ValueDisplay("levels: -")
        self.body_layout().addWidget(self._level_label)

        for channel in SURROUND_CHANNELS:
            self.body_layout().addWidget(self._build_channel_row(channel))

        self.body_layout().addWidget(self._build_bass_group())
        self.body_layout().addWidget(self._build_upmix_row())

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.profile_button = QPushButton("HDMI 5.1 profile")
        self.profile_button.setToolTip("Switch the HDMI card between stereo and surround 5.1")
        self.profile_button.clicked.connect(self.profileRequested.emit)
        actions.addWidget(self.profile_button)
        self.stop_button = QPushButton("Stop test")
        self.stop_button.clicked.connect(lambda: self.testRequested.emit(""))
        actions.addWidget(self.stop_button)
        self.body_layout().addLayout(actions)

    def _build_channel_row(self, channel: str) -> QWidget:
        row = QWidget()
        outer = QVBoxLayout(row)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(2)

        head = QHBoxLayout()
        head.setSpacing(4)
        name = QLabel(SPEAKER_LABELS.get(channel, channel))
        name.setMinimumWidth(58)
        head.addWidget(name)

        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(int(TRIM_DB_MIN * 10), int(TRIM_DB_MAX * 10))
        slider.setValue(0)
        slider.setToolTip(f"{channel} trim in dB")
        slider.valueChanged.connect(lambda value, value_channel=channel: self._on_trim(value_channel, value))
        head.addWidget(slider, 1)
        self._trim_sliders[channel] = slider

        readout = QLabel("+0.0 dB")
        readout.setMinimumWidth(56)
        readout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(readout)
        self._trim_labels[channel] = readout
        outer.addLayout(head)

        controls = QHBoxLayout()
        controls.setSpacing(4)
        delay = QDoubleSpinBox()
        delay.setRange(0.0, 30.0)
        delay.setDecimals(1)
        delay.setSingleStep(0.5)
        delay.setSuffix(" ms")
        delay.setToolTip(f"{channel} delay (distance when the unit is ft or m)")
        delay.valueChanged.connect(lambda value, value_channel=channel: self._on_delay(value_channel, value))
        controls.addWidget(delay)
        self._delay_spins[channel] = delay

        for _key, text, tip, store, slot in (
            ("mute", "M", "Mute this speaker", self._mute_buttons, self._on_mute),
            ("solo", "S", "Solo this speaker", self._solo_buttons, self._on_solo),
            ("polarity", "O", "Invert polarity (180 degrees)", self._polarity_buttons, self._on_polarity),
        ):
            button = QToolButton()
            button.setText(text)
            button.setCheckable(True)
            button.setToolTip(tip)
            button.setMinimumWidth(22)
            button.clicked.connect(
                lambda checked=False, value_channel=channel, handler=slot: handler(value_channel, checked)
            )
            controls.addWidget(button)
            store[channel] = button

        small = QCheckBox("Small")
        small.setToolTip(f"Send {channel}'s bass to the LFE when bass management runs")
        small.toggled.connect(lambda checked, value_channel=channel: self._on_small(value_channel, checked))
        controls.addWidget(small)
        self._small_checks[channel] = small
        controls.addStretch(1)
        outer.addLayout(controls)
        return row

    def _build_bass_group(self) -> QWidget:
        group = QWidget()
        column = QVBoxLayout(group)
        column.setContentsMargins(0, 4, 0, 0)
        column.setSpacing(4)

        head = QHBoxLayout()
        self.bass_switch = ToggleSwitch("Bass management")
        self.bass_switch.setToolTip(
            "Software crossover: high pass small speakers and sum their bass into the LFE. "
            "Leave off when an AV receiver already does the crossover."
        )
        self.bass_switch.toggled.connect(self._on_bass_enabled)
        head.addWidget(self.bass_switch)
        head.addStretch(1)
        column.addLayout(head)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.crossover_combo = QComboBox()
        for hz in CROSSOVER_CHOICES:
            self.crossover_combo.addItem(f"{hz:g} Hz", float(hz))
        self.crossover_combo.setToolTip("Linkwitz-Riley 24 dB/oct crossover frequency")
        self.crossover_combo.currentIndexChanged.connect(self._on_crossover)
        row.addWidget(self.crossover_combo)

        self.lfe_gain_spin = QDoubleSpinBox()
        self.lfe_gain_spin.setRange(-12.0, 10.0)
        self.lfe_gain_spin.setDecimals(1)
        self.lfe_gain_spin.setSingleStep(0.5)
        self.lfe_gain_spin.setSuffix(" dB")
        self.lfe_gain_spin.setToolTip("LFE level trim")
        self.lfe_gain_spin.valueChanged.connect(self._on_lfe_gain)
        row.addWidget(self.lfe_gain_spin)

        self.lfe_hpf_combo = QComboBox()
        for hz in LFE_HPF_CHOICES:
            self.lfe_hpf_combo.addItem("Off" if hz <= 0 else f"{hz:g} Hz", float(hz))
        self.lfe_hpf_combo.setToolTip("Subsonic high pass on the LFE channel")
        self.lfe_hpf_combo.currentIndexChanged.connect(self._on_lfe_hpf)
        row.addWidget(self.lfe_hpf_combo)
        column.addLayout(row)
        return group

    def _build_upmix_row(self) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        label = QLabel("Upmix")
        layout.addWidget(label)
        self.upmix_combo = QComboBox()
        for mode in (UpmixMode.OFF, UpmixMode.SIMPLE, UpmixMode.PROLOGIC):
            self.upmix_combo.addItem(mode.display_name, mode.value)
        self.upmix_combo.setToolTip("How stereo input is spread over the six speakers")
        self.upmix_combo.currentIndexChanged.connect(self._on_upmix)
        layout.addWidget(self.upmix_combo, 1)
        return row

    # ------------------------------------------------------------------ #
    # public API
    # ------------------------------------------------------------------ #
    def load_state(self, state: EQState | None) -> None:
        """Show *state* without emitting any change signal."""
        self._state = state
        if state is None:
            return
        self._loading = True
        try:
            for channel in SURROUND_CHANNELS:
                params = state.channel_params(channel)
                slider = self._trim_sliders[channel]
                blocked = slider.blockSignals(True)
                slider.setValue(round(params.trim_db * 10))
                slider.blockSignals(blocked)
                self._trim_labels[channel].setText(f"{params.trim_db:+.1f} dB")
                spin = self._delay_spins[channel]
                blocked_spin = spin.blockSignals(True)
                spin.setValue(float(params.delay_distance(self._unit)))
                spin.blockSignals(blocked_spin)
                for button, value in (
                    (self._mute_buttons[channel], params.mute),
                    (self._solo_buttons[channel], params.solo),
                    (self._polarity_buttons[channel], params.invert_polarity),
                ):
                    blocked_button = button.blockSignals(True)
                    button.setChecked(bool(value))
                    button.blockSignals(blocked_button)
                check = self._small_checks[channel]
                blocked_check = check.blockSignals(True)
                check.setChecked(bool(params.small))
                check.blockSignals(blocked_check)
                check.setEnabled(state.bass_management.enabled)
            bass = state.bass_management
            blocked = self.bass_switch.blockSignals(True)
            self.bass_switch.setChecked(bool(bass.enabled))
            self.bass_switch.blockSignals(blocked)
            for widget in (self.crossover_combo, self.lfe_hpf_combo, self.upmix_combo):
                blocked_widget = widget.blockSignals(True)
                widget.setEnabled(True)
                widget.blockSignals(blocked_widget)
            self.crossover_combo.setEnabled(bass.enabled)
            index = self.crossover_combo.findData(float(bass.crossover_hz))
            self.crossover_combo.blockSignals(True)
            self.crossover_combo.setCurrentIndex(max(0, index))
            self.crossover_combo.blockSignals(False)
            spin = self.lfe_gain_spin
            blocked_spin = spin.blockSignals(True)
            spin.setValue(float(bass.lfe_gain_db))
            spin.blockSignals(blocked_spin)
            spin.setEnabled(bass.enabled)
            hpf_index = self.lfe_hpf_combo.findData(float(bass.lfe_hpf_hz))
            self.lfe_hpf_combo.blockSignals(True)
            self.lfe_hpf_combo.setCurrentIndex(max(0, hpf_index))
            self.lfe_hpf_combo.blockSignals(False)
            self.lfe_hpf_combo.setEnabled(bass.enabled)
            upmix_index = self.upmix_combo.findData(state.upmix.value)
            self.upmix_combo.blockSignals(True)
            self.upmix_combo.setCurrentIndex(max(0, upmix_index))
            self.upmix_combo.blockSignals(False)
        finally:
            self._loading = False

    def apply_to_state(self, state: EQState) -> None:
        """Write the widget values into *state* (no signals, no side effects)."""
        for channel in SURROUND_CHANNELS:
            params = state.channel_params(channel)
            params.trim_db = self._trim_sliders[channel].value() / 10.0
            params.delay_ms = self._delay_value_ms(channel)
            params.mute = self._mute_buttons[channel].isChecked()
            params.solo = self._solo_buttons[channel].isChecked()
            params.invert_polarity = self._polarity_buttons[channel].isChecked()
            params.small = self._small_checks[channel].isChecked()
        bass = state.bass_management
        bass.enabled = self.bass_switch.isChecked()
        bass.crossover_hz = float(self.crossover_combo.currentData() or 80.0)
        bass.lfe_gain_db = float(self.lfe_gain_spin.value())
        bass.lfe_hpf_hz = float(self.lfe_hpf_combo.currentData() or 0.0)
        state.upmix = UpmixMode.parse(self.upmix_combo.currentData())

    def set_delay_unit(self, unit: str) -> None:
        """Switch the delay boxes between ms, ft and m."""
        unit = unit if unit in DELAY_UNITS else "ms"
        self._unit = unit
        for channel, spin in self._delay_spins.items():
            millis = spin.value() if unit == "ms" else self._state.channel_params(channel).delay_ms
            if unit != "ms" and self._state is not None:
                millis = self._state.channel_params(channel).delay_ms
            blocked = spin.blockSignals(True)
            spin.setSuffix(f" {unit}")
            spin.setRange(*self._range_for_unit(unit))
            spin.setDecimals(2 if unit != "ms" else 1)
            spin.setSingleStep(0.05 if unit != "ms" else 0.5)
            spin.setValue(self._to_unit(millis, unit))
            spin.blockSignals(blocked)
        if self._state is not None:
            self.load_state(self._state)

    def delay_unit(self) -> str:
        return self._unit

    def set_levels(self, levels: dict[str, float]) -> None:
        """Glow the room speakers from per-channel levels in dBFS."""
        live = {name: value for name, value in levels.items() if name in self._speakers}
        for channel, button in self._speakers.items():
            button.set_level(live.get(channel, SpeakerButton.MIN_DB))
        if live:
            loudest = max(live.values())
            name = max(live, key=lambda key: live[key])
            self._level_label.set_value(f"{name} {loudest:+.1f} dB")

    def set_testing(self, channel: str) -> None:
        """Mark the speaker whose test tone is playing ("" = none)."""
        self._active_test = channel if channel in self._speakers else ""
        for name, button in self._speakers.items():
            blocked = button.blockSignals(True)
            button.setChecked(name == self._active_test)
            button.blockSignals(blocked)

    def testing(self) -> str:
        return self._active_test

    def set_profile_available(self, available: bool, label: str = "") -> None:
        self.profile_button.setVisible(bool(available))
        if label:
            self.profile_button.setText(label)

    # ------------------------------------------------------------------ #
    # widget slots
    # ------------------------------------------------------------------ #
    def _params(self, channel: str) -> ChannelParams | None:
        if self._state is None:
            return None
        return self._state.channel_params(channel)

    def _on_trim(self, channel: str, value: int) -> None:
        trim = value / 10.0
        self._trim_labels[channel].setText(f"{trim:+.1f} dB")
        params = self._params(channel)
        if self._loading or params is None:
            return
        params.trim_db = trim
        self.stateEdited.emit(False)

    def _delay_value_ms(self, channel: str) -> float:
        spin = self._delay_spins[channel]
        return float(
            {"ft": feet_to_ms, "m": metres_to_ms}.get(self._unit, float)(spin.value())
        )

    def _to_unit(self, millis: float, unit: str) -> float:
        if unit == "ft":
            return ms_to_feet(millis)
        if unit == "m":
            return ms_to_metres(millis)
        return millis

    @staticmethod
    def _range_for_unit(unit: str) -> tuple[float, float]:
        if unit == "ft":
            return 0.0, ms_to_feet(30.0)
        if unit == "m":
            return 0.0, ms_to_metres(30.0)
        return 0.0, 30.0

    def _on_delay(self, channel: str, value: float) -> None:
        params = self._params(channel)
        if self._loading or params is None:
            return
        params.delay_ms = max(0.0, min(30.0, self._delay_value_ms(channel)))
        self.stateEdited.emit(False)

    def _on_mute(self, channel: str, checked: bool) -> None:
        params = self._params(channel)
        if self._loading or params is None:
            return
        params.mute = bool(checked)
        self.stateEdited.emit(False)

    def _on_solo(self, channel: str, checked: bool) -> None:
        params = self._params(channel)
        if self._loading or params is None:
            return
        params.solo = bool(checked)
        self.stateEdited.emit(False)

    def _on_polarity(self, channel: str, checked: bool) -> None:
        params = self._params(channel)
        if self._loading or params is None:
            return
        params.invert_polarity = bool(checked)
        self.stateEdited.emit(False)

    def _on_small(self, channel: str, checked: bool) -> None:
        params = self._params(channel)
        if self._loading or params is None:
            return
        params.small = bool(checked)
        self.stateEdited.emit(True)

    def _on_bass_enabled(self, checked: bool) -> None:
        for widget in (
            self.crossover_combo,
            self.lfe_gain_spin,
            self.lfe_hpf_combo,
            *self._small_checks.values(),
        ):
            widget.setEnabled(bool(checked))
        if self._loading or self._state is None:
            return
        self._state.bass_management.enabled = bool(checked)
        self.stateEdited.emit(True)

    def _on_crossover(self, _index: int) -> None:
        if self._loading or self._state is None:
            return
        self._state.bass_management.crossover_hz = float(self.crossover_combo.currentData() or 80.0)
        self.stateEdited.emit(False)

    def _on_lfe_gain(self, value: float) -> None:
        if self._loading or self._state is None:
            return
        self._state.bass_management.lfe_gain_db = float(value)
        self.stateEdited.emit(False)

    def _on_lfe_hpf(self, _index: int) -> None:
        if self._loading or self._state is None:
            return
        self._state.bass_management.lfe_hpf_hz = float(self.lfe_hpf_combo.currentData() or 0.0)
        self.stateEdited.emit(True)

    def _on_upmix(self, _index: int) -> None:
        if self._loading or self._state is None:
            return
        self._state.upmix = UpmixMode.parse(self.upmix_combo.currentData())
        self.stateEdited.emit(True)

    def _on_test(self, channel: str) -> None:
        if self._active_test == channel:
            self.set_testing("")
            self.testRequested.emit("")
            return
        self.set_testing(channel)
        self.testRequested.emit(channel)
