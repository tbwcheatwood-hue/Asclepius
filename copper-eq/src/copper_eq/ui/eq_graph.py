"""Interactive frequency-response canvas for Copper EQ.

The widget plots the analytical magnitude response of the current
:class:`~copper_eq.model.EQState` on a logarithmic frequency axis, overlays a
pre/post FFT spectrum, and lets the user drag one node per band.

Mouse handling lives on a locked :class:`pyqtgraph.ViewBox` subclass so that
band dragging always wins over pyqtgraph's own pan/zoom (which is disabled:
the axes are fixed at 20 Hz .. 20 kHz and -24 .. +24 dB).

Signals
-------
bandMoved(id, freq, gain)   emitted continuously while a node is dragged
bandQChanged(id, q)         emitted when the wheel is used over a node
bandSelected(id)            emitted with "" when empty space is clicked
bandContextMenu(id, point)  right click on a node, with a global QPoint
bandAddRequested(freq, gain) double click on empty graph space
bandRemoveRequested(id)     double click on an existing node
bandSoloChanged(id, active) ``Alt`` + drag: temporary solo, ``("", False)`` on release

Analysis overlays
-----------------
The RTA can be tilted (0 / 3.0 / 4.5 dB per octave) and keeps an optional
peak-hold trace that decays at :data:`HOLD_DECAY_DB_PER_SECOND`.  The composite
phase (degrees) and group delay (ms) of the current curve can be drawn on the
right axis; only one scale is labelled at a time, so the dB axis stays clean.
"""

from __future__ import annotations

import math
import time
from typing import Any

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QPoint, QPointF, Qt, Signal
from PySide6.QtWidgets import QButtonGroup, QHBoxLayout, QLabel, QPushButton, QWidget

from ..dsp.biquad import combined_response_db, group_delay_ms, phase_response_deg
from ..model import (
    FREQ_MAX,
    FREQ_MIN,
    GAIN_MAX,
    GAIN_MIN,
    Q_MAX,
    Q_MIN,
    TARGET_ALL,
    Band,
    EQState,
    channels_for_target,
    clamp,
    normalize_target,
    snap_frequency,
)
from .theme import COLORS, qcolor

pg.setConfigOptions(antialias=True)

__all__ = ["EQGraphCanvas"]

LOG_MIN = math.log10(FREQ_MIN)
LOG_MAX = math.log10(FREQ_MAX)
CURVE_POINTS = 1200

TICK_FREQS: tuple[float, ...] = (20.0, 50.0, 100.0, 200.0, 500.0, 1000.0, 2000.0, 5000.0, 10_000.0, 20_000.0)
TICK_LABELS: tuple[str, ...] = ("20", "50", "100", "200", "500", "1k", "2k", "5k", "10k", "20k")
DB_TICKS: tuple[float, ...] = (-24.0, -18.0, -12.0, -6.0, 0.0, 6.0, 12.0, 18.0, 24.0)

HIT_RADIUS_PX = 14.0
X_PADDING = 0.035
Q_STEP = 1.15
#: Fine-tune factor applied to the wheel step while ``Shift`` is held.
Q_FINE_FACTOR = 4.0
#: dBFS value drawn at the bottom of the graph (0 dBFS is drawn at +24 dB).
SPECTRUM_DB_FLOOR = -84.0
#: Peak-hold fall-back speed in dB per second.
HOLD_DECAY_DB_PER_SECOND = 12.0
#: Frequency a spectral tilt pivots around, in Hz.
TILT_REFERENCE_HZ = 1000.0
#: Supported display tilts in dB per octave.
SPECTRUM_TILTS: tuple[float, ...] = (0.0, 3.0, 4.5)
#: Smallest group-delay scale (ms) so a flat curve does not blow up the axis.
GROUP_DELAY_MIN_SCALE_MS = 0.5
#: Curves drawn behind the active one, one colour per speaker group.
GHOST_COLORS: dict[str, str] = {
    TARGET_ALL: "#9AA6B2",
    "FRONTS": "#6FA8C8",
    "CENTER": "#D8B24A",
    "LFE": "#C46A6A",
    "SURROUNDS": "#8E7FC0",
}
#: Groups that get a selector pill (single channels are not offered as tags).
PILL_TARGETS: tuple[str, ...] = ("ALL", "FRONTS", "CENTER", "LFE", "SURROUNDS")
PILL_LABELS: dict[str, str] = {
    "ALL": "All",
    "FRONTS": "Fronts",
    "CENTER": "Center",
    "LFE": "LFE",
    "SURROUNDS": "Surrounds",
    "FL": "FL",
    "FR": "FR",
    "FC": "FC",
    "RL": "RL",
    "RR": "RR",
}


def _f2x(freq: float) -> float:
    return math.log10(clamp(float(freq), FREQ_MIN, FREQ_MAX))


def _x2f(x: float) -> float:
    return clamp(10.0 ** float(x), FREQ_MIN, FREQ_MAX)


def _freq_label(freq: float) -> str:
    nearest = min(range(len(TICK_FREQS)), key=lambda i: abs(math.log(TICK_FREQS[i] / max(freq, 1e-6))))
    return TICK_LABELS[nearest]


class _FreqAxis(pg.AxisItem):
    """Bottom axis: positions are ``log10(Hz)``, labels are engineering Hz."""

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("orientation", "bottom")
        super().__init__(**kwargs)

    def tickValues(self, minVal: float, maxVal: float, size: float) -> list[tuple[float, list[float]]]:
        values = [math.log10(freq) for freq in TICK_FREQS if minVal <= math.log10(freq) <= maxVal]
        return [(1.0, values)] if values else []

    def tickStrings(self, values: list[float], scale: float, spacing: float) -> list[str]:
        return [_freq_label(10.0**value) for value in values]


class _DbAxis(pg.AxisItem):
    """Left axis: fixed -24 .. +24 dB ticks every 6 dB."""

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("orientation", "left")
        super().__init__(**kwargs)

    def tickValues(self, minVal: float, maxVal: float, size: float) -> list[tuple[float, list[float]]]:
        values = [tick for tick in DB_TICKS if minVal <= tick <= maxVal]
        return [(6.0, values)] if values else []

    def tickStrings(self, values: list[float], scale: float, spacing: float) -> list[str]:
        labels = []
        for value in values:
            rounded = round(value)
            labels.append("0" if rounded == 0 else f"{rounded:+d}")
        return labels


class _OverlayAxis(pg.AxisItem):
    """Right axis that labels phase (degrees) or group delay (ms).

    It shares the left axis' coordinates, so its ticks are mapped back to
    degrees or milliseconds instead of dB.  Phase wins when both overlays are
    visible, because it is the one with the fixed scale.
    """

    def __init__(self, canvas: Any, **kwargs: Any) -> None:
        kwargs.setdefault("orientation", "right")
        super().__init__(**kwargs)
        self._canvas = canvas

    def tickValues(self, minVal: float, maxVal: float, size: float) -> list[tuple[float, list[float]]]:
        values = [tick for tick in DB_TICKS if minVal <= tick <= maxVal]
        return [(6.0, values)] if values else []

    def tickStrings(self, values: list[float], scale: float, spacing: float) -> list[str]:
        labels: list[str] = []
        canvas = self._canvas
        for value in values:
            if getattr(canvas, "_phase_visible", False):
                degrees = value / GAIN_MAX * 180.0
                labels.append(f"{degrees:+.0f}\u00b0" if degrees else "0")
            elif getattr(canvas, "_group_visible", False):
                millis = value / GAIN_MAX * max(getattr(canvas, "_gd_scale", 1.0), 0.1)
                labels.append(f"{millis:.1f}" if millis else "0")
            else:
                labels.append("")
        return labels


class _LockedViewBox(pg.ViewBox):
    """A ViewBox that never pans or zooms and forwards mouse input to the canvas."""

    def __init__(self, canvas: Any, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._canvas = canvas

    # -- helpers --------------------------------------------------------- #
    def _local_pos(self, event: Any) -> QPoint:
        position = event.position() if hasattr(event, "position") else event.pos()
        return QPoint(int(position.x()), int(position.y()))

    def _scene_pos(self, event: Any) -> QPointF:
        # QGraphicsSceneMouseEvent positions are already in scene space; the
        # widget-level QMouseEvent (hover) needs mapping through the view.
        scene_pos = getattr(event, "scenePos", None)
        if callable(scene_pos):
            return QPointF(scene_pos())
        return self.mapToScene(self._local_pos(event))

    def _global_pos(self, event: Any) -> QPoint:
        """Screen position of a press, for either event flavour.

        ``QGraphicsSceneMouseEvent`` exposes ``screenPos()``; only widget-level
        ``QMouseEvent`` has ``globalPosition()``/``globalPos()``.
        """
        screen_pos = getattr(event, "screenPos", None)
        if callable(screen_pos):
            point = screen_pos()
            return point.toPoint() if isinstance(point, QPointF) else QPoint(point)
        global_pos = getattr(event, "globalPosition", None)
        if callable(global_pos):
            return global_pos().toPoint()
        legacy_pos = getattr(event, "globalPos", None)
        if callable(legacy_pos):
            return QPoint(legacy_pos())
        return QPoint(0, 0)

    # -- events ---------------------------------------------------------- #
    def mousePressEvent(self, event: Any) -> None:
        global_pos = self._global_pos(event)
        modifiers = event.modifiers() if hasattr(event, "modifiers") else Qt.KeyboardModifier.NoModifier
        if self._canvas._handle_press(
            self._scene_pos(event), event.button(), global_pos, modifiers
        ):
            event.accept()
            return
        event.ignore()

    def mouseMoveEvent(self, event: Any) -> None:
        if self._canvas._handle_move(self._scene_pos(event)):
            event.accept()
            return
        event.ignore()

    def mouseDoubleClickEvent(self, event: Any) -> None:
        if self._canvas._handle_double_click(self._scene_pos(event)):
            event.accept()
            return
        event.ignore()

    def mouseReleaseEvent(self, event: Any) -> None:
        self._canvas._handle_release()
        event.accept()

    def wheelEvent(self, event: Any) -> None:
        delta = event.angleDelta().y() if hasattr(event, "angleDelta") else 0
        modifiers = event.modifiers() if hasattr(event, "modifiers") else Qt.KeyboardModifier.NoModifier
        if self._canvas._handle_wheel(self._scene_pos(event), delta, modifiers):
            event.accept()
            return
        event.ignore()

    def hoverEvent(self, event: Any) -> None:
        if not event.isExit():
            self._canvas._handle_hover(self._scene_pos(event))


class EQGraphCanvas(pg.PlotWidget):
    """The interactive EQ curve and spectrum canvas."""

    bandMoved = Signal(str, float, float)
    bandQChanged = Signal(str, float)
    bandSelected = Signal(str)
    bandContextMenu = Signal(str, object)
    bandAddRequested = Signal(float, float)
    bandRemoveRequested = Signal(str)
    bandSoloChanged = Signal(str, bool)
    #: The band target the user picked ("ALL", "FRONTS", ..., "FL".."RR").
    targetChanged = Signal(str)

    def __init__(self, parent: Any = None) -> None:
        self._state = EQState()
        freqs = np.logspace(LOG_MIN, LOG_MAX, CURVE_POINTS)
        self._freqs = freqs
        self._x = np.log10(freqs)
        self._selected_id = ""
        self._hover_id = ""
        self._drag_id = ""
        self._solo_id = ""
        self._drag_offset = QPointF(0.0, 0.0)
        self._spectrum_visible = True
        self._snap = False
        # -- 5.1 band targeting --------------------------------------- #
        self._target = TARGET_ALL
        self._target_buttons: dict[str, QPushButton] = {}
        self._ghost_items: list[pg.PlotDataItem] = []
        self._ghost_groups: list[str] = []
        # -- analysis overlay state ------------------------------------ #
        self._spectrum_tilt = 0.0
        self._peak_hold = True
        self._hold_stamp = 0.0
        self._hold_db: np.ndarray | None = None
        self._spectrum_x: np.ndarray | None = None
        self._spectrum_pre_db: np.ndarray | None = None
        self._spectrum_post_db: np.ndarray | None = None
        self._phase_visible = False
        self._group_visible = False
        self._gd_scale = GROUP_DELAY_MIN_SCALE_MS
        self._view = _LockedViewBox(self)
        super().__init__(parent=parent, viewBox=self._view, background=COLORS["bg"])

        self._configure_axes()
        self._build_items()
        self._build_readout()
        self._build_channel_bar()
        self.setMinimumHeight(260)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    # ------------------------------------------------------------------ #
    # construction
    # ------------------------------------------------------------------ #
    def _configure_axes(self) -> None:
        axis_pen = pg.mkPen(COLORS["axis"])
        self._overlay_axis = _OverlayAxis(
            self, pen=axis_pen, textPen=pg.mkPen(COLORS["text_dim"])
        )
        self.setAxisItems(
            {
                "bottom": _FreqAxis(pen=axis_pen, textPen=pg.mkPen(COLORS["text_dim"])),
                "left": _DbAxis(pen=axis_pen, textPen=pg.mkPen(COLORS["text_dim"])),
                "right": self._overlay_axis,
            }
        )
        for name in ("bottom", "left", "right"):
            axis = self.getAxis(name)
            axis.setStyle(tickLength=-5, tickTextOffset=6, autoExpandTextSpace=False)
        self.showAxis("right", False)
        self.showAxis("top", False)

        self.setMenuEnabled(False)
        self.setMouseEnabled(False, False)
        self.plotItem.hideButtons()
        self.plotItem.setMenuEnabled(False)
        self.plotItem.setMouseEnabled(False, False)
        self._view.setMouseEnabled(False, False)
        self._view.setLimits(
            xMin=LOG_MIN - X_PADDING,
            xMax=LOG_MAX + X_PADDING,
            yMin=GAIN_MIN,
            yMax=GAIN_MAX,
        )
        # a hair of horizontal padding keeps the 20 Hz / 20 kHz labels visible
        self._view.setRange(
            xRange=(LOG_MIN - X_PADDING, LOG_MAX + X_PADDING),
            yRange=(GAIN_MIN, GAIN_MAX),
            padding=0.0,
        )
        self._view.disableAutoRange()
        self.plotItem.layout.setContentsMargins(6, 6, 12, 6)

    def _build_items(self) -> None:
        grid_pen = pg.mkPen(COLORS["grid"], width=1)
        for freq in TICK_FREQS:
            line = pg.InfiniteLine(
                pos=math.log10(freq), angle=90, pen=grid_pen, movable=False
            )
            line.setZValue(-40)
            self.addItem(line, ignoreBounds=True)
        for db in DB_TICKS:
            pen = pg.mkPen(COLORS["grid_major"], width=1) if db == 0.0 else grid_pen
            line = pg.InfiniteLine(pos=db, angle=0, pen=pen, movable=False)
            line.setZValue(-40)
            self.addItem(line, ignoreBounds=True)

        self._spectrum_pre = pg.PlotDataItem(
            pen=pg.mkPen(qcolor("spectrum_pre", 220), width=1),
            fillLevel=GAIN_MIN,
            brush=pg.mkBrush(qcolor("spectrum_pre", 55)),
        )
        self._spectrum_post = pg.PlotDataItem(
            pen=pg.mkPen(qcolor("spectrum_post", 220), width=1),
            fillLevel=GAIN_MIN,
            brush=pg.mkBrush(qcolor("spectrum_post", 55)),
        )
        for item in (self._spectrum_pre, self._spectrum_post):
            item.setZValue(-20)
            self.addItem(item, ignoreBounds=True)

        self._curve = pg.PlotDataItem(
            pen=pg.mkPen(COLORS["curve"], width=2),
            fillLevel=GAIN_MIN,
            brush=pg.mkBrush(qcolor("curve_fill", 110)),
        )
        self._curve.setZValue(0)
        self.addItem(self._curve, ignoreBounds=True)

        self._curve_secondary = pg.PlotDataItem(
            pen=pg.mkPen(qcolor("curve", 130), width=1.5, style=Qt.PenStyle.DashLine),
        )
        self._curve_secondary.setZValue(0)
        self.addItem(self._curve_secondary, ignoreBounds=True)

        self._nodes_disabled = pg.ScatterPlotItem(
            size=12,
            symbol="o",
            pen=pg.mkPen(qcolor("text_faint", 200), width=1),
            brush=pg.mkBrush(0, 0, 0, 0),
        )
        self._nodes_disabled.setZValue(10)
        self.addItem(self._nodes_disabled, ignoreBounds=True)

        self._nodes = pg.ScatterPlotItem(
            size=12,
            symbol="o",
            pen=pg.mkPen(COLORS["border_strong"], width=1),
            brush=pg.mkBrush(COLORS["band"]),
        )
        self._nodes.setZValue(11)
        self.addItem(self._nodes, ignoreBounds=True)

        self._selection = pg.ScatterPlotItem(
            size=22,
            symbol="o",
            pen=pg.mkPen(COLORS["band_selected"], width=2),
            brush=pg.mkBrush(0, 0, 0, 0),
        )
        self._selection.setZValue(12)
        self.addItem(self._selection, ignoreBounds=True)

        self._solo_ring = pg.ScatterPlotItem(
            size=30,
            symbol="o",
            pen=pg.mkPen(qcolor("accent_bright", 230), width=2),
            brush=pg.mkBrush(0, 0, 0, 0),
        )
        self._solo_ring.setZValue(13)
        self.addItem(self._solo_ring, ignoreBounds=True)

        self._spectrum_hold = pg.PlotDataItem(
            pen=pg.mkPen(qcolor("text_faint", 200), width=1, style=Qt.PenStyle.DotLine),
        )
        self._spectrum_hold.setZValue(-19)
        self.addItem(self._spectrum_hold, ignoreBounds=True)

        self._phase_curve = pg.PlotDataItem(
            pen=pg.mkPen(qcolor("spectrum_pre", 210), width=1.4, style=Qt.PenStyle.DashLine)
        )
        self._phase_curve.setZValue(-5)
        self.addItem(self._phase_curve, ignoreBounds=True)
        self._phase_curve.setVisible(False)

        self._group_curve = pg.PlotDataItem(
            pen=pg.mkPen(qcolor("warn", 210), width=1.4, style=Qt.PenStyle.DotLine)
        )
        self._group_curve.setZValue(-5)
        self.addItem(self._group_curve, ignoreBounds=True)
        self._group_curve.setVisible(False)

    def _build_readout(self) -> None:
        self._readout = QLabel(self)
        self._readout.setObjectName("EqReadout")
        self._readout.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._readout.setStyleSheet(
            f"background-color: {COLORS['surface_high']};"
            f"color: {COLORS['text']};"
            f"border: 1px solid {COLORS['border_strong']};"
            "border-radius: 4px; padding: 2px 6px;"
            'font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace; font-size: 9pt;'
        )
        self._readout.hide()

    def _build_channel_bar(self) -> None:
        """Small channel/group pills floating over the top-left grid."""
        bar = QWidget(self)
        row = QHBoxLayout(bar)
        row.setContentsMargins(4, 4, 4, 4)
        row.setSpacing(3)
        group = QButtonGroup(bar)
        group.setExclusive(True)
        for target in PILL_TARGETS:
            button = QPushButton(PILL_LABELS.get(target, target), bar)
            button.setCheckable(True)
            button.setChecked(target == self._target)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(f"Route new and selected EQ bands to {PILL_LABELS.get(target, target)}")
            button.setStyleSheet(
                "QPushButton { background-color: #1B1F25; color: #98A0A8;"
                " border: 1px solid #2C323A; border-radius: 7px; padding: 1px 7px;"
                " font-size: 8pt; }"
                "QPushButton:checked { background-color: #3A2C1D; color: #E5A05C;"
                " border-color: #7E5228; }"
            )
            button.clicked.connect(lambda _checked=False, name=target: self.set_target(name))
            group.addButton(button)
            row.addWidget(button)
            self._target_buttons[target] = button
        bar.adjustSize()
        bar.hide()
        self._channel_bar = bar

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        bar = getattr(self, "_channel_bar", None)
        if bar is not None:
            bar.adjustSize()
            bar.move(10, 8)
            bar.raise_()

    # ------------------------------------------------------------------ #
    # public API
    # ------------------------------------------------------------------ #
    @property
    def state(self) -> EQState:
        return self._state

    @property
    def target(self) -> str:
        """The band target new bands use (ignored in 2.0)."""
        return self._target

    def set_target(self, target: str, *, emit: bool = True) -> None:
        """Select the group/channel the graph edits."""
        value = normalize_target(target)
        if value == self._target:
            self._sync_target_buttons()
            return
        self._target = value
        self._sync_target_buttons()
        self.refresh_curve()
        if emit:
            self.targetChanged.emit(value)

    def _sync_target_buttons(self) -> None:
        for name, button in self._target_buttons.items():
            blocked = button.blockSignals(True)
            button.setChecked(name == self._target)
            button.blockSignals(blocked)

    def set_surround_mode(self, names: list[str] | tuple[str, ...] | None = None) -> None:
        """Show the channel pills only when a 5.1 chain is running."""
        surround = bool(names) and len(names) > 2
        self._channel_bar.setVisible(surround)
        if not surround:
            self._target = TARGET_ALL
            self._sync_target_buttons()
        self.refresh_curve()

    @property
    def selected_band_id(self) -> str:
        return self._selected_id

    def set_state(self, state: EQState) -> None:
        solo = self._solo_id
        self._solo_id = ""
        if solo:
            self.bandSoloChanged.emit("", False)
        self._state = state if state is not None else EQState()
        if self._selected_id and self._state.band(self._selected_id) is None:
            self._selected_id = ""
        self._drag_id = ""
        self._readout.hide()
        self._channel_bar.setVisible(self._state.surround_active())
        self.refresh_curve()

    def select_band(self, band_id: str) -> None:
        band_id = band_id or ""
        if band_id and self._state.band(band_id) is None:
            band_id = ""
        self._selected_id = band_id
        self._refresh_nodes()

    def set_spectrum_visible(self, visible: bool) -> None:
        self._spectrum_visible = bool(visible)
        self._spectrum_pre.setVisible(self._spectrum_visible)
        self._spectrum_post.setVisible(self._spectrum_visible)

    def set_spectrum(
        self,
        freqs: np.ndarray | None,
        pre_db: np.ndarray | None = None,
        post_db: np.ndarray | None = None,
    ) -> None:
        """Update the spectrum overlay; any argument may be ``None`` to clear.

        ``pre_db`` / ``post_db`` are dBFS magnitudes (0 dBFS = full scale).
        They are mapped onto the EQ display range with 0 dBFS at the top and
        :data:`SPECTRUM_DB_FLOOR` at the bottom, so the EQ curve stays readable
        on top of the analyser.
        """
        if freqs is None:
            self._clear_spectrum()
            return
        try:
            frequencies = np.asarray(freqs, dtype=float).ravel()
        except (TypeError, ValueError):
            return
        if frequencies.size == 0:
            self._clear_spectrum()
            return
        self._spectrum_x = np.clip(frequencies, FREQ_MIN, FREQ_MAX)
        self._spectrum_pre_db = self._clean_spectrum(pre_db, self._spectrum_x.size)
        self._spectrum_post_db = self._clean_spectrum(post_db, self._spectrum_x.size)
        self._render_spectrum()

    @staticmethod
    def _clean_spectrum(values: Any, count: int) -> np.ndarray | None:
        if values is None:
            return None
        try:
            data = np.asarray(values, dtype=float).ravel()
        except (TypeError, ValueError):
            return None
        if data.size == 0 or count == 0:
            return None
        data = np.nan_to_num(
            data[: min(data.size, count)],
            nan=SPECTRUM_DB_FLOOR,
            posinf=0.0,
            neginf=SPECTRUM_DB_FLOOR,
        )
        return np.clip(data, SPECTRUM_DB_FLOOR, 0.0)

    def _clear_spectrum(self) -> None:
        self._spectrum_x = None
        self._spectrum_pre_db = None
        self._spectrum_post_db = None
        self._spectrum_pre.setData([], [])
        self._spectrum_post.setData([], [])
        self._spectrum_hold.setData([], [])
        self._hold_db = None

    def _tilt_offset(self, freqs: np.ndarray) -> np.ndarray:
        """Per-bin dB offset for the selected spectral tilt."""
        tilt = float(self._spectrum_tilt)
        if tilt == 0.0:
            return np.zeros_like(freqs)
        octaves = np.log2(np.maximum(freqs, FREQ_MIN) / TILT_REFERENCE_HZ)
        return tilt * octaves

    def _render_spectrum(self) -> None:
        freqs = self._spectrum_x
        if freqs is None:
            return
        x = np.log10(freqs)
        offset = self._tilt_offset(freqs)
        displayed: dict[str, np.ndarray] = {}
        for name, item, values in (
            ("pre", self._spectrum_pre, self._spectrum_pre_db),
            ("post", self._spectrum_post, self._spectrum_post_db),
        ):
            if values is None:
                item.setData([], [])
                continue
            tilted = np.clip(values + offset, SPECTRUM_DB_FLOOR, GAIN_MAX)
            displayed[name] = tilted
            item.setData(x, self._db_to_graph(tilted))
        self._update_peak_hold(displayed, x)

    @staticmethod
    def _db_to_graph(values: np.ndarray) -> np.ndarray:
        """Map dBFS magnitudes onto the graph's dB axis."""
        span = 0.0 - SPECTRUM_DB_FLOOR
        return GAIN_MIN + (values - SPECTRUM_DB_FLOOR) / span * (GAIN_MAX - GAIN_MIN)

    def _update_peak_hold(self, displayed: dict[str, np.ndarray], x: np.ndarray) -> None:
        if not self._peak_hold:
            self._hold_db = None
            self._spectrum_hold.setData([], [])
            return
        source = displayed.get("post")
        if source is None:
            source = displayed.get("pre")
        if source is None:
            self._spectrum_hold.setData([], [])
            return
        now = time.monotonic()
        # advance by at least one 60 fps frame so a burst of updates still decays
        elapsed = max(1.0 / 60.0, now - self._hold_stamp) if self._hold_stamp else 1.0 / 60.0
        self._hold_stamp = now
        decay = HOLD_DECAY_DB_PER_SECOND * elapsed
        previous = self._hold_db
        if previous is None or previous.size != source.size:
            held = source.astype(float).copy()
        else:
            held = np.maximum(source, previous - decay)
        self._hold_db = held
        self._spectrum_hold.setData(x, self._db_to_graph(np.clip(held, SPECTRUM_DB_FLOOR, GAIN_MAX)))

    # -- analysis settings --------------------------------------------- #
    def set_spectrum_tilt(self, tilt_db_per_oct: float) -> None:
        """Tilt the drawn RTA without touching the measured data."""
        try:
            value = float(tilt_db_per_oct)
        except (TypeError, ValueError):
            value = 0.0
        self._spectrum_tilt = value if math.isfinite(value) else 0.0
        self._render_spectrum()

    def spectrum_tilt(self) -> float:
        return self._spectrum_tilt

    def set_peak_hold(self, enabled: bool) -> None:
        self._peak_hold = bool(enabled)
        if not self._peak_hold:
            self._hold_db = None
            self._spectrum_hold.setData([], [])

    def peak_hold_values(self) -> np.ndarray | None:
        """The decaying peak-hold trace in dBFS (``None`` when empty)."""
        return None if self._hold_db is None else self._hold_db.copy()

    def set_phase_visible(self, visible: bool) -> None:
        self._phase_visible = bool(visible)
        self._refresh_overlays()

    def phase_visible(self) -> bool:
        return self._phase_visible

    def set_group_delay_visible(self, visible: bool) -> None:
        self._group_visible = bool(visible)
        self._refresh_overlays()

    def group_delay_visible(self) -> bool:
        return self._group_visible

    def _refresh_overlays(self) -> None:
        """Draw the phase / group-delay curves on the right axis."""
        self._phase_curve.setVisible(self._phase_visible)
        self._group_curve.setVisible(self._group_visible)
        self.showAxis("right", self._phase_visible or self._group_visible)
        if not (self._phase_visible or self._group_visible):
            self._phase_curve.setData([], [])
            self._group_curve.setData([], [])
            return
        try:
            state = self._state
            role = self._role()
            if self._phase_visible:
                phase = phase_response_deg(state, self._freqs, role)
                phase = np.nan_to_num(phase, nan=0.0, posinf=0.0, neginf=0.0)
                self._phase_curve.setData(self._x, np.clip(phase / 180.0 * GAIN_MAX, GAIN_MIN, GAIN_MAX))
            else:
                self._phase_curve.setData([], [])
            if self._group_visible:
                delay = np.asarray(group_delay_ms(state, self._freqs, role), dtype=float)
                delay = np.nan_to_num(delay, nan=0.0, posinf=0.0, neginf=0.0)
                peak = float(np.max(np.abs(delay))) if delay.size else 0.0
                self._gd_scale = max(peak, GROUP_DELAY_MIN_SCALE_MS)
                self._group_curve.setData(
                    self._x, np.clip(delay / self._gd_scale * GAIN_MAX, GAIN_MIN, GAIN_MAX)
                )
            else:
                self._group_curve.setData([], [])
        except Exception:  # pragma: no cover - overlays must never break the UI
            self._phase_curve.setData([], [])
            self._group_curve.setData([], [])

    def refresh_curve(self) -> None:
        """Recompute the analytical curve and re-place every band node."""
        state = self._state
        if state is None:
            return
        if state.surround_active():
            self._refresh_surround_curve(state)
            self._refresh_nodes()
            if self._phase_visible or self._group_visible:
                self._refresh_overlays()
            return
        self._clear_ghosts()
        roles = state.roles or ("linked",)
        primary = roles[0]
        try:
            curve = np.asarray(combined_response_db(state, self._freqs, primary), dtype=float)
            curve = np.nan_to_num(curve, nan=0.0, posinf=GAIN_MAX, neginf=GAIN_MIN)
        except Exception:  # pragma: no cover - never let a curve kill the UI
            curve = np.zeros_like(self._x)
        self._curve.setData(self._x, np.clip(curve, GAIN_MIN, GAIN_MAX))

        if len(roles) > 1:
            try:
                secondary = np.asarray(
                    combined_response_db(state, self._freqs, roles[1]), dtype=float
                )
                secondary = np.nan_to_num(secondary, nan=0.0, posinf=GAIN_MAX, neginf=GAIN_MIN)
                self._curve_secondary.setData(self._x, np.clip(secondary, GAIN_MIN, GAIN_MAX))
                self._curve_secondary.setVisible(True)
            except Exception:  # pragma: no cover
                self._curve_secondary.setData([], [])
        else:
            self._curve_secondary.setData([], [])

        self._refresh_nodes()
        if self._phase_visible or self._group_visible:
            self._refresh_overlays()

    def _refresh_surround_curve(self, state: EQState) -> None:
        """Draw the selected group prominently and the rest as ghost curves."""
        channel = self._role()
        self._curve.setData(self._x, self._curve_for(state, channel))
        self._curve_secondary.setData([], [])
        self._clear_ghosts()
        for group in PILL_TARGETS:
            if group == self._target:
                continue
            if not self._group_has_bands(state, group):
                continue
            colour = GHOST_COLORS.get(group, "#66707A")
            item = pg.PlotDataItem(pen=pg.mkPen(colour, width=1.1, style=Qt.PenStyle.DashLine))
            item.setZValue(-2)
            item.setData(self._x, self._curve_for(state, channels_for_target(group)[0]))
            self.addItem(item, ignoreBounds=True)
            self._ghost_items.append(item)
            self._ghost_groups.append(group)

    def _curve_for(self, state: EQState, channel: str) -> np.ndarray:
        scoped = state.copy()
        scoped.bands = [band for band in scoped.bands if state.band_applies_to(band, channel)]
        try:
            curve = np.asarray(combined_response_db(scoped, self._freqs, channel), dtype=float)
        except Exception:  # pragma: no cover - never let a curve kill the UI
            curve = np.zeros_like(self._x)
        curve = np.nan_to_num(curve, nan=0.0, posinf=GAIN_MAX, neginf=GAIN_MIN)
        return np.clip(curve, GAIN_MIN, GAIN_MAX)

    def _group_has_bands(self, state: EQState, group: str) -> bool:
        members = set(channels_for_target(group))
        return any(
            band.enabled and members & set(channels_for_target(band.target))
            for band in state.bands
        )

    def _clear_ghosts(self) -> None:
        for item in self._ghost_items:
            self.removeItem(item)
        self._ghost_items.clear()
        self._ghost_groups.clear()

    def ghost_groups(self) -> list[str]:
        """Groups currently drawn as background curves."""
        return list(self._ghost_groups)

    # ------------------------------------------------------------------ #
    # nodes / geometry helpers
    # ------------------------------------------------------------------ #
    def _node_y(self, band: Band, role: str) -> float:
        if not band.type.uses_gain:
            return 0.0
        if self._state.surround_active():
            return band.gain
        return band.gain_for(role)

    def _band_gain(self, band: Band) -> float:
        """The gain to show for *band* under the active layout/target."""
        return self._node_y(band, self._role())

    def _role(self) -> str:
        if self._state.surround_active():
            return channels_for_target(self._target)[0]
        roles = self._state.roles or ("linked",)
        return roles[0]

    def _refresh_nodes(self) -> None:
        state = self._state
        if state is None:
            return
        role = self._role()
        live_x: list[float] = []
        live_y: list[float] = []
        live_ids: list[str] = []
        off_x: list[float] = []
        off_y: list[float] = []
        off_ids: list[str] = []
        for band in state.sorted_bands():
            x = _f2x(band.freq)
            y = clamp(self._node_y(band, role), GAIN_MIN, GAIN_MAX)
            if band.enabled:
                live_x.append(x)
                live_y.append(y)
                live_ids.append(band.id)
            else:
                off_x.append(x)
                off_y.append(y)
                off_ids.append(band.id)
        self._nodes.setData(x=live_x, y=live_y, data=live_ids)
        self._nodes_disabled.setData(x=off_x, y=off_y, data=off_ids)

        selected = state.band(self._selected_id) if self._selected_id else None
        if selected is not None and selected.enabled:
            self._selection.setData(
                x=[_f2x(selected.freq)],
                y=[clamp(self._node_y(selected, role), GAIN_MIN, GAIN_MAX)],
            )
        else:
            self._selection.setData([], [])

        solo = state.band(self._solo_id) if self._solo_id else None
        if solo is not None:
            self._solo_ring.setData(
                x=[_f2x(solo.freq)],
                y=[clamp(self._node_y(solo, role), GAIN_MIN, GAIN_MAX)],
            )
        else:
            self._solo_ring.setData([], [])

    def _view_to_scene(self, x: float, y: float) -> QPointF:
        mapper = getattr(self._view, "mapViewToScene", None)
        if mapper is not None:
            return mapper(QPointF(x, y))
        return self._view.mapToScene(self._view.mapFromView(QPointF(x, y)))

    def _scene_point_for_band(self, band: Band) -> QPointF:
        return self._view_to_scene(_f2x(band.freq), clamp(self._node_y(band, self._role()), GAIN_MIN, GAIN_MAX))

    def _band_at(self, scene_pos: QPointF) -> Band | None:
        state = self._state
        if state is None:
            return None
        role = self._role()
        best: Band | None = None
        best_distance = HIT_RADIUS_PX
        for band in state.sorted_bands():
            if not band.enabled:
                continue
            point = self._view_to_scene(_f2x(band.freq), clamp(self._node_y(band, role), GAIN_MIN, GAIN_MAX))
            distance = math.hypot(point.x() - scene_pos.x(), point.y() - scene_pos.y())
            if distance <= best_distance:
                best = band
                best_distance = distance
        return best

    def _view_pos(self, scene_pos: QPointF) -> QPointF:
        return self._view.mapSceneToView(scene_pos)

    def _widget_pos(self, scene_pos: QPointF) -> QPoint:
        point = self.mapFromScene(scene_pos)
        return QPoint(int(point.x()), int(point.y()))

    # ------------------------------------------------------------------ #
    # mouse handling (called by _LockedViewBox)
    # ------------------------------------------------------------------ #
    def _handle_press(
        self,
        scene_pos: QPointF,
        button: Any,
        global_pos: QPoint,
        modifiers: Any = None,
    ) -> bool:
        band = self._band_at(scene_pos)
        modifiers = modifiers if modifiers is not None else Qt.KeyboardModifier.NoModifier
        if band is None:
            if button == Qt.MouseButton.LeftButton and self._selected_id:
                self._selected_id = ""
                self._refresh_nodes()
                self.bandSelected.emit("")
                return True
            return False

        if button == Qt.MouseButton.RightButton:
            self.bandContextMenu.emit(band.id, global_pos)
            return True
        if button != Qt.MouseButton.LeftButton:
            return False

        if modifiers & Qt.KeyboardModifier.AltModifier:
            # temporary solo: no drag, no state edit, release restores playback
            self._selected_id = band.id
            self._solo_id = band.id
            self._drag_id = ""
            self._refresh_nodes()
            self.bandSelected.emit(band.id)
            self.bandSoloChanged.emit(band.id, True)
            return True

        self._selected_id = band.id
        self._drag_id = band.id
        view_pos = self._view_pos(scene_pos)
        self._drag_offset = QPointF(
            _f2x(band.freq) - view_pos.x(),
            self._node_y(band, self._role()) - view_pos.y(),
        )
        self._refresh_nodes()
        self.bandSelected.emit(band.id)
        return True

    def _handle_move(self, scene_pos: QPointF) -> bool:
        if self._drag_id:
            band = self._state.band(self._drag_id)
            if band is None:
                self._drag_id = ""
                return False
            view_pos = self._view_pos(scene_pos)
            new_freq = _x2f(view_pos.x() + self._drag_offset.x())
            if self._snap:
                new_freq = snap_frequency(new_freq)
            band.freq = new_freq
            if band.type.uses_gain:
                gain = clamp(view_pos.y() + self._drag_offset.y(), GAIN_MIN, GAIN_MAX)
                if self._state.surround_active():
                    # one linked gain per band: 5.1 target groups own the band
                    band.gain = round(gain, 2)
                else:
                    band.set_gain_for(self._role(), round(gain, 2))
            self.refresh_curve()
            self._show_readout(band, scene_pos)
            self.bandMoved.emit(band.id, band.freq, self._band_gain(band))
            return True

        band = self._band_at(scene_pos)
        self._set_hover(band, scene_pos)
        return band is not None

    def _handle_double_click(self, scene_pos: QPointF) -> bool:
        """Double-click adds a band on empty space and removes a node on a band."""
        hit = self._band_at(scene_pos)
        if hit is not None:
            self._selected_id = hit.id
            self._drag_id = ""
            self._refresh_nodes()
            self.bandSelected.emit(hit.id)
            self.bandRemoveRequested.emit(hit.id)
            return True
        view_pos = self._view_pos(scene_pos)
        freq = _x2f(view_pos.x())
        if self._snap:
            freq = snap_frequency(freq)
        gain = clamp(view_pos.y(), GAIN_MIN, GAIN_MAX)
        self.bandAddRequested.emit(float(freq), round(float(gain), 2))
        return True

    # ------------------------------------------------------------------ #
    # snapping
    # ------------------------------------------------------------------ #
    def set_snap(self, enabled: bool) -> None:
        """Snap dragged/added frequencies to a 1/24 octave grid."""
        self._snap = bool(enabled)

    def snap_enabled(self) -> bool:
        return self._snap

    def _handle_release(self) -> None:
        self._drag_id = ""
        if self._solo_id:
            self._solo_id = ""
            self._refresh_nodes()
            self.bandSoloChanged.emit("", False)

    def _handle_wheel(self, scene_pos: QPointF, delta: int, modifiers: Any = None) -> bool:
        band = self._band_at(scene_pos)
        if band is None or delta == 0:
            return False
        steps = 1 if delta > 0 else -1
        modifiers = modifiers if modifiers is not None else Qt.KeyboardModifier.NoModifier
        if modifiers & Qt.KeyboardModifier.ShiftModifier:
            steps *= 1.0 / Q_FINE_FACTOR
        band.q = clamp(band.q * (Q_STEP**steps), Q_MIN, Q_MAX)
        self.refresh_curve()
        self._show_readout(band, scene_pos)
        self.bandQChanged.emit(band.id, band.q)
        return True

    def _handle_hover(self, scene_pos: QPointF) -> None:
        band = self._band_at(scene_pos) if not self._drag_id else self._state.band(self._drag_id)
        self._set_hover(band, scene_pos)

    # ------------------------------------------------------------------ #
    # hover readout
    # ------------------------------------------------------------------ #
    def _set_hover(self, band: Band | None, scene_pos: QPointF) -> None:
        self._hover_id = band.id if band is not None else ""
        if band is None:
            self._readout.hide()
            self.unsetCursor()
            return
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._show_readout(band, scene_pos)

    def _show_readout(self, band: Band, scene_pos: QPointF) -> None:
        gain = self._band_gain(band)
        if band.type.uses_gain:
            text = f"{band.freq:,.0f} Hz   {gain:+.1f} dB   Q {band.q:.2f}"
        else:
            text = f"{band.freq:,.0f} Hz   Q {band.q:.2f}"
        self._readout.setText(f"{band.type.display_name}   {text}")
        self._readout.adjustSize()
        anchor = self._widget_pos(scene_pos)
        x = anchor.x() + 16
        y = anchor.y() - self._readout.height() - 12
        x = max(4, min(x, self.width() - self._readout.width() - 4))
        y = max(4, min(y, self.height() - self._readout.height() - 4))
        self._readout.move(x, y)
        self._readout.show()
        self._readout.raise_()

    # ------------------------------------------------------------------ #
    # Qt overrides
    # ------------------------------------------------------------------ #
    def leaveEvent(self, event: Any) -> None:
        self._readout.hide()
        self.unsetCursor()
        super().leaveEvent(event)

    def keyPressEvent(self, event: Any) -> None:
        if event.key() == Qt.Key.Key_Escape and self._selected_id:
            self._selected_id = ""
            self._refresh_nodes()
            self.bandSelected.emit("")
            event.accept()
            return
        super().keyPressEvent(event)
