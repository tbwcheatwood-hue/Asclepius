"""Local command channel between the CLI and a running Copper EQ window.

The GUI listens on a Unix domain socket next to its configuration; every CLI
flag (``--bypass``, ``--ab``, ``--preset``, ``--device``, ``--status``) is sent
as one line of JSON and answered with one line of JSON.  When nothing is
listening the CLI runs the command directly against PipeWire instead, so a
headless session keeps working.

The module is deliberately dependency-free: no Qt import in the wire helpers so
both the GUI and the plain CLI can use them, and the parsing functions are pure
so they can be tested without a socket.
"""

from __future__ import annotations

import json
import logging
import socket
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

__all__ = [
    "SOCKET_NAME",
    "CommandRequest",
    "CommandServer",
    "decode_reply",
    "default_socket_path",
    "encode_command",
    "is_listening",
    "parse_cli_action",
    "resolve_toggle",
    "send_command",
]

_LOG = logging.getLogger(__name__)

SOCKET_NAME = "copper-eq.sock"
DEFAULT_TIMEOUT = 2.0
MAX_MESSAGE = 64 * 1024

_TRUE = {"on", "true", "1", "yes", "enable", "enabled"}
_FALSE = {"off", "false", "0", "no", "disable", "disabled"}
_TOGGLE = {"toggle", "next", "flip", ""}

#: CLI flags that trigger an action instead of opening the window.
_ACTION_FLAGS = (
    "--preset",
    "--bypass",
    "--ab",
    "--device",
    "--status",
    "--layout",
    "--test-channel",
)

#: Channel names the test tone accepts (plus ``stop``).
_TEST_CHANNELS = ("FL", "FR", "FC", "LFE", "RL", "RR")
_LAYOUTS = ("2.0", "5.1", "auto")


# --------------------------------------------------------------------------- #
# Paths and wire format
# --------------------------------------------------------------------------- #


def default_socket_path(paths: Any = None) -> Path:
    """Unix socket used by the running instance."""
    if paths is not None:
        explicit = getattr(paths, "ipc_socket", None)
        if explicit:
            return Path(explicit)
        config_dir = getattr(paths, "config_dir", None)
        if config_dir:
            return Path(config_dir) / SOCKET_NAME
    from .paths import AppPaths

    return AppPaths.default().config_dir / SOCKET_NAME


def encode_command(payload: dict[str, Any]) -> bytes:
    """Serialise a command or reply as one JSON line."""
    return (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")


def decode_reply(raw: bytes | bytearray | str) -> dict[str, Any]:
    """Parse one JSON line; anything malformed becomes ``{"ok": False}``."""
    if isinstance(raw, (bytes, bytearray)):
        text = bytes(raw).decode("utf-8", "replace")
    else:
        text = str(raw)
    line = next((part for part in text.splitlines() if part.strip()), "")
    if not line:
        return {"ok": False, "detail": "empty reply"}
    try:
        data = json.loads(line)
    except json.JSONDecodeError:
        return {"ok": False, "detail": "malformed reply"}
    return data if isinstance(data, dict) else {"ok": False, "detail": "malformed reply"}


def resolve_toggle(value: Any, current: bool) -> bool | None:
    """Resolve ``on``/``off``/``toggle`` against *current* (``None`` = unknown)."""
    token = str(value).strip().lower() if value is not None else "toggle"
    if token in _TRUE:
        return True
    if token in _FALSE:
        return False
    if token in _TOGGLE:
        return not current
    return None


# --------------------------------------------------------------------------- #
# CLI parsing
# --------------------------------------------------------------------------- #


def _split_flag(token: str) -> tuple[str, str | None]:
    if token.startswith("--") and "=" in token:
        flag, value = token.split("=", 1)
        return flag, value
    return token, None


def parse_cli_action(argv: list[str]) -> dict[str, Any]:
    """Turn command-line arguments into one IPC command.

    Returns ``{}`` when no action flag is present.  Raises ``ValueError`` for an
    unknown value, a missing argument or more than one action flag.
    """
    tokens = [str(token) for token in argv]
    actions: list[dict[str, Any]] = []
    index = 0
    while index < len(tokens):
        flag, inline = _split_flag(tokens[index])
        index += 1
        if flag not in _ACTION_FLAGS:
            continue

        if flag == "--status":
            actions.append({"command": "status"})
            continue

        if inline is not None:
            value = inline
        elif index < len(tokens):
            value = tokens[index]
            index += 1
        else:
            raise ValueError(f"{flag} needs a value")

        if flag == "--preset":
            name = value.strip()
            if not name:
                raise ValueError("--preset needs a preset name")
            actions.append({"command": "preset", "value": name})
        elif flag == "--bypass":
            token = value.strip().lower()
            if resolve_toggle(token, False) is None:
                raise ValueError(f"--bypass expects on, off or toggle (got {token!r})")
            actions.append({"command": "bypass", "value": token})
        elif flag == "--ab":
            token = value.strip().lower()
            if token not in ("a", "b", "toggle"):
                raise ValueError(f"--ab expects a, b or toggle (got {token!r})")
            actions.append({"command": "ab", "value": token})
        elif flag == "--device":
            name = value.strip()
            if not name:
                raise ValueError("--device needs a sink name or id")
            actions.append({"command": "device", "value": name})
        elif flag == "--layout":
            token = value.strip().lower()
            if token not in _LAYOUTS:
                raise ValueError(f"--layout expects 2.0, 5.1 or auto (got {token!r})")
            actions.append({"command": "layout", "value": token})
        elif flag == "--test-channel":
            token = value.strip().upper()
            if token == "STOP":
                token = ""
            elif token not in _TEST_CHANNELS:
                raise ValueError(
                    "--test-channel expects FL, FR, FC, LFE, RL, RR or stop "
                    f"(got {value!r})"
                )
            actions.append({"command": "test_channel", "value": token})

    if len(actions) > 1:
        names = ", ".join(sorted(action["command"] for action in actions))
        raise ValueError(f"give only one action at a time (got {names})")
    return actions[0] if actions else {}


class CommandRequest:
    """One command in flight, carried from the socket thread to the GUI thread.

    The server thread fills ``command``, emits a Qt signal and waits on ``done``;
    the window runs the command and stores ``result`` before setting the event.
    """

    __slots__ = ("command", "done", "result")

    def __init__(self, command: dict[str, Any]) -> None:
        self.command = command
        self.result: dict[str, Any] | None = None
        self.done = threading.Event()

    def finish(self, result: dict[str, Any]) -> None:
        self.result = result
        self.done.set()

    def wait(self, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any] | None:
        """Block until the GUI thread answered (``None`` on timeout)."""
        return self.result if self.done.wait(timeout) else None


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #


def _connect(path: Path, timeout: float) -> socket.socket:
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(timeout)
    client.connect(str(path))
    return client


def is_listening(socket_path: Path | None = None, timeout: float = 0.3) -> bool:
    """True when a Copper EQ instance answers on the socket."""
    path = Path(socket_path) if socket_path is not None else default_socket_path()
    try:
        client = _connect(path, timeout)
    except OSError:
        return False
    client.close()
    return True


def send_command(
    payload: dict[str, Any],
    *,
    socket_path: Path | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any] | None:
    """Send *payload* to the running window; ``None`` when nothing listens."""
    path = Path(socket_path) if socket_path is not None else default_socket_path()
    try:
        client = _connect(path, timeout)
    except (TimeoutError, FileNotFoundError, ConnectionRefusedError, OSError):
        return None
    chunks: list[bytes] = []
    try:
        client.sendall(encode_command(payload))
        while True:
            data = client.recv(MAX_MESSAGE)
            if not data:
                break
            chunks.append(data)
            if b"\n" in data:
                break
    except (TimeoutError, OSError):
        if not chunks:
            return None
    finally:
        client.close()
    return decode_reply(b"".join(chunks))


# --------------------------------------------------------------------------- #
# Server
# --------------------------------------------------------------------------- #


class CommandServer:
    """Thread that serves one command at a time from a unix socket.

    A plain thread (not a Qt thread) keeps the wire logic testable without a
    QApplication; ``start``/``stop`` are idempotent and never raise.
    """

    def __init__(
        self,
        handler: Callable[[dict[str, Any]], dict[str, Any]],
        *,
        socket_path: Path | None = None,
        parent: Any = None,
    ) -> None:
        self._handler = handler
        self._parent = parent
        self.path = Path(socket_path) if socket_path is not None else default_socket_path()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._lock = threading.Lock()
        self.listening = False

    # -- lifecycle ------------------------------------------------------- #
    def start(self) -> bool:
        """Start serving; returns False when the socket cannot be created."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self.listening
            self._stop.clear()
            self._ready.clear()
            self._thread = threading.Thread(
                target=self._serve, name="copper-eq-ipc", daemon=True
            )
            self._thread.start()
        self._ready.wait(DEFAULT_TIMEOUT)
        return self.listening

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(2.0)
        self.listening = False
        with _suppress_oserror():
            self.path.unlink(missing_ok=True)

    def wait_until_listening(self, timeout: float = DEFAULT_TIMEOUT) -> bool:
        return self._ready.wait(timeout) and self.listening

    # -- serving --------------------------------------------------------- #
    def _prepare_path(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() or self.path.is_symlink():
            # A leftover socket from a crashed session would block bind().
            self.path.unlink(missing_ok=True)

    def _serve(self) -> None:  # pragma: no cover - thread body, covered via tests
        server: socket.socket | None = None
        try:
            self._prepare_path()
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(str(self.path))
            server.listen(4)
            server.settimeout(0.25)
            self.listening = True
        except OSError as exc:
            _LOG.info("command channel unavailable on %s: %s", self.path, exc)
            self.listening = False
            self._ready.set()
            if server is not None:
                server.close()
            return
        self._ready.set()
        try:
            while not self._stop.is_set():
                try:
                    connection, _addr = server.accept()
                except TimeoutError:
                    continue
                except OSError:
                    break
                with connection:
                    self._handle_connection(connection)
        finally:
            server.close()
            self.listening = False
            with _suppress_oserror():
                self.path.unlink(missing_ok=True)

    def _handle_connection(self, connection: socket.socket) -> None:
        connection.settimeout(DEFAULT_TIMEOUT)
        chunks: list[bytes] = []
        try:
            while True:
                data = connection.recv(MAX_MESSAGE)
                if not data:
                    break
                chunks.append(data)
                if b"\n" in data:
                    break
        except (TimeoutError, OSError):
            return
        reply = self.handle(b"".join(chunks))
        with _suppress_oserror():
            connection.sendall(encode_command(reply))

    # -- pure handling --------------------------------------------------- #
    def handle(self, raw: bytes | str) -> dict[str, Any]:
        """Parse one command and run the handler (never raises)."""
        if isinstance(raw, (bytes, bytearray)):
            text = bytes(raw).decode("utf-8", "replace")
        else:
            text = str(raw)
        line = next((part for part in text.splitlines() if part.strip()), "")
        if not line:
            return {"ok": False, "detail": "empty command"}
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            return {"ok": False, "detail": "malformed command"}
        if not isinstance(payload, dict):
            return {"ok": False, "detail": "malformed command"}
        try:
            reply = self._handler(payload)
        except Exception as exc:  # pragma: no cover - defensive
            _LOG.exception("command handler failed")
            return {"ok": False, "detail": f"handler failed: {exc}"}
        if isinstance(reply, dict):
            return reply
        return {"ok": True, "detail": str(reply)}


class _suppress_oserror:
    """Ignore filesystem errors while cleaning up the socket."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        return issubclass(exc_type, OSError) if exc_type else False
