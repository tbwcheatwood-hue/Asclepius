"""The Copper EQ main window.

The window owns the editable :class:`~copper_eq.model.EQState` and decides how
each change reaches PipeWire:

* slider drags, preamp, bypass, limiter and solo -> ``pw-cli`` control-port
  writes on the running chain (:class:`_LiveSync`, off the GUI thread)
* adding/removing bands, filter type, slope and channel mode -> regenerate the
  config fragment and restart the ``filter-chain`` service (:class:`_Task`)

Metering uses two monitor taps: the virtual sink (pre-EQ input) and the
hardware sink the chain plays into (post-EQ output).
"""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import math
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import (
    QByteArray,
    QEvent,
    QMutex,
    QMutexLocker,
    QPoint,
    Qt,
    QThread,
    QTimer,
    QWaitCondition,
    Signal,
)
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, __version__
from ..audio.meter import AudioMeterWorker, SpectrumFrame
from ..dsp import filter_chain
from ..dsp.controller import PipeWireController, format_steps
from ..dsp.devices import DeviceWatcher, SinkInfo
from ..model import (
    GAIN_MAX,
    GAIN_MIN,
    GRAPHIC_SIZES,
    LIMITER_DB_MAX,
    LIMITER_DB_MIN,
    MAX_BANDS,
    PREAMP_MAX,
    PREAMP_MIN,
    Q_MAX,
    Q_MIN,
    Band,
    ChannelMode,
    EQState,
    FilterType,
    ViewMode,
    clamp,
    snap_frequency,
)
from ..paths import AppPaths
from ..presets import PresetManager
from ..settings import Settings, save_settings
from .eq_graph import EQGraphCanvas
from .widgets import (
    GainReductionMeter,
    IconButton,
    Knob,
    SectionCard,
    SegmentedControl,
    StereoMeter,
    ToggleSwitch,
    ValueDisplay,
)

_LOG = logging.getLogger(__name__)

FREQ_KNOB_MAX = 1000.0
Q_KNOB_MAX = 1000.0
PANIC_HINT = "Ctrl+Shift+P"
LIVE_DEBOUNCE_MS = 30
PIXEL_TICK_MS = 16
HISTORY_LIMIT = 100
HISTORY_COALESCE_S = 0.8
#: Octave centres used for the flat starter layout of a fresh session.
FLAT_BAND_FREQS: tuple[float, ...] = (32.0, 64.0, 125.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0, 16000.0)
FLAT_BAND_Q = 1.41


def _hz_to_knob(hz: float) -> float:
    ratio = max(hz, 20.0) / 20.0
    return clamp(FREQ_KNOB_MAX * math.log(ratio) / math.log(1000.0), 0.0, FREQ_KNOB_MAX)


def _knob_to_hz(position: float) -> float:
    return clamp(20.0 * 1000.0 ** (position / FREQ_KNOB_MAX), 20.0, 20000.0)


def _q_to_knob(q: float) -> float:
    ratio = max(q, Q_MIN) / Q_MIN
    return clamp(Q_KNOB_MAX * math.log(ratio) / math.log(Q_MAX / Q_MIN), 0.0, Q_KNOB_MAX)


def _knob_to_q(position: float) -> float:
    return clamp(Q_MIN * (Q_MAX / Q_MIN) ** (position / Q_KNOB_MAX), Q_MIN, Q_MAX)


def format_hz(hz: float) -> str:
    """Engineering notation for frequencies (``1.2 kHz``, ``240 Hz``)."""
    if hz >= 1000.0:
        value = hz / 1000.0
        return f"{value:.2f} kHz" if value < 10 else f"{value:.1f} kHz"
    return f"{hz:.0f} Hz"


def format_db(db: float) -> str:
    return f"{db:+.1f} dB"


def format_q(q: float) -> str:
    return f"Q {q:.2f}"


class _Task(QThread):
    """Run one blocking controller operation off the GUI thread."""

    done = Signal(object)
    failed = Signal(str)

    def __init__(self, work: Callable[[], Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._work = work

    def run(self) -> None:  # pragma: no cover - thread body
        try:
            self.done.emit(self._work())
        except Exception as exc:
            _LOG.exception("background task failed")
            self.failed.emit(str(exc))


class _LiveSync(QThread):
    """Applies control-port updates as fast as they change, coalescing bursts."""

    failed = Signal(str)

    def __init__(self, controller: PipeWireController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._controller = controller
        self._mutex = QMutex()
        self._condition = QWaitCondition()
        self._pending: EQState | None = None
        self._stop = False
        self._last_error = ""

    def request(self, state: EQState) -> None:
        with QMutexLocker(self._mutex):
            self._pending = state.copy()
            self._condition.wakeAll()

    def stop(self) -> None:
        with QMutexLocker(self._mutex):
            self._stop = True
            self._condition.wakeAll()
        self.wait(5000)

    def run(self) -> None:  # pragma: no cover - thread body
        while True:
            with QMutexLocker(self._mutex):
                while self._pending is None and not self._stop:
                    self._condition.wait(self._mutex, 200)
                if self._stop:
                    return
                state = self._pending
                self._pending = None
            if state is None:
                continue
            result = self._controller.apply_live(state)
            if result.ok:
                self._last_error = ""
            elif result.error != self._last_error:
                self._last_error = result.error
                self.failed.emit(result.error)


class MainWindow(QMainWindow):
    """System-wide equalizer window."""

    def __init__(
        self,
        *,
        paths: AppPaths | None = None,
        settings: Settings | None = None,
        controller: PipeWireController | None = None,
        presets: PresetManager | None = None,
        autostart: bool = True,
        enable_metering: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.paths = paths or AppPaths.default()
        self.paths.ensure()
        self.settings = settings or Settings()
        self.controller = controller or PipeWireController(self.paths)
        self.presets = presets or PresetManager(self.paths.preset_dir)
        self.presets.ensure_directory()

        self.state: EQState = self._load_initial_state()
        self._slots: dict[str, EQState] = {"A": self.state.copy(), "B": self.state.copy()}
        self._slot = "A"
        self._applied = self.state.copy()
        self._inflight: EQState | None = None
        self._selected_id = ""
        self._solo_id = ""
        self._target: str = self.settings.target_sink
        self._enabled = False
        self._pending_reload = False
        self._reload_task: _Task | None = None
        self._tasks: list[_Task] = []
        self._in_frame: SpectrumFrame | None = None
        self._out_frame: SpectrumFrame | None = None
        self._quitting = False
        self._shut_down = False
        self._status = ""
        self._autostart = bool(autostart)
        self._enable_metering = bool(enable_metering)
        self._history: list[dict[str, Any]] = []
        self._redo: list[dict[str, Any]] = []
        self._last_history = 0.0
        self._over_ceiling = 0.0

        self._build_ui()
        self._build_shortcuts()
        self._build_tray()

        self._live = _LiveSync(self.controller, self)
        self._live.failed.connect(self._on_live_failed)
        self._live.start()

        self._live_timer = QTimer(self)
        self._live_timer.setSingleShot(True)
        self._live_timer.setInterval(LIVE_DEBOUNCE_MS)
        self._live_timer.timeout.connect(self._flush_live)

        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(PIXEL_TICK_MS)
        self._ui_timer.timeout.connect(self._paint_levels)
        self._ui_timer.start()

        self._watcher = DeviceWatcher(self)
        self._watcher.sinksChanged.connect(self._on_sinks_changed)
        self._watcher.defaultSinkChanged.connect(self._on_default_sink_changed)
        sources_changed = getattr(self._watcher, "sourcesChanged", None)
        if sources_changed is not None:
            sources_changed.connect(self._on_sources_changed)

        self._meter_in = AudioMeterWorker(
            self, device=filter_chain.SINK_NODE_NAME, rate=self.settings.last_rate
        )
        self._meter_out = AudioMeterWorker(self, device="", rate=self.settings.last_rate)
        self._meter_in.frame.connect(self._on_in_frame)
        self._meter_out.frame.connect(self._on_out_frame)
        self._meter_in.error.connect(self._on_meter_error)
        self._meter_out.error.connect(self._on_meter_error)

        self._refresh_all()
        self._set_status("Ready")
        if self._autostart:
            QTimer.singleShot(0, self._startup)

    # ------------------------------------------------------------------ #
    # construction
    # ------------------------------------------------------------------ #
    def _load_initial_state(self) -> EQState:
        name = self.settings.preset
        if name and self.presets.exists(name):
            try:
                return self.presets.load(name).state
            except (FileNotFoundError, ValueError) as exc:
                _LOG.warning("cannot load preset %s: %s", name, exc)
        try:
            return self.presets.ensure_default().state
        except (OSError, ValueError):  # pragma: no cover - unwritable home
            return EQState(name="Flat")

    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(14, 12, 14, 8)
        root.setSpacing(10)
        root.addLayout(self._build_header())

        body = QHBoxLayout()
        body.setSpacing(12)
        self.canvas = EQGraphCanvas()
        self.canvas.setMinimumSize(520, 320)
        self.canvas.bandMoved.connect(self._on_band_moved)
        self.canvas.bandQChanged.connect(self._on_band_q)
        self.canvas.bandSelected.connect(self._on_band_selected)
        self.canvas.bandContextMenu.connect(self._on_band_context)
        self.canvas.bandAddRequested.connect(self._add_band_at)
        body.addWidget(self.canvas, 1)
        body.addWidget(self._build_sidebar(), 0)
        root.addLayout(body, 1)
        root.addLayout(self._build_footer())

        self.setCentralWidget(central)
        self._build_menu()
        self.setMinimumSize(1000, 660)
        self.resize(1220, 760)
        self.setWindowTitle(f"{APP_NAME} {__version__}")

    def _build_menu(self) -> None:
        bar = self.menuBar()
        file_menu = bar.addMenu("File")
        file_menu.addAction("Save preset...", self._save_preset_dialog)
        file_menu.addAction("Import AutoEQ / EqualizerAPO...", self._import_autoeq)
        export = file_menu.addMenu("Export")
        export.addAction("Parametric (.txt)", lambda: self._export_autoeq("parametric"))
        export.addAction("Graphic (.txt)", lambda: self._export_autoeq("graphic"))
        file_menu.addSeparator()
        file_menu.addAction("Quit", self._quit)

        edit_menu = bar.addMenu("Edit")
        edit_menu.addAction("Undo", self._undo)
        edit_menu.addAction("Redo", self._redo_action)
        edit_menu.addSeparator()
        edit_menu.addAction("Add band", self._add_band)
        edit_menu.addAction("Duplicate band", self._duplicate_band)
        edit_menu.addAction("Reset band", self._reset_band)
        edit_menu.addAction("Delete band", self._delete_band)
        self._snap_action = QAction("Snap frequencies", self)
        self._snap_action.setCheckable(True)
        self._snap_action.setChecked(self.settings.snap_frequency)
        self._snap_action.toggled.connect(self._set_snap)
        edit_menu.addAction(self._snap_action)

        preset_menu = bar.addMenu("Presets")
        preset_menu.addAction("Rename...", self._rename_preset)
        preset_menu.addAction("Duplicate...", self._duplicate_preset)
        preset_menu.addAction("Toggle favorite", self._toggle_favorite_preset)
        preset_menu.addAction("Set category...", self._set_preset_category)
        preset_menu.addSeparator()
        preset_menu.addAction("Bind to this device", self._bind_to_device)
        preset_menu.addAction("Delete", self._delete_preset)

        device_menu = bar.addMenu("Devices")
        device_menu.addAction("Refresh devices", self._refresh_devices)
        device_menu.addAction("Release to hardware", lambda: self._set_system_enabled(False))
        device_menu.addAction("Re-apply system EQ", lambda: self._enable_system("manual"))
        device_menu.addSeparator()
        device_menu.addAction("Panic / Restore Audio", self._panic)

        spectrum_menu = bar.addMenu("Spectrum")
        for label in ("Off", "Pre", "Post", "Both"):
            spectrum_menu.addAction(label, lambda checked=False, text=label: self._set_spectrum_mode(text))

        settings_menu = bar.addMenu("Settings")
        self._tray_action = QAction("Minimize to tray", self)
        self._tray_action.setCheckable(True)
        self._tray_action.setChecked(self.settings.minimize_to_tray)
        self._tray_action.toggled.connect(self._set_minimize_to_tray)
        settings_menu.addAction(self._tray_action)
        settings_menu.addAction("Clear clip indicators", self._reset_clip)

        help_menu = bar.addMenu("Help")
        help_menu.addAction("Diagnostics...", self._show_diagnostics)
        help_menu.addAction("About Copper EQ", self._show_about)

    def _refresh_devices(self) -> None:
        sinks = self.controller.sinks()
        self._refresh_device_combo(sinks)
        self._set_status(f"{len(sinks)} output device(s) found")

    def _set_minimize_to_tray(self, enabled: bool) -> None:
        self.settings.minimize_to_tray = bool(enabled)
        self._set_status("Minimize to tray on" if enabled else "Minimize to tray off")

    def _show_diagnostics(self) -> None:
        tools = self.controller.available_tools()
        missing = [name for name, ok in tools.items() if not ok]
        lines = [
            f"service unit: {self.controller.service_unit()}",
            f"unit active: {self.controller.unit_active()}",
            f"chain running: {self.controller.chain_running()}",
            f"default sink: {self.controller.default_sink() or '-'}",
            f"chain target: {self._target or '-'}",
            f"missing tools: {', '.join(missing) if missing else 'none'}",
            f"config: {self.paths.chain_conf}",
            f"presets: {self.paths.preset_dir}",
        ]
        QMessageBox.information(self, "Copper EQ diagnostics", "\n".join(lines))

    def _show_about(self) -> None:
        QMessageBox.about(
            self,
            f"About {APP_NAME}",
            f"{APP_NAME} {__version__}\n\n"
            "System-wide parametric and graphic equalizer for PipeWire.\n"
            "Audio processing runs inside libpipewire-module-filter-chain; "
            "the UI only generates configuration and control-port updates.",
        )

    def _build_header(self) -> QHBoxLayout:
        header = QHBoxLayout()
        header.setSpacing(10)

        titles = QVBoxLayout()
        titles.setSpacing(0)
        title = QLabel(APP_NAME)
        title.setObjectName("Heading")
        self._subtitle = QLabel("PipeWire filter-chain equalizer")
        self._subtitle.setObjectName("SubHeading")
        titles.addWidget(title)
        titles.addWidget(self._subtitle)
        header.addLayout(titles)
        header.addStretch(1)

        self._preset_combo = QComboBox()
        self._preset_combo.setMinimumWidth(150)
        self._preset_combo.setToolTip("Presets from ~/.config/copper-eq/presets")
        self._preset_combo.currentTextChanged.connect(self._on_preset_changed)
        header.addWidget(self._preset_combo)

        self._save_button = IconButton("Save", "Save the current settings as a preset")
        self._save_button.clicked.connect(self._save_preset_dialog)
        header.addWidget(self._save_button)

        self._preset_menu_button = IconButton("...", "Import, export and manage presets")
        self._preset_menu_button.clicked.connect(self._show_preset_menu)
        header.addWidget(self._preset_menu_button)

        self._undo_button = IconButton("Undo", "Undo the last change (Ctrl+Z)")
        self._undo_button.clicked.connect(self._undo)
        header.addWidget(self._undo_button)
        self._redo_button = IconButton("Redo", "Redo the last undone change (Ctrl+Shift+Z)")
        self._redo_button.clicked.connect(self._redo_action)
        header.addWidget(self._redo_button)

        header.addSpacing(12)
        self._ab_control = SegmentedControl(["A", "B"])
        self._ab_control.setToolTip("A/B comparison - switch between two settings")
        self._ab_control.changed.connect(self._switch_slot)
        header.addWidget(self._ab_control)

        self._bypass_switch = ToggleSwitch("Bypass")
        self._bypass_switch.setToolTip("Bypass the equalizer without stopping the chain (Ctrl+B)")
        self._bypass_switch.toggled.connect(self._set_bypass)
        header.addWidget(self._bypass_switch)

        self._system_switch = ToggleSwitch("System EQ")
        self._system_switch.setToolTip("Route the default output through the virtual sink")
        self._system_switch.toggled.connect(self._set_system_enabled)
        header.addWidget(self._system_switch)

        return header

    def _build_sidebar(self) -> QScrollArea:
        container = QWidget()
        column = QVBoxLayout(container)
        column.setContentsMargins(0, 0, 4, 0)
        column.setSpacing(10)

        # -- band editor (first: the thing you actually adjust) ---------- #
        column.addWidget(self._build_band_card())

        # -- output ----------------------------------------------------- #
        output_card = SectionCard("Output device")
        self._device_combo = QComboBox()
        self._device_combo.currentIndexChanged.connect(self._on_device_combo_changed)
        output_card.body_layout().addWidget(self._device_combo)
        self._inputs_label = ValueDisplay("inputs: -")
        self._inputs_label.setToolTip("Input devices reported by PipeWire")
        output_card.body_layout().addWidget(self._inputs_label)
        self._chain_state = ValueDisplay("chain: unknown")
        output_card.body_layout().addWidget(self._chain_state)
        column.addWidget(output_card)

        # -- gain staging ----------------------------------------------- #
        gain_card = SectionCard("Gain staging")
        knobs = QHBoxLayout()
        knobs.setSpacing(8)
        self._preamp_knob = Knob("Preamp", PREAMP_MIN, PREAMP_MAX, 0.0, " dB", decimals=1, default_value=0.0)
        self._preamp_knob.setToolTip("Input trim before the EQ bands")
        self._preamp_knob.valueChanged.connect(self._on_preamp)
        knobs.addWidget(self._preamp_knob, 0, Qt.AlignmentFlag.AlignHCenter)
        knobs.addStretch(1)
        gain_card.body_layout().addLayout(knobs)

        toggles = QHBoxLayout()
        toggles.setSpacing(10)
        self._auto_gain_switch = ToggleSwitch("Auto gain")
        self._auto_gain_switch.setToolTip("Trim the preamp by the largest boost in the curve")
        self._auto_gain_switch.toggled.connect(self._set_auto_gain)
        toggles.addWidget(self._auto_gain_switch)
        self._limiter_switch = ToggleSwitch("Limiter")
        self._limiter_switch.setToolTip("Brickwall limiter at 0 dBFS")
        self._limiter_switch.toggled.connect(self._set_limiter)
        toggles.addWidget(self._limiter_switch)
        toggles.addStretch(1)
        gain_card.body_layout().addLayout(toggles)

        ceiling_row = QHBoxLayout()
        ceiling_row.setSpacing(8)
        self._limiter_knob = Knob(
            "Ceiling", LIMITER_DB_MIN, LIMITER_DB_MAX, 0.0, " dBFS", decimals=1, default_value=0.0
        )
        self._limiter_knob.setToolTip("Limiter clamp ceiling in dBFS (0 = full scale)")
        self._limiter_knob.valueChanged.connect(self._on_limiter_threshold)
        ceiling_row.addWidget(self._limiter_knob, 0, Qt.AlignmentFlag.AlignHCenter)
        self._snap_switch = ToggleSwitch("Snap 1/24 oct")
        self._snap_switch.setToolTip("Snap dragged and added bands to a musical frequency grid")
        self._snap_switch.toggled.connect(self._set_snap)
        ceiling_row.addWidget(self._snap_switch)
        ceiling_row.addStretch(1)
        gain_card.body_layout().addLayout(ceiling_row)

        self._preamp_readout = ValueDisplay("0.0 dB")
        gain_card.body_layout().addWidget(self._preamp_readout)
        column.addWidget(gain_card)

        # -- channel mode ----------------------------------------------- #
        channel_card = SectionCard("Channels")
        self._channel_control = SegmentedControl(
            [mode.display_name for mode in ChannelMode]
        )
        self._channel_control.changed.connect(self._set_channel_mode)
        channel_card.body_layout().addWidget(self._channel_control)
        column.addWidget(channel_card)

        # -- view ------------------------------------------------------- #
        view_card = SectionCard("View")
        self._view_control = SegmentedControl(["Parametric", "Graphic"])
        self._view_control.changed.connect(self._set_view)
        view_card.body_layout().addWidget(self._view_control)
        self._graphic_control = SegmentedControl([f"{size} band" for size in GRAPHIC_SIZES])
        self._graphic_control.changed.connect(self._set_graphic_size)
        view_card.body_layout().addWidget(self._graphic_control)
        column.addWidget(view_card)

        # -- metering --------------------------------------------------- #
        meter_card = SectionCard("Levels")
        self._meter_in_widget = StereoMeter("IN  pre-EQ")
        self._meter_in_widget.set_orientation(True)
        self._meter_out_widget = StereoMeter("OUT post-EQ")
        self._meter_out_widget.set_orientation(True)
        meters = QHBoxLayout()
        meters.setSpacing(10)
        meters.addWidget(self._meter_in_widget)
        meters.addWidget(self._meter_out_widget)
        meter_card.body_layout().addLayout(meters)

        self._gr_meter = GainReductionMeter("Over ceiling")
        self._gr_meter.setToolTip(
            "Output peak above the limiter ceiling (estimated from the output meter)"
        )
        meter_card.body_layout().addWidget(self._gr_meter)
        self._peak_label = ValueDisplay("peak: -")
        meter_card.body_layout().addWidget(self._peak_label)

        spectrum_row = QHBoxLayout()
        self._spectrum_control = SegmentedControl(["Off", "Pre", "Post", "Both"])
        self._spectrum_control.changed.connect(self._set_spectrum_mode)
        spectrum_row.addWidget(self._spectrum_control, 1)
        reset_clip = IconButton("Reset", "Clear the clip indicators")
        reset_clip.clicked.connect(self._reset_clip)
        spectrum_row.addWidget(reset_clip)
        meter_card.body_layout().addLayout(spectrum_row)
        column.addWidget(meter_card)

        column.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidget(container)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFixedWidth(316)
        return scroll

    def _build_band_card(self) -> SectionCard:
        band_card = SectionCard("Band")
        self._band_title = ValueDisplay("no band selected")
        self._band_title.setToolTip(
            "Drag a node on the graph, double-click empty graph space to add a band, "
            "or press Add band"
        )
        band_card.body_layout().addWidget(self._band_title)

        self._type_combo = QComboBox()
        for kind in FilterType:
            self._type_combo.addItem(kind.display_name, kind.value)
        self._type_combo.currentIndexChanged.connect(self._on_type_changed)
        band_card.body_layout().addWidget(self._type_combo)

        grid = QGridLayout()
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(4)
        self._freq_knob = Knob("Freq", 0.0, FREQ_KNOB_MAX, 0.0, "", decimals=0)
        self._freq_knob.set_value_formatter(lambda position: format_hz(_knob_to_hz(position)))
        self._freq_knob.valueChanged.connect(self._on_freq_knob)
        self._gain_knob = Knob("Gain", GAIN_MIN, GAIN_MAX, 0.0, " dB", decimals=1, default_value=0.0)
        self._gain_knob.valueChanged.connect(self._on_gain_knob)
        self._q_knob = Knob("Q", 0.0, Q_KNOB_MAX, 0.0, "", decimals=0)
        self._q_knob.set_value_formatter(lambda position: format_q(_knob_to_q(position)))
        self._q_knob.valueChanged.connect(self._on_q_knob)
        grid.addWidget(self._freq_knob, 0, 0)
        grid.addWidget(self._gain_knob, 0, 1)
        grid.addWidget(self._q_knob, 0, 2)
        band_card.body_layout().addLayout(grid)

        band_actions = QHBoxLayout()
        self._enable_switch = ToggleSwitch("On")
        self._enable_switch.toggled.connect(self._set_band_enabled)
        band_actions.addWidget(self._enable_switch)
        self._add_button = QPushButton("Add band")
        self._add_button.setToolTip("Add a band at 1 kHz (or double-click the graph)")
        self._add_button.clicked.connect(self._add_band)
        band_actions.addWidget(self._add_button)
        self._delete_button = QPushButton("Delete")
        self._delete_button.clicked.connect(self._delete_band)
        band_actions.addWidget(self._delete_button)
        band_actions.addStretch(1)
        band_card.body_layout().addLayout(band_actions)
        return band_card

    def _build_footer(self) -> QHBoxLayout:
        footer = QHBoxLayout()
        footer.setSpacing(8)
        self._status_label = QLabel("")
        self._status_label.setObjectName("Dim")
        self._status_label.setWordWrap(False)
        footer.addWidget(self._status_label, 1)
        self._panic_button = QPushButton("Panic / Restore Audio")
        self._panic_button.setObjectName("Danger")
        self._panic_button.setToolTip("Immediately hand playback back to the hardware sink")
        self._panic_button.clicked.connect(self._panic)
        footer.addWidget(self._panic_button)
        chain = QLabel(f"pipewire filter-chain  -  {APP_NAME} {__version__}")
        chain.setObjectName("Dim")
        footer.addWidget(chain)
        return footer

    def _build_shortcuts(self) -> None:
        self._shortcut("Ctrl+B", self._toggle_bypass_shortcut)
        self._shortcut("Ctrl+S", self._save_preset_dialog)
        self._shortcut(PANIC_HINT, self._panic)
        self._shortcut("F5", lambda: self._enable_system("manual"))
        self._shortcut("Ctrl+Q", self._quit)
        self._shortcut("Ctrl+Z", self._undo)
        self._shortcut("Ctrl+Shift+Z", self._redo_action)
        self._shortcut("Ctrl+D", self._duplicate_band)
        self._shortcut("Ctrl+R", self._reset_band)
        self._shortcut("Delete", self._delete_band)
        self._shortcut("S", self._toggle_solo_selected)

    def _shortcut(self, sequence: str, slot: Callable[[], None]) -> None:
        shortcut = QShortcut(QKeySequence(sequence), self)
        shortcut.activated.connect(slot)

    def _build_tray(self) -> None:
        self.tray = None
        try:
            from .tray import TrayIcon

            if not TrayIcon.available():
                return
            icon = QApplication.windowIcon()
            self.tray = TrayIcon(icon, self)
            self.tray.showRequested.connect(self._show_window)
            self.tray.quitRequested.connect(self._quit)
            self.tray.presetSelected.connect(self._load_preset_by_name)
            self.tray.bypassToggled.connect(self._set_bypass)
            self.tray.panicRequested.connect(self._panic)
            self.tray.reloadRequested.connect(lambda: self._enable_system("tray"))
            self.tray.set_shortcut_hint(PANIC_HINT)
            self.tray.show()
        except Exception as exc:  # pragma: no cover - no AppIndicator / headless
            _LOG.info("tray unavailable: %s", exc)
            self.tray = None

    # ------------------------------------------------------------------ #
    # startup
    # ------------------------------------------------------------------ #
    def _startup(self) -> None:
        self._seed_flat_bands()
        self._watcher.start()
        self._refresh_presets()
        heal = _Task(lambda: self.controller.ensure_routing(self._target), self)
        heal.done.connect(self._after_self_heal)
        heal.failed.connect(self._on_task_failed)
        self._track(heal)
        heal.start()
        QTimer.singleShot(150, self._resolve_startup_target)

    def _seed_flat_bands(self) -> None:
        """Start a fresh session with a flat 10-band layout to drag.

        Without this an empty state renders a curve with no nodes, so there is
        nothing to grab on the graph. Every seeded band is at 0 dB, so the
        audio stays bit-transparent until the user moves something.
        """
        if self.state.bands:
            if not self._selected_id:
                self._selected_id = self.state.sorted_bands()[0].id
                self._refresh_band_editor()
                self.canvas.select_band(self._selected_id)
            return
        for freq in FLAT_BAND_FREQS:
            self.state.add_band(freq=freq, gain=0.0, q=FLAT_BAND_Q)
        if self.state.bands:
            self._selected_id = self.state.sorted_bands()[0].id
            self.canvas.select_band(self._selected_id)
        self._refresh_all()
        self._on_state_changed(structural=True)

    def _after_self_heal(self, result: object) -> None:
        steps = result if isinstance(result, list) else []
        if steps:
            self._set_status("Recovered: " + "; ".join(name for name, _ok in steps))
            self._refresh_chain_state()

    def _resolve_startup_target(self) -> None:
        sinks = self.controller.sinks()
        if sinks:
            self._refresh_device_combo(sinks)
        self._target = self.controller.resolve_target(self._target) or self._target
        if self._target:
            self.settings.target_sink = self._target
        if not self._target:
            self._set_status("No hardware sink found - connect an output device")
            return
        preset = self.presets.find_by_device(self._target)
        if preset is not None and preset.name != self.state.name:
            self._load_preset(preset.name, apply=False)
        self._enable_system("startup")

    # ------------------------------------------------------------------ #
    # state plumbing
    # ------------------------------------------------------------------ #
    def _effective_state(self) -> EQState:
        state = self.state
        if self._solo_id:
            state = state.copy()
            for band in state.bands:
                if band.id != self._solo_id:
                    band.enabled = False
        return state

    def _selected_band(self) -> Band | None:
        return self.state.band(self._selected_id) if self._selected_id else None

    # ------------------------------------------------------------------ #
    # undo / redo
    # ------------------------------------------------------------------ #
    def _record_history(self) -> None:
        """Remember the state *before* a change, coalescing fast drag bursts."""
        now = time.monotonic()
        if now - self._last_history < HISTORY_COALESCE_S:
            return
        self._last_history = now
        self._history.append(self.state.to_dict())
        del self._history[:-HISTORY_LIMIT]
        self._redo.clear()
        self._refresh_history_buttons()

    def _refresh_history_buttons(self) -> None:
        self._undo_button.setEnabled(bool(self._history))
        self._redo_button.setEnabled(bool(self._redo))

    def _undo(self) -> None:
        if not self._history:
            self._set_status("Nothing to undo")
            return
        self._redo.append(self.state.to_dict())
        self._restore_snapshot(self._history.pop())
        self._set_status("Undo")

    def _redo_action(self) -> None:
        if not self._redo:
            self._set_status("Nothing to redo")
            return
        self._history.append(self.state.to_dict())
        self._restore_snapshot(self._redo.pop())
        self._set_status("Redo")

    def _restore_snapshot(self, snapshot: dict[str, Any]) -> None:
        self.state = EQState.from_dict(snapshot)
        if not self.state.band(self._selected_id):
            self._selected_id = self.state.bands[0].id if self.state.bands else ""
        self._solo_id = ""
        self._refresh_all()
        self._on_state_changed(structural=True)

    def _save_settings(self) -> None:
        self.settings.window_geometry = self.geometry_string()
        self.settings.snap_frequency = self.canvas.snap_enabled()
        save_settings(self.paths.settings_file, self.settings)

    def _on_state_changed(self, *, structural: bool = False) -> None:
        effective = self._effective_state()
        self.canvas.refresh_curve()
        self._refresh_band_editor()
        self._refresh_readouts()
        if structural or filter_chain.needs_reload(self._applied, effective):
            self._enable_system("structural")
        else:
            self._live_timer.start()

    def _flush_live(self) -> None:
        if self._enabled:
            self._live.request(self._effective_state())

    def _track(self, task: _Task) -> None:
        self._tasks.append(task)

        def _cleanup() -> None:
            if task in self._tasks:
                self._tasks.remove(task)
            if self._reload_task is task:
                self._reload_task = None

        task.finished.connect(_cleanup, Qt.ConnectionType.QueuedConnection)

    # ------------------------------------------------------------------ #
    # chain lifecycle
    # ------------------------------------------------------------------ #
    def _enable_system(self, reason: str = "manual") -> None:
        """Write the config and (re)start the filter chain."""
        if self._reload_task is not None and self._reload_task.isRunning():
            self._pending_reload = True
            return
        if not self._target:
            self._target = self.controller.resolve_target() or ""
            if self._target:
                self.settings.target_sink = self._target
        if not self._target:
            self._set_status("No output device selected")
            return
        state = self._effective_state()
        written = self.controller.write_conf(
            state, target_sink=self._target, rate=self.settings.last_rate
        )
        if not written.ok:
            self._set_status(f"Cannot write filter-chain config: {written.error}")
            return
        self._inflight = state
        self._set_status("Applying filter chain...")
        task = _Task(self._chain_work, self)
        task.done.connect(self._on_chain_ready)
        task.failed.connect(self._on_task_failed)
        self._reload_task = task
        self._track(task)
        task.start()
        _LOG.info("filter-chain reload requested (%s)", reason)

    def _chain_work(self) -> list[tuple[str, bool]]:
        steps: list[tuple[str, bool]] = []
        restarted = self.controller.restart_chain()
        steps.append((f"restart {self.controller.service_unit()}", restarted.ok))
        ready = self.controller.wait_for_sink(6.0)
        steps.append((f"{filter_chain.SINK_NODE_NAME} available", ready))
        if ready:
            state = self._inflight
            if state is not None:
                applied = self.controller.apply_live(state)
                steps.append(("apply all controls", applied.ok))
            routed = self.controller.set_default_sink(filter_chain.SINK_NODE_NAME)
            steps.append((f"route default output through {filter_chain.SINK_NODE_NAME}", routed.ok))
        return steps

    def _on_chain_ready(self, result: object) -> None:
        steps = result if isinstance(result, list) else []
        if self._inflight is not None:
            self._applied = self._inflight.copy()
            self._inflight = None
        self._enabled = self.controller.chain_running()
        failures = [name for name, ok in steps if not ok]
        if failures:
            self._set_status("Chain warning: " + ", ".join(failures))
        else:
            self._set_status(f"System EQ active via {self._target or 'hardware sink'}")
        self._sync_switches()
        self._refresh_chain_state()
        if self._enabled:
            self._start_meters()
        if self._pending_reload:
            self._pending_reload = False
            self._enable_system("queued")

    def _on_task_failed(self, message: str) -> None:
        self._set_status(f"Error: {message}")

    def _set_system_enabled(self, enabled: bool) -> None:
        if enabled == self._enabled:
            return
        if enabled:
            self._enable_system("user")
            return
        self._enabled = False
        steps = self.controller.release(self._target)
        failures = [name for name, ok in steps if not ok]
        message = f"Released to {self._target or 'hardware sink'}"
        if failures:
            message += " - " + "; ".join(failures)
        self._set_status(message)
        self._stop_meters()
        self._refresh_chain_state()

    def _panic(self) -> None:
        self._panic_button.setEnabled(False)
        self._set_status("Panic: restoring hardware playback...")
        task = _Task(lambda: self.controller.panic(self._target), self)
        task.done.connect(self._after_panic)
        task.failed.connect(self._on_task_failed)
        self._track(task)
        task.start()

    def _after_panic(self, result: object) -> None:
        steps = result if isinstance(result, list) else []
        self._panic_button.setEnabled(True)
        self._enabled = False
        self._stop_meters()
        self._sync_switches()
        self._refresh_chain_state()
        self._set_status("Panic: playback restored to hardware" if any(ok for _n, ok in steps) else "Panic failed")
        box = QMessageBox(self)
        box.setWindowTitle("Panic / Restore Audio")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText("Playback was handed back to the hardware sink.")
        box.setDetailedText(format_steps(steps) or "no steps ran")
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        box.open()

    def _toggle_bypass_shortcut(self) -> None:
        self._bypass_switch.setChecked(not self._bypass_switch.isChecked())

    def _set_bypass(self, bypassed: bool) -> None:
        if self.state.bypass == bypassed:
            return
        self._record_history()
        self.state.bypass = bool(bypassed)
        self._sync_switches()
        self.canvas.refresh_curve()
        self._on_state_changed()

    # ------------------------------------------------------------------ #
    # meters
    # ------------------------------------------------------------------ #
    def _start_meters(self) -> None:
        if not self._enable_metering:
            return
        settings = self.settings
        self._meter_in.configure(
            device=filter_chain.SINK_NODE_NAME,
            fft_size=settings.fft_size,
            smoothing=settings.smoothing,
            mode="both",
            rate=settings.last_rate,
            floor_db=settings.spectrum_floor,
        )
        if not self._meter_in.isRunning():
            self._meter_in.start()
        for meter in (self._meter_in_widget, self._meter_out_widget):
            meter.set_decay(settings.meter_decay)
            meter.set_hold_seconds(settings.meter_hold)
        if self._target:
            self._meter_out.configure(
                device=self._target,
                fft_size=settings.fft_size,
                smoothing=settings.smoothing,
                mode="both",
                rate=settings.last_rate,
                floor_db=settings.spectrum_floor,
            )
            if not self._meter_out.isRunning():
                self._meter_out.start()

    def _stop_meters(self) -> None:
        for worker in (self._meter_in, self._meter_out):
            with contextlib.suppress(Exception):  # pragma: no cover - shutdown path
                worker.stop()
        self._in_frame = None
        self._out_frame = None
        self.canvas.set_spectrum(None)

    def _on_in_frame(self, frame: object) -> None:
        if isinstance(frame, SpectrumFrame):
            self._in_frame = frame
            self._meter_in_widget.set_levels(
                frame.rms_db[0], frame.rms_db[1], frame.peak_db[0], frame.peak_db[1]
            )

    def _on_out_frame(self, frame: object) -> None:
        if isinstance(frame, SpectrumFrame):
            self._out_frame = frame
            peak = max(frame.peak_db[0], frame.peak_db[1])
            if frame.peak_freq > 0:
                self._peak_label.set_value(
                    f"peak: {format_hz(frame.peak_freq)}  {peak:+.1f} dB"
                )
            else:
                self._peak_label.set_value(f"peak: -  {peak:+.1f} dB")

    def _on_meter_error(self, message: str) -> None:
        if self._enabled and "not available" not in message:
            self._set_status(f"Meter: {message}")

    def _paint_levels(self) -> None:
        out = self._out_frame
        if out is not None:
            self._meter_out_widget.set_levels(
                out.rms_db[0], out.rms_db[1], out.peak_db[0], out.peak_db[1]
            )
            if self.state.limiter:
                peak = max(out.peak_db[0], out.peak_db[1])
                ceiling = self.state.limiter_threshold
                self._over_ceiling = max(0.0, peak - ceiling) if peak > -120.0 else 0.0
            else:
                self._over_ceiling = 0.0
            self._gr_meter.set_reduction(-self._over_ceiling)
        mode = self.settings.spectrum_mode
        if mode == "off":
            self.canvas.set_spectrum(None)
            return
        pre = post = None
        freqs = None
        if self._in_frame is not None and mode in ("pre", "both"):
            freqs = self._in_frame.freqs
            pre = self._in_frame.pre_db
        if self._out_frame is not None and mode in ("post", "both"):
            post = self._out_frame.post_db
            if freqs is None:
                freqs = self._out_frame.freqs
        if freqs is None:
            self.canvas.set_spectrum(None)
            return
        self.canvas.set_spectrum(freqs, pre, post)

    def _reset_clip(self) -> None:
        self._meter_in_widget.reset_clip()
        self._meter_out_widget.reset_clip()

    def _set_spectrum_mode(self, label: str) -> None:
        mapping = {"Off": "off", "Pre": "pre", "Post": "post", "Both": "both"}
        self.settings.spectrum_mode = mapping.get(label, "both")
        self.canvas.set_spectrum_visible(self.settings.spectrum_mode != "off")
        if self.settings.spectrum_mode == "off":
            self.canvas.set_spectrum(None)

    @property
    def spectrum_mode(self) -> str:
        return self.settings.spectrum_mode

    # ------------------------------------------------------------------ #
    # editing
    # ------------------------------------------------------------------ #
    def _on_band_moved(self, band_id: str, freq: float, gain: float) -> None:
        band = self.state.band(band_id)
        if band is None:
            return
        self._record_history()
        snapped = snap_frequency(freq) if self.settings.snap_frequency else float(freq)
        band.freq = clamp(snapped, 20.0, 20000.0)
        if band.type.uses_gain:
            band.gain = clamp(float(gain), GAIN_MIN, GAIN_MAX)
        self._selected_id = band_id
        self._on_state_changed()

    def _on_band_q(self, band_id: str, q: float) -> None:
        band = self.state.band(band_id)
        if band is None:
            return
        self._record_history()
        band.q = clamp(float(q), Q_MIN, Q_MAX)
        self._selected_id = band_id
        self._on_state_changed()

    def _on_band_selected(self, band_id: str) -> None:
        self._selected_id = band_id if self.state.band(band_id) else ""
        self.canvas.select_band(self._selected_id)
        self._refresh_band_editor()

    def _on_band_context(self, band_id: str, position: object) -> None:
        band = self.state.band(band_id)
        if band is None:
            return
        self._selected_id = band_id
        self.canvas.select_band(band_id)
        self._refresh_band_editor()
        menu = QMenu(self)
        type_menu = menu.addMenu("Filter type")
        for kind in FilterType:
            action = QAction(kind.display_name, type_menu)
            action.setCheckable(True)
            action.setChecked(kind is band.type)
            action.triggered.connect(lambda _checked=False, k=kind: self._change_type(k))
            type_menu.addAction(action)
        menu.addSeparator()
        solo = QAction("Solo band", menu)
        solo.setCheckable(True)
        solo.setChecked(self._solo_id == band_id)
        solo.triggered.connect(lambda checked=False, bid=band_id: self._toggle_solo(bid))
        menu.addAction(solo)
        enable = QAction("Disable band" if band.enabled else "Enable band", menu)
        enable.triggered.connect(self._toggle_band_enabled)
        menu.addAction(enable)
        duplicate = QAction("Duplicate band", menu)
        duplicate.triggered.connect(self._duplicate_band)
        menu.addAction(duplicate)
        reset = QAction("Reset band", menu)
        reset.triggered.connect(self._reset_band)
        menu.addAction(reset)
        menu.addSeparator()
        delete = QAction("Delete band", menu)
        delete.triggered.connect(self._delete_band)
        menu.addAction(delete)
        point = position if isinstance(position, QPoint) else None
        if point is not None:
            menu.exec(point)
        else:  # pragma: no cover - defensive
            menu.exec(self.mapToGlobal(self.rect().center()))

    def _refresh_band_editor(self) -> None:
        band = self._selected_band()
        enabled = band is not None
        editable: list[QWidget] = [
            self._type_combo,
            self._freq_knob,
            self._gain_knob,
            self._q_knob,
            self._enable_switch,
            self._delete_button,
        ]
        for widget in editable:
            widget.setEnabled(enabled)
        self._gain_knob.setEnabled(enabled and bool(band and band.type.uses_gain))
        if band is None:
            self._band_title.set_value("no band selected")
            return
        self._band_title.set_value(f"{band.type.display_name} - {format_hz(band.freq)}")
        blocked = [
            self._type_combo,
            self._freq_knob,
            self._gain_knob,
            self._q_knob,
            self._enable_switch,
        ]
        states = [w.blockSignals(True) for w in blocked]
        try:
            index = self._type_combo.findData(band.type.value)
            if index >= 0:
                self._type_combo.setCurrentIndex(index)
            self._freq_knob.set_value(_hz_to_knob(band.freq))
            self._gain_knob.set_value(band.gain_for(self.state.roles[0]))
            self._q_knob.set_value(_q_to_knob(band.q))
            self._enable_switch.setChecked(band.enabled)
        finally:
            for widget, previous in zip(blocked, states, strict=True):
                widget.blockSignals(previous)

    def _refresh_readouts(self) -> None:
        effective = self.state.effective_preamp()
        if self.state.auto_gain:
            self._preamp_readout.set_value(
                f"{format_db(effective)}  (auto {format_db(self.state.auto_preamp())})"
            )
        else:
            self._preamp_readout.set_value(format_db(effective))
        self._refresh_chain_state()

    def _refresh_chain_state(self) -> None:
        running = self.controller.chain_running()
        default = self.controller.is_chain_default()
        self._chain_state.set_value(
            f"chain: {'running' if running else 'stopped'}   default: {'eq' if default else 'hardware'}"
        )

    def _sync_switches(self) -> None:
        for widget, value in (
            (self._bypass_switch, self.state.bypass),
            (self._system_switch, self._enabled),
            (self._auto_gain_switch, self.state.auto_gain),
            (self._limiter_switch, self.state.limiter),
        ):
            blocked = widget.blockSignals(True)
            widget.setChecked(bool(value))
            widget.blockSignals(blocked)
        if self.tray is not None:
            self.tray.set_bypass(self.state.bypass)

    def _refresh_all(self) -> None:
        self.canvas.set_state(self.state)
        self._selected_id = self._selected_id if self.state.band(self._selected_id) else ""
        self.canvas.select_band(self._selected_id)
        self._sync_switches()
        self._refresh_band_editor()
        self._refresh_readouts()
        self._refresh_presets()
        self._refresh_view_controls()
        self._preamp_knob.set_value(self.state.preamp)
        blocked = self._limiter_knob.blockSignals(True)
        self._limiter_knob.set_value(self.state.limiter_threshold)
        self._limiter_knob.blockSignals(blocked)
        self._limiter_knob.setEnabled(self.state.limiter)
        snap = self._snap_switch.blockSignals(True)
        self._snap_switch.setChecked(self.settings.snap_frequency)
        self._snap_switch.blockSignals(snap)
        self.canvas.set_snap(self.settings.snap_frequency)
        self._refresh_history_buttons()

    def _refresh_view_controls(self) -> None:
        view = self.state.view
        self._view_control.set_current(view.display_name)
        self._graphic_control.set_current(
            f"{self.state.graphic_size} band"
        )
        self._graphic_control.setVisible(view is ViewMode.GRAPHIC)
        self._channel_control.set_current(self.state.channel_mode.display_name)
        self._spectrum_control.set_current(
            {"off": "Off", "pre": "Pre", "post": "Post", "both": "Both"}.get(
                self.settings.spectrum_mode, "Both"
            )
        )
        self.canvas.set_spectrum_visible(self.settings.spectrum_mode != "off")

    # -- control callbacks ---------------------------------------------- #
    def _on_preamp(self, value: float) -> None:
        self._record_history()
        self.state.preamp = clamp(float(value), PREAMP_MIN, PREAMP_MAX)
        self._on_state_changed()

    def _set_auto_gain(self, enabled: bool) -> None:
        self._record_history()
        self.state.auto_gain = bool(enabled)
        self._on_state_changed()

    def _set_limiter(self, enabled: bool) -> None:
        self._record_history()
        self.state.limiter = bool(enabled)
        self._limiter_knob.setEnabled(self.state.limiter)
        if not self.state.limiter:
            self._over_ceiling = 0.0
            self._gr_meter.set_reduction(0.0)
        self._on_state_changed()

    def _on_limiter_threshold(self, value: float) -> None:
        self._record_history()
        self.state.limiter_threshold = clamp(float(value), LIMITER_DB_MIN, LIMITER_DB_MAX)
        self._on_state_changed()

    def _set_snap(self, enabled: bool) -> None:
        self.settings.snap_frequency = bool(enabled)
        self.canvas.set_snap(self.settings.snap_frequency)
        self._set_status("Frequency snap on" if enabled else "Frequency snap off")

    def _toggle_solo_selected(self) -> None:
        if self._selected_id:
            self._toggle_solo(self._selected_id)

    def _reset_band(self) -> None:
        band = self._selected_band()
        if band is None:
            return
        self._record_history()
        band.reset(freq=band.freq)
        self._on_state_changed()

    def _add_band_at(self, freq: float, gain: float) -> None:
        if len(self.state.bands) >= MAX_BANDS:
            self._set_status(f"Maximum of {MAX_BANDS} bands reached")
            return
        self._record_history()
        target = snap_frequency(freq) if self.settings.snap_frequency else clamp(freq, 20.0, 20000.0)
        band = self.state.add_band(freq=target, gain=clamp(gain, GAIN_MIN, GAIN_MAX), q=1.0)
        if band is None:
            return
        self._selected_id = band.id
        self.canvas.select_band(band.id)
        self._on_state_changed(structural=True)
        self._set_status(f"Added band at {format_hz(band.freq)}")

    def _on_freq_knob(self, position: float) -> None:
        band = self._selected_band()
        if band is None:
            return
        self._record_history()
        band.freq = _knob_to_hz(position)
        self._on_state_changed()

    def _on_gain_knob(self, value: float) -> None:
        band = self._selected_band()
        if band is None:
            return
        self._record_history()
        band.set_gain_for(self.state.roles[0], clamp(float(value), GAIN_MIN, GAIN_MAX))
        self._on_state_changed()

    def _on_q_knob(self, position: float) -> None:
        band = self._selected_band()
        if band is None:
            return
        self._record_history()
        band.q = _knob_to_q(position)
        self._on_state_changed()

    def _on_type_changed(self, index: int) -> None:
        value = self._type_combo.itemData(index)
        if not value:
            return
        self._change_type(FilterType(value))

    def _change_type(self, kind: FilterType) -> None:
        band = self._selected_band()
        if band is None or band.type is kind:
            return
        self._record_history()
        band.type = kind
        self._on_state_changed(structural=True)

    def _set_band_enabled(self, enabled: bool) -> None:
        band = self._selected_band()
        if band is None or band.enabled == enabled:
            return
        self._record_history()
        band.enabled = bool(enabled)
        self._on_state_changed(structural=True)

    def _toggle_band_enabled(self) -> None:
        band = self._selected_band()
        if band is not None:
            self._set_band_enabled(not band.enabled)

    def _toggle_solo(self, band_id: str) -> None:
        self._solo_id = "" if self._solo_id == band_id else band_id
        self._on_state_changed(structural=True)

    def _add_band(self) -> None:
        if len(self.state.bands) >= MAX_BANDS:
            self._set_status(f"Maximum of {MAX_BANDS} bands reached")
            return
        self._record_history()
        band = self.state.add_band(freq=1000.0, gain=0.0, q=1.0)
        if band is None:
            return
        self._selected_id = band.id
        self.canvas.select_band(band.id)
        self._on_state_changed(structural=True)

    def _duplicate_band(self) -> None:
        band = self._selected_band()
        if band is None or len(self.state.bands) >= MAX_BANDS:
            return
        self._record_history()
        clone = self.state.add_band(
            type=band.type,
            freq=clamp(band.freq * 1.05, 20.0, 20000.0),
            gain=band.gain,
            q=band.q,
            slope=band.slope,
        )
        if clone is not None:
            self._selected_id = clone.id
            self.canvas.select_band(clone.id)
            self._on_state_changed(structural=True)

    def _delete_band(self) -> None:
        self._record_history()
        if self._selected_id and self.state.remove_band(self._selected_id):
            if self._solo_id == self._selected_id:
                self._solo_id = ""
            self._selected_id = ""
            self.canvas.select_band("")
            self._on_state_changed(structural=True)

    def _set_channel_mode(self, label: str) -> None:
        for mode in ChannelMode:
            if mode.display_name == label and mode is not self.state.channel_mode:
                self._record_history()
                self.state.channel_mode = mode
                self._on_state_changed(structural=True)
                return

    def _set_view(self, label: str) -> None:
        if label == ViewMode.GRAPHIC.display_name:
            self.state.apply_graphic(self.state.graphic_size)
            self._selected_id = self.state.bands[0].id if self.state.bands else ""
            self._on_state_changed(structural=True)
        elif self.state.view is not ViewMode.PARAMETRIC:
            self.state.view = ViewMode.PARAMETRIC
            self._graphic_control.setVisible(False)
        self._refresh_view_controls()

    def _set_graphic_size(self, label: str) -> None:
        try:
            size = int(label.split()[0])
        except (ValueError, IndexError):
            return
        if size == self.state.graphic_size and self.state.view is ViewMode.GRAPHIC:
            return
        self._record_history()
        self.state.apply_graphic(size)
        self._selected_id = self.state.bands[0].id if self.state.bands else ""
        self._refresh_view_controls()
        self._on_state_changed(structural=True)

    # ------------------------------------------------------------------ #
    # presets
    # ------------------------------------------------------------------ #
    def _refresh_presets(self) -> None:
        names = self.presets.names()
        blocked = self._preset_combo.blockSignals(True)
        self._preset_combo.clear()
        self._preset_combo.addItems(names)
        current = self.settings.preset or self.state.name
        index = self._preset_combo.findText(current)
        if index >= 0:
            self._preset_combo.setCurrentIndex(index)
        self._preset_combo.blockSignals(blocked)
        self._preset_combo.setEnabled(bool(names))
        if self.tray is not None:
            self.tray.set_presets(names, current)

    def _on_preset_changed(self, name: str) -> None:
        if name and name != self.state.name:
            self._load_preset_by_name(name)

    def _load_preset_by_name(self, name: str) -> None:
        self._load_preset(name, apply=True)

    def _load_preset(self, name: str, *, apply: bool = True) -> None:
        try:
            preset = self.presets.load(name)
        except (FileNotFoundError, ValueError) as exc:
            self._set_status(f"Cannot load preset: {exc}")
            return
        self._record_history()
        self.state = preset.state.copy()
        self._slots[self._slot] = self.state.copy()
        self.settings.preset = name
        self._selected_id = self.state.bands[0].id if self.state.bands else ""
        self._solo_id = ""
        self._refresh_all()
        if apply:
            self._on_state_changed(structural=True)
        self._set_status(f"Loaded preset '{name}'")

    def _save_preset_dialog(self) -> None:
        default = self.settings.preset or self.state.name or "My EQ"
        name, accepted = QInputDialog.getText(self, "Save preset", "Preset name:", text=default)
        name = name.strip()
        if not accepted or not name:
            return
        try:
            self.presets.save_state(name, self.state, device=self._target or "")
        except OSError as exc:
            self._set_status(f"Cannot save preset: {exc}")
            return
        self.state.name = name
        self.settings.preset = name
        self._refresh_presets()
        self._set_status(f"Saved preset '{name}'")

    def _show_preset_menu(self) -> None:
        menu = QMenu(self)
        import_action = menu.addAction("Import AutoEQ / EqualizerAPO...")
        import_action.triggered.connect(self._import_autoeq)
        export_action = menu.addMenu("Export")
        export_parametric = export_action.addAction("AutoEQ parametric (.txt)")
        export_parametric.triggered.connect(lambda: self._export_autoeq("parametric"))
        export_graphic = export_action.addAction("AutoEQ graphic (.txt)")
        export_graphic.triggered.connect(lambda: self._export_autoeq("graphic"))
        menu.addSeparator()
        bind = menu.addAction("Bind current preset to this device")
        bind.triggered.connect(self._bind_to_device)
        menu.addSeparator()
        rename = menu.addAction("Rename preset...")
        rename.triggered.connect(self._rename_preset)
        duplicate = menu.addAction("Duplicate preset...")
        duplicate.triggered.connect(self._duplicate_preset)
        favorite = menu.addAction("Toggle favorite")
        favorite.triggered.connect(self._toggle_favorite_preset)
        category = menu.addAction("Set category...")
        category.triggered.connect(self._set_preset_category)
        delete = menu.addAction(f"Delete preset '{self.settings.preset or self.state.name}'")
        delete.triggered.connect(self._delete_preset)
        menu.exec(self._preset_menu_button.mapToGlobal(QPoint(0, self._preset_menu_button.height())))

    def _import_autoeq(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self, "Import AutoEQ profile", str(self.paths.config_dir), "EQ profiles (*.txt);;All files (*)"
        )
        if not path:
            return
        from .. import autoeq

        result = autoeq.parse_file(Path(path))
        if not result.bands:
            detail = "\n".join(result.errors[:8]) or "no filters found"
            QMessageBox.warning(self, "AutoEQ import", f"Nothing usable in {Path(path).name}:\n{detail}")
            self._set_status("Import failed: no usable filters")
            return
        name = result.state.name or Path(path).stem
        self._record_history()
        try:
            self.presets.save_state(name, result.state, device=self._target or "")
        except OSError as exc:
            self._set_status(f"Import failed: {exc}")
            return
        self._refresh_presets()
        self._load_preset(name)
        message = f"Imported '{name}' ({len(result.bands)} bands)"
        if result.warnings:
            message += f" - {len(result.warnings)} warning(s)"
            QMessageBox.information(
                self,
                "AutoEQ import",
                message + "\n\n" + "\n".join(result.warnings[:10]),
            )
        self._set_status(message)

    def _export_autoeq(self, fmt: str) -> None:
        name = self.settings.preset or self.state.name
        suggested = f"{name}.txt"
        path, _filter = QFileDialog.getSaveFileName(
            self, "Export AutoEQ profile", str(self.paths.config_dir / suggested), "Text (*.txt)"
        )
        if not path:
            return
        try:
            self.presets.save_state(name, self.state, device=self._target or "")
            self.presets.export_autoeq(name, Path(path), format=fmt)
        except (OSError, ValueError) as exc:
            self._set_status(f"Export failed: {exc}")
            return
        self._set_status(f"Exported {path}")

    def _bind_to_device(self) -> None:
        name = self.settings.preset or self.state.name
        if not self._target:
            self._set_status("No output device to bind")
            return
        try:
            self.presets.save_state(name, self.state, device=self._target)
        except OSError as exc:
            self._set_status(f"Cannot bind preset: {exc}")
            return
        self.settings.device_presets[self._target] = name
        self._refresh_presets()
        self._set_status(f"'{name}' will load automatically for {self._target}")

    def _rename_preset(self) -> None:
        old = self.settings.preset or self.state.name
        if not old or not self.presets.exists(old):
            self._set_status("No saved preset to rename")
            return
        name, accepted = QInputDialog.getText(self, "Rename preset", "New name:", text=old)
        name = name.strip()
        if not accepted or not name or name == old:
            return
        if not self.presets.rename(old, name):
            self._set_status(f"Cannot rename to '{name}'")
            return
        self.settings.preset = name
        self.state.name = name
        for key, value in list(self.settings.device_presets.items()):
            if value == old:
                self.settings.device_presets[key] = name
        self._refresh_presets()
        self._set_status(f"Renamed '{old}' to '{name}'")

    def _duplicate_preset(self) -> None:
        name = self.settings.preset or self.state.name
        if not name or not self.presets.exists(name):
            self._set_status("No saved preset to duplicate")
            return
        clone = self.presets.duplicate(name)
        if not clone:
            self._set_status("Could not duplicate the preset")
            return
        self._refresh_presets()
        self._set_status(f"Duplicated '{name}' as '{clone}'")

    def _toggle_favorite_preset(self) -> None:
        name = self.settings.preset or self.state.name
        if not name or not self.presets.exists(name):
            return
        entry = next((item for item in self.presets.entries() if item.name == name), None)
        favorite = not bool(entry and entry.favorite)
        if self.presets.set_favorite(name, favorite):
            self._set_status(f"{'Favorited' if favorite else 'Unfavorited'} '{name}'")

    def _set_preset_category(self) -> None:
        name = self.settings.preset or self.state.name
        if not name or not self.presets.exists(name):
            return
        categories = self.presets.categories()
        hint = ", ".join(categories[:6]) if categories else "e.g. Headphones, Speakers"
        value, accepted = QInputDialog.getText(
            self, "Preset category", f"Category for '{name}' ({hint}):"
        )
        if not accepted:
            return
        if self.presets.set_category(name, value.strip()):
            self._set_status(f"Category set to '{value.strip()}'")

    def _delete_preset(self) -> None:
        name = self.settings.preset or self.state.name
        if not name:
            return
        if self.presets.delete(name):
            self._set_status(f"Deleted preset '{name}'")
            self.settings.preset = ""
            self._refresh_presets()
        else:
            self._set_status(f"Preset '{name}' not found")

    # ------------------------------------------------------------------ #
    # A/B
    # ------------------------------------------------------------------ #
    def _switch_slot(self, slot: str) -> None:
        if slot not in self._slots or slot == self._slot:
            return
        self._slots[self._slot] = self.state.copy()
        self._slot = slot
        self.state = self._slots[slot].copy()
        self._selected_id = self.state.bands[0].id if self.state.bands else ""
        self._refresh_all()
        self._on_state_changed(structural=filter_chain.needs_reload(self._applied, self.state))
        self._set_status(f"Auditioning settings {slot}")

    # ------------------------------------------------------------------ #
    # devices
    # ------------------------------------------------------------------ #
    def _refresh_device_combo(self, sinks: list[SinkInfo]) -> None:
        hardware = [sink for sink in sinks if not sink.is_copper]
        blocked = self._device_combo.blockSignals(True)
        self._device_combo.clear()
        for sink in hardware:
            label = getattr(sink, "display_label", "") or sink.display_name
            self._device_combo.addItem(label, sink.key)
            self._device_combo.setItemData(
                self._device_combo.count() - 1, sink.key, Qt.ItemDataRole.ToolTipRole
            )
        if self._target:
            index = self._device_combo.findData(self._target)
            if index >= 0:
                self._device_combo.setCurrentIndex(index)
        self._device_combo.blockSignals(blocked)

    def _on_device_combo_changed(self, index: int) -> None:
        key = self._device_combo.itemData(index)
        if not key or key == self._target:
            return
        self._target = str(key)
        self.settings.target_sink = self._target
        preset = self.presets.find_by_device(self._target)
        if preset is not None:
            self._load_preset(preset.name, apply=False)
        self._stop_meters()
        self._enable_system("device")

    def _on_sinks_changed(self, sinks: object) -> None:
        if not isinstance(sinks, list):
            return
        self._refresh_device_combo(sinks)
        hardware = [sink for sink in sinks if isinstance(sink, SinkInfo) and not sink.is_copper]
        if self._target and not any(sink.key == self._target for sink in hardware):
            new_target = self.controller.resolve_target(self._target)
            if new_target and new_target != self._target:
                self._target = new_target
                self.settings.target_sink = new_target
                preset = self.presets.find_by_device(new_target)
                if preset is not None:
                    self._load_preset(preset.name, apply=False)
                self._set_status(f"Output device changed - switching to {new_target}")
                self._stop_meters()
                self._enable_system("device")

    def _on_sources_changed(self, sources: object) -> None:
        if not isinstance(sources, list):
            return
        labels = [getattr(item, "display_label", "") or getattr(item, "name", "") for item in sources]
        self._inputs_label.set_value(f"inputs: {len(sources)}")
        self._inputs_label.setToolTip("\n".join(labels) or "no input devices")

    def _on_default_sink_changed(self, sink: object) -> None:
        if not isinstance(sink, SinkInfo) or sink.is_copper:
            return
        if sink.key == self._target:
            return
        self._target = sink.key
        self.settings.target_sink = sink.key
        preset = self.presets.find_by_device(sink.key)
        if preset is not None:
            self._load_preset(preset.name, apply=False)
        self._stop_meters()
        self._enable_system("device")

    # ------------------------------------------------------------------ #
    # misc
    # ------------------------------------------------------------------ #
    def _on_live_failed(self, message: str) -> None:
        self._set_status(f"Live update failed: {message}")

    def _set_status(self, message: str) -> None:
        self._status = message
        self._status_label.setText(message)
        if self.tray is not None:
            self.tray.set_status(message)

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        if hasattr(self, "_subtitle"):
            self._subtitle.setVisible(self.width() >= 1120)

    def changeEvent(self, event: Any) -> None:
        if (
            event.type() == QEvent.Type.WindowStateChange
            and self.isMinimized()
            and self.settings.minimize_to_tray
            and self.tray is not None
        ):
            QTimer.singleShot(0, self.hide)
        super().changeEvent(event)

    def start_minimized(self) -> None:
        if self.tray is not None:
            self.tray.show()
        self.hide()

    def _show_window(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()
        if self.tray is not None:
            self.tray.set_visible_window(True)

    def _quit(self) -> None:
        self._quitting = True
        self.close()

    def geometry_string(self) -> str:
        return base64.b64encode(self.saveGeometry().data()).decode("ascii")

    @staticmethod
    def geometry_from_string(value: str) -> QByteArray:
        return QByteArray(base64.b64decode(value))

    def save_state(self) -> None:
        payload = json.dumps(self.state.to_dict(), indent=2) + "\n"
        with contextlib.suppress(OSError):  # read-only homes are not fatal
            self.paths.state_file.write_text(payload, encoding="utf-8")

    def closeEvent(self, event: Any) -> None:
        if not self._quitting and self.tray is not None and self.tray.isVisible():
            event.ignore()
            self.hide()
            if self.tray is not None:
                self.tray.set_visible_window(False)
            self._set_status("Running in the tray")
            return
        self._shutdown()
        super().closeEvent(event)

    def _shutdown(self) -> None:
        if self._shut_down:
            return
        self._shut_down = True
        self._stop_meters()
        with contextlib.suppress(Exception):  # pragma: no cover - shutdown path
            self._watcher.stop()
        self._live.stop()
        for task in list(self._tasks):
            if task.isRunning():
                task.wait(1500)
        self._save_settings()
        self.save_state()


__all__ = ["MainWindow", "format_db", "format_hz", "format_q"]
