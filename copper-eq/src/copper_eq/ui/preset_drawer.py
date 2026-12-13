"""Local preset list plus the built-in AutoEQ / Squiglink browser."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QWidget,
)

from .widgets import IconButton, SectionCard, SegmentedControl, ValueDisplay

__all__ = ["PRESET_TARGETS", "PresetDrawer"]

#: Target curves the browser can morph a measurement onto.
PRESET_TARGETS: tuple[str, ...] = ("Flat", "Harman", "Diffuse")


class PresetDrawer(SectionCard):
    """Presets and the cached AutoEQ index in one collapsible card."""

    presetSelected = Signal(str)
    saveRequested = Signal()
    manageRequested = Signal()
    searchChanged = Signal(str)
    entryActivated = Signal(str)
    entryAuditioned = Signal(str)
    targetChanged = Signal(str)
    refreshIndexRequested = Signal()
    bindRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Presets", parent)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.combo = QComboBox()
        self.combo.setMinimumWidth(150)
        self.combo.setToolTip("Presets from ~/.config/copper-eq/presets")
        self.combo.currentTextChanged.connect(self._on_combo)
        row.addWidget(self.combo, 1)
        self.save_button = IconButton("Save", "Save the current settings as a preset")
        self.save_button.clicked.connect(self.saveRequested.emit)
        row.addWidget(self.save_button)
        self.manage_button = IconButton("...", "Import, export and manage presets")
        self.manage_button.clicked.connect(self.manageRequested.emit)
        row.addWidget(self.manage_button)
        self.body_layout().addLayout(row)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search AutoEQ / Squiglink...")
        self.search.setToolTip("Filter the cached AutoEQ measurement index")
        self.search.textChanged.connect(self.searchChanged.emit)
        self.body_layout().addWidget(self.search)

        self.target_control = SegmentedControl(list(PRESET_TARGETS))
        self.target_control.setToolTip("Target curve used when an AutoEQ result is audited")
        self.target_control.changed.connect(self.targetChanged.emit)
        self.body_layout().addWidget(self.target_control)

        self.entries = QListWidget()
        self.entries.setToolTip("Double-click to load; single click then Audition to compare")
        self.entries.itemActivated.connect(self._on_activated)
        self.entries.setMinimumHeight(120)
        self.body_layout().addWidget(self.entries)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.audition_button = QPushButton("Audition")
        self.audition_button.setToolTip("Audition the highlighted result on the selected target")
        self.audition_button.clicked.connect(self._on_audition)
        actions.addWidget(self.audition_button)
        self.refresh_button = QPushButton("Sync index")
        self.refresh_button.setToolTip("Refresh the local AutoEQ index cache")
        self.refresh_button.clicked.connect(self.refreshIndexRequested.emit)
        actions.addWidget(self.refresh_button)
        actions.addStretch(1)
        self.body_layout().addLayout(actions)

        self.bind_button = QPushButton("Bind to device")
        self.bind_button.setToolTip("Load this preset automatically for the current output")
        self.bind_button.clicked.connect(self.bindRequested.emit)
        self.body_layout().addWidget(self.bind_button)

        self.index_label = ValueDisplay("0 measurement(s) cached")
        self.body_layout().addWidget(self.index_label)

    # ------------------------------------------------------------------ #
    def set_presets(self, names: list[str], current: str = "") -> None:
        blocked = self.combo.blockSignals(True)
        self.combo.clear()
        self.combo.addItems(names)
        index = self.combo.findText(current)
        if index >= 0:
            self.combo.setCurrentIndex(index)
        self.combo.blockSignals(blocked)
        self.combo.setEnabled(bool(names))
        self.bind_button.setEnabled(bool(names))

    def set_entries(self, entries: list[tuple[str, str]]) -> None:
        """Replace the browser list with ``[(key, label)]`` pairs."""
        self.entries.clear()
        for key, label in entries:
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.entries.addItem(item)
        self.index_label.set_value(f"{len(entries)} measurement(s) cached")

    def set_index_message(self, text: str) -> None:
        self.index_label.set_value(text)

    def set_target(self, name: str) -> None:
        self.target_control.set_current(name)

    def target(self) -> str:
        return self.target_control.current_text()

    def selected_key(self) -> str:
        item = self.entries.currentItem()
        if item is None:
            return ""
        data = item.data(Qt.ItemDataRole.UserRole)
        return str(data) if data else ""

    def _on_combo(self, name: str) -> None:
        if name:
            self.presetSelected.emit(name)

    def _on_activated(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole)
        if data:
            self.entryActivated.emit(str(data))

    def _on_audition(self) -> None:
        key = self.selected_key()
        if key:
            self.entryAuditioned.emit(key)

