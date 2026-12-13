"""Output device selector, auto-switch binding and per-app routing trigger."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QPushButton, QWidget

from .widgets import IconButton, SectionCard, ToggleSwitch, ValueDisplay

__all__ = ["DeviceBar"]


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

    def _on_index(self, index: int) -> None:
        key = self.device_combo.itemData(index)
        if key:
            self.deviceSelected.emit(str(key))
