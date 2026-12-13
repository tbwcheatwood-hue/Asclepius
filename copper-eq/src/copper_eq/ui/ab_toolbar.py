"""A/B snapshots, loudness-matched bypass, auto-preamp lock and limiter toggle."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QWidget

from .widgets import IconButton, SegmentedControl, ToggleSwitch

__all__ = ["ABToolbar"]


class ABToolbar(QWidget):
    """The compare strip that sits in the window header."""

    slotChanged = Signal(str)
    copyRequested = Signal(str)
    bypassToggled = Signal(bool)
    matchToggled = Signal(bool)
    preampLockToggled = Signal(bool)
    limiterToggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)

        self.slot_control = SegmentedControl(["A", "B"])
        self.slot_control.setToolTip("A/B comparison - switch between two settings")
        self.slot_control.changed.connect(self.slotChanged.emit)
        row.addWidget(self.slot_control)

        self.copy_to_b = IconButton("A>B", "Copy settings A to B")
        self.copy_to_b.clicked.connect(lambda: self.copyRequested.emit("ab"))
        row.addWidget(self.copy_to_b)
        self.copy_to_a = IconButton("B>A", "Copy settings B to A")
        self.copy_to_a.clicked.connect(lambda: self.copyRequested.emit("ba"))
        row.addWidget(self.copy_to_a)

        self.bypass_switch = ToggleSwitch("Bypass")
        self.bypass_switch.setToolTip("Bypass the equalizer without stopping the chain (Ctrl+B)")
        self.bypass_switch.toggled.connect(self.bypassToggled.emit)
        row.addWidget(self.bypass_switch)

        self.match_switch = ToggleSwitch("Match")
        self.match_switch.setToolTip(
            "Loudness-matched bypass: trim the bypass path by the measured level difference"
        )
        self.match_switch.toggled.connect(self.matchToggled.emit)
        row.addWidget(self.match_switch)

        self.preamp_lock_switch = ToggleSwitch("Lock")
        self.preamp_lock_switch.setToolTip(
            "Freeze auto-preamp at its current value so later edits keep the gain"
        )
        self.preamp_lock_switch.toggled.connect(self.preampLockToggled.emit)
        row.addWidget(self.preamp_lock_switch)

        self.limiter_switch = ToggleSwitch("Limiter")
        self.limiter_switch.setToolTip("Post-EQ limiter at the configured ceiling")
        self.limiter_switch.toggled.connect(self.limiterToggled.emit)
        row.addWidget(self.limiter_switch)

        row.addStretch(1)

    # ------------------------------------------------------------------ #
    def set_slot(self, slot: str) -> None:
        self.slot_control.set_current(slot)

    def slot(self) -> str:
        return self.slot_control.current_text()

    def set_bypass(self, checked: bool) -> None:
        self._set(self.bypass_switch, checked)

    def set_limiter(self, checked: bool) -> None:
        self._set(self.limiter_switch, checked)

    def set_match(self, checked: bool) -> None:
        self._set(self.match_switch, checked)

    def set_preamp_lock(self, checked: bool) -> None:
        self._set(self.preamp_lock_switch, checked)

    @staticmethod
    def _set(widget: QWidget, value: bool) -> None:
        blocked = widget.blockSignals(True)
        widget.setChecked(bool(value))  # type: ignore[attr-defined]
        widget.blockSignals(blocked)
