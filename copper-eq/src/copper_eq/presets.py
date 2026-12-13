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
from .model import (
    BassManagementConfig,
    EQState,
    FilterType,
    channels_for_target,
)

__all__ = [
    "FACTORY_CATEGORIES",
    "FACTORY_PRESETS",
    "FactoryPreset",
    "Preset",
    "PresetInfo",
    "PresetManager",
    "factory_entries",
    "factory_preset",
]

#: ``&`` stays in a file name so "Hip-Hop / R&B" keeps its look; ``/`` does not,
#: because it would turn a preset name into a directory.
_ILLEGAL = re.compile(r"[^A-Za-z0-9 _.\-()&]+")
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
    #: True for a preset that ships with the app; its ``path`` is empty.
    factory: bool = False


# --------------------------------------------------------------------------- #
# Built-in preset library
# --------------------------------------------------------------------------- #

#: Categories in the order the drawer and the tray show them.
FACTORY_CATEGORIES: tuple[str, ...] = (
    "Reference & Utility",
    "Music",
    "Gaming & Cinema",
    "5.1 Home Theater",
    "Voice & Hardware",
)

_KINDS = {
    "PK": FilterType.PEAKING,
    "LS": FilterType.LOW_SHELF,
    "HS": FilterType.HIGH_SHELF,
    "HP": FilterType.HIGH_PASS,
}

#: Suffix of the user copy that a save over a built-in preset creates.
_CUSTOM_SUFFIX = " (custom)"


@dataclass(frozen=True)
class FactoryPreset:
    """One preset that ships with the app; it is never written to disk.

    ``bands`` holds ``(kind, freq, gain, q)`` rows where *kind* is ``PK``
    (peaking), ``LS`` (low shelf), ``HS`` (high shelf) or ``HP`` (high pass).
    """

    name: str
    category: str
    description: str
    bands: tuple[tuple, ...] = ()
    #: ``"2.0"`` or ``"5.1"``; 5.1 presets drive the six speaker chains.
    channel_layout: str = "2.0"
    #: ``(target, trim_db)`` rows applied to every speaker of the group.
    trims: tuple[tuple[str, float], ...] = ()
    #: Optional bass-management overrides (kHz values and switches).
    bass: dict[str, Any] | None = None
    #: Optional stereo upmix mode for the virtual sink.
    upmix: str = "off"

    def build(self) -> Preset:
        """A fresh :class:`Preset`; auto gain keeps the preamp safe."""
        state = EQState(
            name=self.name,
            preamp=0.0,
            auto_gain=True,
            channel_layout=self.channel_layout,
            upmix=self.upmix,
        )
        for row in self.bands:
            kind, freq, gain, q, *rest = row
            target = rest[0] if rest else "ALL"
            state.add_band(type=_KINDS[kind], freq=freq, gain=gain, q=q, target=target)
        for target, trim in self.trims:
            for channel in channels_for_target(target):
                params = state.channels.get(channel)
                if params is not None:
                    params.trim_db = float(trim)
        if self.bass:
            state.bass_management = BassManagementConfig(**self.bass)
        return Preset(
            name=self.name,
            state=state,
            source="factory",
            category=self.category,
            description=self.description,
        )


FACTORY_PRESETS: tuple[FactoryPreset, ...] = (
    # -- Reference & Utility ------------------------------------------- #
    FactoryPreset(
        name="Flat",
        category="Reference & Utility",
        description="No boost and no cut. The reference point for every comparison.",
    ),
    FactoryPreset(
        name="Harman Target (Warm)",
        category="Reference & Utility",
        description="A gentle in-room target: full low end, a softer upper midrange.",
        bands=(
            ("LS", 105.0, 4.0, 0.71),
            ("PK", 250.0, -1.5, 1.0),
            ("PK", 3000.0, 2.5, 1.2),
            ("HS", 8000.0, -1.0, 0.71),
        ),
    ),
    FactoryPreset(
        name="Late Night",
        category="Reference & Utility",
        description="Keeps the bass out and the speech band clear at low volume.",
        bands=(
            ("HP", 45.0, 0.0, 0.71),
            ("LS", 90.0, -4.0, 0.71),
            ("PK", 2500.0, 2.5, 1.1),
            ("HS", 10000.0, -2.0, 0.71),
        ),
    ),
    FactoryPreset(
        name="Low-Volume Loudness",
        category="Reference & Utility",
        description="Restores the bass and treble the ear misses when the level drops.",
        bands=(
            ("LS", 85.0, 5.5, 0.71),
            ("PK", 1000.0, -1.5, 0.8),
            ("HS", 9000.0, 4.0, 0.71),
        ),
    ),
    FactoryPreset(
        name="Anti-Fatigue / Warm",
        category="Reference & Utility",
        description="Takes the edge off long sessions without losing the body.",
        bands=(
            ("LS", 120.0, 2.0, 0.71),
            ("PK", 3500.0, -2.5, 1.4),
            ("PK", 6500.0, -3.0, 2.0),
            ("HS", 10000.0, -1.5, 0.71),
        ),
    ),
    # -- Music ---------------------------------------------------------- #
    FactoryPreset(
        name="Bass Boost (Clean)",
        category="Music",
        description="Deep low end with a small dip so the bass stays tight.",
        bands=(
            ("LS", 80.0, 5.5, 0.71),
            ("PK", 160.0, -1.5, 1.2),
            ("PK", 3200.0, 1.0, 1.0),
        ),
    ),
    FactoryPreset(
        name="Rock & Metal",
        category="Music",
        description="Scooped low midrange, bite in the attack, air on the cymbals.",
        bands=(
            ("LS", 90.0, 3.5, 0.71),
            ("PK", 250.0, -2.5, 1.2),
            ("PK", 1200.0, 1.5, 1.0),
            ("PK", 3500.0, 3.0, 1.3),
            ("HS", 8500.0, 2.5, 0.71),
        ),
    ),
    FactoryPreset(
        name="Electronic / EDM",
        category="Music",
        description="Sub weight, a cleaner low midrange and open highs.",
        bands=(
            ("LS", 65.0, 6.0, 0.71),
            ("PK", 220.0, -2.0, 1.2),
            ("PK", 2800.0, 1.5, 1.0),
            ("HS", 10000.0, 3.5, 0.71),
        ),
    ),
    FactoryPreset(
        name="Hip-Hop / R&B",
        category="Music",
        description="Kick and sub-bass forward, vocals a little closer.",
        bands=(
            ("PK", 50.0, 5.5, 0.9),
            ("LS", 100.0, 2.5, 0.71),
            ("PK", 300.0, -2.0, 1.1),
            ("PK", 3000.0, 2.0, 1.2),
            ("HS", 12000.0, 2.0, 0.71),
        ),
    ),
    FactoryPreset(
        name="Acoustic & Folk",
        category="Music",
        description="Natural body on guitars with a clean, open top end.",
        bands=(
            ("LS", 100.0, 1.5, 0.71),
            ("PK", 200.0, -1.5, 1.1),
            ("PK", 2500.0, 2.0, 1.0),
            ("HS", 11000.0, 2.5, 0.71),
        ),
    ),
    FactoryPreset(
        name="Jazz & Classical",
        category="Music",
        description="Almost flat, with a little warmth and air for acoustic rooms.",
        bands=(
            ("LS", 90.0, 2.0, 0.71),
            ("PK", 400.0, -1.0, 0.9),
            ("PK", 2000.0, 1.0, 0.8),
            ("HS", 10000.0, 1.5, 0.71),
        ),
    ),
    FactoryPreset(
        name="Pop / Vocal Forward",
        category="Music",
        description="Puts the voice in front and keeps the low midrange out of the way.",
        bands=(
            ("LS", 85.0, 2.5, 0.71),
            ("PK", 280.0, -2.0, 1.2),
            ("PK", 2800.0, 3.0, 1.2),
            ("HS", 9500.0, 2.0, 0.71),
        ),
    ),
    # -- Gaming & Cinema ------------------------------------------------ #
    FactoryPreset(
        name="FPS Footsteps",
        category="Gaming & Cinema",
        description="Cuts rumble and lifts footsteps so you hear them first.",
        bands=(
            ("HP", 80.0, 0.0, 0.71),
            ("LS", 180.0, -4.5, 0.71),
            ("PK", 2200.0, 3.5, 1.4),
            ("PK", 4500.0, 4.5, 1.6),
            ("PK", 8000.0, 2.0, 1.2),
        ),
    ),
    FactoryPreset(
        name="RPG / Open World",
        category="Gaming & Cinema",
        description="Wide and warm for long sessions and ambient scores.",
        bands=(
            ("LS", 75.0, 4.0, 0.71),
            ("PK", 250.0, -1.5, 1.1),
            ("PK", 3200.0, 2.0, 1.1),
            ("HS", 10000.0, 3.0, 0.71),
        ),
    ),
    FactoryPreset(
        name="Cinema & Dialogue",
        category="Gaming & Cinema",
        description="Takes the lowest rumble out and makes dialogue easy to follow.",
        bands=(
            ("HP", 35.0, 0.0, 0.71),
            ("LS", 80.0, 3.0, 0.71),
            ("PK", 250.0, -2.5, 1.2),
            ("PK", 1800.0, 2.5, 1.0),
            ("PK", 3500.0, 3.0, 1.3),
        ),
    ),
    # -- Voice & Hardware ----------------------------------------------- #
    FactoryPreset(
        name="Podcast / Voice Clarity",
        category="Voice & Hardware",
        description="Removes the room and the chest boom, then lifts the consonants.",
        bands=(
            ("HP", 85.0, 0.0, 0.71),
            ("PK", 240.0, -3.5, 1.3),
            ("PK", 3000.0, 3.5, 1.2),
            ("PK", 6500.0, -2.5, 2.5),
            ("HS", 10000.0, 1.5, 0.71),
        ),
    ),
    FactoryPreset(
        name="Small / Laptop Speakers",
        category="Voice & Hardware",
        description="Adds the low end a small driver cannot make and tames the box.",
        bands=(
            ("HP", 110.0, 0.0, 0.71),
            ("PK", 160.0, 3.5, 1.2),
            ("PK", 600.0, -2.0, 1.0),
            ("PK", 3000.0, 2.5, 1.1),
            ("HS", 8000.0, 2.0, 0.71),
        ),
    ),
    # -- 5.1 Home Theater ----------------------------------------------- #
    FactoryPreset(
        name="5.1 Cinema (Reference)",
        category="5.1 Home Theater",
        description="Flat mains with a little presence on the centre and a subsonic guard on the LFE.",
        channel_layout="5.1",
        bands=(
            ("PK", 2500.0, 1.5, 1.1, "CENTER"),
            ("HP", 22.0, 0.0, 0.71, "LFE"),
        ),
    ),
    FactoryPreset(
        name="5.1 Dialogue Clarity",
        category="5.1 Home Theater",
        description="Clears the centre of boxiness and lifts the consonants; fronts step back a little.",
        channel_layout="5.1",
        bands=(
            ("HP", 90.0, 0.0, 0.71, "CENTER"),
            ("PK", 250.0, -2.5, 1.2, "CENTER"),
            ("PK", 2200.0, 3.0, 1.1, "CENTER"),
            ("PK", 3800.0, 2.0, 1.4, "CENTER"),
            ("PK", 2500.0, -1.0, 1.0, "FRONTS"),
        ),
    ),
    FactoryPreset(
        name="5.1 Late Night (Sub Tamed)",
        category="5.1 Home Theater",
        description="Takes the sub down 6 dB and the rumble out of the fronts for quiet evenings.",
        channel_layout="5.1",
        trims=(("LFE", -6.0),),
        bands=(
            ("HP", 40.0, 0.0, 0.71, "LFE"),
            ("LS", 90.0, -3.5, 0.71, "FRONTS"),
            ("PK", 2500.0, 3.0, 1.1, "CENTER"),
        ),
    ),
    FactoryPreset(
        name="5.1 Action / LFE Punch",
        category="5.1 Home Theater",
        description="More weight at 45 Hz, open highs on the fronts and a touch more surround.",
        channel_layout="5.1",
        trims=(("SURROUNDS", 1.5),),
        bands=(
            ("HP", 24.0, 0.0, 0.71, "LFE"),
            ("PK", 45.0, 3.5, 1.2, "LFE"),
            ("HS", 10000.0, 1.5, 0.71, "FRONTS"),
        ),
    ),
    FactoryPreset(
        name="5.1 Gaming (Spatial Cues)",
        category="5.1 Home Theater",
        description="Surrounds louder with a lift in the cue range; the centre gains a little bite.",
        channel_layout="5.1",
        trims=(("SURROUNDS", 2.0),),
        bands=(
            ("PK", 3000.0, 2.5, 1.2, "SURROUNDS"),
            ("PK", 6000.0, 2.0, 1.3, "SURROUNDS"),
            ("PK", 2500.0, 2.0, 1.1, "CENTER"),
            ("HP", 30.0, 0.0, 0.71, "LFE"),
        ),
    ),
    FactoryPreset(
        name="5.1 Multi-Ch Music (Warm)",
        category="5.1 Home Theater",
        description="Warm shelves on every speaker with the surrounds eased back for multichannel music.",
        channel_layout="5.1",
        trims=(("SURROUNDS", -1.5),),
        bands=(
            ("LS", 85.0, 2.5, 0.71, "ALL"),
            ("PK", 300.0, -1.5, 1.1, "ALL"),
            ("HS", 10000.0, 1.5, 0.71, "ALL"),
        ),
    ),
)

_FACTORY_INDEX: dict[str, FactoryPreset] = {spec.name: spec for spec in FACTORY_PRESETS}


def factory_preset(name: str) -> Preset | None:
    """The built-in preset called *name*, or ``None``."""
    spec = _FACTORY_INDEX.get(str(name or ""))
    return None if spec is None else spec.build()


def factory_base(name: str) -> str:
    """The built-in preset a name belongs to; empty when it belongs to none.

    ``"Late Night (custom)"`` maps back to ``"Late Night"``, so the editor can
    offer "Reset to factory" for a user copy as well as for the preset itself.
    """
    text = str(name or "")
    if text in _FACTORY_INDEX:
        return text
    if text.endswith(_CUSTOM_SUFFIX):
        base = text[: -len(_CUSTOM_SUFFIX)]
        if base in _FACTORY_INDEX:
            return base
    return ""


def factory_entries() -> list[PresetInfo]:
    """Library metadata for the built-in presets, in category order."""
    rows = [
        PresetInfo(
            name=spec.name,
            path=Path(),
            category=spec.category,
            band_count=len(spec.bands),
            description=spec.description,
            factory=True,
        )
        for spec in FACTORY_PRESETS
    ]
    rows.sort(key=lambda info: (FACTORY_CATEGORIES.index(info.category), info.name.lower()))
    return rows


def _safe_filename(name: str) -> str:
    cleaned = _ILLEGAL.sub("", name).strip().strip(".")
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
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
        return self.path_for(name).is_file() or self.is_factory(name)

    def is_factory(self, name: str) -> bool:
        """Whether *name* is a built-in preset (read-only)."""
        return str(name or "") in _FACTORY_INDEX

    def factory_base(self, name: str) -> str:
        """The built-in preset behind *name* (empty when there is none)."""
        return factory_base(name)

    def writable_name(self, name: str) -> str:
        """The file name a save should use; a built-in preset gets a user copy."""
        base = factory_base(name)
        if not base:
            return name
        return _safe_filename(base + _CUSTOM_SUFFIX) or "custom"

    def reset_factory(self, name: str) -> bool:
        """Delete the user copy of a built-in preset; True when one was removed."""
        base = factory_base(name)
        if not base:
            return False
        path = self.path_for(base + _CUSTOM_SUFFIX)
        if not path.is_file():
            return False
        self._backup(path)
        try:
            path.unlink()
        except OSError:
            return False
        return True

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

    def library(self, query: str = "", category: str = "") -> list[PresetInfo]:
        """Built-in presets first, then user presets, both grouped by category."""
        rows = factory_entries() + self.entries()
        if category:
            rows = [row for row in rows if row.category == category]
        needle = (query or "").strip().lower()
        if needle:
            rows = [
                row
                for row in rows
                if needle in row.name.lower()
                or needle in row.category.lower()
                or needle in row.description.lower()
            ]
        order = {name: index for index, name in enumerate(FACTORY_CATEGORIES)}
        rows.sort(
            key=lambda info: (order.get(info.category, len(order)), info.name.lower())
        )
        return rows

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
            builtin = factory_preset(name)
            if builtin is not None:
                return builtin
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
        if self.is_factory(preset.name):
            raise ValueError(
                f"{preset.name!r} is a built-in preset; save a copy instead"
            )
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
        """Save *state*.  A built-in name becomes a ``(custom)`` user copy."""
        target = self.writable_name(name)
        state.name = target
        return self.save(Preset(name=target, state=state, device=device, source=source))

    def delete(self, name: str) -> bool:
        path = self.path_for(name)
        if not path.is_file():
            return False
        self._backup(path)
        try:
            path.unlink()
        except OSError:
            return False
        return True

    def rename(self, old: str, new: str) -> bool:
        if old == new:
            return self.exists(old)
        if self.is_factory(old):
            return False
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
        if not self.path_for(name).is_file():
            return False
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
        preset_name = self.writable_name(name or autoeq.guess_name(str(path)))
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
        """The preset a fresh session starts from; never shadows a built-in one."""
        if not self.paths():
            builtin = factory_preset(name)
            if builtin is not None:
                return builtin
            preset = Preset(name=name, state=EQState(name=name))
            self.save(preset)
            return preset
        return self.load(self.paths()[0].stem)
