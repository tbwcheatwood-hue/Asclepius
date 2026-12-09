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
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QPoint, QPointF, Qt, Signal
from PySide6.QtWidgets import QLabel

from ..dsp.biquad import combined_response_db
from ..model import (
    FREQ_MAX,
    FREQ_MIN,
    GAIN_MAX,
    GAIN_MIN,
    Q_MAX,
    Q_MIN,
    Band,
    EQState,
    clamp,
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
#: dBFS value drawn at the bottom of the graph (0 dBFS is drawn at +24 dB).
SPECTRUM_DB_FLOOR = -84.0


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
        if self._canvas._handle_press(self._scene_pos(event), event.button(), global_pos):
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
        if self._canvas._handle_wheel(self._scene_pos(event), delta):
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

    def __init__(self, parent: Any = None) -> None:
        self._state = EQState()
        freqs = np.logspace(LOG_MIN, LOG_MAX, CURVE_POINTS)
        self._freqs = freqs
        self._x = np.log10(freqs)
        self._selected_id = ""
        self._hover_id = ""
        self._drag_id = ""
        self._drag_offset = QPointF(0.0, 0.0)
        self._spectrum_visible = True
        self._snap = False
        self._view = _LockedViewBox(self)
        super().__init__(parent=parent, viewBox=self._view, background=COLORS["bg"])

        self._configure_axes()
        self._build_items()
        self._build_readout()
        self.setMinimumHeight(260)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    # ------------------------------------------------------------------ #
    # construction
    # ------------------------------------------------------------------ #
    def _configure_axes(self) -> None:
        axis_pen = pg.mkPen(COLORS["axis"])
        self.setAxisItems(
            {
                "bottom": _FreqAxis(pen=axis_pen, textPen=pg.mkPen(COLORS["text_dim"])),
                "left": _DbAxis(pen=axis_pen, textPen=pg.mkPen(COLORS["text_dim"])),
            }
        )
        for name in ("bottom", "left"):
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

    # ------------------------------------------------------------------ #
    # public API
    # ------------------------------------------------------------------ #
    @property
    def state(self) -> EQState:
        return self._state

    @property
    def selected_band_id(self) -> str:
        return self._selected_id

    def set_state(self, state: EQState) -> None:
        self._state = state if state is not None else EQState()
        if self._selected_id and self._state.band(self._selected_id) is None:
            self._selected_id = ""
        self._drag_id = ""
        self._readout.hide()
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
            self._spectrum_pre.setData([], [])
            self._spectrum_post.setData([], [])
            return
        try:
            frequencies = np.asarray(freqs, dtype=float).ravel()
        except (TypeError, ValueError):
            return
        if frequencies.size == 0:
            self._spectrum_pre.setData([], [])
            self._spectrum_post.setData([], [])
            return
        x = np.log10(np.clip(frequencies, FREQ_MIN, FREQ_MAX))
        for item, values in ((self._spectrum_pre, pre_db), (self._spectrum_post, post_db)):
            if values is None:
                item.setData([], [])
                continue
            try:
                y = np.asarray(values, dtype=float).ravel()
            except (TypeError, ValueError):
                item.setData([], [])
                continue
            count = min(x.size, y.size)
            if count == 0:
                item.setData([], [])
                continue
            y = np.nan_to_num(
                y[:count], nan=SPECTRUM_DB_FLOOR, posinf=0.0, neginf=SPECTRUM_DB_FLOOR
            )
            y = np.clip(y, SPECTRUM_DB_FLOOR, 0.0)
            mapped = GAIN_MIN + (y - SPECTRUM_DB_FLOOR) / (0.0 - SPECTRUM_DB_FLOOR) * (
                GAIN_MAX - GAIN_MIN
            )
            item.setData(x[:count], mapped)

    def refresh_curve(self) -> None:
        """Recompute the analytical curve and re-place every band node."""
        state = self._state
        if state is None:
            return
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

    # ------------------------------------------------------------------ #
    # nodes / geometry helpers
    # ------------------------------------------------------------------ #
    def _node_y(self, band: Band, role: str) -> float:
        return band.gain_for(role) if band.type.uses_gain else 0.0

    def _role(self) -> str:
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
    def _handle_press(self, scene_pos: QPointF, button: Any, global_pos: QPoint) -> bool:
        band = self._band_at(scene_pos)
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
                band.set_gain_for(self._role(), round(gain, 2))
            self.refresh_curve()
            self._show_readout(band, scene_pos)
            self.bandMoved.emit(band.id, band.freq, band.gain_for(self._role()))
            return True

        band = self._band_at(scene_pos)
        self._set_hover(band, scene_pos)
        return band is not None

    def _handle_double_click(self, scene_pos: QPointF) -> bool:
        """Double-click on empty graph space adds a band at that point."""
        if self._band_at(scene_pos) is not None:
            return False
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

    def _handle_wheel(self, scene_pos: QPointF, delta: int) -> bool:
        band = self._band_at(scene_pos)
        if band is None or delta == 0:
            return False
        steps = 1 if delta > 0 else -1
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
        gain = band.gain_for(self._role())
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
