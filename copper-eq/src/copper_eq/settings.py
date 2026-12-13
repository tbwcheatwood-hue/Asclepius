"""Small JSON-backed settings store (``~/.config/copper-eq/settings.json``)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = ["Settings", "load_settings", "save_settings"]


@dataclass
class Settings:
    """User preferences that are not part of the equalizer curve."""

    preset: str = ""
    target_sink: str = ""
    device_presets: dict[str, str] = field(default_factory=dict)
    spectrum_mode: str = "both"  # off | pre | post | both
    fft_size: int = 4096
    smoothing: float = 0.6
    window_geometry: str = ""
    start_minimized: bool = False
    minimize_to_tray: bool = False
    restore_on_start: bool = True
    last_rate: int = 48000
    snap_frequency: bool = False
    meter_decay: float = 20.0
    meter_hold: float = 1.2
    spectrum_floor: float = -96.0
    # -- device automation ------------------------------------------- #
    auto_switch: bool = True
    delay_unit: str = "ms"
    # -- channel layout (5.1) ---------------------------------------- #
    #: ``"2.0"``, ``"5.1"`` or ``"auto"`` (follow the target sink).
    layout: str = "2.0"
    #: ``"off"``, ``"simple"`` or ``"prologic_like"`` stereo upmix.
    upmix: str = "off"
    # -- compare / display ------------------------------------------- #
    loudness_match: bool = False
    loudness_match_db: float = 0.0
    spectrum_tilt: float = 0.0
    peak_hold: bool = True
    autoeq_target: str = "Flat"
    autoeq_index_signature: str = ""
    #: Preset names pinned to the top of the tray quick menu.
    pinned_presets: list[str] = field(default_factory=list)
    #: application or binary name -> ``"bypass"`` or ``"flat"``
    app_routing: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "preset": self.preset,
            "target_sink": self.target_sink,
            "device_presets": dict(self.device_presets),
            "spectrum_mode": self.spectrum_mode,
            "fft_size": self.fft_size,
            "smoothing": self.smoothing,
            "window_geometry": self.window_geometry,
            "start_minimized": self.start_minimized,
            "minimize_to_tray": self.minimize_to_tray,
            "restore_on_start": self.restore_on_start,
            "last_rate": self.last_rate,
            "snap_frequency": self.snap_frequency,
            "meter_decay": self.meter_decay,
            "meter_hold": self.meter_hold,
            "spectrum_floor": self.spectrum_floor,
            "auto_switch": self.auto_switch,
            "delay_unit": self.delay_unit,
            "layout": self.layout,
            "upmix": self.upmix,
            "loudness_match": self.loudness_match,
            "loudness_match_db": self.loudness_match_db,
            "spectrum_tilt": self.spectrum_tilt,
            "peak_hold": self.peak_hold,
            "autoeq_target": self.autoeq_target,
            "autoeq_index_signature": self.autoeq_index_signature,
            "pinned_presets": list(self.pinned_presets),
            "app_routing": dict(self.app_routing),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Settings:
        settings = cls()
        if not isinstance(data, dict):
            return settings
        settings.preset = str(data.get("preset") or "")
        settings.target_sink = str(data.get("target_sink") or "")
        raw_devices = data.get("device_presets")
        if isinstance(raw_devices, dict):
            settings.device_presets = {
                str(key): str(value)
                for key, value in raw_devices.items()
                if isinstance(value, str)
            }
        mode = str(data.get("spectrum_mode") or "both")
        settings.spectrum_mode = mode if mode in ("off", "pre", "post", "both") else "both"
        try:
            settings.fft_size = int(data.get("fft_size") or 4096)
        except (TypeError, ValueError):
            settings.fft_size = 4096
        try:
            settings.smoothing = float(data.get("smoothing", 0.6))
        except (TypeError, ValueError):
            settings.smoothing = 0.6
        settings.window_geometry = str(data.get("window_geometry") or "")
        settings.start_minimized = bool(data.get("start_minimized", False))
        settings.minimize_to_tray = bool(data.get("minimize_to_tray", False))
        settings.restore_on_start = bool(data.get("restore_on_start", True))
        settings.snap_frequency = bool(data.get("snap_frequency", False))
        try:
            settings.last_rate = int(data.get("last_rate") or 48000)
        except (TypeError, ValueError):
            settings.last_rate = 48000
        settings.last_rate = settings.last_rate if 8000 <= settings.last_rate <= 384000 else 48000
        try:
            settings.meter_decay = float(data.get("meter_decay", 20.0))
        except (TypeError, ValueError):
            settings.meter_decay = 20.0
        settings.meter_decay = min(60.0, max(3.0, settings.meter_decay))
        try:
            settings.meter_hold = float(data.get("meter_hold", 1.2))
        except (TypeError, ValueError):
            settings.meter_hold = 1.2
        settings.meter_hold = min(10.0, max(0.0, settings.meter_hold))
        try:
            settings.spectrum_floor = float(data.get("spectrum_floor", -96.0))
        except (TypeError, ValueError):
            settings.spectrum_floor = -96.0
        settings.spectrum_floor = min(-20.0, max(-140.0, settings.spectrum_floor))
        settings.auto_switch = bool(data.get("auto_switch", True))
        unit = str(data.get("delay_unit") or "ms").lower()
        settings.delay_unit = unit if unit in ("ms", "mm") else "ms"
        layout = str(data.get("layout") or "2.0").strip().lower()
        settings.layout = layout if layout in ("2.0", "5.1", "auto") else "2.0"
        upmix = str(data.get("upmix") or "off").strip().lower()
        settings.upmix = (
            upmix if upmix in ("off", "simple", "prologic_like") else "off"
        )
        settings.loudness_match = bool(data.get("loudness_match", False))
        try:
            settings.loudness_match_db = float(data.get("loudness_match_db", 0.0) or 0.0)
        except (TypeError, ValueError):
            settings.loudness_match_db = 0.0
        settings.loudness_match_db = min(24.0, max(-24.0, settings.loudness_match_db))
        try:
            tilt = float(data.get("spectrum_tilt", 0.0) or 0.0)
        except (TypeError, ValueError):
            tilt = 0.0
        settings.spectrum_tilt = tilt if tilt in (0.0, 3.0, 4.5) else 0.0
        settings.peak_hold = bool(data.get("peak_hold", True))
        target = str(data.get("autoeq_target") or "Flat")
        settings.autoeq_target = target if target in ("Flat", "Harman", "Diffuse") else "Flat"
        settings.autoeq_index_signature = str(data.get("autoeq_index_signature") or "")
        raw_pins = data.get("pinned_presets")
        if isinstance(raw_pins, list):
            settings.pinned_presets = [
                str(item) for item in raw_pins if isinstance(item, str) and item
            ][:64]
        raw_routes = data.get("app_routing")
        if isinstance(raw_routes, dict):
            settings.app_routing = {
                str(key): str(value)
                for key, value in raw_routes.items()
                if isinstance(value, str) and value in ("bypass", "flat")
            }
        return settings


def load_settings(path: Path) -> Settings:
    """Load settings, returning defaults when the file is missing or broken."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return Settings()
    return Settings.from_dict(data if isinstance(data, dict) else {})


def save_settings(path: Path, settings: Settings) -> None:
    """Write settings atomically; failures are ignored (read-only home etc.)."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(settings.to_dict(), indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError:
        return
