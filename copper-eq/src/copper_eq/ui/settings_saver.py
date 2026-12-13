"""Debounced writer for ``settings.json``.

The window asks for a save right after the user changes something, so a crash
or a kill keeps the preset, the output device, the pins and the per-app
routes.  Changes that arrive inside one delay share a single write.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, QTimer

__all__ = ["DEFAULT_SAVE_DELAY_MS", "SettingsSaver"]

#: Long enough to merge a burst of changes, short enough to survive a crash.
DEFAULT_SAVE_DELAY_MS = 800


class SettingsSaver(QObject):
    """Call *writer* once, a short delay after the last change."""

    def __init__(
        self,
        writer: Callable[[], None],
        *,
        delay_ms: int = DEFAULT_SAVE_DELAY_MS,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._writer = writer
        self._dirty = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(max(0, int(delay_ms)))
        self._timer.timeout.connect(self.flush)

    # ------------------------------------------------------------------ #
    @property
    def pending(self) -> bool:
        """True when a change waits for its write."""
        return self._dirty

    def delay_ms(self) -> int:
        return self._timer.interval()

    def set_delay(self, delay_ms: int) -> None:
        """Change the delay in milliseconds (tests use a short one)."""
        self._timer.setInterval(max(0, int(delay_ms)))

    # ------------------------------------------------------------------ #
    def schedule(self) -> None:
        """Record a change and restart the delay."""
        self._dirty = True
        self._timer.start()

    def flush(self) -> None:
        """Write now when a change is pending."""
        self._timer.stop()
        if not self._dirty:
            return
        self._dirty = False
        self._writer()

    def cancel(self) -> None:
        """Drop a pending change; the caller writes it another way."""
        self._timer.stop()
        self._dirty = False
