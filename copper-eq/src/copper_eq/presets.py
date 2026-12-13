"""Preset storage: one JSON file per preset in ``~/.config/copper-eq/presets``.

Presets carry the full :class:`~copper_eq.model.EQState` plus optional
metadata (device binding, category, favourite flag, description).  The device
binding is what the watcher uses to switch profiles when the user moves between
speakers, a USB DAC, HDMI/AVR and Bluetooth.

Files written by older versions have no ``meta`` object and may even be bare
``EQState`` documents; both still load.  Unknown top-level keys and unknown
``meta`` keys are preserved when a preset is rewritten, and every destructive
operation copies the previous file into ``presets/.backups`` first.
"""

from __future__ import annotations

import json
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import autoeq
from .model import EQState

__all__ = ["Preset", "PresetInfo", "PresetManager"]

_ILLEGAL = re.compile(r"[^A-Za-z0-9 _.\-()]+")
_MAX_NAME = 80
_MAX_BACKUPS = 20
_BACKUP_DIR = ".backups"
_META_KEYS = {"category", "favorite", "description"}
_KNOWN_KEYS = frozenset(
    {"version", "name", "device", "source", "created", "updated", "state", "meta"}
)
_DEFAULTS: tuple[object, ...] = ("", False, 0, 0.0, None)


def _timestamp(value: object, fallback: float = 0.0) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback
    return number if number == number else fallback


@dataclass
class Preset:
    """A named equalizer state with optional metadata."""

    name: str
    state: EQState
    device: str = ""
    source: str = "manual"
    created: float = field(default_factory=time.time)
    updated: float = 0.0
    category: str = ""
    favorite: bool = False
    description: str = ""
    extra: dict[str, Any] = field(default_factory=dict, repr=False)
    extra_meta: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = dict(self.extra)
        payload.update(
            {
                "version": 1,
                "name": self.name,
                "device": self.device,
                "source": self.source,
                "created": self.created,
                "updated": self.updated or time.time(),
                "state": self.state.to_dict(),
            }
        )
        meta = dict(self.extra_meta)
        meta.update(
            {
                "category": self.category,
                "favorite": bool(self.favorite),
                "description": self.description,
            }
        )
        payload["meta"] = meta
        return payload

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
        raw_meta = data.get("meta")
        meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
        name = str(data.get("name") or state.name or "Untitled")
        state.name = name
        created = _timestamp(data.get("created", meta.get("created")), time.time())
        updated = _timestamp(data.get("updated", meta.get("updated")), 0.0)
        return cls(
            name=name,
            state=state,
            device=str(data.get("device") or ""),
            source=str(data.get("source") or "manual"),
            created=created or time.time(),
            updated=updated,
            category=str(meta.get("category") or ""),
            favorite=bool(meta.get("favorite", False)),
            description=str(meta.get("description") or ""),
            extra={key: value for key, value in data.items() if key not in _KNOWN_KEYS},
            extra_meta={key: value for key, value in meta.items() if key not in _META_KEYS},
        )


@dataclass(frozen=True)
class PresetInfo:
    """Lightweight description of a stored preset (no full state load)."""

    name: str
    path: Path
    category: str = ""
    favorite: bool = False
    created: float = 0.0
    updated: float = 0.0
    band_count: int = 0
    description: str = ""


def _safe_filename(name: str) -> str:
    cleaned = _ILLEGAL.sub("", name).strip().strip(".")
    return (cleaned or "preset")[:_MAX_NAME]


def is_valid_name(name: str) -> bool:
    """Whether *name* can be used as a preset file name."""
    if not isinstance(name, str) or not name.strip():
        return False
    if len(name) > _MAX_NAME * 2:
        return False
    return bool(_ILLEGAL.sub("", name).strip().strip("."))


class PresetManager:
    """CRUD, metadata and backups over the preset directory."""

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
        return [path.stem for path in self.paths()]

    def list_names(self) -> list[str]:
        """Alias for :meth:`names` used by newer callers."""
        return self.names()

    def path_for(self, name: str) -> Path:
        return self.directory / f"{_safe_filename(name)}.json"

    def exists(self, name: str) -> bool:
        return self.path_for(name).is_file()

    def _read_json(self, path: Path) -> dict[str, Any] | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def entries(self) -> list[PresetInfo]:
        """Metadata for every readable preset, sorted by name."""
        infos: list[PresetInfo] = []
        for path in self.paths():
            data = self._read_json(path)
            if data is None:
                continue
            try:
                preset = Preset.from_dict(data)
            except (TypeError, ValueError):
                continue
            try:
                stamped = path.stat().st_mtime
            except OSError:
                stamped = 0.0
            infos.append(
                PresetInfo(
                    name=path.stem,
                    path=path,
                    category=preset.category,
                    favorite=preset.favorite,
                    created=preset.created,
                    updated=preset.updated or stamped,
                    band_count=len(preset.state.bands),
                    description=preset.description,
                )
            )
        infos.sort(key=lambda info: info.name.lower())
        return infos

    def search(self, query: str) -> list[PresetInfo]:
        """Case-insensitive search over name, category and description."""
        needle = (query or "").strip().lower()
        if not needle:
            return self.entries()
        return [
            info
            for info in self.entries()
            if needle in info.name.lower()
            or needle in info.category.lower()
            or needle in info.description.lower()
        ]

    def categories(self) -> list[str]:
        seen = {info.category for info in self.entries() if info.category}
        return sorted(seen, key=str.lower)

    # -- backups ----------------------------------------------------------- #
    @property
    def backup_dir(self) -> Path:
        return self.directory / _BACKUP_DIR

    def _backup(self, path: Path) -> None:
        """Copy *path* into ``.backups`` keeping the newest 20; never raises."""
        if not path.is_file():
            return
        try:
            self.backup_dir.mkdir(parents=True, exist_ok=True)
            now = time.time()
            stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
            stamp += f"-{int(now * 1000) % 1000:03d}"
            target = self.backup_dir / f"{path.stem}.{stamp}.json"
            suffix = 1
            while target.exists():  # two saves inside one millisecond
                suffix += 1
                target = self.backup_dir / f"{path.stem}.{stamp}-{suffix}.json"
            shutil.copy2(path, target)
            files = sorted(
                self.backup_dir.glob("*.json"),
                key=lambda item: item.name,
                reverse=True,
            )
            for stale in files[_MAX_BACKUPS:]:
                stale.unlink(missing_ok=True)
        except OSError:
            return

    def backups(self, name: str) -> list[Path]:
        """Backup files for *name*, newest first."""
        try:
            return sorted(
                self.backup_dir.glob(f"{_safe_filename(name)}.*.json"),
                key=lambda item: item.name,
                reverse=True,
            )
        except OSError:
            return []

    # -- CRUD -------------------------------------------------------------- #
    def load(self, name: str) -> Preset:
        path = self.path_for(name)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise FileNotFoundError(f"preset {name!r} not found") from exc
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"preset {name!r} is not valid JSON: {exc}") from exc
        preset = Preset.from_dict(data)
        if not preset.name:
            preset.name = name
        return preset

    def save(self, preset: Preset) -> Path:
        """Write *preset*, backing up and merging the previous file if any."""
        self.ensure_directory()
        path = self.path_for(preset.name)
        previous = self._read_json(path)
        if previous is not None:
            self._backup(path)
        payload = preset.to_dict()
        if previous is not None:
            for key, value in previous.items():
                if key not in _KNOWN_KEYS:
                    payload.setdefault(key, value)
            created = previous.get("created")
            if isinstance(created, (int, float)):
                payload["created"] = float(created)
            prev_meta = previous.get("meta")
            if isinstance(prev_meta, dict):
                merged = dict(prev_meta)
                for key, value in (payload.get("meta") or {}).items():
                    if value not in _DEFAULTS:
                        merged[key] = value
                payload["meta"] = merged
        text = json.dumps(payload, indent=2) + "\n"
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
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
        self._backup(path)
        try:
            path.unlink()
        except OSError:
            return False
        return True

    def rename(self, old: str, new: str) -> bool:
        if old == new:
            return self.exists(old)
        if not is_valid_name(new):
            return False
        if self.exists(new):
            return False
        try:
            preset = self.load(old)
        except (FileNotFoundError, ValueError):
            return False
        preset.name = new
        preset.state.name = new
        preset.updated = time.time()
        self.save(preset)
        self._backup(self.path_for(old))
        try:
            self.path_for(old).unlink(missing_ok=True)
        except OSError:
            return False
        return True

    def duplicate(self, name: str, new_name: str | None = None) -> str | None:
        """Copy *name* to a new preset and return the new name."""
        try:
            preset = self.load(name)
        except (FileNotFoundError, ValueError):
            return None
        base = new_name if new_name is not None else f"{name} copy"
        if not is_valid_name(base):
            return None
        candidate = base
        counter = 2
        while self.exists(candidate):
            if new_name is not None or counter > 999:
                return None
            candidate = f"{base} {counter}"
            counter += 1
        copy = Preset(
            name=candidate,
            state=preset.state.copy(),
            device=preset.device,
            source=preset.source,
            created=time.time(),
            category=preset.category,
            favorite=preset.favorite,
            description=preset.description,
            extra=dict(preset.extra),
            extra_meta=dict(preset.extra_meta),
        )
        self.save(copy)
        return candidate

    # -- metadata ---------------------------------------------------------- #
    def _update_meta(self, name: str, **changes: object) -> bool:
        try:
            preset = self.load(name)
        except (FileNotFoundError, ValueError):
            return False
        for key, value in changes.items():
            setattr(preset, key, value)
        preset.updated = time.time()
        self.save(preset)
        return True

    def set_favorite(self, name: str, favorite: bool) -> bool:
        return self._update_meta(name, favorite=bool(favorite))

    def set_category(self, name: str, category: str) -> bool:
        return self._update_meta(name, category=str(category).strip())

    def set_description(self, name: str, description: str) -> bool:
        return self._update_meta(name, description=str(description).strip())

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
        preset.updated = time.time()
        self.save(preset)
        return True

    def bound_preset(
        self, device: str, bindings: dict[str, str] | None = None
    ) -> Preset | None:
        """The preset for *device*, honouring the settings-level bindings.

        ``Settings.device_presets`` records ``device -> preset name`` and is the
        fastest path; the preset file's own ``device`` field is the fallback so
        old presets keep working.
        """
        if not device:
            return None
        name = (bindings or {}).get(device, "")
        if name and self.exists(name):
            try:
                return self.load(name)
            except (FileNotFoundError, ValueError):
                pass
        return self.find_by_device(device)

    def sync_device_bindings(self, bindings: dict[str, str]) -> int:
        """Persist ``device -> preset`` pairs onto presets that lack a device.

        Returns how many presets were updated.  Missing presets and presets
        already bound to another device are left alone.
        """
        updated = 0
        for device, name in (bindings or {}).items():
            if not device or not name:
                continue
            try:
                preset = self.load(name)
            except (FileNotFoundError, ValueError):
                continue
            if preset.device:
                continue
            preset.device = str(device)
            preset.updated = time.time()
            self.save(preset)
            updated += 1
        return updated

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
