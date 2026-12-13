"""Headless GUI smoke tests (QT_QPA_PLATFORM=offscreen)."""

from __future__ import annotations

import time

import pytest

from copper_eq.model import ChannelMode, FilterType, ViewMode
from copper_eq.presets import PresetManager
from copper_eq.settings import Settings
from copper_eq.ui.main_window import MainWindow, format_hz
from copper_eq.ui.widgets import ToggleSwitch
from tests.fakes import FakeController


def _settle(qapp, predicate=None, timeout: float = 4.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate is None:
            time.sleep(0.01)
            continue
        if predicate():
            return True
        time.sleep(0.02)
    qapp.processEvents()
    return predicate() if predicate is not None else True


@pytest.fixture
def window(qapp, paths):
    controller = FakeController(paths)
    win = MainWindow(
        paths=paths,
        settings=Settings(),
        controller=controller,
        presets=PresetManager(paths.preset_dir),
        autostart=False,
        enable_metering=False,
    )
    win.resize(1100, 700)
    yield win, controller
    win._quitting = True
    win._shutdown()


def test_toggle_switch_syncs_lever_when_signals_blocked(qapp) -> None:
    switch = ToggleSwitch("Auto gain")
    blocked = switch.blockSignals(True)
    switch.setChecked(True)
    switch.blockSignals(blocked)
    assert switch.isChecked()
    assert switch._position == pytest.approx(1.0)
    switch.setChecked(False)
    assert switch._position == pytest.approx(0.0)


def test_window_syncs_switches_from_state(window) -> None:
    win, _controller = window
    win.state.auto_gain = True
    win.state.limiter = True
    win._refresh_all()
    assert win._auto_gain_switch.isChecked()
    assert win._limiter_switch._position == pytest.approx(1.0)
    win.state.auto_gain = False
    win._refresh_all()
    assert win._auto_gain_switch._position == pytest.approx(0.0)


def test_initial_state_is_flat(window) -> None:
    win, _controller = window
    assert win.state.bands == []
    assert win.state.view is ViewMode.PARAMETRIC
    assert win.windowTitle().startswith("Copper EQ")
    assert win._preset_list.count() >= 17  # the built-in library is listed


def test_add_band_writes_config_and_paints(window, qapp) -> None:
    win, controller = window
    win.show()
    win._add_band()
    assert len(win.state.bands) == 1
    band = win.state.bands[0]
    assert _settle(qapp, lambda: "bq_peaking" in controller.conf)
    assert f"b{band.id}" in controller.conf
    assert not win.grab().isNull()
    win.hide()


def test_dragging_a_band_pushes_live_parameters(window, qapp) -> None:
    win, controller = window
    win._add_band()
    band = win.state.bands[0]
    win._on_band_moved(band.id, 250.0, 4.5)
    assert band.freq == pytest.approx(250.0)
    assert band.gain == pytest.approx(4.5)
    assert _settle(qapp, lambda: bool(controller.applied))
    applied = controller.applied[-1]
    moved = applied.band(band.id)
    assert moved is not None
    assert moved.freq == pytest.approx(250.0)


def test_wheel_changes_q(window, qapp) -> None:
    win, _controller = window
    win._add_band()
    band = win.state.bands[0]
    win._on_band_q(band.id, 3.5)
    assert band.q == pytest.approx(3.5)
    _settle(qapp, None, 0.2)


def test_type_change_and_channel_mode_reload(window, qapp) -> None:
    win, controller = window
    win._add_band()
    win._change_type(FilterType.NOTCH)
    assert win.state.bands[0].type is FilterType.NOTCH
    assert _settle(qapp, lambda: "bq_notch" in controller.conf)
    win._set_channel_mode("L / R")
    assert win.state.channel_mode is ChannelMode.LEFT_RIGHT
    assert _settle(qapp, lambda: "c_L:In" in controller.conf)


def test_graphic_view_builds_iso_bands(window, qapp) -> None:
    win, controller = window
    win._set_graphic_size("31 band")
    assert win.state.view is ViewMode.GRAPHIC
    assert len(win.state.bands) == 31
    assert win.state.bands[0].freq == pytest.approx(20.0)
    assert _settle(qapp, lambda: "bq_peaking" in controller.conf)
    win._set_view("Parametric")
    assert win.state.view is ViewMode.PARAMETRIC


def test_bypass_and_limiter_are_live(window, qapp) -> None:
    win, controller = window
    win._add_band()
    _settle(qapp, lambda: bool(controller.applied))
    win._set_bypass(True)
    assert win.state.bypass is True
    assert _settle(qapp, lambda: any(state.bypass for state in controller.applied))
    win._set_limiter(True)
    assert win.state.limiter is True
    assert _settle(qapp, lambda: any(state.limiter for state in controller.applied))


def test_ab_slots_keep_separate_settings(window) -> None:
    win, _controller = window
    win._add_band()
    win.state.bands[0].gain = 6.0
    win._switch_slot("B")
    assert win._slot == "B"
    assert win.state.bands == []
    win._switch_slot("A")
    assert len(win.state.bands) == 1
    assert win.state.bands[0].gain == pytest.approx(6.0)


def test_preset_save_and_load(window, paths) -> None:
    win, _controller = window
    win._add_band()
    win.state.bands[0].gain = 5.0
    win.presets.save_state("Smoke", win.state)
    assert win.presets.exists("Smoke")
    win._load_preset("Smoke")
    assert win.state.name == "Smoke"
    assert len(win.state.bands) == 1
    assert "Loaded preset" in win._status


def test_panic_reports_and_disables_system_eq(window, qapp) -> None:
    win, controller = window
    win._enabled = True
    win._panic()
    assert _settle(qapp, lambda: controller.panic_calls == 1)
    assert _settle(qapp, lambda: win._enabled is False)


def test_delete_band_removes_it(window, qapp) -> None:
    win, controller = window
    win._add_band()
    band = win.state.bands[0]
    win._selected_id = band.id
    win._delete_band()
    assert win.state.bands == []
    assert _settle(qapp, lambda: f"b{band.id}" not in controller.conf)


def test_format_hz() -> None:
    assert format_hz(240.0) == "240 Hz"
    assert format_hz(1000.0) == "1.00 kHz"
    assert format_hz(12000.0) == "12.0 kHz"
