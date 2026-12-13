"""Application bootstrap: logging, QApplication, theme, main window.

Command-line actions (``--preset``, ``--bypass``, ``--ab``, ``--device``,
``--status``) are first offered to a running window over the local Unix socket.
When nothing answers they run directly against PipeWire, so the CLI works in a
headless session too.
"""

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
from .ipc import (
    default_socket_path,
    is_listening,
    parse_cli_action,
    resolve_toggle,
    send_command,
)
from .model import EQState
from .paths import AppPaths
from .presets import PresetManager
from .settings import load_settings, save_settings

__all__ = ["create_application", "main", "run", "run_headless_action"]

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


def _make_controller(paths: AppPaths) -> PipeWireController:
    """Factory kept separate so tests can swap in a fake."""
    return PipeWireController(paths)


def _make_presets(paths: AppPaths) -> PresetManager:
    presets = PresetManager(paths.preset_dir)
    presets.ensure_directory()
    return presets


def _cli_panic(paths: AppPaths) -> int:
    """``copper-eq --panic``: restore audio without opening a window."""
    controller = _make_controller(paths)
    steps = controller.panic()
    print(format_steps(steps))
    return 0 if any(ok for _name, ok in steps) else 1


def _current_state(presets: PresetManager, settings) -> EQState:
    """The state a headless command should act on."""
    name = settings.preset
    if name and presets.exists(name):
        try:
            return presets.load(name).state
        except (FileNotFoundError, ValueError):
            pass
    try:
        return presets.ensure_default().state
    except (OSError, ValueError):  # pragma: no cover - unwritable home
        return EQState(name="Flat")


def _status_lines(controller: PipeWireController, settings, paths: AppPaths) -> list[str]:
    running = controller.chain_running()
    return [
        f"chain: {'running' if running else 'stopped'}",
        f"default sink: {controller.default_sink() or '-'}",
        f"target sink: {settings.target_sink or '-'}",
        f"preset: {settings.preset or '-'}",
        f"config: {paths.chain_conf}",
    ]


def run_headless_action(paths: AppPaths, action: dict) -> int:
    """Execute one CLI action without a window (no socket listener)."""
    command = str(action.get("command") or "").strip().lower()
    value = action.get("value")
    settings = load_settings(paths.settings_file)
    controller = _make_controller(paths)

    if command == "status":
        for line in _status_lines(controller, settings, paths):
            print(line)
        return 0

    presets = _make_presets(paths)

    if command == "bypass":
        state = _current_state(presets, settings)
        target = resolve_toggle(value, state.bypass)
        if target is None:
            print(f"unknown bypass value: {value}")
            return 2
        state.bypass = target
        result = controller.apply_live(state)
        print(f"bypass {'on' if target else 'off'} ({result.summary()})")
        return 0 if result.ok else 1

    if command == "preset":
        name = str(value or "").strip()
        if not presets.exists(name):
            print(f"no preset named {name}")
            return 1
        settings.preset = name
        save_settings(paths.settings_file, settings)
        print(f"preset {name} selected (opens with the next start)")
        return 0

    if command == "device":
        requested = str(value or "").strip()
        target = controller.resolve_target(requested)
        if not target:
            print(f"no such output device: {requested}")
            return 1
        state = _current_state(presets, settings)
        written = controller.write_conf(state, target_sink=target, rate=settings.last_rate)
        if not written.ok:
            print(f"cannot write filter-chain config: {written.error}")
            return 1
        settings.target_sink = target
        save_settings(paths.settings_file, settings)
        print(f"output device {target}")
        return 0

    if command == "layout":
        token = str(value or "").strip().lower()
        if token not in ("2.0", "5.1", "auto"):
            print(f"unknown layout: {value}")
            return 2
        settings.layout = token
        save_settings(paths.settings_file, settings)
        print(f"layout {token} saved (applies on the next start)")
        return 0

    if command == "test_channel":
        print("the channel test needs a running Copper EQ window")
        return 1

    if command == "ab":
        print("A/B comparison needs a running Copper EQ window (the slots live in the GUI)")
        return 1

    print(f"unknown command: {command or '-'}")
    return 2


def run(
    *,
    minimized: bool = False,
    preset: str | None = None,
    panic: bool = False,
    reset: bool = False,
    verbose: bool = False,
    argv: list[str] | None = None,
    action: dict | None = None,
) -> int:
    """Start the GUI, or run one CLI action against the running instance."""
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

    if action:
        reply = send_command(action, socket_path=default_socket_path(paths))
        if reply is not None:
            print(str(reply.get("detail") or ("ok" if reply.get("ok") else "failed")))
            return 0 if reply.get("ok") else 1
        if action.get("command") != "preset":
            return run_headless_action(paths, action)
        # A preset alone keeps the old behaviour: open the GUI on that preset.
        preset = str(action.get("value") or preset or "")

    # One engine only: a second window would fight the first over the chain,
    # rewriting the config and restarting the service until both stall.
    socket_path = default_socket_path(paths)
    if is_listening(socket_path):
        reply = send_command({"command": "show"}, socket_path=socket_path)
        if reply is not None and reply.get("ok"):
            print(f"{APP_NAME} is already running")
            return 0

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
        "--bypass",
        choices=("on", "off", "toggle"),
        metavar="on|off|toggle",
        help="switch the equalizer bypass and exit",
    )
    parser.add_argument(
        "--ab",
        choices=("a", "b", "toggle"),
        metavar="a|b|toggle",
        help="switch the A/B comparison slot and exit",
    )
    parser.add_argument(
        "--device", metavar="NAME", help="route the equalizer to this output device and exit"
    )
    parser.add_argument(
        "--layout",
        choices=("2.0", "5.1", "auto"),
        metavar="2.0|5.1|auto",
        help="set the channel layout of the running equalizer and exit",
    )
    parser.add_argument(
        "--test-channel",
        choices=("FL", "FR", "FC", "LFE", "RL", "RR", "stop"),
        metavar="FL|FR|FC|LFE|RL|RR|stop",
        help="play a pink-noise test on one 5.1 speaker (stop ends it) and exit",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="print the chain and device status and exit",
    )
    parser.add_argument(
        "--panic",
        action="store_true",
        help="route audio back to the hardware sink and exit (no window)",
    )
    parser.add_argument("--reset", action="store_true", help="forget the window state and exit")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    args = parser.parse_args(argv)

    raw_argv = list(argv) if argv is not None else sys.argv[1:]
    try:
        action = parse_cli_action(raw_argv)
    except ValueError as exc:
        parser.error(str(exc))
        return 2  # pragma: no cover - parser.error raises SystemExit

    return run(
        minimized=args.minimized,
        preset=args.preset,
        panic=args.panic,
        reset=args.reset,
        verbose=args.verbose,
        action=action or None,
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "ICON_PATH",
    "Qt",
    "app_icon",
    "create_application",
    "main",
    "run",
    "run_headless_action",
]
