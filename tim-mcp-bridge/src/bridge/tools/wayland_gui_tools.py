"""Triple-isolated headless Wayland GUI automation tools.

Each session gets a private ``XDG_RUNTIME_DIR``, a unique Wayland socket, a
headless virtual compositor (KWin with a Weston fallback) and an application
launched under ``dbus-run-session``. Host ``WAYLAND_DISPLAY``, ``DISPLAY`` and
``DBUS_SESSION_BUS_ADDRESS`` values are removed before any child is spawned and
never reused for input or capture commands.
"""

from __future__ import annotations

import os
import secrets
import shutil
import signal
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ._common import (
    ToolError,
    child_env,
    clamp_timeout,
    ok,
    register_shutdown_hook,
    relative_to_workspace,
    require_write_scope,
    resolve_workspace_path,
    run_command,
    tool,
    validate_args,
    workspace_root,
)

_MAX_SESSIONS = 2
_MIN_DIMENSION = 100
_MAX_DIMENSION = 4096
_MAX_TEXT_CHARS = 10_000
_MAX_STDIO_CHARS = 8_000
_HOST_DISPLAY_VARS = (
    "WAYLAND_DISPLAY",
    "WAYLAND_SOCKET",
    "DISPLAY",
    "DBUS_SESSION_BUS_ADDRESS",
    "DBUS_STARTER_ADDRESS",
    "DBUS_STARTER_BUS_TYPE",
    "XAUTHORITY",
)
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

_LOCK = threading.RLock()


@dataclass
class _WaylandSession:
    session_id: str
    width: int
    height: int
    runtime_dir: Path
    socket_name: str
    compositor_kind: str
    compositor_proc: subprocess.Popen[bytes]
    app_proc: subprocess.Popen[bytes]
    env: dict[str, str]
    log_path: Path
    log_handle: Any = None
    created_at: float = field(default_factory=time.time)
    closed: bool = False

    @property
    def wayland_socket(self) -> Path:
        return self.runtime_dir / self.socket_name


_SESSIONS: dict[str, _WaylandSession] = {}


def _unavailable(reason: str, **extra: Any) -> dict[str, Any]:
    return ok({"available": False, "reason": reason, **extra})


def _bounded_dimension(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError(f"{label} must be an integer", "INVALID_DIMENSION")
    if not _MIN_DIMENSION <= value <= _MAX_DIMENSION:
        raise ToolError(
            f"{label} must be between {_MIN_DIMENSION} and {_MAX_DIMENSION}",
            "INVALID_DIMENSION",
        )
    return value


def _private_runtime_dir(session_id: str) -> Path:
    path = resolve_workspace_path(
        f".mcp_state/wayland/{session_id}", must_exist=False, allow_root=False
    )
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _isolated_env(runtime_dir: Path, socket_name: str) -> dict[str, str]:
    """Build a child environment with every host display variable removed."""
    env = child_env(
        {
            "XDG_RUNTIME_DIR": str(runtime_dir),
            "WAYLAND_DISPLAY": socket_name,
            "XDG_SESSION_TYPE": "wayland",
            "GDK_BACKEND": "wayland",
            "QT_QPA_PLATFORM": "wayland",
            "SDL_VIDEODRIVER": "wayland",
            "ELECTRON_OZONE_PLATFORM_HINT": "wayland",
            # Keep ydotool off any host daemon socket by default.
            "YDOTOOL_SOCKET": str(runtime_dir / ".ydotool.sock"),
        }
    )
    for key in _HOST_DISPLAY_VARS:
        env.pop(key, None)
    # child_env may copy host XDG runtime via extra only; force the private path.
    env["XDG_RUNTIME_DIR"] = str(runtime_dir)
    env["WAYLAND_DISPLAY"] = socket_name
    return env


def _validate_command(cmd: Any, args: Any) -> tuple[list[str], str]:
    """Validate a workspace-contained executable or bare PATH command."""
    if not isinstance(cmd, str) or not cmd.strip():
        raise ToolError("cmd must be a non-empty string", "INVALID_COMMAND")
    text = cmd.strip()
    if "\x00" in text or "\n" in text or "\r" in text:
        raise ToolError("cmd contains invalid control characters", "INVALID_COMMAND")
    clean_args = validate_args(args)
    if "/" in text or "\\" in text:
        path = resolve_workspace_path(text, must_exist=True, allow_root=False)
        if not path.is_file():
            raise ToolError("cmd must name an executable file", "INVALID_COMMAND")
        if not os.access(path, os.X_OK):
            raise ToolError("cmd is not executable", "INVALID_COMMAND")
        executable = str(path)
    else:
        if text in {".", ".."} or any(ch in text for ch in ";|&$`><"):
            raise ToolError("cmd must be a bare executable name", "INVALID_COMMAND")
        resolved = shutil.which(text)
        if resolved is None:
            raise ToolError(f"executable not found: {text}", "COMMAND_NOT_FOUND")
        executable = text
    return [executable, *clean_args], executable


def _read_log_tail(path: Path, max_chars: int = _MAX_STDIO_CHARS) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text[-max_chars:]


def _wait_for_socket(session: _WaylandSession, timeout: float) -> bool:
    deadline = time.monotonic() + max(0.1, timeout)
    while time.monotonic() < deadline:
        if session.wayland_socket.exists():
            return True
        if session.compositor_proc.poll() is not None:
            return False
        time.sleep(0.05)
    return session.wayland_socket.exists()


def _terminate_process(proc: subprocess.Popen[bytes] | None, timeout: float = 3.0) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
    except Exception:  # noqa: BLE001 - defensive teardown
        pass
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (OSError, ProcessLookupError):
        try:
            proc.terminate()
        except OSError:
            pass
    try:
        proc.wait(timeout=timeout)
        return
    except Exception:  # noqa: BLE001 - escalate to kill
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=1.0)
    except Exception:  # noqa: BLE001 - best effort
        pass


def _close_session(session: _WaylandSession) -> dict[str, Any]:
    session.closed = True
    _terminate_process(session.app_proc)
    _terminate_process(session.compositor_proc)
    if session.log_handle is not None:
        try:
            session.log_handle.close()
        except OSError:
            pass
        session.log_handle = None
    try:
        if session.runtime_dir.is_relative_to(workspace_root() / ".mcp_state" / "wayland"):
            shutil.rmtree(session.runtime_dir, ignore_errors=True)
    except OSError:
        pass
    return {
        "session_id": session.session_id,
        "closed": True,
        "compositor": session.compositor_kind,
        "runtime_dir_removed": not session.runtime_dir.exists(),
    }


def _get_session(session_id: Any) -> _WaylandSession:
    if not isinstance(session_id, str) or not session_id.strip():
        raise ToolError("session_id must be a non-empty string", "INVALID_SESSION")
    with _LOCK:
        session = _SESSIONS.get(session_id.strip())
    if session is None or session.closed:
        raise ToolError(f"unknown GUI session: {session_id!r}", "SESSION_NOT_FOUND")
    return session


def _assert_session_alive_and_isolated(session: _WaylandSession) -> None:
    if session.closed:
        raise ToolError("GUI session is closed", "SESSION_CLOSED")
    if session.compositor_proc.poll() is not None:
        raise ToolError("virtual compositor is no longer running", "SESSION_DEAD")
    app_dead = session.app_proc.poll() is not None
    env = session.env
    if env.get("WAYLAND_DISPLAY") != session.socket_name:
        raise ToolError(
            "session is not isolated from the host Wayland display", "ISOLATION_VIOLATION"
        )
    if env.get("XDG_RUNTIME_DIR") != str(session.runtime_dir):
        raise ToolError(
            "session is not using its private runtime directory", "ISOLATION_VIOLATION"
        )
    if "DISPLAY" in env:
        raise ToolError("session environment contains a host DISPLAY", "ISOLATION_VIOLATION")
    host_values = {os.environ.get(key) for key in _HOST_DISPLAY_VARS if os.environ.get(key)}
    if env.get("DBUS_SESSION_BUS_ADDRESS") in host_values:
        raise ToolError(
            "session uses the host D-Bus session address", "ISOLATION_VIOLATION"
        )
    if str(session.runtime_dir) == os.environ.get("XDG_RUNTIME_DIR"):
        raise ToolError(
            "session reuses the host XDG_RUNTIME_DIR", "ISOLATION_VIOLATION"
        )
    if app_dead:
        raise ToolError("GUI application has exited", "APP_EXITED")


def _run_session_command(
    session: _WaylandSession, argv: list[str], *, timeout: float = 10.0
) -> dict[str, Any]:
    _assert_session_alive_and_isolated(session)
    result = run_command(
        argv,
        cwd=session.runtime_dir,
        timeout_sec=timeout,
        max_output_chars=_MAX_STDIO_CHARS,
        extra_env=dict(session.env),
    )
    if result.get("missing"):
        raise ToolError(f"required tool not found: {argv[0]}", "COMMAND_NOT_FOUND")
    if result.get("timed_out"):
        raise ToolError(f"command timed out: {Path(argv[0]).name}", "TIMEOUT")
    if result.get("exit_code") != 0:
        detail = (result.get("stderr") or result.get("stdout") or "").strip()
        raise ToolError(
            f"session command failed: {Path(argv[0]).name}: {detail[:300]}",
            "SESSION_COMMAND_FAILED",
        )
    return result


def _find_tool(*names: str) -> tuple[str, str] | None:
    for name in names:
        path = shutil.which(name)
        if path:
            return name, path
    return None


def _parse_png_size(path: Path) -> tuple[int, int]:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ToolError(f"cannot read screenshot: {exc}", "CAPTURE_FAILED") from exc
    if len(data) < 24 or not data.startswith(_PNG_MAGIC):
        raise ToolError("capture did not produce a valid PNG", "CAPTURE_FAILED")
    width, height = struct.unpack(">II", data[16:24])
    if width <= 0 or height <= 0:
        raise ToolError("capture produced invalid PNG dimensions", "CAPTURE_FAILED")
    return int(width), int(height)


@tool("exec")
def gui_launch(
    cmd: str,
    args: list[str] | None = None,
    cwd: str = ".",
    width: int = 1280,
    height: int = 800,
    timeout_sec: int = 30,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Launch a GUI app in a private headless Wayland + D-Bus session."""
    if not sys.platform.startswith("linux"):
        return _unavailable(
            "isolated Wayland GUI sessions are supported on Linux only",
            platform=sys.platform,
        )
    clean_width = _bounded_dimension(width, "width")
    clean_height = _bounded_dimension(height, "height")
    timeout = clamp_timeout(timeout_sec, default=30, maximum=120)

    compositor = _find_tool("kwin_wayland", "weston")
    dbus_runner = shutil.which("dbus-run-session")
    if compositor is None:
        return _unavailable(
            "no virtual Wayland compositor found (install kwin_wayland or weston)",
            missing=["kwin_wayland", "weston"],
        )
    if dbus_runner is None:
        return _unavailable(
            "dbus-run-session is not installed",
            missing=["dbus-run-session"],
        )
    app_argv, executable = _validate_command(cmd, args)
    clean_cwd = resolve_workspace_path(cwd, must_exist=True)
    if not clean_cwd.is_dir():
        raise ToolError("cwd must be a directory", "INVALID_PATH")

    with _LOCK:
        if len(_SESSIONS) >= _MAX_SESSIONS:
            raise ToolError(
                f"at most {_MAX_SESSIONS} concurrent Wayland GUI sessions are allowed",
                "SESSION_LIMIT",
            )
        session_id = "gui-" + secrets.token_hex(6)
        runtime_dir = _private_runtime_dir(session_id)
        socket_name = f"wayland-{session_id}"
        env = _isolated_env(runtime_dir, socket_name)
        compositor_name, compositor_bin = compositor
        if compositor_name == "kwin_wayland":
            compositor_argv = [
                compositor_bin,
                "--virtual",
                "--width",
                str(clean_width),
                "--height",
                str(clean_height),
                "--socket",
                socket_name,
            ]
        else:
            compositor_argv = [
                compositor_bin,
                "--backend=headless-backend.so",
                f"--width={clean_width}",
                f"--height={clean_height}",
                f"--socket={socket_name}",
                "--idle-time=0",
            ]
        log_path = runtime_dir / "session.log"
        log_handle = log_path.open("ab")
        compositor_proc: subprocess.Popen[bytes] | None = None
        app_proc: subprocess.Popen[bytes] | None = None
        try:
            compositor_proc = subprocess.Popen(  # noqa: S603 - shell=False and validated argv
                compositor_argv,
                cwd=str(runtime_dir),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                shell=False,
            )
            session = _WaylandSession(
                session_id=session_id,
                width=clean_width,
                height=clean_height,
                runtime_dir=runtime_dir,
                socket_name=socket_name,
                compositor_kind=compositor_name,
                compositor_proc=compositor_proc,
                app_proc=None,  # type: ignore[arg-type]
                env=env,
                log_path=log_path,
                log_handle=log_handle,
            )
            if not _wait_for_socket(session, min(timeout, 5.0)):
                detail = _read_log_tail(log_path, 400)
                raise ToolError(
                    "virtual compositor did not create its Wayland socket"
                    + (f": {detail}" if detail else ""),
                    "COMPOSITOR_FAILED",
                )
            app_wrapper = [dbus_runner, "--", *app_argv]
            app_proc = subprocess.Popen(  # noqa: S603 - shell=False and validated argv
                app_wrapper,
                cwd=str(clean_cwd),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                shell=False,
            )
            session.app_proc = app_proc
            time.sleep(0.05)
            if app_proc.poll() is not None:
                detail = _read_log_tail(log_path, 400)
                raise ToolError(
                    f"GUI application exited during launch"
                    + (f": {detail}" if detail else ""),
                    "APP_LAUNCH_FAILED",
                )
            _SESSIONS[session_id] = session
        except Exception:
            if app_proc is not None:
                _terminate_process(app_proc)
            if compositor_proc is not None:
                _terminate_process(compositor_proc)
            try:
                log_handle.close()
            except OSError:
                pass
            shutil.rmtree(runtime_dir, ignore_errors=True)
            raise

    return ok(
        {
            "available": True,
            "session_id": session_id,
            "width": clean_width,
            "height": clean_height,
            "compositor": compositor_name,
            "compositor_pid": compositor_proc.pid,
            "app_pid": app_proc.pid,
            "app_executable": executable,
            "wayland_display": socket_name,
            "wayland_socket": relative_to_workspace(session.wayland_socket),
            "runtime_dir": relative_to_workspace(runtime_dir),
            "dbus_isolated": True,
            "host_display_isolated": True,
        }
    )


@tool("exec")
def gui_click(
    session_id: str,
    x: int,
    y: int,
    button: str = "left",
    double_click: bool = False,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Click inside an isolated virtual Wayland session."""
    session = _get_session(session_id)
    if isinstance(x, bool) or not isinstance(x, int) or isinstance(y, bool) or not isinstance(y, int):
        raise ToolError("x and y must be integers", "INVALID_COORDINATES")
    if not (0 <= x < session.width and 0 <= y < session.height):
        raise ToolError(
            f"coordinates must be inside {session.width}x{session.height}",
            "INVALID_COORDINATES",
        )
    if not isinstance(button, str) or button.strip().lower() not in {"left", "right", "middle"}:
        raise ToolError("button must be left, right or middle", "INVALID_BUTTON")
    clean_button = button.strip().lower()
    if not isinstance(double_click, bool):
        raise ToolError("double_click must be a boolean", "INVALID_ARGUMENT")
    tool_found = _find_tool("ydotool")
    if tool_found is None:
        return _unavailable(
            "pointer injection requires ydotool",
            session_id=session.session_id,
            action="click",
            missing=["ydotool"],
        )
    _name, binary = tool_found
    _assert_session_alive_and_isolated(session)
    button_code = {"left": "0xC0", "right": "0xC1", "middle": "0xC2"}[clean_button]
    _run_session_command(
        session, [binary, "mousemove", "--absolute", str(x), str(y)], timeout=10.0
    )
    clicks = 2 if double_click else 1
    for _ in range(clicks):
        _run_session_command(session, [binary, "click", button_code], timeout=10.0)
    return ok(
        {
            "available": True,
            "session_id": session.session_id,
            "action": "click",
            "x": x,
            "y": y,
            "button": clean_button,
            "clicks": clicks,
        }
    )


@tool("exec")
def gui_type(
    session_id: str,
    text: str,
    press_enter: bool = False,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Inject keystrokes into an isolated virtual Wayland session."""
    session = _get_session(session_id)
    if not isinstance(text, str):
        raise ToolError("text must be a string", "INVALID_TEXT")
    if len(text) > _MAX_TEXT_CHARS:
        raise ToolError(
            f"text must be at most {_MAX_TEXT_CHARS} characters", "TEXT_TOO_LONG"
        )
    if "\x00" in text:
        raise ToolError("text must not contain NUL bytes", "INVALID_TEXT")
    if not isinstance(press_enter, bool):
        raise ToolError("press_enter must be a boolean", "INVALID_ARGUMENT")
    if not text and not press_enter:
        raise ToolError("text or press_enter is required", "INVALID_TEXT")
    tool_found = _find_tool("wtype", "ydotool")
    if tool_found is None:
        return _unavailable(
            "keyboard injection requires wtype or ydotool",
            session_id=session.session_id,
            action="type",
            missing=["wtype", "ydotool"],
        )
    tool_name, binary = tool_found
    _assert_session_alive_and_isolated(session)
    if text:
        if tool_name == "wtype":
            _run_session_command(session, [binary, "--", text], timeout=10.0)
        else:
            _run_session_command(session, [binary, "type", "--", text], timeout=10.0)
    if press_enter:
        if tool_name == "wtype":
            _run_session_command(session, [binary, "-k", "Return"], timeout=10.0)
        else:
            _run_session_command(session, [binary, "key", "28"], timeout=10.0)
    return ok(
        {
            "available": True,
            "session_id": session.session_id,
            "action": "type",
            "characters": len(text),
            "press_enter": press_enter,
        }
    )


@tool("exec")
def gui_close(session_id: str, *, approve: bool = False) -> dict[str, Any]:
    """Terminate a GUI session, its app, compositor and private D-Bus."""
    session = _get_session(session_id)
    with _LOCK:
        _SESSIONS.pop(session.session_id, None)
        detail = _close_session(session)
    return ok({"available": True, **detail})


@tool("read")
def gui_screenshot(session_id: str, out_path: str | None = None) -> dict[str, Any]:
    """Capture an isolated virtual Wayland framebuffer to a workspace PNG."""
    session = _get_session(session_id)
    if out_path is None or not str(out_path).strip():
        target = resolve_workspace_path(
            f".mcp_artifacts/gui/{session.session_id}.png",
            must_exist=False,
            allow_root=False,
        )
    else:
        raw_path = str(out_path)
        if "\x00" in raw_path:
            raise ToolError("out_path contains a NUL byte", "INVALID_PATH")
        target = resolve_workspace_path(raw_path, must_exist=False, allow_root=False)
        if target.suffix.lower() != ".png":
            raise ToolError("out_path must end with .png", "INVALID_PATH")
    require_write_scope(target, allow_artifacts=True)
    if target.exists() and target.is_dir():
        raise ToolError("out_path is a directory", "NOT_A_FILE")
    capture = _find_tool("grim", "wayshot", "spectacle")
    if capture is None:
        return _unavailable(
            "screenshot capture requires grim, wayshot or spectacle",
            session_id=session.session_id,
            missing=["grim", "wayshot", "spectacle"],
        )
    tool_name, binary = capture
    _assert_session_alive_and_isolated(session)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ToolError(f"cannot create screenshot directory: {exc}", "WRITE_FAILED") from exc
    if tool_name == "grim":
        argv = [binary, str(target)]
    elif tool_name == "wayshot":
        argv = [binary, "-f", str(target)]
    else:
        argv = [binary, "-b", "-n", "-o", str(target)]
    try:
        _run_session_command(session, argv, timeout=15.0)
        if not target.exists():
            raise ToolError("capture command did not create a file", "CAPTURE_FAILED")
        width, height = _parse_png_size(target)
        size = target.stat().st_size
    except Exception:
        if target.exists():
            try:
                target.unlink()
            except OSError:
                pass
        raise
    return ok(
        {
            "available": True,
            "session_id": session.session_id,
            "path": relative_to_workspace(target),
            "absolute_path": str(target),
            "width": width,
            "height": height,
            "bytes": size,
            "format": "png",
            "capture_tool": tool_name,
        }
    )


def cleanup_all_wayland_sessions() -> None:
    """Shutdown hook: close every managed Wayland session."""
    with _LOCK:
        sessions = list(_SESSIONS.values())
        _SESSIONS.clear()
    for session in sessions:
        try:
            _close_session(session)
        except Exception:  # noqa: BLE001 - shutdown is best effort
            pass


register_shutdown_hook(cleanup_all_wayland_sessions)


__all__ = [
    "cleanup_all_wayland_sessions",
    "gui_click",
    "gui_close",
    "gui_launch",
    "gui_screenshot",
    "gui_type",
]
