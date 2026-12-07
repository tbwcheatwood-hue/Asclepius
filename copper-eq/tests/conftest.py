"""Shared pytest fixtures: isolated config dirs and an offscreen QApplication."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

# Qt must be told to run headless before any PySide6 module is imported.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_LOGGING_RULES", "qt.qpa.*=false")

FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture(autouse=True)
def _no_pipewire_noise(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep stray user config out of the tests."""
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """AppPaths pointing at a throw-away tree."""
    monkeypatch.setenv("COPPER_EQ_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("COPPER_EQ_PIPEWIRE_DIR", str(tmp_path / "pipewire"))
    from copper_eq.paths import AppPaths

    result = AppPaths.default()
    result.ensure()
    return result


@pytest.fixture(scope="session")
def qapp():
    """One offscreen QApplication for the whole test session."""
    from copper_eq.app import create_application

    app = create_application([])
    yield app


@pytest.fixture
def fixture_text():
    def _read(name: str) -> str:
        return (FIXTURES / name).read_text(encoding="utf-8")

    return _read
