"""The built-in preset library: values, categories and the override rules."""

from __future__ import annotations

import pytest

from copper_eq.model import PREAMP_MIN, EQState, FilterType
from copper_eq.presets import (
    FACTORY_CATEGORIES,
    FACTORY_PRESETS,
    Preset,
    PresetManager,
    factory_base,
    factory_preset,
)

# --------------------------------------------------------------------------- #
# The library itself
# --------------------------------------------------------------------------- #


def test_library_covers_every_category_in_order() -> None:
    names = [spec.name for spec in FACTORY_PRESETS]
    assert len(names) == len(set(names)) == 23
    categories = [spec.category for spec in FACTORY_PRESETS]
    assert set(categories) == set(FACTORY_CATEGORIES)
    counts = {
        category: sum(1 for spec in FACTORY_PRESETS if spec.category == category)
        for category in FACTORY_CATEGORIES
    }
    assert counts == {
        "Reference & Utility": 5,
        "Music": 7,
        "Gaming & Cinema": 3,
        "5.1 Home Theater": 6,
        "Voice & Hardware": 2,
    }
    for spec in FACTORY_PRESETS:
        assert spec.description, spec.name
        assert len(spec.bands) <= 32, spec.name


def test_reference_recipes_match_the_specification() -> None:
    harman = factory_preset("Harman Target (Warm)")
    assert harman is not None
    assert [
        (band.type, band.freq, band.gain, band.q) for band in harman.state.bands
    ] == [
        (FilterType.LOW_SHELF, pytest.approx(105.0), pytest.approx(4.0), pytest.approx(0.71)),
        (FilterType.PEAKING, pytest.approx(250.0), pytest.approx(-1.5), pytest.approx(1.0)),
        (FilterType.PEAKING, pytest.approx(3000.0), pytest.approx(2.5), pytest.approx(1.2)),
        (FilterType.HIGH_SHELF, pytest.approx(8000.0), pytest.approx(-1.0), pytest.approx(0.71)),
    ]

    footsteps = factory_preset("FPS Footsteps")
    assert footsteps is not None
    first = footsteps.state.bands[0]
    assert first.type is FilterType.HIGH_PASS
    assert first.freq == pytest.approx(80.0)
    assert first.q == pytest.approx(0.71)
    assert first.gain == pytest.approx(0.0)

    flat = factory_preset("Flat")
    assert flat is not None
    assert flat.state.bands == []
    assert flat.state.effective_preamp() == pytest.approx(0.0)


def test_every_built_in_preset_keeps_the_preamp_safe() -> None:
    for name in [spec.name for spec in FACTORY_PRESETS]:
        preset = factory_preset(name)
        assert preset is not None, name
        state = preset.state
        assert state.auto_gain is True, name
        assert state.preamp == pytest.approx(0.0), name
        effective = state.effective_preamp()
        assert effective >= PREAMP_MIN, name
        assert effective <= 0.0 + 1e-9, name
        peak = state.max_composite_gain_db()
        assert peak + effective <= 1e-6, name


def test_factory_base_maps_a_user_copy_back() -> None:
    assert factory_base("Late Night") == "Late Night"
    assert factory_base("Late Night (custom)") == "Late Night"
    assert factory_base("My EQ") == ""
    assert factory_base("") == ""


# --------------------------------------------------------------------------- #
# Manager: discovery, read-only rules and overrides
# --------------------------------------------------------------------------- #


@pytest.fixture
def manager(paths) -> PresetManager:
    return PresetManager(paths.preset_dir)


def test_library_lists_built_in_presets_first(manager: PresetManager) -> None:
    manager.save_state("Mine", EQState(name="Mine"))
    rows = manager.library()
    assert [row.name for row in rows][:2] == ["Anti-Fatigue / Warm", "Flat"]
    assert rows[-1].name == "Mine"
    assert [row.factory for row in rows] == [True] * len(FACTORY_PRESETS) + [False]


def test_library_filters_by_category_and_query(manager: PresetManager) -> None:
    assert [row.name for row in manager.library(category="Gaming & Cinema")] == [
        "Cinema & Dialogue",
        "FPS Footsteps",
        "RPG / Open World",
    ]
    assert [row.name for row in manager.library(query="jazz")] == ["Jazz & Classical"]
    assert [row.name for row in manager.library(query="podcast")] == [
        "Podcast / Voice Clarity"
    ]
    assert [row.name for row in manager.library(category="Voice & Hardware")] == [
        "Podcast / Voice Clarity",
        "Small / Laptop Speakers",
    ]
    assert manager.library(category="Nothing") == []


def test_built_in_presets_are_read_only(manager: PresetManager) -> None:
    assert manager.is_factory("Flat") is True
    assert manager.exists("Flat") is True
    assert manager.load("Flat").state.bands == []
    assert not manager.path_for("Flat").exists()

    assert manager.delete("Flat") is False
    assert manager.rename("Flat", "Mine") is False
    assert manager.set_favorite("Flat", True) is False
    assert manager.set_category("Flat", "Mine") is False
    with pytest.raises(ValueError):
        manager.save(Preset(name="Flat", state=EQState(name="Flat")))


def test_saving_over_a_built_in_preset_makes_a_custom_copy(
    manager: PresetManager,
) -> None:
    state = EQState(name="Late Night", preamp=-3.0)
    state.add_band(freq=120.0, gain=6.0, q=1.0)

    path = manager.save_state("Late Night", state)

    assert path.stem == "Late Night (custom)"
    assert state.name == "Late Night (custom)"
    assert manager.load("Late Night (custom)").state.bands[0].gain == pytest.approx(6.0)
    built_in = manager.load("Late Night")
    assert len(built_in.state.bands) == 4
    assert built_in.state.name == "Late Night"

    # Saving again reuses the same copy instead of piling up new names.
    again = manager.save_state("Late Night", state)
    assert again.stem == "Late Night (custom)"
    assert [row.name for row in manager.entries()] == ["Late Night (custom)"]

    assert manager.reset_factory("Late Night (custom)") is True
    assert not manager.path_for("Late Night (custom)").exists()
    assert manager.reset_factory("Late Night") is False
    assert manager.load("Late Night").state.name == "Late Night"


def test_ensure_default_does_not_shadow_flat(manager: PresetManager) -> None:
    preset = manager.ensure_default()
    assert preset.name == "Flat"
    assert preset.state.bands == []
    assert manager.paths() == []


def test_import_autoeq_does_not_overwrite_a_built_in_preset(
    manager: PresetManager, fixture_text
) -> None:
    from pathlib import Path

    text = "Filter 1: ON PK Fc 100 Hz Gain 3.0 dB Q 1.00\n"
    path = Path(manager.directory) / "import.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")

    preset = manager.import_autoeq(path, name="Flat")

    assert preset.name == "Flat (custom)"
    assert manager.load("Flat").state.bands == []


# --------------------------------------------------------------------------- #
# View: category filter, search, pinning and the tray order
# --------------------------------------------------------------------------- #


def test_drawer_filters_searches_and_emits_pin(qapp, paths) -> None:
    from copper_eq.ui.preset_drawer import PresetDrawer

    manager = PresetManager(paths.preset_dir)
    drawer = PresetDrawer()
    drawer.set_library(
        [
            (row.name, row.category, row.description, row.factory, False)
            for row in manager.library()
        ]
    )
    assert drawer.library.count() == len(FACTORY_PRESETS)

    drawer.library_filter.setCurrentText("Music")
    assert drawer.library.count() == 7

    drawer.library_search.setText("jazz")
    assert drawer.library.count() == 1
    drawer.library.setCurrentRow(0)
    assert drawer.selected_preset() == "Jazz & Classical"
    assert drawer.reset_button.isEnabled() is True

    picked: list[str] = []
    drawer.pinRequested.connect(picked.append)
    drawer.pin_button.click()
    assert picked == ["Jazz & Classical"]

    drawer.library_search.setText("nothing here")
    assert drawer.library.count() == 0
    assert drawer.pin_button.isEnabled() is False


def test_drawer_marks_pinned_presets_and_offers_reset(qapp, paths) -> None:
    from copper_eq.ui.preset_drawer import PresetDrawer

    manager = PresetManager(paths.preset_dir)
    manager.save_state("My EQ", EQState(name="My EQ"))
    drawer = PresetDrawer()
    drawer.set_library(
        [
            (row.name, row.category, row.description, row.factory, row.name == "Flat")
            for row in manager.library()
        ]
    )
    texts = [drawer.library.item(index).text() for index in range(drawer.library.count())]
    assert "★ Flat  (built-in)" in texts
    assert "My EQ" in texts

    drawer.library.setCurrentRow(texts.index("My EQ"))
    assert drawer.reset_button.isEnabled() is False
    drawer.library.setCurrentRow(texts.index("★ Flat  (built-in)"))
    assert drawer.reset_button.isEnabled() is True


def test_tray_puts_pinned_presets_first(qapp) -> None:
    from PySide6.QtGui import QIcon

    from copper_eq.ui.tray import TrayIcon

    tray = TrayIcon(QIcon())
    tray.set_presets(["Flat", "Work", "Vocal"], "Work", pinned=["Vocal"])
    labels = [
        action.text()
        for action in tray._preset_menu.actions()
        if not action.isSeparator()
    ]
    assert labels == ["Vocal", "Flat", "Work"]
    assert tray._preset_menu.actions()[1].isSeparator() is True


# --------------------------------------------------------------------------- #
# Window: saving over a built-in preset and pinning
# --------------------------------------------------------------------------- #


def _window(paths, qapp):
    from copper_eq.settings import Settings
    from copper_eq.ui.main_window import MainWindow
    from tests.fakes import FakeController

    return MainWindow(
        paths=paths,
        settings=Settings(),
        controller=FakeController(paths),
        presets=PresetManager(paths.preset_dir),
        autostart=False,
        enable_metering=False,
    )


def test_window_saves_a_copy_and_resets_to_factory(qapp, paths, monkeypatch) -> None:
    win = _window(paths, qapp)
    try:
        win.state.add_band(freq=120.0, gain=6.0, q=1.0)
        monkeypatch.setattr(
            "copper_eq.ui.main_window.QInputDialog.getText",
            lambda *_args, **_kwargs: ("Late Night", True),
        )
        win._save_preset_dialog()

        assert win.settings.preset == "Late Night (custom)"
        assert win.presets.path_for("Late Night (custom)").is_file()
        assert win.presets.load("Late Night").state.bands != []

        win._reset_to_factory("Late Night (custom)")

        assert not win.presets.path_for("Late Night (custom)").exists()
        assert win.settings.preset == "Late Night"
        assert len(win.state.bands) == 4
    finally:
        win._quitting = True
        win._shutdown()


def test_window_pins_a_built_in_preset(qapp, paths) -> None:
    win = _window(paths, qapp)
    try:
        win._toggle_pin("FPS Footsteps")
        assert win.settings.pinned_presets == ["FPS Footsteps"]
        rows = [(row[0], row[4]) for row in win.preset_drawer._rows]
        assert ("FPS Footsteps", True) in rows

        win._toggle_pin("FPS Footsteps")
        assert win.settings.pinned_presets == []
    finally:
        win._quitting = True
        win._shutdown()
