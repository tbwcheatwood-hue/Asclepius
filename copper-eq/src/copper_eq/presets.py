"""Preset storage: one JSON file per preset in ``~/.config/copper-eq/presets``.

Presets carry the full :class:`~copper_eq.model.EQState` plus an optional
device binding, which is what the device watcher uses to switch profiles when
the user moves between speakers, a USB DAC, HDMI/AVR and Bluetooth.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import autoeq
from .model import EQState

__all__ = ["Preset", "PresetManager"]

_ILLEGAL = re.compile(r"[^A-Za-z0-9 _.\-()]+")


@dataclass
class Preset:
    """A named equalizer state, optionally bound to one output device."""

    name: str
    state: EQState
    device: str = ""
    source: str = "manual"
    created: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "name": self.name,
            "device": self.device,
            "source": self.source,
            "created": self.created,
            "state": self.state.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Preset:
        """Accept both preset files and bare EQState documents."""
        if not isinstance(data, dict):
            raise ValueError("preset must be a JSON object")
        state_data = data.get("state")
        if isinstance(state_data, dict):
            state = EQState.from_dict(state_data)
        else:  # a bare EQState (e.g. the Flat.json seed written by install.sh)
            state = EQState.from_dict(data)
        name = str(data.get("name") or state.name or "Untitled")
        state.name = name
        try:
            created = float(data.get("created") or time.time())
        except (TypeError, ValueError):
            created = time.time()
        return cls(
            name=name,
            state=state,
            device=str(data.get("device") or ""),
            source=str(data.get("source") or "manual"),
            created=created,
        )


def _safe_filename(name: str) -> str:
    cleaned = _ILLEGAL.sub("", name).strip().strip(".")
    return (cleaned or "preset")[:80]


class PresetManager:
    """CRUD over the preset directory."""

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)

    # -- discovery --------------------------------------------------------- #
    def ensure_directory(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)

    def paths(self) -> list[Path]:
        try:
            return sorted(self.directory.glob("*.json"), key=lambda path: path.name.lower())
        except OSError:
            return []

    def names(self) -> list[str]:
        names: list[str] = []
        for path in self.paths():
            names.append(path.stem)
        return names

    def path_for(self, name: str) -> Path:
        return self.directory / f"{_safe_filename(name)}.json"

    def exists(self, name: str) -> bool:
        return self.path_for(name).is_file()

    # -- CRUD -------------------------------------------------------------- #
    def load(self, name: str) -> Preset:
        path = self.path_for(name)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise FileNotFoundError(f"preset {name!r} not found") from exc
        except json.JSONDecodeError as exc:
            raise ValueError(f"preset {name!r} is not valid JSON: {exc}") from exc
        preset = Preset.from_dict(data)
        if not preset.name:
            preset.name = name
        return preset

    def save(self, preset: Preset) -> Path:
        self.ensure_directory()
        path = self.path_for(preset.name)
        payload = json.dumps(preset.to_dict(), indent=2) + "\n"
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(path)
        return path

    def save_state(
        self,
        name: str,
        state: EQState,
        *,
        device: str = "",
        source: str = "manual",
    ) -> Path:
        state.name = name
        return self.save(Preset(name=name, state=state, device=device, source=source))

    def delete(self, name: str) -> bool:
        path = self.path_for(name)
        try:
            path.unlink()
        except OSError:
            return False
        return True

    def rename(self, old: str, new: str) -> bool:
        if old == new:
            return self.exists(old)
        try:
            preset = self.load(old)
        except (FileNotFoundError, ValueError):
            return False
        preset.name = new
        preset.state.name = new
        self.save(preset)
        if old != new:
            self.delete(old)
        return True

    # -- device binding ---------------------------------------------------- #
    def find_by_device(self, device: str) -> Preset | None:
        if not device:
            return None
        for path in self.paths():
            try:
                preset = self.load(path.stem)
            except (FileNotFoundError, ValueError):
                continue
            if preset.device and preset.device == device:
                return preset
        return None

    def bind_device(self, name: str, device: str) -> bool:
        try:
            preset = self.load(name)
        except (FileNotFoundError, ValueError):
            return False
        preset.device = device
        self.save(preset)
        return True

    # -- import / export --------------------------------------------------- #
    def import_autoeq(self, path: Path, *, name: str | None = None) -> Preset:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
        preset_name = name or autoeq.guess_name(str(path))
        result = autoeq.parse_autoeq(text, name=preset_name)
        preset = Preset(
            name=preset_name,
            state=result.state,
            source="autoeq",
            created=time.time(),
        )
        self.save(preset)
        return preset

    def export_autoeq(
        self, name: str, path: Path, *, format: str = "parametric"
    ) -> Path:
        preset = self.load(name)
        text = autoeq.to_autoeq(preset.state, format=format)
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(text, encoding="utf-8")
        return destination

    # -- bulk -------------------------------------------------------------- #
    def ensure_default(self, name: str = "Flat") -> Preset:
        """Create a flat preset when the directory is empty."""
        if not self.paths():
            preset = Preset(name=name, state=EQState(name=name))
            self.save(preset)
            return preset
        return self.load(self.paths()[0].stem)
