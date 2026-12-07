"""Application bootstrap: logging, QApplication, theme, main window."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from . import APP_DESCRIPTION, APP_ID, APP_NAME, __version__
from .dsp.controller import PipeWireController, format_steps
from .paths import AppPaths
from .settings import load_settings, save_settings

__all__ = ["create_application", "main", "run"]

_LOG = logging.getLogger(__name__)

RESOURCE_DIR = Path(__file__).resolve().parent / "resources"
ICON_PATH = RESOURCE_DIR / "copper-eq.svg"


def app_icon() -> QIcon:
    icon = QIcon(str(ICON_PATH))
    if icon.isNull():  # pragma: no cover - icon is shipped with the package
        icon = QIcon.fromTheme("audio-volume-high")
    return icon


def _configure_logging(paths: AppPaths, verbose: bool = False) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    try:
        paths.config_dir.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(paths.log_file, encoding="utf-8"))
    except OSError:  # pragma: no cover - read-only home
        pass
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )


def create_application(argv: list[str] | None = None) -> QApplication:
    """Create and theme the QApplication (also used by the GUI tests)."""
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    QApplication.setApplicationName(APP_ID)
    QApplication.setApplicationDisplayName(APP_NAME)
    QApplication.setApplicationVersion(__version__)
    QApplication.setDesktopFileName(APP_ID)
    QApplication.setOrganizationName("copper-eq")
    app = QApplication(argv if argv is not None else sys.argv[:1])
    from .ui.theme import apply_theme

    apply_theme(app)
    app.setWindowIcon(app_icon())
    return app


def _cli_panic(paths: AppPaths) -> int:
    """``copper-eq --panic``: restore audio without opening a window."""
    controller = PipeWireController(paths)
    steps = controller.panic()
    print(format_steps(steps))
    return 0 if any(ok for _name, ok in steps) else 1


def run(
    *,
    minimized: bool = False,
    preset: str | None = None,
    panic: bool = False,
    reset: bool = False,
    verbose: bool = False,
    argv: list[str] | None = None,
) -> int:
    """Start the GUI (or the headless panic fallback)."""
    paths = AppPaths.default()
    _configure_logging(paths, verbose)

    if reset:
        try:
            paths.state_file.unlink(missing_ok=True)
        except OSError as exc:  # pragma: no cover
            _LOG.warning("cannot remove %s: %s", paths.state_file, exc)
        print(f"removed {paths.state_file}")

    if panic:
        return _cli_panic(paths)

    app = create_application(argv)
    from .ui.main_window import MainWindow

    settings = load_settings(paths.settings_file)
    if preset:
        settings.preset = preset
    window = MainWindow(paths=paths, settings=settings)
    window.setWindowIcon(app_icon())
    if settings.window_geometry:
        window.restoreGeometry(window.geometry_from_string(settings.window_geometry))
    if minimized or settings.start_minimized:
        window.start_minimized()
    else:
        window.show()

    exit_code = app.exec()

    try:
        settings.window_geometry = window.geometry_string()
        settings.spectrum_mode = window.spectrum_mode
        save_settings(paths.settings_file, settings)
        window.save_state()
    except Exception as exc:  # pragma: no cover - shutdown must never raise
        _LOG.warning("shutdown save failed: %s", exc)
    return exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="copper-eq",
        description=f"{APP_NAME} - {APP_DESCRIPTION}",
    )
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.add_argument("--minimized", action="store_true", help="start hidden in the tray")
    parser.add_argument("--preset", metavar="NAME", help="load this preset on start")
    parser.add_argument(
        "--panic",
        action="store_true",
        help="route audio back to the hardware sink and exit (no window)",
    )
    parser.add_argument("--reset", action="store_true", help="forget the window state and exit")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    args = parser.parse_args(argv)
    return run(
        minimized=args.minimized,
        preset=args.preset,
        panic=args.panic,
        reset=args.reset,
        verbose=args.verbose,
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = ["ICON_PATH", "Qt", "app_icon", "create_application", "main", "run"]
