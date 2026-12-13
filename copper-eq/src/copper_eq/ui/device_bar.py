"""Output device selector, auto-switch binding and per-app routing trigger."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QPushButton, QWidget

from .widgets import IconButton, SectionCard, ToggleSwitch, ValueDisplay

__all__ = ["LAYOUT_CYCLE", "DeviceBar"]

#: Layout badge values, in click order.
LAYOUT_CYCLE: tuple[str, ...] = ("2.0", "5.1", "Auto")


class DeviceBar(SectionCard):
    """The 'Output device' card.

    Shows the hardware sinks PipeWire reports, the chain state and the live
    input count.  Auto-switch binds a preset to a device/port and reloads it when
    that device becomes the default output.
    """

    deviceSelected = Signal(str)
    autoSwitchToggled = Signal(bool)
    bindRequested = Signal()
    perAppRoutingRequested = Signal()
    refreshRequested = Signal()
    #: Layout badge clicked: "2.0", "5.1" or "auto".
    layoutChanged = Signal(str)
    #: HDMI stereo/surround profile switch asked for by the user.
    profileRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Output device", parent)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.device_combo = QComboBox()
        self.device_combo.setToolTip("Hardware sinks reported by PipeWire")
        self.device_combo.currentIndexChanged.connect(self._on_index)
        row.addWidget(self.device_combo, 1)
        self.refresh_button = IconButton("Refresh", "Rescan PipeWire sinks")
        self.refresh_button.clicked.connect(self.refreshRequested.emit)
        row.addWidget(self.refresh_button)
        self.body_layout().addLayout(row)

        layout_row = QHBoxLayout()
        layout_row.setSpacing(6)
        self.layout_button = QPushButton("2.0")
        self.layout_button.setToolTip(
            "Channel layout: click to cycle 2.0, 5.1 and Auto (follow the output device)"
        )
        self.layout_button.setMinimumWidth(72)
        self.layout_button.clicked.connect(self._cycle_layout)
        layout_row.addWidget(self.layout_button)
        self.profile_button = QPushButton("HDMI 5.1")
        self.profile_button.setToolTip("Switch the HDMI card between stereo and surround 5.1")
        self.profile_button.clicked.connect(self.profileRequested.emit)
        self.profile_button.hide()
        layout_row.addWidget(self.profile_button)
        layout_row.addStretch(1)
        self.body_layout().addLayout(layout_row)

        self.inputs_label = ValueDisplay("inputs: -")
        self.inputs_label.setToolTip("Input devices reported by PipeWire")
        self.body_layout().addWidget(self.inputs_label)

        self.chain_state = ValueDisplay("chain: unknown")
        self.body_layout().addWidget(self.chain_state)

        toggles = QHBoxLayout()
        toggles.setSpacing(8)
        self.auto_switch_switch = ToggleSwitch("Auto-switch")
        self.auto_switch_switch.setToolTip(
            "Load the preset bound to a device when that device becomes the default output"
        )
        self.auto_switch_switch.toggled.connect(self.autoSwitchToggled.emit)
        toggles.addWidget(self.auto_switch_switch)
        toggles.addStretch(1)
        self.body_layout().addLayout(toggles)

        self.binding_label = ValueDisplay("no preset bound")
        self.body_layout().addWidget(self.binding_label)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.bind_button = QPushButton("Bind preset")
        self.bind_button.setToolTip("Load the current preset automatically for this device")
        self.bind_button.clicked.connect(self.bindRequested.emit)
        actions.addWidget(self.bind_button)
        self.apps_button = QPushButton("Per-app...")
        self.apps_button.setToolTip(
            "Bypass the equalizer for one application or route it to a flat profile"
        )
        self.apps_button.clicked.connect(self.perAppRoutingRequested.emit)
        actions.addWidget(self.apps_button)
        self.body_layout().addLayout(actions)

    # ------------------------------------------------------------------ #
    def set_sinks(self, sinks: list[tuple[str, str]], current: str = "") -> None:
        """Replace the combo contents with ``[(key, label)]`` pairs."""
        blocked = self.device_combo.blockSignals(True)
        self.device_combo.clear()
        for key, label in sinks:
            self.device_combo.addItem(label, key)
            self.device_combo.setItemData(
                self.device_combo.count() - 1, key, Qt.ItemDataRole.ToolTipRole
            )
        if current:
            index = self.device_combo.findData(current)
            if index >= 0:
                self.device_combo.setCurrentIndex(index)
        self.device_combo.blockSignals(blocked)

    def set_auto_switch(self, enabled: bool) -> None:
        blocked = self.auto_switch_switch.blockSignals(True)
        self.auto_switch_switch.setChecked(bool(enabled))
        self.auto_switch_switch.blockSignals(blocked)

    def set_binding(self, text: str) -> None:
        self.binding_label.set_value(text)

    # -- layout badge / HDMI profile ----------------------------------- #
    def set_layout(self, label: str) -> None:
        """Show the active layout on the badge without emitting a change."""
        text = str(label or "2.0")
        self.layout_button.setText(text)
        surround = text.startswith("5.1")
        self.layout_button.setStyleSheet(
            "QPushButton { background-color: #3A2C1D; color: #E5A05C;"
            " border: 1px solid #7E5228; border-radius: 4px; padding: 2px 6px; }"
            if surround
            else "QPushButton { background-color: #1B1F25; color: #98A0A8;"
            " border: 1px solid #2C323A; border-radius: 4px; padding: 2px 6px; }"
        )

    def layout_label(self) -> str:
        return self.layout_button.text()

    def _cycle_layout(self) -> None:
        current = self.layout_button.text()
        try:
            index = LAYOUT_CYCLE.index(current)
        except ValueError:
            index = 0
        value = LAYOUT_CYCLE[(index + 1) % len(LAYOUT_CYCLE)]
        self.set_layout(value)
        self.layoutChanged.emit(value.lower())

    def set_profile_available(self, available: bool, label: str = "") -> None:
        """Offer the HDMI profile switch only when the card reports one."""
        self.profile_button.setVisible(bool(available))
        if label:
            self.profile_button.setText(label)

    def _on_index(self, index: int) -> None:
        key = self.device_combo.itemData(index)
        if key:
            self.deviceSelected.emit(str(key))
