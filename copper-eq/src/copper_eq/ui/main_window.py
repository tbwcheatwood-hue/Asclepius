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
    QFileDialog,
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
from ..ipc import CommandRequest, CommandServer, default_socket_path, resolve_toggle
from ..model import (
    DEFAULT_LIMITER_CEILING,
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
    SURROUND_CHANNELS,
    Band,
    ChannelLayout,
    ChannelMode,
    EQState,
    FilterType,
    UpmixMode,
    ViewMode,
    clamp,
    inspect_ir_file,
    snap_frequency,
)
from ..paths import AppPaths
from ..presets import PresetManager
from ..settings import Settings, save_settings
from .ab_toolbar import ABToolbar
from .band_table import BandTable
from .convolver_panel import ConvolverPanel
from .device_bar import DeviceBar
from .eq_graph import EQGraphCanvas
from .formatting import (
    format_db,
    format_hz,
    format_q,
    hz_to_knob,
    knob_to_hz,
    knob_to_q,
    q_to_knob,
)
from .preset_drawer import PresetDrawer
from .settings_saver import SettingsSaver
from .spectrum_panel import SpectrumPanel
from .surround_panel import SurroundPanel
from .widgets import IconButton, Knob, SectionCard, SegmentedControl, ToggleSwitch, ValueDisplay

_LOG = logging.getLogger(__name__)

PANIC_HINT = "Ctrl+Shift+P"
LIVE_DEBOUNCE_MS = 30
PIXEL_TICK_MS = 16
HISTORY_LIMIT = 100
HISTORY_COALESCE_S = 0.8
#: Octave centres used for the flat starter layout of a fresh session.
FLAT_BAND_FREQS: tuple[float, ...] = (32.0, 64.0, 125.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0, 16000.0)
FLAT_BAND_Q = 1.41


def _hdmi_card_profiles(text: str) -> tuple[str, dict[str, Any]]:
    """Find the first HDMI card in ``pactl list cards`` output.

    Returns ``(card_name, {"active": ..., "profiles": [...]})`` or ``("", {})``
    when no card offers an ``output:hdmi-*`` profile.
    """
    cards: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    in_profiles = False
    for raw in str(text or "").splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if line.startswith("Card #"):
            current = {"name": "", "active": "", "profiles": []}
            cards.append(current)
            in_profiles = False
            continue
        if current is None:
            continue
        if stripped.startswith("Name:"):
            current["name"] = stripped.split(":", 1)[1].strip()
            continue
        if stripped.startswith("Active Profile:"):
            current["active"] = stripped.split(":", 1)[1].strip()
            continue
        if stripped == "Profiles:":
            in_profiles = True
            continue
        if in_profiles:
            if not line.startswith("        "):
                in_profiles = False
            elif stripped.endswith(":"):
                name = stripped[:-1].strip()
                if name.startswith("output:hdmi"):
                    current["profiles"].append(name)
    for entry in cards:
        if entry["name"] and entry["profiles"]:
            return str(entry["name"]), {
                "active": str(entry["active"]),
                "profiles": list(entry["profiles"]),
            }
    return "", {}


#: Backwards-compatible aliases for the knob mapping helpers.
_hz_to_knob = hz_to_knob
_knob_to_hz = knob_to_hz
_q_to_knob = q_to_knob
_knob_to_q = knob_to_q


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

    #: Carries a :class:`CommandRequest` from the IPC thread to the GUI thread.
    commandPosted = Signal(object)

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
        # the saved layout wins over the preset's own layout on a fresh start
        self._layout = ChannelLayout.parse(getattr(self.settings, "layout", "2.0"))
        #: The layout the user chose; it survives a run that had to fall back.
        self._layout_preference = self._layout
        self.state.channel_layout = self._layout
        if getattr(self.settings, "upmix", "off") != "off":
            self.state.upmix = UpmixMode.parse(self.settings.upmix)
        self._tone: Any = None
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

        self._command_server: CommandServer | None = None
        self.commandPosted.connect(self._run_posted_command)
        self._build_ui()
        # Settings reach the disk shortly after a change, so a crash or a kill
        # keeps the preset, the output device, the pins and the per-app routes.
        self._settings_saver = SettingsSaver(self._write_settings, parent=self)
        self._build_shortcuts()
        self._build_tray()
        self._refresh_presets()
        self._command_server = self._start_command_server()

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

        self._volume_timer = QTimer(self)
        self._volume_timer.setInterval(2000)
        self._volume_timer.timeout.connect(self._poll_sink_volume)
        self._volume_timer.start()

        self._watcher = DeviceWatcher(self)
        self._watcher.sinksChanged.connect(self._on_sinks_changed)
        self._watcher.defaultSinkChanged.connect(self._on_default_sink_changed)
        output_changed = getattr(self._watcher, "outputChanged", None)
        if output_changed is not None:
            output_changed.connect(self._on_output_changed)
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
        solo_signal = getattr(self.canvas, "bandSoloChanged", None)
        if solo_signal is not None:
            solo_signal.connect(self._on_band_solo_changed)
        remove_signal = getattr(self.canvas, "bandRemoveRequested", None)
        if remove_signal is not None:
            remove_signal.connect(self._remove_band)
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
        spectrum_menu.addSeparator()
        self._phase_action = QAction("Phase overlay", self)
        self._phase_action.setCheckable(True)
        self._phase_action.toggled.connect(self._set_phase_overlay)
        spectrum_menu.addAction(self._phase_action)
        self._delay_action = QAction("Group delay overlay", self)
        self._delay_action.setCheckable(True)
        self._delay_action.toggled.connect(self._set_group_delay_overlay)
        spectrum_menu.addAction(self._delay_action)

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
        self._schedule_settings_save()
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

        self._undo_button = IconButton("Undo", "Undo the last change (Ctrl+Z)")
        self._undo_button.clicked.connect(self._undo)
        header.addWidget(self._undo_button)
        self._redo_button = IconButton("Redo", "Redo the last undone change (Ctrl+Shift+Z)")
        self._redo_button.clicked.connect(self._redo_action)
        header.addWidget(self._redo_button)

        header.addSpacing(10)
        self.ab_toolbar = ABToolbar(self)
        self.ab_toolbar.slotChanged.connect(self._switch_slot)
        self.ab_toolbar.copyRequested.connect(self._copy_slot)
        self.ab_toolbar.bypassToggled.connect(self._set_bypass)
        self.ab_toolbar.matchToggled.connect(self._set_loudness_match)
        self.ab_toolbar.preampLockToggled.connect(self._set_auto_preamp_lock)
        self.ab_toolbar.limiterToggled.connect(self._set_limiter)
        header.addWidget(self.ab_toolbar)
        self._ab_control = self.ab_toolbar.slot_control
        self._bypass_switch = self.ab_toolbar.bypass_switch
        self._limiter_switch = self.ab_toolbar.limiter_switch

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
        self.band_table = BandTable(self)
        self._wire_band_table()
        column.addWidget(self.band_table)

        # -- presets and the AutoEQ browser ----------------------------- #
        self.preset_drawer = PresetDrawer(self)
        self._wire_preset_drawer()
        column.addWidget(self.preset_drawer)

        # -- output ----------------------------------------------------- #
        self.device_bar = DeviceBar(self)
        self._wire_device_bar()
        column.addWidget(self.device_bar)

        # -- 5.1 speakers (hidden in stereo, so 2.0 stays uncluttered) --- #
        self.surround_panel = SurroundPanel(self)
        self._wire_surround_panel()
        self.surround_panel.hide()
        column.addWidget(self.surround_panel)

        # -- convolver -------------------------------------------------- #
        self.convolver_panel = ConvolverPanel(self)
        self.convolver_panel.enabledChanged.connect(self._set_convolver_enabled)
        self.convolver_panel.loadRequested.connect(self._load_ir_dialog)
        self.convolver_panel.clearRequested.connect(self._clear_ir)
        self.convolver_panel.gainChanged.connect(self._on_convolver_gain)
        self.convolver_panel.wetChanged.connect(self._on_convolver_wet)
        column.addWidget(self.convolver_panel)

        # -- gain staging and view -------------------------------------- #
        column.addWidget(self._build_gain_card())
        column.addWidget(self._build_view_card())

        # -- metering, RTA and loudness --------------------------------- #
        self.spectrum_panel = SpectrumPanel(self)
        self._wire_spectrum_panel()
        column.addWidget(self.spectrum_panel)

        column.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidget(container)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFixedWidth(382)
        self._bind_aliases()
        return scroll

    # -- panel wiring --------------------------------------------------- #
    def _bind_aliases(self) -> None:
        """Keep the historical widget names working for plugins and tests."""
        self._band_title = self.band_table.band_title
        self._type_combo = self.band_table.type_combo
        self._freq_knob = self.band_table.freq_knob
        self._gain_knob = self.band_table.gain_knob
        self._q_knob = self.band_table.q_knob
        self._enable_switch = self.band_table.enable_switch
        self._add_button = self.band_table.add_button
        self._delete_button = self.band_table.delete_button
        self._channel_control = self.band_table.channel_control
        self._preset_list = self.preset_drawer.library
        self._save_button = self.preset_drawer.save_button
        self._preset_menu_button = self.preset_drawer.manage_button
        self._device_combo = self.device_bar.device_combo
        self._inputs_label = self.device_bar.inputs_label
        self._chain_state = self.device_bar.chain_state
        self._meter_in_widget = self.spectrum_panel.meter_in
        self._meter_out_widget = self.spectrum_panel.meter_out
        self._gr_meter = self.spectrum_panel.gr_meter
        self._peak_label = self.spectrum_panel.peak_label
        self._spectrum_control = self.spectrum_panel.spectrum_control

    def _wire_band_table(self) -> None:
        table = self.band_table
        table.freqChanged.connect(self._on_freq_knob)
        table.gainChanged.connect(self._on_gain_knob)
        table.qChanged.connect(self._on_q_knob)
        table.typeChanged.connect(self._change_type)
        table.enabledChanged.connect(self._set_band_enabled)
        table.addRequested.connect(self._add_band)
        table.deleteRequested.connect(self._delete_band)
        table.duplicateRequested.connect(self._duplicate_band)
        table.resetRequested.connect(self._reset_band)
        table.channelModeChanged.connect(self._set_channel_mode)
        table.roleSelected.connect(self._on_role_selected)
        table.delayChanged.connect(self._on_delay_changed)
        table.delayUnitChanged.connect(self._on_delay_unit_changed)
        table.polarityChanged.connect(self._on_polarity_changed)

    def _wire_preset_drawer(self) -> None:
        drawer = self.preset_drawer
        drawer.librarySelected.connect(self._load_preset_by_name)
        drawer.pinRequested.connect(self._toggle_pin)
        drawer.resetFactoryRequested.connect(self._reset_to_factory)
        drawer.saveRequested.connect(self._save_preset_dialog)
        drawer.manageRequested.connect(self._show_preset_menu)
        drawer.searchChanged.connect(self._on_autoeq_search)
        drawer.entryActivated.connect(self._on_autoeq_activated)
        drawer.entryAuditioned.connect(self._audition_autoeq)
        drawer.targetChanged.connect(self._on_target_changed)
        drawer.refreshIndexRequested.connect(self._refresh_autoeq_index)
        drawer.bindRequested.connect(self._bind_to_device)

    def _wire_device_bar(self) -> None:
        bar = self.device_bar
        bar.deviceSelected.connect(self._on_device_selected)
        bar.autoSwitchToggled.connect(self._set_auto_switch)
        bar.bindRequested.connect(self._bind_to_device)
        bar.perAppRoutingRequested.connect(self._show_app_routing)
        bar.refreshRequested.connect(self._refresh_devices)
        bar.layoutChanged.connect(self._set_channel_layout)
        bar.profileRequested.connect(self._toggle_hdmi_profile)

    def _wire_surround_panel(self) -> None:
        panel = self.surround_panel
        panel.stateEdited.connect(self._on_surround_edited)
        panel.testRequested.connect(self._test_channel)
        panel.profileRequested.connect(self._toggle_hdmi_profile)

    def _wire_spectrum_panel(self) -> None:
        panel = self.spectrum_panel
        panel.spectrumModeChanged.connect(self._set_spectrum_mode)
        panel.tiltChanged.connect(self._set_spectrum_tilt)
        panel.peakHoldToggled.connect(self._set_peak_hold)
        panel.resetClipRequested.connect(self._reset_clip)
        panel.loudnessToggled.connect(self._set_loudness)
        panel.loudnessReferenceChanged.connect(self._on_loudness_reference)
        panel.loudnessAmountChanged.connect(self._on_loudness_amount)

    def _build_gain_card(self) -> SectionCard:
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
        self._auto_preamp_button = IconButton("Lock preamp", "Freeze the auto-preamp value")
        self._auto_preamp_button.setCheckable(True)
        self._auto_preamp_button.toggled.connect(self._set_auto_preamp_lock)
        toggles.addWidget(self._auto_preamp_button)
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
        return gain_card

    def _build_view_card(self) -> SectionCard:
        view_card = SectionCard("View")
        self._view_control = SegmentedControl(["Parametric", "Graphic"])
        self._view_control.changed.connect(self._set_view)
        view_card.body_layout().addWidget(self._view_control)
        self._graphic_control = SegmentedControl([f"{size} band" for size in GRAPHIC_SIZES])
        self._graphic_control.changed.connect(self._set_graphic_size)
        view_card.body_layout().addWidget(self._graphic_control)
        return view_card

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
            for signal_name, slot in (
                ("slotSelected", self._switch_slot),
                ("matchToggled", self._set_loudness_match),
                ("autoSwitchToggled", self._set_auto_switch),
                ("preampLockToggled", self._set_auto_preamp_lock),
                ("limiterToggled", self._set_limiter),
                ("loudnessToggled", self._set_loudness),
            ):
                signal = getattr(self.tray, signal_name, None)
                if signal is not None:
                    signal.connect(slot)
            self.tray.set_shortcut_hint(PANIC_HINT)
            self.tray.set_auto_switch(self.settings.auto_switch)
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
        self.preset_drawer.set_target(self.settings.autoeq_target)
        self._refresh_autoeq_index()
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
            self._schedule_settings_save()
        if not self._target:
            self._set_status("No hardware sink found - connect an output device")
            return
        if self.settings.auto_switch:
            preset = self._bound_preset(self._target)
            if preset is not None and preset.name != self.state.name:
                self._load_preset(preset.name, apply=False)
        fell_back = False
        if self._layout is ChannelLayout.SURROUND and not self._sink_has_surround():
            # Keep the 5.1 choice saved, run 2.0 here and say why.
            self.state.channel_layout = ChannelLayout.STEREO
            self._layout = ChannelLayout.STEREO
            fell_back = True
        self._follow_sink_layout()
        self._enable_system("startup")
        if fell_back:
            self._warn_two_channel_output("Saved 5.1 layout")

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
        """Write settings now and drop a pending delayed write."""
        self._settings_saver.cancel()
        self._write_settings()

    def _write_settings(self) -> None:
        """Collect the values the widgets own and write settings.json."""
        self.settings.window_geometry = self.geometry_string()
        self.settings.snap_frequency = self.canvas.snap_enabled()
        self.settings.layout = self._layout_preference.value
        self.settings.upmix = self.state.upmix.value
        save_settings(self.paths.settings_file, self.settings)

    def _schedule_settings_save(self) -> None:
        """Write settings shortly after a change, even if the app is killed."""
        self._settings_saver.schedule()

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
                self._schedule_settings_save()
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
            if routed.ok:
                moved = self.controller.move_streams(filter_chain.SINK_NODE_NAME)
                steps.append(("move playing apps into the chain", moved.ok))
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
        if bypassed:
            self._apply_bypass_match()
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
        channels = 6 if self.state.surround_active() else 2
        self._meter_in.configure(
            device=filter_chain.SINK_NODE_NAME,
            fft_size=settings.fft_size,
            smoothing=settings.smoothing,
            mode="both",
            rate=settings.last_rate,
            floor_db=settings.spectrum_floor,
            channels=channels,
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
                channels=channels,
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
            self._paint_channel_levels(out)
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
        if self.settings.loudness_match and self.state.bypass:
            measured = self._measured_gain_db()
            if abs(measured - self.state.bypass_match_db) >= 0.5:
                self.state.bypass_match_db = measured
                self.settings.loudness_match_db = measured
                self._live_timer.start()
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
        self._schedule_settings_save()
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
        self.band_table.set_band(self._selected_band(), self.band_table.role())
        self._refresh_alignment()

    def _refresh_alignment(self) -> None:
        role = self.band_table.role()
        self.band_table.set_alignment(
            self.state.delay_ms_for(role), self.state.polarity_for(role)
        )

    def _on_role_selected(self, role: str) -> None:
        self._refresh_band_editor()

    def _on_delay_changed(self, role: str, millis: float) -> None:
        self._record_history()
        self.state.set_delay(role, millis)
        self._refresh_alignment()
        self._on_state_changed()

    def _on_delay_unit_changed(self, unit: str) -> None:
        self.settings.delay_unit = "mm" if unit == "mm" else "ms"
        self._schedule_settings_save()
        self._refresh_alignment()
        self._set_status(f"Delay shown in {self.settings.delay_unit}")

    def _on_polarity_changed(self, role: str, inverted: bool) -> None:
        self._record_history()
        self.state.set_polarity(role, inverted)
        self._refresh_alignment()
        self._on_state_changed()
        self._set_status(f"Polarity {'inverted' if inverted else 'normal'} ({role})")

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
        self.ab_toolbar.set_slot(self._slot)
        self.ab_toolbar.set_match(self.settings.loudness_match)
        self.ab_toolbar.set_preamp_lock(self.state.auto_preamp_lock)
        blocked = self._auto_preamp_button.blockSignals(True)
        self._auto_preamp_button.setChecked(bool(self.state.auto_preamp_lock))
        self._auto_preamp_button.blockSignals(blocked)
        self.band_table.set_channel_mode(self.state.channel_mode)
        self.band_table.set_delay_unit(self.settings.delay_unit)
        if self.tray is not None:
            self.tray.set_bypass(self.state.bypass)
            self.tray.set_slot(self._slot)
            self.tray.set_match(self.settings.loudness_match)
            self.tray.set_device(self._target)
            self.tray.set_auto_switch(self.settings.auto_switch)
            self.tray.set_limiter(self.state.limiter)
            self.tray.set_preamp_lock(self.state.auto_preamp_lock)
            self.tray.set_loudness(self.state.loudness.enabled)

    def _refresh_all(self) -> None:
        self.canvas.set_state(self.state)
        self._refresh_surround()
        self._selected_id = self._selected_id if self.state.band(self._selected_id) else ""
        self.canvas.select_band(self._selected_id)
        self._sync_switches()
        self._refresh_band_editor()
        self._refresh_readouts()
        self._sync_preset_selection()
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
        self.band_table.set_channel_mode(self.state.channel_mode)
        self.band_table.set_delay_unit(self.settings.delay_unit)
        self._refresh_alignment()
        self._sync_preset_selection()
        self._refresh_history_buttons()

    def _refresh_view_controls(self) -> None:
        view = self.state.view
        self._view_control.set_current(view.display_name)
        self._graphic_control.set_current(
            f"{self.state.graphic_size} band"
        )
        self._graphic_control.setVisible(view is ViewMode.GRAPHIC)
        self._channel_control.set_current(self.state.channel_mode.display_name)
        self.spectrum_panel.set_spectrum_mode(self.settings.spectrum_mode)
        self.spectrum_panel.set_tilt(self.settings.spectrum_tilt)
        self.spectrum_panel.set_peak_hold(self.settings.peak_hold)
        self.canvas.set_spectrum_visible(self.settings.spectrum_mode != "off")
        if hasattr(self.canvas, "set_spectrum_tilt"):
            self.canvas.set_spectrum_tilt(self.settings.spectrum_tilt)
        if hasattr(self.canvas, "set_peak_hold"):
            self.canvas.set_peak_hold(self.settings.peak_hold)
        self._refresh_loudness()
        self._refresh_convolver()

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
        if self.state.limiter and self.state.limiter_threshold == 0.0:
            # The UI starts the limiter at the true-peak friendly default ceiling.
            self.state.limiter_threshold = DEFAULT_LIMITER_CEILING
            blocked = self._limiter_knob.blockSignals(True)
            self._limiter_knob.set_value(self.state.limiter_threshold)
            self._limiter_knob.blockSignals(blocked)
        self.ab_toolbar.set_limiter(self.state.limiter)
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
        self._schedule_settings_save()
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
        band_target = self.canvas.target if self.state.surround_active() else "ALL"
        band = self.state.add_band(
            freq=target, gain=clamp(gain, GAIN_MIN, GAIN_MAX), q=1.0, target=band_target
        )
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
        band.set_gain_for(self.band_table.role(), clamp(float(value), GAIN_MIN, GAIN_MAX))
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

    def _remove_band(self, band_id: str) -> None:
        """Remove one band by id (double-click on a node in the graph)."""
        band = self.state.band(band_id)
        if band is None:
            return
        self._record_history()
        self.state.remove_band(band_id)
        if self._solo_id == band_id:
            self._solo_id = ""
        if self._selected_id == band_id:
            self._selected_id = ""
            self.canvas.select_band("")
        self._refresh_band_editor()
        self._on_state_changed(structural=True)
        self._set_status(f"Removed band at {format_hz(band.freq)}")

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
                self.band_table.set_channel_mode(mode)
                self._refresh_alignment()
                self._refresh_band_editor()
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
        """Rebuild the library views; call this only when the library changed."""
        library = self.presets.library()
        pinned = self._pinned_names()
        current = self.settings.preset or self.state.name
        self.preset_drawer.set_library(
            [
                (info.name, info.category, info.description, info.factory, info.name in pinned)
                for info in library
            ]
        )
        self.preset_drawer.set_current(current)
        if self.tray is not None:
            self.tray.set_presets([info.name for info in library], current, pinned)

    def _sync_preset_selection(self) -> None:
        """Follow the active preset without rebuilding the library.

        A name that is not in the view came from outside the window (a preset
        bound to a device, a file dropped in the folder), so rebuild once.
        """
        current = self.settings.preset or self.state.name
        if current and not self.preset_drawer.has_preset(current):
            self._refresh_presets()
            return
        self.preset_drawer.set_current(current)
        if self.tray is not None:
            self.tray.set_current(current)

    def _pinned_names(self) -> list[str]:
        """Preset names pinned to the tray, in the order they were pinned."""
        order = list(dict.fromkeys(self.settings.pinned_presets))
        for info in self.presets.entries():
            if info.favorite and info.name not in order:
                order.append(info.name)
        return [name for name in order if self.presets.exists(name)]

    def _toggle_pin(self, name: str) -> None:
        if not name:
            return
        if name in self._pinned_names():
            self.settings.pinned_presets = [
                item for item in self.settings.pinned_presets if item != name
            ]
            if self.presets.path_for(name).is_file():
                self.presets.set_favorite(name, False)
            self._refresh_presets()
            self._save_settings()
            self._set_status(f"Unpinned '{name}'")
            return
        self.settings.pinned_presets = list(
            dict.fromkeys([*self.settings.pinned_presets, name])
        )
        self._refresh_presets()
        self._save_settings()
        self._set_status(f"Pinned '{name}' to the top of the tray menu")

    def _reset_to_factory(self, name: str = "") -> None:
        """Drop the edited copy of a built-in preset and load the preset again."""
        target = name or self.settings.preset or self.state.name
        base = self.presets.factory_base(target)
        if not base:
            self._set_status(f"'{target}' is not a built-in preset")
            return
        removed = self.presets.reset_factory(target)
        self.settings.preset = base
        self._schedule_settings_save()
        if base not in self._pinned_names():
            self.settings.pinned_presets = [
                item for item in self.settings.pinned_presets if item != target
            ]
        self._load_preset(base)
        self._set_status(
            f"Reset '{base}' to the built-in preset"
            if removed
            else f"Loaded built-in preset '{base}'"
        )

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
        self._match_preset_layout(name)
        self._slots[self._slot] = self.state.copy()
        self.settings.preset = name
        self._schedule_settings_save()
        self._selected_id = self.state.bands[0].id if self.state.bands else ""
        self._solo_id = ""
        self._refresh_all()
        if apply:
            self._on_state_changed(structural=True)
        self._set_status(f"Loaded preset '{name}'")

    def _match_preset_layout(self, name: str) -> None:
        """Keep the user's layout choice while honouring a 5.1 preset.

        A 2.0 preset must not drop a 5.1 chain the user chose, and a 5.1 preset
        must not build six channels into a two-channel output: that case warns
        and keeps the layout that is running.
        """
        if self.state.surround_active() and not self._sink_has_surround():
            self.state.channel_layout = self._layout
            self._warn_two_channel_output(f"Preset '{name}'")
            return
        if not self.state.surround_active() and self._layout is ChannelLayout.SURROUND:
            self.state.channel_layout = ChannelLayout.SURROUND

    def _save_preset_dialog(self) -> None:
        default = self.settings.preset or self.state.name or "My EQ"
        name, accepted = QInputDialog.getText(self, "Save preset", "Preset name:", text=default)
        name = name.strip()
        if not accepted or not name:
            return
        try:
            path = self.presets.save_state(name, self.state, device=self._target or "")
        except (OSError, ValueError) as exc:
            self._set_status(f"Cannot save preset: {exc}")
            return
        saved = path.stem
        self.state.name = saved
        self.settings.preset = saved
        self._schedule_settings_save()
        self._refresh_presets()
        if saved != name:
            self._set_status(f"'{name}' is built in; saved your copy as '{saved}'")
            return
        self._set_status(f"Saved preset '{saved}'")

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
        reset = menu.addAction("Reset to factory")
        reset.setEnabled(
            bool(self.presets.factory_base(self.settings.preset or self.state.name))
        )
        reset.triggered.connect(lambda: self._reset_to_factory())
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
        self._schedule_settings_save()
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
        self._schedule_settings_save()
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
        self._toggle_pin(name)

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
        if self.presets.is_factory(name) and not self.presets.path_for(name).is_file():
            self._set_status(f"'{name}' is built in and cannot be deleted; use Reset to factory")
            return
        if self.presets.delete(name):
            self._set_status(f"Deleted preset '{name}'")
            self.settings.preset = ""
            self._schedule_settings_save()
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
        rows = [
            (sink.key, getattr(sink, "display_label", "") or sink.display_name)
            for sink in hardware
        ]
        self.device_bar.set_sinks(rows, self._target)
        self.device_bar.set_auto_switch(self.settings.auto_switch)
        bound = self.settings.device_presets.get(self._target, "") if self._target else ""
        self.device_bar.set_binding(f"preset: {bound}" if bound else "no preset bound")

    def _on_device_selected(self, key: str) -> None:
        if not key or key == self._target:
            return
        self._switch_target(key)

    def _target_channel_count(self, key: str | None = None) -> int:
        """Speaker channels of the hardware sink the chain plays into."""
        name = key or self._target
        for sink in self.controller.sinks():
            if sink.key == name or sink.name == name:
                count = getattr(sink, "channel_count", 0) or getattr(sink, "channels", 0)
                try:
                    return int(count)
                except (TypeError, ValueError):
                    return 0
        return 0

    def _follow_sink_layout(self) -> None:
        """In auto layout, match the chain to the sink: a 5.1 AVR or a stereo DAC."""
        if ChannelLayout.parse(getattr(self.settings, "layout", "2.0")) is not ChannelLayout.AUTO:
            return
        wanted = (
            ChannelLayout.SURROUND
            if self._target_channel_count() >= 6
            else ChannelLayout.STEREO
        )
        self._layout_preference = ChannelLayout.AUTO
        if wanted is self.state.channel_layout:
            self._layout = wanted
            self._refresh_surround()
            return
        self._record_history()
        self.state.channel_layout = wanted
        self._layout = wanted
        self.settings.layout = ChannelLayout.AUTO.value
        self._schedule_settings_save()
        self._refresh_surround()
        self._on_state_changed(structural=True)
        self._set_status(f"Layout {wanted.display_name} for {self._target or 'output'}")

    def _bound_preset(self, key: str):
        """Preset bound to *key* through settings first, then the preset file."""
        lookup = getattr(self.presets, "bound_preset", None)
        if lookup is not None:
            try:
                return lookup(key, self.settings.device_presets)
            except TypeError:  # pragma: no cover - older signature
                return lookup(key)
        return self.presets.find_by_device(key)

    def _switch_target(self, key: str) -> None:
        """Follow a device/port change, loading the preset bound to it."""
        self._target = key
        self.settings.target_sink = key
        self._schedule_settings_save()
        bound = self.settings.device_presets.get(key, "")
        self.device_bar.set_binding(f"preset: {bound}" if bound else "no preset bound")
        self.device_bar.set_auto_switch(self.settings.auto_switch)
        if self.settings.auto_switch:
            preset = self._bound_preset(key)
            if preset is not None and preset.name != self.state.name:
                self._load_preset(preset.name, apply=False)
                self._set_status(f"Auto-switched to preset '{preset.name}' for {key}")
        self._follow_sink_layout()
        self._stop_meters()
        self._enable_system("device")

    def _on_output_changed(self, key: str) -> None:
        """PipeWire reported a new active hardware output.

        While the app runs the chain, "active hardware output" is only a guess:
        the chain's own playback keeps that device busy, and a chain restart
        drops the default sink for a moment, so the guess falls back to the
        loudest hardware sink.  The saved target is the user's real choice
        there, so it wins.
        """
        if not key or key == self._target or key in (filter_chain.SINK_NODE_NAME,):
            return
        if self._enabled:
            return
        if self._reload_task is not None and self._reload_task.isRunning():
            return
        chain_default = getattr(self.controller, "is_chain_default", None)
        if callable(chain_default) and chain_default():
            return
        self._refresh_device_combo(self.controller.sinks())
        self._switch_target(key)
        self._set_status(f"Output changed - now using {key}")

    def _on_sinks_changed(self, sinks: object) -> None:
        if not isinstance(sinks, list):
            return
        self._refresh_device_combo(sinks)
        hardware = [sink for sink in sinks if isinstance(sink, SinkInfo) and not sink.is_copper]
        if self._target and not any(sink.key == self._target for sink in hardware):
            new_target = self.controller.resolve_target(self._target)
            if new_target and new_target != self._target:
                self._switch_target(new_target)
                self._set_status(f"Output device changed - switching to {new_target}")

    def _on_sources_changed(self, sources: object) -> None:
        if not isinstance(sources, list):
            return
        labels = [getattr(item, "display_label", "") or getattr(item, "name", "") for item in sources]
        self._inputs_label.set_value(f"inputs: {len(sources)}")
        self._inputs_label.setToolTip("\n".join(labels) or "no input devices")

    def _on_default_sink_changed(self, sink: object) -> None:
        """PipeWire changed the default output.

        While the app runs the chain the default belongs to the chain: a chain
        restart drops it for a moment, and the fallback device PipeWire picks
        is not a user choice.  Only a real pick may move the target.
        """
        if not isinstance(sink, SinkInfo) or sink.is_copper:
            return
        if sink.key == self._target:
            return
        if self._enabled:
            return
        if self._reload_task is not None and self._reload_task.isRunning():
            return
        chain_default = getattr(self.controller, "is_chain_default", None)
        if callable(chain_default) and chain_default():
            return
        self._switch_target(sink.key)

    # ------------------------------------------------------------------ #
    # optional stages: convolver and ISO 226 loudness
    # ------------------------------------------------------------------ #
    def _refresh_convolver(self) -> None:
        settings = self.state.convolver
        info = ""
        if settings.ir_path:
            try:
                info = inspect_ir_file(settings.ir_path).display
            except ValueError:
                info = ""
        self.convolver_panel.sync(settings, info=info)

    def _set_convolver_enabled(self, enabled: bool) -> None:
        self._record_history()
        self.state.convolver.enabled = bool(enabled)
        if enabled:
            problems = self.state.convolver.validate()
            if problems:
                self._set_status(f"Convolver: {problems[0]}")
        self._refresh_convolver()
        self._on_state_changed(structural=True)

    def _load_ir_dialog(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self,
            "Load impulse response",
            str(self.paths.config_dir),
            "Impulse responses (*.wav);;All files (*)",
        )
        if not path:
            return
        try:
            info = inspect_ir_file(path)
        except ValueError as exc:
            QMessageBox.warning(self, "Impulse response", str(exc))
            self._set_status(f"IR rejected: {exc}")
            return
        self._record_history()
        self.state.convolver.ir_path = str(path)
        self.state.convolver.enabled = True
        self._refresh_convolver()
        self.convolver_panel.set_info(info.display)
        self._on_state_changed(structural=True)
        self._set_status(f"IR loaded: {info.display}")

    def _clear_ir(self) -> None:
        self._record_history()
        self.state.convolver.ir_path = ""
        self.state.convolver.enabled = False
        self._refresh_convolver()
        self._on_state_changed(structural=True)
        self._set_status("Convolver cleared")

    def _on_convolver_gain(self, value: float) -> None:
        self.state.convolver.gain_db = clamp(float(value), GAIN_MIN, GAIN_MAX)
        self._on_state_changed()

    def _on_convolver_wet(self, value: float) -> None:
        self.state.convolver.wet = clamp(float(value), 0.0, 1.0)
        self._on_state_changed()

    def _refresh_loudness(self) -> None:
        loudness = self.state.loudness
        self.spectrum_panel.set_loudness(
            loudness.enabled, loudness.reference_spl, loudness.amount
        )
        low, high = self.state.loudness_gains()
        self.spectrum_panel.set_loudness_gains(low, high)

    def _set_loudness(self, enabled: bool) -> None:
        self._record_history()
        self.state.loudness.enabled = bool(enabled)
        self._refresh_loudness()
        self._on_state_changed()
        self._set_status(
            "ISO 226 loudness compensation on" if enabled else "Loudness compensation off"
        )

    def _on_loudness_reference(self, value: float) -> None:
        self.state.loudness.reference_spl = value
        self._refresh_loudness()
        self._on_state_changed()

    def _on_loudness_amount(self, value: float) -> None:
        self.state.loudness.amount = value
        self._refresh_loudness()
        self._on_state_changed()

    def _poll_sink_volume(self) -> None:
        """Feed the current sink volume to the ISO 226 stage (live, no reload)."""
        getter = getattr(self.controller, "sink_volume_percent", None)
        if getter is None:
            return
        try:
            volume = float(getter())
        except Exception:  # pragma: no cover - defensive, controller failures
            return
        if abs(volume - self.state.loudness.volume_percent) < 0.5:
            return
        self.state.loudness.volume_percent = volume
        self._refresh_loudness()
        if self.state.loudness.enabled:
            self._live_timer.start()

    # ------------------------------------------------------------------ #
    # preamp lock and loudness-matched compare
    # ------------------------------------------------------------------ #
    def _set_auto_preamp_lock(self, locked: bool) -> None:
        self._record_history()
        if locked:
            value = self.state.lock_auto_preamp()
            self._set_status(f"Auto-preamp locked at {format_db(value)}")
        else:
            self.state.unlock_auto_preamp()
            self._set_status("Auto-preamp follows the curve")
        self._sync_switches()
        self._on_state_changed()

    def _set_loudness_match(self, enabled: bool) -> None:
        self.settings.loudness_match = bool(enabled)
        self._schedule_settings_save()
        self.ab_toolbar.set_match(self.settings.loudness_match)
        if self.tray is not None:
            self.tray.set_match(self.settings.loudness_match)
        if not enabled:
            self.state.bypass_match_db = 0.0
            self._on_state_changed()
        self._set_status(
            "Loudness-matched bypass on" if enabled else "Loudness-matched bypass off"
        )

    def _measured_gain_db(self) -> float:
        """Level difference between the pre and post taps (dB)."""
        pre, post = self._in_frame, self._out_frame
        if pre is None or post is None:
            return 0.0
        pre_level = max(pre.rms_db)
        post_level = max(post.rms_db)
        if pre_level <= -120.0 or post_level <= -120.0:
            return 0.0
        return clamp(post_level - pre_level, GAIN_MIN, GAIN_MAX)

    def _apply_bypass_match(self) -> None:
        self.state.bypass_match_db = (
            self._measured_gain_db() if self.settings.loudness_match else 0.0
        )
        self.settings.loudness_match_db = self.state.bypass_match_db

    def _copy_slot(self, direction: str) -> None:
        self._slots[self._slot] = self.state.copy()
        source, target = ("A", "B") if direction == "ab" else ("B", "A")
        self._slots[target] = self._slots[source].copy()
        if target == self._slot:
            self.state = self._slots[target].copy()
            self._selected_id = self.state.bands[0].id if self.state.bands else ""
            self._refresh_all()
            self._on_state_changed(
                structural=filter_chain.needs_reload(self._applied, self.state)
            )
        self._set_status(f"Copied {source} to {target}")

    # ------------------------------------------------------------------ #
    # device automation and per-app routing
    # ------------------------------------------------------------------ #
    def _set_auto_switch(self, enabled: bool) -> None:
        self.settings.auto_switch = bool(enabled)
        self._schedule_settings_save()
        self.device_bar.set_auto_switch(self.settings.auto_switch)
        self._set_status(
            "Preset auto-switch on" if self.settings.auto_switch else "Preset auto-switch off"
        )

    def _show_app_routing(self) -> None:
        try:
            from ..dsp.app_routing import AppRouter
        except ImportError as exc:  # pragma: no cover - module ships with automation
            self._set_status(f"Per-app routing unavailable: {exc}")
            return
        try:
            router = AppRouter(self.controller, self.settings)
            streams = router.streams()
        except Exception as exc:  # pragma: no cover - PipeWire hiccup
            self._set_status(f"Cannot list playback streams: {exc}")
            return
        menu = QMenu(self)
        header = menu.addAction(f"{len(streams)} playback stream(s)")
        header.setEnabled(False)
        if not streams:
            menu.addSeparator()
        for stream in streams:
            sub = menu.addMenu(stream.label)
            current = router.route_for(stream)
            for mode, text in (
                ("eq", "Equalized (default)"),
                ("bypass", "Bypass - direct to hardware"),
                ("flat", "Flat profile"),
            ):
                action = sub.addAction(text)
                action.setCheckable(True)
                action.setChecked(current == mode)
                action.triggered.connect(
                    lambda _checked=False, s=stream, m=mode: self._route_stream(router, s, m)
                )
        menu.exec(self.device_bar.apps_button.mapToGlobal(QPoint(0, self.device_bar.apps_button.height())))

    def _route_stream(self, router: object, stream: object, mode: str) -> None:
        try:
            message = router.route(stream, mode)  # type: ignore[attr-defined]
        except Exception as exc:  # pragma: no cover - defensive
            self._set_status(f"Routing failed: {exc}")
            return
        self._set_status(message or f"{stream.label}: {mode}")  # type: ignore[attr-defined]
        self._save_settings()

    # ------------------------------------------------------------------ #
    # AutoEQ / Squiglink browser
    # ------------------------------------------------------------------ #
    def _autoeq_index(self) -> Any | None:
        try:
            from ..autoeq import AutoEQIndex
        except ImportError:  # pragma: no cover - index module always ships
            return None
        cache_dir = getattr(self.paths, "cache_dir", self.paths.config_dir / "cache")
        try:
            return AutoEQIndex(cache_dir)
        except Exception as exc:  # pragma: no cover - defensive
            _LOG.info("AutoEQ index unavailable: %s", exc)
            return None

    def _refresh_autoeq_index(self, *, refresh: bool = False) -> None:
        index = self._autoeq_index()
        if index is None:
            self.preset_drawer.set_index_message("AutoEQ index unavailable")
            return
        try:
            if refresh:
                count = index.refresh()
                self._set_status(f"AutoEQ index: {count} measurement(s)")
            entries = index.search(self.preset_drawer.search.text().strip())
        except Exception as exc:  # pragma: no cover - cache IO failure
            self.preset_drawer.set_index_message(f"index error: {exc}")
            return
        self.preset_drawer.set_entries([(entry.key, entry.label) for entry in entries])

    def _on_autoeq_search(self, text: str) -> None:
        del text
        self._refresh_autoeq_index()

    def _on_target_changed(self, target: str) -> None:
        self.settings.autoeq_target = target
        self._schedule_settings_save()
        self._set_status(f"AutoEQ target: {target}")

    def _on_autoeq_activated(self, key: str) -> None:
        self._audition_autoeq(key)

    def _audition_autoeq(self, key: str) -> None:
        index = self._autoeq_index()
        if index is None:
            self._set_status("AutoEQ index unavailable")
            return
        try:
            state = index.state_for(key, target=self.preset_drawer.target())
        except Exception as exc:
            self._set_status(f"Audition failed: {exc}")
            return
        self._record_history()
        self.state = state
        self._slots[self._slot] = self.state.copy()
        self._selected_id = self.state.bands[0].id if self.state.bands else ""
        self._refresh_all()
        self._on_state_changed(structural=True)
        self._set_status(f"Auditioning {key} ({self.preset_drawer.target()} target)")

    def _set_spectrum_tilt(self, tilt: float) -> None:
        self.settings.spectrum_tilt = float(tilt)
        self._schedule_settings_save()
        if hasattr(self.canvas, "set_spectrum_tilt"):
            self.canvas.set_spectrum_tilt(float(tilt))
        self._set_status(f"RTA tilt {float(tilt):g} dB/oct")

    def _set_peak_hold(self, enabled: bool) -> None:
        self.settings.peak_hold = bool(enabled)
        self._schedule_settings_save()
        if hasattr(self.canvas, "set_peak_hold"):
            self.canvas.set_peak_hold(bool(enabled))

    def _set_phase_overlay(self, enabled: bool) -> None:
        setter = getattr(self.canvas, "set_phase_visible", None)
        if setter is None:
            self._set_status("Phase overlay is not available in this graph")
            return
        setter(bool(enabled))
        self._set_status("Phase overlay on" if enabled else "Phase overlay off")

    def _set_group_delay_overlay(self, enabled: bool) -> None:
        setter = getattr(self.canvas, "set_group_delay_visible", None)
        if setter is None:
            self._set_status("Group delay overlay is not available in this graph")
            return
        setter(bool(enabled))
        self._set_status("Group delay overlay on" if enabled else "Group delay overlay off")

    def _on_band_solo_changed(self, band_id: str, active: bool) -> None:
        """Temporary solo driven by Alt+drag on the graph (no history entry)."""
        self._solo_id = band_id if active else ""
        if self._solo_id and not self.state.band(self._solo_id):
            self._solo_id = ""
        self._on_state_changed(structural=True)
        if self._solo_id:
            self._set_status(f"Solo: band {self._solo_id}")
        else:
            self._set_status("Solo released")

    # ------------------------------------------------------------------ #
    # CLI command channel
    # ------------------------------------------------------------------ #
    # ------------------------------------------------------------------ #
    # 5.1 layout, speakers and the channel test tone
    # ------------------------------------------------------------------ #
    def _layout_display(self) -> str:
        return self._layout.display_name

    def _sink_has_surround(self) -> bool:
        """True when the chosen hardware output reports six or more channels."""
        return self._target_channel_count() >= 6

    def _warn_two_channel_output(self, wanted: str = "5.1") -> str:
        """Tell the user why the layout switch is refused; return the message."""
        name = self._target or "the current output"
        channels = self._target_channel_count()
        count = f"{channels} channels" if channels else "two channels"
        message = (
            f"{wanted} needs a six-channel output: {name} reports {count}. "
            "Switch the HDMI profile to surround first, or stay in 2.0."
        )
        self._set_status(message)
        _LOG.info("layout switch refused: %s", message)
        return message

    def _set_channel_layout(self, value: str) -> None:
        """Switch between 2.0, 5.1 and auto, reloading only a real change."""
        layout = ChannelLayout.parse(value)
        if layout is ChannelLayout.SURROUND and not self._sink_has_surround():
            # Warn instead of building a six-channel chain into a stereo output.
            self._warn_two_channel_output(layout.display_name)
            self._refresh_surround()
            return
        if layout is self._layout and layout is self._layout_preference:
            self._refresh_surround()
            return
        self._record_history()
        self._layout = layout
        self._layout_preference = layout
        self.state.channel_layout = layout
        self.settings.layout = layout.value
        self._schedule_settings_save()
        self._refresh_all()
        self._on_state_changed(structural=True)
        self._set_status(f"Layout {layout.display_name}")

    def _refresh_surround(self) -> None:
        """Show the 5.1 widgets, the six-bar meters and the layout badges."""
        if self.state.channel_layout is not self._layout:
            self._layout = self.state.channel_layout
        active = self.state.surround_active()
        panel = getattr(self, "surround_panel", None)
        if panel is not None:
            panel.setVisible(active)
            unit = self.settings.delay_unit if self.settings.delay_unit in ("ft", "m") else "ms"
            panel.set_delay_unit(unit)
            panel.load_state(self.state if active else None)
            panel.set_profile_available(active)
        channels = list(SURROUND_CHANNELS) if active else ["L", "R"]
        self.spectrum_panel.set_channel_mode(channels)
        self.canvas.set_surround_mode(channels if active else [])
        self.device_bar.set_layout(self._layout_display())
        self.device_bar.set_profile_available(active)
        if self.tray is not None:
            self.tray.set_layout(self._layout_display())
        count = 6 if active else 2
        for meter in (getattr(self, "_meter_in", None), getattr(self, "_meter_out", None)):
            if meter is not None:
                meter.configure(channels=count)

    def _paint_channel_levels(self, frame: SpectrumFrame) -> None:
        """Feed the six speaker bars from a 5.1 frame."""
        names = tuple(frame.channel_names)
        if len(names) < 3:
            return
        rms = dict(zip(names, frame.channel_rms_db, strict=False))
        peak = dict(zip(names, frame.channel_peak_db, strict=False))
        clip = dict(zip(names, frame.channel_clipped, strict=False))
        self.spectrum_panel.set_channel_levels(rms, peak, clip)
        self.spectrum_panel.set_lufs_multi(frame.lufs_multi_db)
        self.surround_panel.set_levels(peak)

    def _on_surround_edited(self, structural: bool = False) -> None:
        """The 5.1 panel changed the live state object."""
        self._record_history()
        self.settings.upmix = self.state.upmix.value
        self._schedule_settings_save()
        self.canvas.refresh_curve()
        self._refresh_readouts()
        self._on_state_changed(structural=bool(structural))

    def _ensure_test_tone(self) -> Any:
        """Build the pink-noise generator on first use (lazy import)."""
        if self._tone is not None:
            return self._tone
        try:
            from ..audio.test_tone import TestToneGenerator
        except Exception as exc:  # pragma: no cover - optional module
            _LOG.info("test tone unavailable: %s", exc)
            self._set_status("Test tone generator is not available")
            return None
        try:
            self._tone = TestToneGenerator(sink=filter_chain.SINK_NODE_NAME)
        except Exception as exc:  # pragma: no cover - defensive
            _LOG.warning("cannot create the test tone generator: %s", exc)
            self._set_status(f"Test tone failed: {exc}")
            return None
        return self._tone

    def _test_channel(self, channel: str) -> None:
        """Play (or stop) a pink-noise test on one 5.1 speaker."""
        name = str(channel or "").strip().upper()
        if name == "STOP":
            name = ""
        if not name:
            self._stop_test_tone()
            return
        if name not in SURROUND_CHANNELS:
            self._set_status(f"Unknown test channel: {channel}")
            return
        tone = self._ensure_test_tone()
        if tone is None:
            return
        try:
            playing = tone.play(name)
        except Exception as exc:
            self._set_status(f"Test tone failed: {exc}")
            return
        self.surround_panel.set_testing(name)
        if playing:
            self._set_status(f"Pink noise on {name} - click again to stop")
        else:
            self._set_status(f"Cannot play a test tone on {name}")

    def _stop_test_tone(self) -> None:
        tone = getattr(self, "_tone", None)
        if tone is not None:
            with contextlib.suppress(Exception):
                tone.stop()
        panel = getattr(self, "surround_panel", None)
        if panel is not None:
            panel.set_testing("")
        if tone is not None:
            self._set_status("Test tone stopped")

    def _toggle_hdmi_profile(self) -> None:
        """Switch the HDMI card between its stereo and surround profiles."""
        task = _Task(self._hdmi_profile_work, self)
        task.done.connect(lambda message: self._set_status(str(message)))
        task.failed.connect(self._on_task_failed)
        self._track(task)
        task.start()

    def _hdmi_profile_work(self) -> str:
        """Blocking half of the HDMI profile switch (runs off the GUI thread)."""
        from ..dsp.controller import run_command

        cards = run_command(["pactl", "list", "cards"], 8.0)
        if not cards.ok:
            return "HDMI profile: pactl is not available"
        card, profiles = _hdmi_card_profiles(cards.output)
        if not card:
            return "HDMI profile: no HDMI output card found"
        active = profiles.get("active", "")
        all_profiles = profiles.get("profiles", [])
        surround = next(
            (name for name in all_profiles if name.startswith("output:hdmi-surround")), ""
        )
        stereo = next((name for name in all_profiles if name.startswith("output:hdmi-stereo")), "")
        target = stereo if "surround" in active else surround
        if not target:
            return "HDMI profile: this card has no surround profile"
        result = run_command(["pactl", "set-card-profile", card, target], 8.0)
        if not result.ok:
            return f"HDMI profile switch failed: {result.error or result.output}"
        return f"HDMI profile {target}"

    def _start_command_server(self) -> CommandServer | None:
        """Listen on the local socket; failing to bind never stops the app."""
        try:
            server = CommandServer(self.handle_command, socket_path=default_socket_path(self.paths))
        except Exception as exc:  # pragma: no cover - defensive
            _LOG.info("command channel disabled: %s", exc)
            return None
        if not server.start():
            _LOG.info("command channel not listening on %s", server.path)
            return None
        _LOG.info("command channel listening on %s", server.path)
        return server

    def _stop_command_server(self) -> None:
        server = getattr(self, "_command_server", None)
        self._command_server = None
        if server is not None:
            with contextlib.suppress(Exception):  # pragma: no cover - shutdown path
                server.stop()

    def _status_text(self) -> str:
        payload = self.status_payload()
        return (
            f"preset={payload['preset']} slot={payload['slot']} "
            f"bypass={'on' if payload['bypass'] else 'off'} "
            f"device={payload['device'] or '-'} "
            f"chain={'running' if payload['chain_running'] else 'stopped'} "
            f"layout={payload['layout']} bands={payload['bands']} "
            f"preamp={payload['preamp']:+.1f} dB"
        )

    def status_payload(self) -> dict[str, Any]:
        """The facts ``--status`` and the IPC reply report."""
        try:
            running = bool(self.controller.chain_running())
        except Exception:  # pragma: no cover - defensive
            running = False
        return {
            "preset": self.settings.preset or self.state.name,
            "slot": self._slot,
            "bypass": bool(self.state.bypass),
            "device": self._target,
            "chain_running": running,
            "system_enabled": bool(self._enabled),
            "layout": self._layout_display(),
            "surround": bool(self.state.surround_active()),
            "bands": len(self.state.bands),
            "preamp": round(self.state.effective_preamp(), 2),
            "limiter": bool(self.state.limiter),
            "loudness": bool(self.state.loudness.enabled),
        }

    def handle_command(self, command: dict[str, Any]) -> dict[str, Any]:
        """Run one IPC command, keeping the visible state in sync.

        The socket server calls this from its own thread, so the command is
        marshalled onto the GUI thread before anything touches a widget or a
        QTimer.  Calls that already happen on the GUI thread run directly.
        """
        if QThread.currentThread() is self.thread():
            return self._apply_command(command)
        request = CommandRequest(command)
        self.commandPosted.emit(request)
        reply = request.wait(2.0)
        if reply is None:
            return {"ok": False, "detail": "window busy: command timed out"}
        return reply

    def _run_posted_command(self, request: object) -> None:
        """GUI-thread slot for :attr:`commandPosted`."""
        if not isinstance(request, CommandRequest):
            return
        try:
            request.finish(self._apply_command(request.command))
        except Exception as exc:  # pragma: no cover - defensive
            _LOG.exception("command failed")
            request.finish({"ok": False, "detail": f"handler failed: {exc}"})

    def _apply_command(self, command: dict[str, Any]) -> dict[str, Any]:
        """Run one command on the GUI thread."""
        name = str(command.get("command") or "").strip().lower()
        value = command.get("value")
        if name == "status":
            return {"ok": True, "detail": self._status_text(), "status": self.status_payload()}
        if name == "show":
            self._show_window_state()
            return {"ok": True, "detail": "window raised"}
        if name == "bypass":
            target = resolve_toggle(value, self.state.bypass)
            if target is None:
                return {"ok": False, "detail": f"unknown bypass value: {value}"}
            self._set_bypass(target)
            self._show_window_state()
            return {"ok": True, "detail": f"bypass {'on' if target else 'off'}"}
        if name == "ab":
            token = str(value).strip().lower() if value is not None else "toggle"
            if token == "toggle":
                target_slot = "B" if self._slot == "A" else "A"
            elif token in ("a", "b"):
                target_slot = token.upper()
            else:
                return {"ok": False, "detail": f"unknown A/B slot: {value}"}
            self._switch_slot(target_slot)
            return {"ok": True, "detail": f"auditioning {self._slot}"}
        if name == "ab_copy":
            direction = str(value or "ab").strip().lower()
            if direction not in ("ab", "ba"):
                return {"ok": False, "detail": f"unknown copy direction: {value}"}
            self._copy_slot(direction)
            return {"ok": True, "detail": f"copied {direction}"}
        if name == "preset":
            preset_name = str(value or "").strip()
            if not preset_name:
                return {"ok": False, "detail": "preset name is empty"}
            if not self.presets.exists(preset_name):
                return {"ok": False, "detail": f"no preset named {preset_name}"}
            self._load_preset(preset_name)
            return {"ok": True, "detail": f"loaded preset {preset_name}"}
        if name == "device":
            target = str(value or "").strip()
            if not target:
                return {"ok": False, "detail": "device is empty"}
            resolved = self.controller.resolve_target(target) or (
                target if self.controller.target_exists(target) else None
            )
            if not resolved:
                return {"ok": False, "detail": f"no such output device: {target}"}
            self._switch_target(resolved)
            self._show_window_state()
            return {"ok": True, "detail": f"output device {resolved}"}
        if name == "layout":
            token = str(value or "").strip().lower()
            if token not in ("2.0", "5.1", "auto"):
                return {"ok": False, "detail": f"unknown layout: {value}"}
            self._set_channel_layout(token)
            self._show_window_state()
            return {"ok": True, "detail": f"layout {token}"}
        if name == "test_channel":
            token = str(value or "").strip().upper()
            if token == "STOP":
                token = ""
            if token and token not in SURROUND_CHANNELS:
                return {"ok": False, "detail": f"unknown channel: {value}"}
            self._test_channel(token)
            return {"ok": True, "detail": f"test tone {token or 'stopped'}"}
        if name == "reload":
            self._enable_system("ipc")
            return {"ok": True, "detail": "filter chain reload requested"}
        if name == "panic":
            self._panic()
            return {"ok": True, "detail": "panic: restoring hardware playback"}
        return {"ok": False, "detail": f"unknown command: {name or '-'}"}

    def _show_window_state(self) -> None:
        """Bring the window forward after a CLI command changed it."""
        self._sync_switches()
        self._refresh_all()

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
        self._stop_test_tone()
        self._stop_command_server()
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
