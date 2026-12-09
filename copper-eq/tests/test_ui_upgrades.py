"""Headless tests for the upgraded interactions (undo, snap, limiter, ceiling)."""

from __future__ import annotations

import time

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from copper_eq.model import FilterType, snap_frequency
from copper_eq.presets import PresetManager
from copper_eq.settings import Settings, load_settings
from copper_eq.ui.main_window import MainWindow
from tests.fakes import FakeController


def _settle(qapp, predicate, timeout: float = 4.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    qapp.processEvents()
    return predicate()


@pytest.fixture
def window(qapp, paths):
    controller = FakeController(paths)
    win = MainWindow(
        paths=paths,
        settings=Settings(target_sink="alsa_output.test"),
        controller=controller,
        presets=PresetManager(paths.preset_dir),
        autostart=False,
        enable_metering=False,
    )
    win.resize(1100, 700)
    yield win, controller
    win._quitting = True
    win._shutdown()


def test_undo_and_redo_restore_bands(window, qapp) -> None:
    win, _controller = window
    win._add_band()
    assert len(win.state.bands) == 1
    assert win._undo_button.isEnabled()
    win._undo()
    assert win.state.bands == []
    assert win._redo_button.isEnabled()
    win._redo_action()
    assert len(win.state.bands) == 1


def test_undo_restores_band_parameters(window, qapp) -> None:
    win, _controller = window
    win._add_band()
    band = win.state.bands[0]
    win._last_history = 0.0
    win._on_band_moved(band.id, 440.0, 6.0)
    assert win.state.band(band.id).gain == pytest.approx(6.0)
    win._undo()
    restored = win.state.band(band.id)
    assert restored is not None
    assert restored.gain == pytest.approx(0.0)


def test_double_click_request_adds_band_at_point(window, qapp) -> None:
    win, _controller = window
    win.canvas.bandAddRequested.emit(440.0, 3.5)
    qapp.processEvents()
    assert len(win.state.bands) == 1
    band = win.state.bands[0]
    assert band.freq == pytest.approx(440.0)
    assert band.gain == pytest.approx(3.5)


def test_snap_rounds_dragged_frequency(window) -> None:
    win, _controller = window
    win._set_snap(True)
    win._add_band()
    band = win.state.bands[0]
    win._on_band_moved(band.id, 1234.0, 2.0)
    assert win.state.band(band.id).freq == pytest.approx(snap_frequency(1234.0))
    win._set_snap(False)
    win._on_band_moved(band.id, 1234.0, 2.0)
    assert win.state.band(band.id).freq == pytest.approx(1234.0)


def test_limiter_ceiling_knob_pushes_the_threshold(window, qapp) -> None:
    win, controller = window
    win.state.limiter = True
    win._enabled = True
    win._refresh_all()
    assert win._limiter_knob.isEnabled()
    win._on_limiter_threshold(-6.0)
    assert win.state.limiter_threshold == pytest.approx(-6.0)
    assert _settle(
        qapp,
        lambda: any(abs(state.limiter_threshold + 6.0) < 1e-6 for state in controller.applied),
    )


def test_reset_band_zeroes_gain_and_keeps_frequency(window) -> None:
    win, _controller = window
    win._add_band()
    band = win.state.bands[0]
    band.type = FilterType.PEAKING
    band.freq = 250.0
    band.gain = 12.0
    band.q = 8.0
    win._selected_id = band.id
    win._reset_band()
    assert band.freq == pytest.approx(250.0)
    assert band.gain == pytest.approx(0.0)
    assert band.q == pytest.approx(1.0)


def test_solo_shortcut_toggles_only_the_selected_band(window) -> None:
    win, _controller = window
    win._add_band()
    band = win.state.bands[0]
    win._selected_id = band.id
    win._toggle_solo_selected()
    assert win._solo_id == band.id
    effective = win._effective_state()
    assert all(item.enabled for item in effective.bands)
    win._toggle_solo_selected()
    assert win._solo_id == ""


def test_ceiling_and_over_meter_widgets_exist(window) -> None:
    win, _controller = window
    win._gr_meter.set_reduction(-3.0)
    assert win._gr_meter.reduction() == pytest.approx(-3.0)
    win._gr_meter.reset()
    assert win._gr_meter.reduction() == pytest.approx(0.0)
    assert win._peak_label is not None


def test_settings_are_saved_on_shutdown(window, paths) -> None:
    win, _controller = window
    win._set_snap(True)
    win._quitting = True
    win._shutdown()
    saved = load_settings(paths.settings_file)
    assert saved.snap_frequency is True


def test_graph_node_can_be_dragged_with_the_mouse(window, qapp) -> None:
    """A real press/drag/release on a node edits that band (no exception)."""
    win, _controller = window
    win._add_band()
    band = win.state.bands[0]
    win._selected_id = band.id
    win.canvas.select_band(band.id)
    win.show()
    for _ in range(6):
        qapp.processEvents()
    canvas = win.canvas
    start = canvas._widget_pos(canvas._scene_point_for_band(band))
    QTest.mousePress(
        canvas.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start
    )
    qapp.processEvents()
    assert canvas._drag_id == band.id
    end = start + QPoint(0, -50)
    QTest.mouseMove(canvas.viewport(), end, 20)
    qapp.processEvents()
    QTest.mouseRelease(
        canvas.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, end
    )
    qapp.processEvents()
    assert band.gain > 1.0
    assert win._gain_knob.value() == pytest.approx(band.gain, abs=0.05)


def test_seed_flat_bands_gives_a_fresh_session_something_to_drag(window) -> None:
    win, _controller = window
    assert win.state.bands == []
    win._seed_flat_bands()
    assert len(win.state.bands) == 10
    assert all(band.gain == 0.0 for band in win.state.bands)
    assert win._selected_id == win.state.sorted_bands()[0].id
    win._seed_flat_bands()
    assert len(win.state.bands) == 10


def test_ab_slots_keep_independent_bands(window) -> None:
    win, _controller = window
    win._add_band()
    assert len(win.state.bands) == 1
    win._switch_slot("B")
    assert win.state.bands == []
    win._add_band()
    win._add_band()
    assert len(win.state.bands) == 2
    win._switch_slot("A")
    assert len(win.state.bands) == 1
    assert win._slots["B"] is not None
