"""System tray integration.

The tray is what lets the window hide to the background while the filter chain
keeps running; every action talks to :class:`~copper_eq.ui.main_window.MainWindow`
through signals so the audio side never depends on the tray being available
(GNOME without an AppIndicator extension, for instance).
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QActionGroup, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon, QWidget

__all__ = ["TrayIcon"]


class TrayIcon(QSystemTrayIcon):
    """Tray icon with quick preset switching, bypass and panic restore."""

    showRequested = Signal()
    quitRequested = Signal()
    presetSelected = Signal(str)
    bypassToggled = Signal(bool)
    panicRequested = Signal()
    reloadRequested = Signal()
    slotSelected = Signal(str)
    matchToggled = Signal(bool)
    autoSwitchToggled = Signal(bool)
    preampLockToggled = Signal(bool)
    limiterToggled = Signal(bool)
    loudnessToggled = Signal(bool)

    def __init__(self, icon: QIcon, parent: QWidget | None = None) -> None:
        super().__init__(icon, parent)
        self._preset_menu = QMenu("Presets")
        self._preset_group = QActionGroup(self)
        self._preset_group.setExclusive(True)

        menu = QMenu()
        self._show_action = QAction("Show Copper EQ", self)
        self._show_action.triggered.connect(self.showRequested.emit)
        menu.addAction(self._show_action)
        menu.addSeparator()
        menu.addMenu(self._preset_menu)
        self._device_action = QAction("Output: -", self)
        self._device_action.setEnabled(False)
        menu.addAction(self._device_action)
        self._layout_action = QAction("Layout: 2.0", self)
        self._layout_action.setEnabled(False)
        menu.addAction(self._layout_action)

        self._ab_menu = QMenu("Compare")
        self._ab_group = QActionGroup(self)
        self._ab_group.setExclusive(True)
        self._ab_actions: dict[str, QAction] = {}
        for slot in ("A", "B"):
            action = QAction(f"Slot {slot}", self)
            action.setCheckable(True)
            action.setChecked(slot == "A")
            action.setData(slot)
            action.triggered.connect(
                lambda _checked=False, value=slot: self.slotSelected.emit(value)
            )
            self._ab_group.addAction(action)
            self._ab_menu.addAction(action)
            self._ab_actions[slot] = action
        menu.addMenu(self._ab_menu)

        self._bypass_action = QAction("Bypass", self)
        self._bypass_action.setCheckable(True)
        self._bypass_action.toggled.connect(self.bypassToggled.emit)
        menu.addAction(self._bypass_action)

        self._match_action = QAction("Loudness-matched bypass", self)
        self._match_action.setCheckable(True)
        self._match_action.toggled.connect(self.matchToggled.emit)
        menu.addAction(self._match_action)

        self._auto_switch_action = QAction("Auto-switch preset per device", self)
        self._auto_switch_action.setCheckable(True)
        self._auto_switch_action.toggled.connect(self.autoSwitchToggled.emit)
        menu.addAction(self._auto_switch_action)

        self._preamp_lock_action = QAction("Lock auto-preamp", self)
        self._preamp_lock_action.setCheckable(True)
        self._preamp_lock_action.toggled.connect(self.preampLockToggled.emit)
        menu.addAction(self._preamp_lock_action)

        self._limiter_action = QAction("Limiter", self)
        self._limiter_action.setCheckable(True)
        self._limiter_action.toggled.connect(self.limiterToggled.emit)
        menu.addAction(self._limiter_action)

        self._loudness_action = QAction("Loudness compensation", self)
        self._loudness_action.setCheckable(True)
        self._loudness_action.toggled.connect(self.loudnessToggled.emit)
        menu.addAction(self._loudness_action)

        self._reload_action = QAction("Re-apply filter chain", self)
        self._reload_action.triggered.connect(self.reloadRequested.emit)
        menu.addAction(self._reload_action)
        self._panic_action = QAction("Panic / Restore Audio", self)
        self._panic_action.triggered.connect(self.panicRequested.emit)
        menu.addAction(self._panic_action)
        menu.addSeparator()
        self._quit_action = QAction("Quit", self)
        self._quit_action.triggered.connect(self.quitRequested.emit)
        menu.addAction(self._quit_action)
        self._menu = menu
        self.setContextMenu(menu)
        self.activated.connect(self._on_activated)

    # ------------------------------------------------------------------ #
    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.showRequested.emit()

    def set_presets(
        self,
        names: list[str],
        current: str = "",
        pinned: list[str] | tuple[str, ...] = (),
    ) -> None:
        """Rebuild the preset submenu; pinned presets come first."""
        self._preset_menu.clear()
        for action in list(self._preset_group.actions()):
            self._preset_group.removeAction(action)
        if not names:
            empty = QAction("No presets", self)
            empty.setEnabled(False)
            self._preset_menu.addAction(empty)
            return
        head = [name for name in dict.fromkeys(pinned or ()) if name in names]
        ordered = head + [name for name in names if name not in head]
        for index, name in enumerate(ordered):
            if head and index == len(head):
                self._preset_menu.addSeparator()
            action = QAction(name, self)
            action.setCheckable(True)
            action.setChecked(name == current)
            action.setData(name)
            action.triggered.connect(lambda _checked=False, value=name: self.presetSelected.emit(value))
            self._preset_group.addAction(action)
            self._preset_menu.addAction(action)

    def set_current(self, name: str) -> None:
        """Check the preset action for *name* without rebuilding the menu."""
        for action in self._preset_group.actions():
            blocked = action.blockSignals(True)
            action.setChecked(action.data() == name)
            action.blockSignals(blocked)

    def set_bypass(self, checked: bool) -> None:
        blocked = self._bypass_action.blockSignals(True)
        self._bypass_action.setChecked(bool(checked))
        self._bypass_action.blockSignals(blocked)

    def set_slot(self, slot: str) -> None:
        action = self._ab_actions.get(slot)
        if action is None:
            return
        blocked = action.blockSignals(True)
        action.setChecked(True)
        action.blockSignals(blocked)

    def set_match(self, checked: bool) -> None:
        blocked = self._match_action.blockSignals(True)
        self._match_action.setChecked(bool(checked))
        self._match_action.blockSignals(blocked)

    def set_auto_switch(self, checked: bool) -> None:
        blocked = self._auto_switch_action.blockSignals(True)
        self._auto_switch_action.setChecked(bool(checked))
        self._auto_switch_action.blockSignals(blocked)

    def set_device(self, name: str) -> None:
        """Show the active output device next to the compare items."""
        self._device_action.setText(f"Output: {name or '-'}")

    def set_layout(self, label: str) -> None:
        """Show the active channel layout (``2.0``, ``5.1`` or ``Auto``)."""
        text = str(label or "2.0")
        self._layout_action.setText(f"Layout: {text}")
        self.setToolTip(f"Copper EQ - {text}")

    def set_preamp_lock(self, checked: bool) -> None:
        blocked = self._preamp_lock_action.blockSignals(True)
        self._preamp_lock_action.setChecked(bool(checked))
        self._preamp_lock_action.blockSignals(blocked)

    def set_limiter(self, checked: bool) -> None:
        blocked = self._limiter_action.blockSignals(True)
        self._limiter_action.setChecked(bool(checked))
        self._limiter_action.blockSignals(blocked)

    def set_loudness(self, checked: bool) -> None:
        blocked = self._loudness_action.blockSignals(True)
        self._loudness_action.setChecked(bool(checked))
        self._loudness_action.blockSignals(blocked)

    def set_status(self, text: str) -> None:
        self.setToolTip(f"Copper EQ - {text}" if text else "Copper EQ")

    def set_visible_window(self, visible: bool) -> None:
        self._show_action.setText("Hide Copper EQ" if visible else "Show Copper EQ")

    @staticmethod
    def available() -> bool:
        return QSystemTrayIcon.isSystemTrayAvailable()

    def set_shortcut_hint(self, hint: str) -> None:
        """Show the panic hotkey next to the menu item (purely informational)."""
        self._panic_action.setText(f"Panic / Restore Audio\t{hint}")


__all__ = ["TrayIcon"]

del Qt  # imported for enum access in older Qt builds
