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
        self._bypass_action = QAction("Bypass", self)
        self._bypass_action.setCheckable(True)
        self._bypass_action.toggled.connect(self.bypassToggled.emit)
        menu.addAction(self._bypass_action)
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

    def set_presets(self, names: list[str], current: str = "") -> None:
        """Rebuild the preset submenu, checking *current*."""
        self._preset_menu.clear()
        for action in list(self._preset_group.actions()):
            self._preset_group.removeAction(action)
        if not names:
            empty = QAction("No presets", self)
            empty.setEnabled(False)
            self._preset_menu.addAction(empty)
            return
        for name in names:
            action = QAction(name, self)
            action.setCheckable(True)
            action.setChecked(name == current)
            action.setData(name)
            action.triggered.connect(lambda _checked=False, value=name: self.presetSelected.emit(value))
            self._preset_group.addAction(action)
            self._preset_menu.addAction(action)

    def set_bypass(self, checked: bool) -> None:
        blocked = self._bypass_action.blockSignals(True)
        self._bypass_action.setChecked(bool(checked))
        self._bypass_action.blockSignals(blocked)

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
