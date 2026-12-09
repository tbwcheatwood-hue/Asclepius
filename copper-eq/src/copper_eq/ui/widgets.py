"""Tactile, hardware-inspired widgets for Copper EQ.

Everything is painted with :class:`QPainter` from the colour tokens in
:mod:`copper_eq.ui.theme`, so the kit follows the same dark metal / copper
palette as the rest of the application.  The widgets avoid images, stylesheet
tricks and event-loop timers beyond one-shot value animations, which keeps them
safe on the ``offscreen`` platform plugin used by the headless smoke test.
"""

from __future__ import annotations

import math
from collections.abc import Callable

from PySide6.QtCore import (
    QEasingCurve,
    QElapsedTimer,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QLabel,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .theme import COLORS, qcolor

_MONO_CANDIDATES = ("JetBrains Mono", "DejaVu Sans Mono", "Liberation Mono", "Noto Sans Mono")


def mono_font(point_size: float = 9.0, bold: bool = False) -> QFont:
    """A monospaced font from the preferred family list, at *point_size*."""
    families: set[str] = set()
    try:
        families = set(QFontDatabase.families())
    except Exception:  # pragma: no cover - very old/mocked Qt builds
        families = set()
    font = None
    for name in _MONO_CANDIDATES:
        if not families or name in families:
            font = QFont(name)
            break
    if font is None:
        font = QFont()
        font.setStyleHint(QFont.StyleHint.Monospace)
    font.setStyleHint(QFont.StyleHint.Monospace)
    font.setPointSizeF(float(point_size))
    font.setBold(bold)
    return font


def _ui_font(point_size: float = 9.0, bold: bool = False) -> QFont:
    font = QFont()
    font.setFamilies(["Inter", "Cantarell", "Noto Sans", "DejaVu Sans"])
    font.setPointSizeF(float(point_size))
    font.setBold(bold)
    return font


def _clamp(value: float, low: float, high: float) -> float:
    if value != value:  # NaN
        return low
    return low if value < low else high if value > high else value


# --------------------------------------------------------------------------- #
# Knob
# --------------------------------------------------------------------------- #


class Knob(QWidget):
    """A rotary control inspired by hardware EQ pots.

    Vertical drag (or the mouse wheel) changes the value; hold ``Shift`` for
    fine adjustment and double-click to return to ``default_value``.
    """

    valueChanged = Signal(float)

    #: Sweep of the knob in degrees (from lower left, clockwise, to lower right).
    SWEEP = 270.0
    START_ANGLE = 225.0
    #: Pixels of vertical drag that cover the whole range.
    DRAG_SPAN = 180.0

    def __init__(
        self,
        label: str,
        minimum: float,
        maximum: float,
        value: float,
        suffix: str = "",
        decimals: int = 1,
        default_value: float | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._label = label
        self._minimum = float(minimum)
        self._maximum = float(maximum) if maximum != minimum else float(minimum) + 1.0
        self._suffix = suffix
        self._decimals = max(0, int(decimals))
        self._default = float(default_value) if default_value is not None else 0.0
        self._value = _clamp(float(value), self._minimum, self._maximum)
        self._dragging = False
        self._drag_origin = 0.0
        self._drag_value = self._value
        self._hover = False
        self._formatter: Callable[[float], str] | None = None

        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    # -- value API --------------------------------------------------------- #
    def value(self) -> float:
        return self._value

    def set_value(self, value: float, emit: bool = False) -> None:
        new_value = _clamp(float(value), self._minimum, self._maximum)
        changed = new_value != self._value
        self._value = new_value
        if changed:
            self.update()
        if emit and changed:
            self.valueChanged.emit(self._value)

    def set_suffix(self, suffix: str) -> None:
        self._suffix = suffix
        self.update()

    def set_range(self, minimum: float, maximum: float) -> None:
        self._minimum = float(minimum)
        self._maximum = float(maximum) if maximum != minimum else float(minimum) + 1.0
        self.set_value(self._value, emit=False)
        self.update()

    def set_label(self, label: str) -> None:
        self._label = label
        self.update()

    def set_value_formatter(self, formatter: Callable[[float], str] | None) -> None:
        """Render the readout through *formatter* instead of ``value + suffix``

        Used for controls whose knob position is not their real value, such as
        a logarithmic frequency or Q control.
        """
        self._formatter = formatter
        self.update()

    def _fraction(self) -> float:
        span = self._maximum - self._minimum
        if span <= 0.0:
            return 0.0
        return _clamp((self._value - self._minimum) / span, 0.0, 1.0)

    def _angle_for(self, fraction: float) -> float:
        return self.START_ANGLE - self.SWEEP * fraction

    # -- geometry ---------------------------------------------------------- #
    def sizeHint(self) -> QSize:
        return QSize(72, 84)

    def minimumSizeHint(self) -> QSize:
        return QSize(52, 64)

    # -- interaction ------------------------------------------------------- #
    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_origin = event.position().y()
            self._drag_value = self._value
            self.setCursor(Qt.CursorShape.SizeVerCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if not self._dragging:
            super().mouseMoveEvent(event)
            return
        delta = self._drag_origin - event.position().y()
        span = self._maximum - self._minimum
        scale = 0.2 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1.0
        self.set_value(self._drag_value + delta * span / self.DRAG_SPAN * scale, emit=True)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.set_value(self._default, emit=True)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event) -> None:
        steps = event.angleDelta().y() / 120.0
        if steps:
            span = self._maximum - self._minimum
            scale = 0.2 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1.0
            self.set_value(self._value + steps * span / 40.0 * scale, emit=True)
            event.accept()
            return
        super().wheelEvent(event)

    def keyPressEvent(self, event) -> None:
        step = (self._maximum - self._minimum) / 100.0
        key = event.key()
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Right):
            self.set_value(self._value + step, emit=True)
            event.accept()
            return
        if key in (Qt.Key.Key_Down, Qt.Key.Key_Left):
            self.set_value(self._value - step, emit=True)
            event.accept()
            return
        if key == Qt.Key.Key_Home:
            self.set_value(self._default, emit=True)
            event.accept()
            return
        super().keyPressEvent(event)

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    # -- painting ---------------------------------------------------------- #
    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setOpacity(1.0 if self.isEnabled() else 0.42)

        rect = QRectF(self.rect())
        label_height = 15.0
        readout_height = 16.0
        available = max(16.0, rect.height() - label_height - readout_height)
        diameter = max(8.0, min(rect.width() - 6.0, available))
        radius = diameter / 2.0
        cx = rect.center().x() + 0.5
        cy = label_height + available / 2.0

        # label
        painter.setFont(_ui_font(7.5, bold=True))
        painter.setPen(qcolor("text_dim"))
        painter.drawText(
            QRectF(0.0, 0.0, rect.width(), label_height),
            int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
            self._label.upper(),
        )

        # brushed metal disc
        disc = QRectF(cx - radius, cy - radius, diameter, diameter)
        body = QRadialGradient(QPointF(cx - radius * 0.32, cy - radius * 0.38), radius * 1.5)
        body.setColorAt(0.0, qcolor("surface_high"))
        body.setColorAt(0.55, qcolor("surface_alt"))
        body.setColorAt(1.0, qcolor("bg"))
        painter.setBrush(body)
        painter.setPen(QPen(qcolor("border_strong"), 1.4))
        painter.drawEllipse(disc)

        inner = disc.adjusted(radius * 0.18, radius * 0.18, -radius * 0.18, -radius * 0.18)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(qcolor("border", 150), 1.0))
        painter.drawEllipse(inner)

        # tick marks
        tick_outer = radius - 2.5
        tick_inner = radius - 6.5
        for index in range(11):
            fraction = index / 10.0
            angle = math.radians(self._angle_for(fraction))
            major = index % 5 == 0
            start_r = tick_inner - (2.0 if major else 0.0)
            pen = QPen(qcolor("text_faint" if major else "border_strong"), 1.6 if major else 1.0)
            painter.setPen(pen)
            painter.drawLine(
                QPointF(cx + math.cos(angle) * start_r, cy - math.sin(angle) * start_r),
                QPointF(cx + math.cos(angle) * tick_outer, cy - math.sin(angle) * tick_outer),
            )

        # copper value arc
        arc_rect = QRectF(
            cx - radius + 4.0, cy - radius + 4.0, (radius - 4.0) * 2.0, (radius - 4.0) * 2.0
        )
        painter.setBrush(Qt.BrushStyle.NoBrush)
        track_pen = QPen(qcolor("border", 190), 3.0)
        track_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(track_pen)
        painter.drawArc(arc_rect, int(self.START_ANGLE * 16), int(-self.SWEEP * 16))
        fraction = self._fraction()
        if fraction > 0.001:
            value_pen = QPen(qcolor("accent"), 3.0)
            value_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(value_pen)
            painter.drawArc(arc_rect, int(self.START_ANGLE * 16), int(-self.SWEEP * fraction * 16))

        # pointer
        angle = math.radians(self._angle_for(fraction))
        pointer_color = "accent_bright" if (self._hover or self._dragging) else "text"
        tip = radius * (0.66 if self._hover else 0.62)
        pointer_pen = QPen(qcolor(pointer_color), 2.6)
        pointer_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pointer_pen)
        painter.drawLine(
            QPointF(cx + math.cos(angle) * radius * 0.24, cy - math.sin(angle) * radius * 0.24),
            QPointF(cx + math.cos(angle) * tip, cy - math.sin(angle) * tip),
        )
        painter.setBrush(qcolor("accent_bright"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(cx, cy), 2.2, 2.2)

        # focus ring
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(qcolor("accent", 120), 1.0, Qt.PenStyle.DotLine))
            painter.drawEllipse(disc.adjusted(-2.0, -2.0, 2.0, 2.0))

        # readout
        painter.setFont(mono_font(8.5, bold=False))
        painter.setPen(qcolor("accent_bright"))
        text = (
            self._formatter(self._value)
            if self._formatter is not None
            else f"{self._value:.{self._decimals}f}{self._suffix}"
        )
        painter.drawText(
            QRectF(0.0, rect.height() - readout_height, rect.width(), readout_height),
            int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
            text,
        )
        painter.end()


# --------------------------------------------------------------------------- #
# Toggle switch
# --------------------------------------------------------------------------- #


class ToggleSwitch(QAbstractButton):
    """A small mechanical toggle with an animated lever."""

    TRACK_WIDTH = 40.0
    TRACK_HEIGHT = 20.0
    LEVER_RADIUS = 7.5
    ANIMATION_MS = 120

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setText(text)
        self._position = 1.0 if self.isChecked() else 0.0
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(self.ANIMATION_MS)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._on_animated)
        self.toggled.connect(self._animate_to)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    # -- API --------------------------------------------------------------- #
    def setChecked(self, checked: bool) -> None:
        """Sync the lever even when the caller blocks ``toggled``.

        Programmatic state sync (preset load, device switch) blocks signals so
        slots do not re-enter; that also suppresses the animation hook, which
        used to leave the lever drawn in the old position.
        """
        was_blocked = self.signalsBlocked()
        super().setChecked(checked)
        if was_blocked:
            self._animation.stop()
            self._position = 1.0 if checked else 0.0
            self.update()

    # -- animation --------------------------------------------------------- #
    def _on_animated(self, value: object) -> None:
        try:
            self._position = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):  # pragma: no cover - defensive
            return
        self.update()

    def _animate_to(self, checked: bool) -> None:
        self._animation.stop()
        target = 1.0 if checked else 0.0
        if not self.isVisible():
            # Programmatic setup (preset load, startup) should not flicker.
            self._position = target
            self.update()
            return
        self._animation.setStartValue(self._position)
        self._animation.setEndValue(target)
        self._animation.start()

    # -- geometry ---------------------------------------------------------- #
    def sizeHint(self) -> QSize:
        width = int(self.TRACK_WIDTH) + 6
        text = self.text()
        if text:
            metrics = QFontMetrics(_ui_font(9.0))
            width += 8 + metrics.horizontalAdvance(text)
        return QSize(max(width, 46), 24)

    def minimumSizeHint(self) -> QSize:
        return QSize(46, 24)

    # -- painting ---------------------------------------------------------- #
    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setOpacity(1.0 if self.isEnabled() else 0.45)

        height = float(self.height())
        top = (height - self.TRACK_HEIGHT) / 2.0
        track = QRectF(0.5, top + 0.5, self.TRACK_WIDTH - 1.0, self.TRACK_HEIGHT - 1.0)

        # interpolation between "off" and "on" track colours
        position = _clamp(self._position, 0.0, 1.0)
        off = qcolor("surface_high")
        on = qcolor("accent_dim")
        mix = QColor(
            int(off.red() + (on.red() - off.red()) * position),
            int(off.green() + (on.green() - off.green()) * position),
            int(off.blue() + (on.blue() - off.blue()) * position),
        )
        painter.setBrush(mix)
        border = qcolor("accent") if position > 0.5 else qcolor("border_strong")
        painter.setPen(QPen(border, 1.2))
        painter.drawRoundedRect(track, self.TRACK_HEIGHT / 2.0, self.TRACK_HEIGHT / 2.0)

        # lever
        travel = self.TRACK_WIDTH - 2.0 * (self.LEVER_RADIUS + 2.0)
        cx = 2.0 + self.LEVER_RADIUS + travel * position
        cy = top + self.TRACK_HEIGHT / 2.0
        gradient = QRadialGradient(QPointF(cx - 2.0, cy - 2.5), self.LEVER_RADIUS * 2.0)
        gradient.setColorAt(0.0, qcolor("text"))
        gradient.setColorAt(0.55, qcolor("band"))
        gradient.setColorAt(1.0, qcolor("surface_high"))
        painter.setBrush(gradient)
        painter.setPen(QPen(qcolor("bg"), 1.0))
        painter.drawEllipse(QPointF(cx, cy), self.LEVER_RADIUS, self.LEVER_RADIUS)

        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(qcolor("accent", 140), 1.0, Qt.PenStyle.DotLine))
            painter.drawRoundedRect(track.adjusted(-3.0, -3.0, 3.0, 3.0), 13.0, 13.0)

        text = self.text()
        if text:
            painter.setFont(_ui_font(9.0, bold=position > 0.5))
            painter.setPen(qcolor("text" if position > 0.5 else "text_dim"))
            painter.drawText(
                QRectF(self.TRACK_WIDTH + 8.0, 0.0, self.width() - self.TRACK_WIDTH - 8.0, height),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                text,
            )
        painter.end()


# --------------------------------------------------------------------------- #
# Segmented control
# --------------------------------------------------------------------------- #


class SegmentedControl(QWidget):
    """A compact row of mutually exclusive segments (hardware-style tabs)."""

    changed = Signal(str)
    HEIGHT = 28

    def __init__(self, options: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._options: list[str] = list(options) or [""]
        self._index = 0
        self._hover = -1
        self.setFixedHeight(self.HEIGHT)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    # -- API --------------------------------------------------------------- #
    def set_options(self, options: list[str]) -> None:
        current = self.current_text()
        self._options = list(options) or [""]
        self._index = self._options.index(current) if current in self._options else 0
        self.updateGeometry()
        self.update()

    def current_text(self) -> str:
        return self._options[self._index]

    def index(self) -> int:
        return self._index

    def set_current(self, text: str, emit: bool = False) -> None:
        if text not in self._options:
            return
        index = self._options.index(text)
        if index != self._index:
            self._index = index
            self.update()
        if emit:
            self.changed.emit(self.current_text())

    # -- geometry ---------------------------------------------------------- #
    def sizeHint(self) -> QSize:
        metrics = QFontMetrics(_ui_font(9.0, bold=True))
        width = 0
        for option in self._options:
            width += metrics.horizontalAdvance(option.upper()) + 26
        return QSize(max(width + 8, 90), self.HEIGHT)

    def minimumSizeHint(self) -> QSize:
        return QSize(90, self.HEIGHT)

    def _index_at(self, x: float) -> int:
        count = len(self._options)
        width = max(self.width() - 4.0, 1.0) / count
        return int(_clamp((x - 2.0) // width, 0, count - 1))

    # -- interaction ------------------------------------------------------- #
    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            index = self._index_at(event.position().x())
            if index != self._index:
                self._index = index
                self.update()
                self.changed.emit(self.current_text())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        index = self._index_at(event.position().x())
        if index != self._hover:
            self._hover = index
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = -1
        self.update()
        super().leaveEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            step = 1 if event.key() == Qt.Key.Key_Right else -1
            index = int(_clamp(self._index + step, 0, len(self._options) - 1))
            if index != self._index:
                self._index = index
                self.update()
                self.changed.emit(self.current_text())
            event.accept()
            return
        super().keyPressEvent(event)

    # -- painting ---------------------------------------------------------- #
    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setOpacity(1.0 if self.isEnabled() else 0.45)

        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setBrush(qcolor("surface_alt"))
        painter.setPen(QPen(qcolor("border"), 1.0))
        painter.drawRoundedRect(rect, 6.0, 6.0)

        count = len(self._options)
        segment_width = rect.width() / count
        font = _ui_font(8.5, bold=True)
        painter.setFont(font)
        metrics = QFontMetrics(font)

        for index, option in enumerate(self._options):
            segment = QRectF(
                rect.left() + index * segment_width + 2.0,
                rect.top() + 2.0,
                segment_width - 4.0,
                rect.height() - 4.0,
            )
            if index == self._index:
                painter.setBrush(qcolor("accent_dim"))
                painter.setPen(QPen(qcolor("accent"), 1.0))
                painter.drawRoundedRect(segment, 4.5, 4.5)
                painter.setPen(qcolor("text"))
            elif index == self._hover:
                painter.setBrush(qcolor("surface_high"))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRoundedRect(segment, 4.5, 4.5)
                painter.setPen(qcolor("text"))
            else:
                painter.setPen(qcolor("text_dim"))

            label = metrics.elidedText(option.upper(), Qt.TextElideMode.ElideRight, int(segment.width()) - 8)
            painter.drawText(segment, int(Qt.AlignmentFlag.AlignCenter), label)

        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(qcolor("accent", 120), 1.0, Qt.PenStyle.DotLine))
            painter.drawRoundedRect(rect, 6.0, 6.0)
        painter.end()


# --------------------------------------------------------------------------- #
# Stereo level meter
# --------------------------------------------------------------------------- #


class StereoMeter(QWidget):
    """Two channel peak/RMS meter with peak-hold ticks and latching clip LEDs."""

    MIN_DB = -60.0
    HOLD_SECONDS = 1.2
    CLIP_SECONDS = 2.0
    FALL_DB_PER_SECOND = 20.0
    CLIP_DB = -0.05

    def __init__(self, title: str = "OUT", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._title = title
        self._vertical = False
        self._rms = [self.MIN_DB, self.MIN_DB]
        self._peak = [self.MIN_DB, self.MIN_DB]
        self._hold = [self.MIN_DB, self.MIN_DB]
        self._hold_until = [0.0, 0.0]
        self._clip = [False, False]
        self._clip_since = [0.0, 0.0]
        # configurable fall timings; the class constants stay the defaults
        self._fall_rate = float(self.FALL_DB_PER_SECOND)
        self._hold_seconds = float(self.HOLD_SECONDS)
        self._clip_seconds = float(self.CLIP_SECONDS)
        self._clock = QElapsedTimer()
        self._clock.start()
        self._last_update = 0.0
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumSize(96, 44)

    # -- API --------------------------------------------------------------- #
    def set_levels(
        self,
        rms_l: float,
        rms_r: float,
        peak_l: float,
        peak_r: float,
    ) -> None:
        """Feed new levels in dBFS.  ``-inf``/``NaN``/``None`` count as silence."""
        now = self._clock.elapsed() / 1000.0
        delta = max(0.0, now - self._last_update)
        self._last_update = now
        for index, (rms, peak) in enumerate(((rms_l, peak_l), (rms_r, peak_r))):
            rms_db = self._sanitise(rms)
            peak_db = self._sanitise(peak)
            self._rms[index] = rms_db
            self._peak[index] = peak_db
            if peak_db >= self._hold[index]:
                self._hold[index] = peak_db
                self._hold_until[index] = now + self._hold_seconds
            elif now > self._hold_until[index]:
                self._hold[index] = max(peak_db, self._hold[index] - self._fall_rate * delta)
            if peak_db >= self.CLIP_DB:
                self._clip[index] = True
                self._clip_since[index] = now
            elif self._clip[index] and now - self._clip_since[index] > self._clip_seconds:
                self._clip[index] = False
        self.update()

    # -- tuning ------------------------------------------------------------ #
    def set_decay(self, db_per_second: float) -> None:
        """How fast the peak-hold marker falls (dB per second)."""
        self._fall_rate = _clamp(float(db_per_second), 1.0, 200.0)

    def set_hold_seconds(self, seconds: float) -> None:
        """How long a peak stays pinned before it starts falling."""
        self._hold_seconds = _clamp(float(seconds), 0.0, 10.0)

    def set_clip_hold(self, seconds: float) -> None:
        """How long the clip LED latches after an over."""
        self._clip_seconds = _clamp(float(seconds), 0.2, 10.0)

    def reset_hold(self) -> None:
        """Drop the hold markers back to the current RMS level."""
        self._hold = list(self._rms)
        self._hold_until = [0.0, 0.0]
        self.update()

    def levels(self) -> tuple[tuple[float, float], tuple[float, float]]:
        """``((rms_l, rms_r), (peak_l, peak_r))`` in dBFS."""
        return (self._rms[0], self._rms[1]), (self._peak[0], self._peak[1])

    def hold_levels(self) -> tuple[float, float]:
        """Current peak-hold marker per channel, in dBFS."""
        return self._hold[0], self._hold[1]

    def set_orientation(self, vertical: bool) -> None:
        self._vertical = bool(vertical)
        self.updateGeometry()
        self.update()

    def reset_clip(self) -> None:
        self._clip = [False, False]
        self._clip_since = [0.0, 0.0]
        self.update()

    def has_clipped(self) -> bool:
        return any(self._clip)

    def set_title(self, title: str) -> None:
        self._title = title
        self.update()

    # -- helpers ----------------------------------------------------------- #
    def _sanitise(self, value: float | None) -> float:
        try:
            number = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return self.MIN_DB
        if number != number or number in (float("-inf"), float("inf")):
            return self.MIN_DB
        return _clamp(number, self.MIN_DB, 0.0)

    def _fraction(self, db: float) -> float:
        return _clamp((db - self.MIN_DB) / (0.0 - self.MIN_DB), 0.0, 1.0)

    def sizeHint(self) -> QSize:
        return QSize(66, 160) if self._vertical else QSize(168, 62)

    def minimumSizeHint(self) -> QSize:
        return QSize(60, 120) if self._vertical else QSize(120, 44)

    # -- painting ---------------------------------------------------------- #
    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setOpacity(1.0 if self.isEnabled() else 0.55)

        if self._vertical:
            self._paint_vertical(painter)
        else:
            self._paint_horizontal(painter)
        painter.end()

    def _clip_led(self, painter: QPainter, centre: QPointF) -> None:
        if self._clip[0] or self._clip[1]:
            painter.setBrush(qcolor("danger"))
            painter.setPen(QPen(qcolor("danger"), 1.0))
            painter.drawEllipse(centre, 3.4, 3.4)
        else:
            painter.setBrush(qcolor("surface_high"))
            painter.setPen(QPen(qcolor("border_strong"), 1.0))
            painter.drawEllipse(centre, 3.0, 3.0)

    def _bar_gradient(self, rect: QRectF, vertical: bool) -> QLinearGradient:
        if vertical:
            gradient = QLinearGradient(rect.left(), rect.bottom(), rect.left(), rect.top())
        else:
            gradient = QLinearGradient(rect.left(), rect.top(), rect.right(), rect.top())
        gradient.setColorAt(0.0, qcolor("ok"))
        gradient.setColorAt(0.72, qcolor("warn"))
        gradient.setColorAt(1.0, qcolor("danger"))
        return gradient

    def _paint_horizontal(self, painter: QPainter) -> None:
        width = float(self.width())
        height = float(self.height())
        painter.setFont(_ui_font(7.5, bold=True))
        painter.setPen(qcolor("text_faint"))
        painter.drawText(
            QRectF(0.0, 0.0, 60.0, 13.0),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            self._title.upper(),
        )
        self._clip_led(painter, QPointF(width - 6.0, 6.5))

        top = 15.0
        row_height = max(10.0, (height - top) / 2.0)
        painter.setFont(mono_font(7.5))
        for index in range(2):
            y = top + index * row_height
            painter.setPen(qcolor("text_dim"))
            painter.setFont(_ui_font(7.5, bold=True))
            painter.drawText(
                QRectF(0.0, y, 12.0, row_height),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                "LR"[index],
            )

            bar_x = 13.0
            bar_width = max(10.0, width - bar_x - 44.0)
            bar = QRectF(bar_x, y + row_height * 0.2, bar_width, row_height * 0.6)

            painter.setBrush(qcolor("surface_high"))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(bar, 2.0, 2.0)

            rms_fraction = self._fraction(self._rms[index])
            if rms_fraction > 0.001:
                fill = QRectF(bar.left(), bar.top(), bar.width() * rms_fraction, bar.height())
                painter.setBrush(self._bar_gradient(bar, vertical=False))
                painter.drawRoundedRect(fill, 2.0, 2.0)

            peak_x = bar.left() + bar.width() * self._fraction(self._peak[index])
            painter.setPen(QPen(qcolor("text", 210), 1.0))
            painter.drawLine(QPointF(peak_x, bar.top()), QPointF(peak_x, bar.bottom()))

            hold_x = bar.left() + bar.width() * self._fraction(self._hold[index])
            if self._hold[index] > self.MIN_DB + 0.5:
                painter.setPen(QPen(qcolor("accent_bright"), 2.0))
                painter.drawLine(
                    QPointF(hold_x, bar.top() - 1.0), QPointF(hold_x, bar.bottom() + 1.0)
                )

            painter.setPen(qcolor("text_dim" if not self._clip[index] else "danger"))
            painter.setFont(mono_font(7.5))
            readout = "--" if self._rms[index] <= self.MIN_DB + 0.05 else f"{self._rms[index]:5.1f}"
            painter.drawText(
                QRectF(width - 42.0, y, 42.0, row_height),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                readout,
            )

    def _paint_vertical(self, painter: QPainter) -> None:
        width = float(self.width())
        height = float(self.height())
        painter.setFont(_ui_font(7.5, bold=True))
        painter.setPen(qcolor("text_faint"))
        painter.drawText(
            QRectF(0.0, 0.0, width - 10.0, 12.0),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            self._title.upper(),
        )
        self._clip_led(painter, QPointF(width - 6.0, 6.0))

        top = 14.0
        readout_height = 13.0
        bar_bottom = height - readout_height
        column_width = width / 2.0

        for index in range(2):
            left = index * column_width + 4.0
            bar = QRectF(left, top, column_width - 12.0, max(8.0, bar_bottom - top))

            painter.setBrush(qcolor("surface_high"))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(bar, 2.0, 2.0)

            rms_fraction = self._fraction(self._rms[index])
            if rms_fraction > 0.001:
                fill_height = bar.height() * rms_fraction
                fill = QRectF(bar.left(), bar.bottom() - fill_height, bar.width(), fill_height)
                painter.setBrush(self._bar_gradient(bar, vertical=True))
                painter.drawRoundedRect(fill, 2.0, 2.0)

            peak_y = bar.bottom() - bar.height() * self._fraction(self._peak[index])
            painter.setPen(QPen(qcolor("text", 210), 1.0))
            painter.drawLine(QPointF(bar.left(), peak_y), QPointF(bar.right(), peak_y))

            if self._hold[index] > self.MIN_DB + 0.5:
                hold_y = bar.bottom() - bar.height() * self._fraction(self._hold[index])
                painter.setPen(QPen(qcolor("accent_bright"), 2.0))
                painter.drawLine(QPointF(bar.left(), hold_y), QPointF(bar.right(), hold_y))

            painter.setPen(qcolor("text_dim"))
            painter.setFont(_ui_font(7.5, bold=True))
            painter.drawText(
                QRectF(left, bar_bottom, bar.width(), readout_height),
                int(Qt.AlignmentFlag.AlignCenter),
                "LR"[index],
            )


# --------------------------------------------------------------------------- #
# LED, cards, buttons
# --------------------------------------------------------------------------- #


class GainReductionMeter(QWidget):
    """Horizontal limiter gain-reduction bar (0 to -24 dB).

    ``set_reduction()`` takes the limiter's gain change in dB, i.e. ``0.0``
    when the signal passes untouched and a negative value while it is being
    pulled down.  The bar fills towards the right as more reduction is applied
    and shows the current amount as text.
    """

    MAX_REDUCTION = 24.0

    def __init__(self, title: str = "GR", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._title = title
        self._reduction = 0.0
        self.setMinimumSize(120, 26)
        self.setMaximumHeight(34)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    # -- API --------------------------------------------------------------- #
    def set_reduction(self, db: float) -> None:
        try:
            value = float(db)
        except (TypeError, ValueError):
            value = 0.0
        if value != value:  # NaN
            value = 0.0
        self._reduction = _clamp(value, -self.MAX_REDUCTION, 0.0)
        self.update()

    def reduction(self) -> float:
        """Current gain change in dB (negative while the limiter is working)."""
        return self._reduction

    def reset(self) -> None:
        self.set_reduction(0.0)

    def set_title(self, title: str) -> None:
        self._title = title
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(180, 30)

    # -- painting ---------------------------------------------------------- #
    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setOpacity(1.0 if self.isEnabled() else 0.5)

        rect = QRectF(self.rect())
        painter.setFont(_ui_font(7.5, bold=True))
        painter.setPen(qcolor("text_faint"))
        painter.drawText(
            QRectF(0.0, 0.0, 24.0, rect.height()),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            self._title.upper(),
        )

        bar = QRectF(26.0, rect.height() / 2.0 - 4.0, max(20.0, rect.width() - 78.0), 8.0)
        painter.setBrush(qcolor("surface_high"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(bar, 4.0, 4.0)

        fraction = _clamp(-self._reduction / self.MAX_REDUCTION, 0.0, 1.0)
        if fraction > 0.002:
            fill = QRectF(bar.left(), bar.top(), bar.width() * fraction, bar.height())
            gradient = QLinearGradient(bar.left(), bar.top(), bar.right(), bar.top())
            gradient.setColorAt(0.0, qcolor("ok"))
            gradient.setColorAt(0.6, qcolor("warn"))
            gradient.setColorAt(1.0, qcolor("accent_bright"))
            painter.setBrush(gradient)
            painter.drawRoundedRect(fill, 4.0, 4.0)

        # -3 / -6 / -12 dB reference ticks
        painter.setPen(QPen(qcolor("border_strong"), 1.0))
        for mark in (3.0, 6.0, 12.0):
            x = bar.left() + bar.width() * (mark / self.MAX_REDUCTION)
            painter.drawLine(QPointF(x, bar.top() - 2.0), QPointF(x, bar.bottom() + 2.0))

        painter.setFont(mono_font(7.5))
        painter.setPen(qcolor("text_dim") if self._reduction > -0.05 else qcolor("accent_bright"))
        text = f"{self._reduction:5.1f} dB" if self._reduction < -0.05 else "  0.0 dB"
        painter.drawText(
            QRectF(rect.width() - 50.0, 0.0, 50.0, rect.height()),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            text,
        )
        painter.end()


class Led(QWidget):
    """A tiny status LED with a soft glow when lit."""

    def __init__(self, color_name: str = "ok", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color_name = color_name
        self._on = False
        self.setFixedSize(10, 10)

    def set_on(self, on: bool) -> None:
        if bool(on) != self._on:
            self._on = bool(on)
            self.update()

    def is_on(self) -> bool:
        return self._on

    def set_color(self, color_name: str) -> None:
        self._color_name = color_name
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(10, 10)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        centre = QPointF(self.width() / 2.0, self.height() / 2.0)
        if self._on:
            glow = QRadialGradient(centre, 5.0)
            lit = qcolor(self._color_name)
            glow.setColorAt(0.0, lit)
            glow.setColorAt(0.45, QColor(lit.red(), lit.green(), lit.blue(), 90))
            glow.setColorAt(1.0, QColor(lit.red(), lit.green(), lit.blue(), 0))
            painter.setBrush(glow)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(centre, 5.0, 5.0)
            painter.setBrush(lit)
            painter.drawEllipse(centre, 2.6, 2.6)
        else:
            painter.setBrush(qcolor("surface_high"))
            painter.setPen(QPen(qcolor("border_strong"), 1.0))
            painter.drawEllipse(centre, 2.6, 2.6)
        painter.end()


class SectionCard(QFrame):
    """A titled card container used for each control cluster."""

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(14, 12, 14, 14)
        self._outer.setSpacing(8)

        self._title = QLabel(title.upper(), self)
        self._title.setObjectName("CardTitle")
        self._outer.addWidget(self._title)

        self._subtitle: QLabel | None = None

        self._body = QWidget(self)
        self._body.setStyleSheet("background: transparent;")
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(0, 0, 0, 0)
        self._body_layout.setSpacing(8)
        self._outer.addWidget(self._body, 1)

    def body_layout(self) -> QVBoxLayout:
        return self._body_layout

    def set_subtitle(self, text: str) -> None:
        if self._subtitle is None:
            self._subtitle = QLabel(text, self)
            self._subtitle.setObjectName("Dim")
            self._subtitle.setWordWrap(True)
            self._outer.insertWidget(1, self._subtitle)
        else:
            self._subtitle.setText(text)

    def title(self) -> str:
        return self._title.text()


class IconButton(QToolButton):
    """A compact flat button for toolbar-style actions."""

    def __init__(
        self,
        text: str,
        tooltip: str = "",
        checkable: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setText(text)
        self.setToolTip(tooltip or text)
        self.setCheckable(checkable)
        self.setAutoRaise(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setObjectName("Primary" if checkable and self.isChecked() else "Ghost")
        self.setStyleSheet(
            f"""
            QToolButton {{
                background: transparent;
                border: 1px solid transparent;
                border-radius: 5px;
                color: {COLORS["text_dim"]};
                padding: 4px 9px;
                font-size: 9pt;
            }}
            QToolButton:hover {{
                color: {COLORS["text"]};
                border-color: {COLORS["border"]};
            }}
            QToolButton:checked {{
                color: {COLORS["accent_bright"]};
                border-color: {COLORS["accent"]};
                background: {COLORS["surface_alt"]};
            }}
            QToolButton:disabled {{
                color: {COLORS["text_faint"]};
            }}
            """
        )
        self.toggled.connect(self._sync_object_name)

    def _sync_object_name(self, checked: bool) -> None:
        self.setObjectName("Primary" if checked else "Ghost")
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()


class ValueDisplay(QLabel):
    """A monospaced accent readout (frequency, gain, preset name ...)."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("Readout")
        self.setFont(mono_font(9.0))
        self.setStyleSheet(f"color: {COLORS['accent_bright']}; background: transparent;")

    def set_value(self, text: str) -> None:
        self.setText(text)


__all__ = [
    "GainReductionMeter",
    "IconButton",
    "Knob",
    "Led",
    "SectionCard",
    "SegmentedControl",
    "StereoMeter",
    "ToggleSwitch",
    "ValueDisplay",
    "mono_font",
]
