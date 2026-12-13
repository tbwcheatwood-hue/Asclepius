"""Filesystem locations used by Copper EQ.

Everything is derived from the XDG base directories so the app can live in a
normal user session and still be pointed at a temporary tree in tests via
``COPPER_EQ_CONFIG_DIR`` / ``COPPER_EQ_PIPEWIRE_DIR``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

__all__ = ["APP_DIR_NAME", "CHAIN_CONF_NAME", "IPC_SOCKET_NAME", "AppPaths"]

APP_DIR_NAME = "copper-eq"
CHAIN_CONF_NAME = "eq-sink.conf"
IPC_SOCKET_NAME = "copper-eq.sock"


def _xdg_config_home() -> Path:
    value = os.environ.get("XDG_CONFIG_HOME")
    return Path(value) if value else Path.home() / ".config"


def _xdg_data_home() -> Path:
    value = os.environ.get("XDG_DATA_HOME")
    return Path(value) if value else Path.home() / ".local" / "share"


@dataclass(frozen=True)
class AppPaths:
    """Where Copper EQ keeps its configuration and generated PipeWire files."""

    config_dir: Path
    preset_dir: Path
    state_file: Path
    settings_file: Path
    chain_conf: Path
    log_file: Path

    @classmethod
    def default(cls) -> AppPaths:
        config_root = Path(
            os.environ.get("COPPER_EQ_CONFIG_DIR") or (_xdg_config_home() / APP_DIR_NAME)
        )
        pipewire_root = Path(
            os.environ.get("COPPER_EQ_PIPEWIRE_DIR") or (_xdg_config_home() / "pipewire")
        )
        return cls(
            config_dir=config_root,
            preset_dir=config_root / "presets",
            state_file=config_root / "state.json",
            settings_file=config_root / "settings.json",
            chain_conf=pipewire_root / "filter-chain.conf.d" / CHAIN_CONF_NAME,
            log_file=config_root / "copper-eq.log",
        )

    def ensure(self) -> None:
        """Create the directories the app writes into."""
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.preset_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.chain_conf.parent.mkdir(parents=True, exist_ok=True)

    # -- derived locations ------------------------------------------------ #
    @property
    def cache_dir(self) -> Path:
        """Downloaded / generated caches (AutoEQ index, spectra)."""
        return self.config_dir / "cache"

    @property
    def autoeq_index_file(self) -> Path:
        """JSON index of every known AutoEQ / Squiglink measurement."""
        return self.cache_dir / "autoeq-index.json"

    @property
    def autoeq_cache_dir(self) -> Path:
        """Raw AutoEQ profile text cached on disk."""
        return self.cache_dir / "autoeq"

    @property
    def ir_dir(self) -> Path:
        """Impulse responses (room correction, headphone convolution)."""
        return self.config_dir / "irs"

    @property
    def ipc_socket(self) -> Path:
        """Unix domain socket the running GUI listens on for CLI commands."""
        return self.config_dir / IPC_SOCKET_NAME

    @property
    def data_dir(self) -> Path:
        """Installed application data (virtualenv) used by the installer."""
        value = os.environ.get("COPPER_EQ_DATA_DIR")
        return Path(value) if value else _xdg_data_home() / APP_DIR_NAME
