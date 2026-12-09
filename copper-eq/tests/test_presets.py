"""Preset storage, device binding and AutoEQ import/export."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from copper_eq.model import ChannelMode, EQState
from copper_eq.presets import Preset, PresetManager

FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture
def manager(paths) -> PresetManager:
    return PresetManager(paths.preset_dir)


def _state() -> EQState:
    state = EQState(name="Studio", preamp=-2.0, limiter=True)
    state.add_band(freq=250.0, gain=4.0, q=1.2)
    state.add_band(freq=4000.0, gain=-3.0, q=0.8)
    state.channel_mode = ChannelMode.MID_SIDE
    return state


def test_save_and_load_round_trip(manager: PresetManager) -> None:
    path = manager.save_state("Studio", _state())
    assert path.exists()
    preset = manager.load("Studio")
    assert preset.name == "Studio"
    assert preset.state.limiter is True
    assert len(preset.state.bands) == 2
    assert preset.state.channel_mode is ChannelMode.MID_SIDE
    assert preset.state.bands[0].freq == pytest.approx(250.0)


def test_names_are_sorted_and_sanitised(manager: PresetManager) -> None:
    manager.save_state("Zed", EQState(name="Zed"))
    manager.save_state("Alpha", EQState(name="Alpha"))
    assert manager.names() == ["Alpha", "Zed"]
    manager.save_state("../../evil", EQState(name="evil"))
    assert manager.path_for("../../evil").parent == manager.directory


def test_load_accepts_bare_state_document(manager: PresetManager, tmp_path: Path) -> None:
    manager.ensure_directory()
    (manager.directory / "Flat.json").write_text(
        json.dumps({"version": 1, "name": "Flat", "bands": []}), encoding="utf-8"
    )
    preset = manager.load("Flat")
    assert preset.name == "Flat"
    assert preset.state.bands == []


def test_load_missing_preset_raises(manager: PresetManager) -> None:
    with pytest.raises(FileNotFoundError):
        manager.load("Nope")


def test_load_invalid_json_raises(manager: PresetManager) -> None:
    manager.ensure_directory()
    (manager.directory / "Broken.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        manager.load("Broken")


def test_delete_and_rename(manager: PresetManager) -> None:
    manager.save_state("Old", EQState(name="Old"))
    assert manager.rename("Old", "New") is True
    assert manager.exists("New") and not manager.exists("Old")
    assert manager.delete("New") is True
    assert manager.delete("New") is False


def test_device_binding(manager: PresetManager) -> None:
    manager.save_state("Headphones", _state(), device="bluez_output.WH")
    manager.save_state("Speakers", EQState(name="Speakers"))
    assert manager.find_by_device("bluez_output.WH") is not None
    assert manager.find_by_device("bluez_output.WH").name == "Headphones"
    assert manager.find_by_device("nope") is None
    assert manager.bind_device("Speakers", "alsa_output.usb") is True
    assert manager.find_by_device("alsa_output.usb").name == "Speakers"


def test_import_and_export_autoeq(manager: PresetManager, tmp_path: Path) -> None:
    preset = manager.import_autoeq(FIXTURES / "autoeq_parametric.txt")
    assert preset.source == "autoeq"
    assert len(preset.state.bands) == 6
    assert manager.exists(preset.name)
    target = tmp_path / "export.txt"
    result = manager.export_autoeq(preset.name, target)
    assert result == target
    text = target.read_text()
    assert text.startswith("Preamp:")
    assert "Filter 1:" in text


def test_ensure_default_creates_flat_preset(manager: PresetManager) -> None:
    preset = manager.ensure_default()
    assert preset.name == "Flat"
    assert manager.exists("Flat")
    assert manager.ensure_default().name == "Flat"


def test_preset_serialisation_keeps_metadata() -> None:
    preset = Preset(name="X", state=_state(), device="dev", source="autoeq", created=123.0)
    restored = Preset.from_dict(preset.to_dict())
    assert restored.name == "X"
    assert restored.device == "dev"
    assert restored.source == "autoeq"
    assert restored.created == pytest.approx(123.0)
    assert len(restored.state.bands) == 2


def test_save_state_updates_state_name(manager: PresetManager) -> None:
    state = EQState(name="")
    manager.save_state("Renamed", state)
    assert state.name == "Renamed"
    assert manager.load("Renamed").state.name == "Renamed"


# --------------------------------------------------------------------------- #
# Metadata, search and organisation
# --------------------------------------------------------------------------- #


def test_metadata_round_trip(manager: PresetManager) -> None:
    manager.save_state("Studio", _state())
    assert manager.set_category("Studio", "Headphones") is True
    assert manager.set_favorite("Studio", True) is True
    assert manager.set_description("Studio", "Warm tilt") is True
    info = {entry.name: entry for entry in manager.entries()}
    assert info["Studio"].category == "Headphones"
    assert info["Studio"].favorite is True
    assert info["Studio"].description == "Warm tilt"
    assert info["Studio"].band_count == 2
    assert info["Studio"].created > 0
    loaded = manager.load("Studio")
    assert loaded.category == "Headphones"
    assert loaded.favorite is True


def test_created_is_preserved_and_updated_refreshed(manager: PresetManager) -> None:
    manager.ensure_directory()
    path = manager.directory / "Legacy.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "name": "Legacy",
                "created": 111.0,
                "custom": [1, 2],
                "meta": {"category": "DJ", "plugin": "x"},
                "state": {"name": "Legacy", "bands": []},
            }
        ),
        encoding="utf-8",
    )
    manager.save_state("Legacy", EQState(name="Legacy", preamp=-3.0))
    data = json.loads(path.read_text())
    assert data["created"] == pytest.approx(111.0)
    assert data["updated"] > 0
    assert data["custom"] == [1, 2]
    assert data["meta"]["category"] == "DJ"
    assert data["meta"]["plugin"] == "x"
    assert manager.load("Legacy").state.preamp == pytest.approx(-3.0)


def test_categories_and_search(manager: PresetManager) -> None:
    manager.save_state("Neutral", EQState(name="Neutral"))
    manager.save_state("Bassy", EQState(name="Bassy"))
    manager.save_state("Bright", EQState(name="Bright"))
    manager.set_category("Bassy", "Headphones")
    manager.set_category("Bright", "Speakers")
    manager.set_favorite("Bright", True)
    assert manager.categories() == ["Headphones", "Speakers"]
    assert [entry.name for entry in manager.search("head")] == ["Bassy"]
    assert [entry.name for entry in manager.search("bright")] == ["Bright"]
    assert len(manager.search("")) == 3
    assert manager.search("nothing") == []


def test_duplicate_and_rename_metadata(manager: PresetManager) -> None:
    manager.save_state("One", _state())
    manager.set_category("One", "Headphones")
    assert manager.rename("One", "Two") is True
    assert manager.exists("Two") and not manager.exists("One")
    assert manager.load("Two").state.name == "Two"
    assert manager.load("Two").category == "Headphones"
    copy = manager.duplicate("Two", "Three")
    assert copy == "Three"
    assert manager.load("Three").state.bands[0].freq == pytest.approx(250.0)
    assert manager.load("Three").category == "Headphones"
    auto = manager.duplicate("Two")
    assert auto == "Two copy"
    assert manager.duplicate("Two", "Three") is None


def test_invalid_names_are_rejected(manager: PresetManager) -> None:
    manager.save_state("Ok", EQState(name="Ok"))
    assert manager.rename("Ok", "   ") is False
    assert manager.rename("Ok", "../..") is False
    assert manager.duplicate("Ok", "   ") is None
    assert manager.exists("Ok")
    assert manager.rename("Missing", "Whatever") is False


def test_backups_on_overwrite_and_delete(manager: PresetManager) -> None:
    manager.save_state("Guard", EQState(name="Guard"))
    manager.save_state("Guard", EQState(name="Guard", preamp=-6.0))
    backups = manager.backups("Guard")
    assert len(backups) == 1
    first = json.loads(backups[0].read_text())
    assert first["state"]["preamp"] == pytest.approx(0.0)
    assert manager.delete("Guard") is True
    assert len(manager.backups("Guard")) == 2
    assert manager.backup_dir.name == ".backups"


def test_backups_are_capped(manager: PresetManager) -> None:
    manager.save_state("Loop", EQState(name="Loop"))
    for index in range(24):
        manager.save_state("Loop", EQState(name="Loop", preamp=float(index % 5)))
    assert len(manager.backups("Loop")) <= 20


def test_corrupt_presets_are_skipped(manager: PresetManager) -> None:
    manager.ensure_directory()
    (manager.directory / "Broken.json").write_text("{not json", encoding="utf-8")
    (manager.directory / "List.json").write_text("[1, 2, 3]", encoding="utf-8")
    manager.save_state("Good", EQState(name="Good"))
    assert [entry.name for entry in manager.entries()] == ["Good"]
    assert manager.names() == ["Broken", "Good", "List"]
    assert manager.search("good")[0].band_count == 0


def test_list_names_alias(manager: PresetManager) -> None:
    manager.save_state("Alias", EQState(name="Alias"))
    assert manager.list_names() == manager.names()
