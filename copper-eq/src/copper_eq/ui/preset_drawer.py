"""Local preset library plus the built-in AutoEQ / Squiglink browser."""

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

from ..presets import factory_base
from .widgets import IconButton, SectionCard, SegmentedControl, ValueDisplay

__all__ = ["ALL_CATEGORIES", "PRESET_TARGETS", "PresetDrawer"]

#: Target curves the browser can morph a measurement onto.
PRESET_TARGETS: tuple[str, ...] = ("Flat", "Harman", "Diffuse")

ALL_CATEGORIES = "All categories"
UNCATEGORISED = "Uncategorised"


class PresetDrawer(SectionCard):
    """Presets, the built-in library and the cached AutoEQ index in one card."""

    librarySelected = Signal(str)
    pinRequested = Signal(str)
    resetFactoryRequested = Signal(str)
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
        self._rows: list[tuple[str, str, str, bool, bool]] = []

        row = QHBoxLayout()
        row.setSpacing(6)
        row.addStretch(1)
        self.save_button = IconButton("Save", "Save the current settings as a preset")
        self.save_button.clicked.connect(self.saveRequested.emit)
        row.addWidget(self.save_button)
        self.manage_button = IconButton("...", "Import, export and manage presets")
        self.manage_button.clicked.connect(self.manageRequested.emit)
        row.addWidget(self.manage_button)
        self.body_layout().addLayout(row)

        # -- preset library -------------------------------------------- #
        self.library_filter = QComboBox()
        self.library_filter.setToolTip("Show one preset category")
        self.library_filter.currentTextChanged.connect(self._apply_library_filter)
        self.body_layout().addWidget(self.library_filter)

        self.library_search = QLineEdit()
        self.library_search.setPlaceholderText("Search presets...")
        self.library_search.setToolTip("Filter the library by name, category or description")
        self.library_search.textChanged.connect(self._apply_library_filter)
        self.body_layout().addWidget(self.library_search)

        self.library = QListWidget()
        self.library.setToolTip("Double-click a preset to load it; pin it to reach it from the tray")
        self.library.setMinimumHeight(190)
        self.library.itemActivated.connect(self._on_library_activated)
        self.library.currentItemChanged.connect(lambda *_args: self._refresh_library_buttons())
        self.body_layout().addWidget(self.library)

        pins = QHBoxLayout()
        pins.setSpacing(6)
        self.pin_button = QPushButton("Pin")
        self.pin_button.setToolTip("Pin the highlighted preset to the top of the tray menu")
        self.pin_button.clicked.connect(self._on_pin)
        pins.addWidget(self.pin_button)
        self.reset_button = QPushButton("Reset to factory")
        self.reset_button.setToolTip("Drop your edited copy and load the built-in preset again")
        self.reset_button.clicked.connect(self._on_reset_factory)
        pins.addWidget(self.reset_button)
        pins.addStretch(1)
        self.body_layout().addLayout(pins)

        # -- AutoEQ browser --------------------------------------------- #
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
        self.entries.setMinimumHeight(96)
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
        self._refresh_library_buttons()

    # ------------------------------------------------------------------ #
    def set_library(self, rows: list[tuple[str, str, str, bool, bool]]) -> None:
        """Replace the library with ``(name, category, description, built_in, pinned)`` rows."""
        self._rows = list(rows)
        categories = [ALL_CATEGORIES]
        for _name, category, _description, _builtin, _pinned in self._rows:
            label = category or UNCATEGORISED
            if label not in categories:
                categories.append(label)
        current = self.library_filter.currentText() or ALL_CATEGORIES
        blocked = self.library_filter.blockSignals(True)
        self.library_filter.clear()
        self.library_filter.addItems(categories)
        index = self.library_filter.findText(current)
        self.library_filter.setCurrentIndex(index if index >= 0 else 0)
        self.library_filter.blockSignals(blocked)
        self._apply_library_filter()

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

    def selected_preset(self) -> str:
        """Name of the highlighted library preset, or ``""``."""
        item = self.library.currentItem()
        if item is None:
            return ""
        data = item.data(Qt.ItemDataRole.UserRole)
        return str(data) if data else ""

    def has_preset(self, name: str) -> bool:
        """Whether *name* is in the library, whatever the filter shows."""
        return any(row[0] == name for row in self._rows)

    def set_current(self, name: str) -> None:
        """Highlight *name* without emitting a selection."""
        match = None
        for index in range(self.library.count()):
            item = self.library.item(index)
            if str(item.data(Qt.ItemDataRole.UserRole)) == name:
                match = item
                break
        blocked = self.library.blockSignals(True)
        self.library.setCurrentItem(match)
        self.library.blockSignals(blocked)
        self._refresh_library_buttons()

    # ------------------------------------------------------------------ #
    def _apply_library_filter(self, *_args: object) -> None:
        category = self.library_filter.currentText()
        needle = self.library_search.text().strip().lower()
        self.library.clear()
        for name, group, description, builtin, pinned in self._rows:
            label = group or UNCATEGORISED
            if category and category != ALL_CATEGORIES and label != category:
                continue
            if needle and not (
                needle in name.lower()
                or needle in label.lower()
                or needle in description.lower()
            ):
                continue
            text = f"★ {name}" if pinned else name
            if builtin:
                text += "  (built-in)"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, name)
            item.setToolTip(description or label)
            self.library.addItem(item)
        self._refresh_library_buttons()

    def _refresh_library_buttons(self) -> None:
        name = self.selected_preset()
        pinned = any(name == row[0] and row[4] for row in self._rows)
        self.pin_button.setEnabled(bool(name))
        self.pin_button.setText("Unpin" if pinned else "Pin")
        self.reset_button.setEnabled(bool(factory_base(name)))

    def _on_library_activated(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole)
        if data:
            self.librarySelected.emit(str(data))

    def _on_pin(self) -> None:
        name = self.selected_preset()
        if name:
            self.pinRequested.emit(name)

    def _on_reset_factory(self) -> None:
        name = self.selected_preset()
        if name:
            self.resetFactoryRequested.emit(name)

    def _on_activated(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole)
        if data:
            self.entryActivated.emit(str(data))

    def _on_audition(self) -> None:
        key = self.selected_key()
        if key:
            self.entryAuditioned.emit(key)
