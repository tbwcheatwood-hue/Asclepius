"""Workflow tests: CLI parsing, the IPC channel, command handling and the tray."""

from __future__ import annotations

import dataclasses
import threading
import time

import numpy as np
import pytest
from PySide6.QtGui import QIcon

from copper_eq import app as app_module
from copper_eq.audio.meter import SpectrumFrame
from copper_eq.ipc import (
    CommandServer,
    decode_reply,
    default_socket_path,
    encode_command,
    parse_cli_action,
    resolve_toggle,
    send_command,
)
from copper_eq.model import EQState
from copper_eq.presets import PresetManager
from copper_eq.settings import Settings, load_settings
from copper_eq.ui.main_window import MainWindow
from copper_eq.ui.tray import TrayIcon
from tests.fakes import FakeController


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _frame(rms_db: float, peak_db: float | None = None) -> SpectrumFrame:
    """Build a SpectrumFrame with every required field the dataclass demands."""
    freqs = np.array([100.0, 1000.0], dtype=float)
    level = np.full(2, float(rms_db), dtype=float)
    peak = float(rms_db if peak_db is None else peak_db)
    payload: dict[str, object] = {
        "freqs": freqs,
        "pre_db": level,
        "post_db": level,
        "rms_db": (float(rms_db), float(rms_db)),
        "peak_db": (peak, peak),
        "clipping": False,
        "timestamp": time.monotonic(),
    }
    required = {
        field.name
        for field in dataclasses.fields(SpectrumFrame)
        if field.default is dataclasses.MISSING
        and field.default_factory is dataclasses.MISSING
    }
    missing = required - set(payload)
    assert not missing, f"SpectrumFrame gained required fields: {sorted(missing)}"
    return SpectrumFrame(**payload)  # type: ignore[arg-type]


@pytest.fixture
def window(qapp, paths):
    controller = FakeController(paths)
    win = MainWindow(
        paths=paths,
        settings=Settings(target_sink="alsa_output.test"),
        controller=controller,
        presets=PresetManager(paths.preset_dir),
        autostart=False,
        enable_metering=False,
    )
    win.resize(1100, 700)
    yield win, controller
    win._quitting = True
    win._shutdown()


# --------------------------------------------------------------------------- #
# CLI parsing
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        ([], {}),
        (["--minimized"], {}),
        (["--status"], {"command": "status"}),
        (["--bypass", "on"], {"command": "bypass", "value": "on"}),
        (["--bypass=off"], {"command": "bypass", "value": "off"}),
        (["--bypass", "TOGGLE"], {"command": "bypass", "value": "toggle"}),
        (["--ab", "b"], {"command": "ab", "value": "b"}),
        (["--ab", "A"], {"command": "ab", "value": "a"}),
        (["--preset", "Work"], {"command": "preset", "value": "Work"}),
        (["--preset=Headphones", "-v"], {"command": "preset", "value": "Headphones"}),
        (["--device", "alsa_output.usb"], {"command": "device", "value": "alsa_output.usb"}),
        (["-v", "--status", "--minimized"], {"command": "status"}),
    ],
)
def test_parse_cli_action(argv: list[str], expected: dict) -> None:
    assert parse_cli_action(argv) == expected


@pytest.mark.parametrize(
    "argv",
    [
        ["--bypass"],
        ["--bypass", "loud"],
        ["--ab", "c"],
        ["--preset"],
        ["--preset", "  "],
        ["--device"],
        ["--preset", "A", "--bypass", "on"],
        ["--status", "--ab", "a"],
    ],
)
def test_parse_cli_action_rejects_bad_input(argv: list[str]) -> None:
    with pytest.raises(ValueError):
        parse_cli_action(argv)


def test_resolve_toggle_covers_every_spelling() -> None:
    assert resolve_toggle("on", False) is True
    assert resolve_toggle("OFF", True) is False
    assert resolve_toggle("toggle", False) is True
    assert resolve_toggle(None, True) is False
    assert resolve_toggle("maybe", True) is None


# --------------------------------------------------------------------------- #
# wire format
# --------------------------------------------------------------------------- #
def test_encode_and_decode_round_trip() -> None:
    raw = encode_command({"command": "status", "value": 3})
    assert raw.endswith(b"\n")
    assert decode_reply(raw) == {"command": "status", "value": 3}


@pytest.mark.parametrize("raw", [b"", b"   ", b"not json", b'["a", "b"]'])
def test_decode_reply_rejects_garbage(raw: bytes) -> None:
    reply = decode_reply(raw)
    assert reply["ok"] is False


def test_default_socket_path_follows_the_config_dir(paths) -> None:
    assert default_socket_path(paths) == paths.config_dir / "copper-eq.sock"


# --------------------------------------------------------------------------- #
# command server
# --------------------------------------------------------------------------- #
def test_command_server_round_trip(tmp_path) -> None:
    seen: list[dict] = []

    def handler(command: dict) -> dict:
        seen.append(command)
        return {"ok": True, "detail": f"echo {command['command']}"}

    socket_path = tmp_path / "cmds.sock"
    server = CommandServer(handler, socket_path=socket_path)
    assert server.start() is True
    try:
        assert server.wait_until_listening(2.0)
        assert socket_path.exists()
        reply = send_command({"command": "status"}, socket_path=socket_path)
        assert reply == {"ok": True, "detail": "echo status"}
        assert seen == [{"command": "status"}]
    finally:
        server.stop()
    assert not socket_path.exists()


def test_command_server_handles_bad_payloads_without_raising(tmp_path) -> None:
    def handler(command: dict) -> dict:
        raise RuntimeError("boom")

    server = CommandServer(handler, socket_path=tmp_path / "bad.sock")
    assert server.handle(b"")["ok"] is False
    assert server.handle(b"garbage")["ok"] is False
    assert server.handle(b'[1, 2]')["ok"] is False
    reply = server.handle(b'{"command": "x"}')
    assert reply["ok"] is False
    assert "handler failed" in reply["detail"]


def test_send_command_returns_none_without_a_listener(tmp_path) -> None:
    assert send_command({"command": "status"}, socket_path=tmp_path / "nobody.sock") is None


# --------------------------------------------------------------------------- #
# command handling in the window
# --------------------------------------------------------------------------- #
def test_handle_command_bypass_updates_the_ui(window) -> None:
    win, _controller = window
    assert win.handle_command({"command": "bypass", "value": "on"})["ok"] is True
    assert win.state.bypass is True
    assert win._bypass_switch.isChecked() is True
    assert win.handle_command({"command": "bypass", "value": "toggle"})["ok"] is True
    assert win.state.bypass is False
    assert win._bypass_switch.isChecked() is False
    assert win.handle_command({"command": "bypass", "value": "loud"})["ok"] is False


def test_handle_command_ab_switches_and_copies(window) -> None:
    win, _controller = window
    win._add_band()
    assert win.handle_command({"command": "ab", "value": "b"})["ok"] is True
    assert win._slot == "B"
    assert win.state.bands == []
    assert win.handle_command({"command": "ab", "value": "a"})["ok"] is True
    assert win._slot == "A"
    assert len(win.state.bands) == 1
    assert win.handle_command({"command": "ab", "value": "toggle"})["ok"] is True
    assert win._slot == "B"
    reply = win.handle_command({"command": "ab", "value": "z"})
    assert reply["ok"] is False
    assert win._ab_control.current_text() == win._slot


def test_handle_command_ab_copy_mirrors_the_slots(window) -> None:
    win, _controller = window
    win._add_band()
    assert win.handle_command({"command": "ab_copy", "value": "ab"})["ok"] is True
    assert len(win._slots["B"].bands) == 1
    assert win.handle_command({"command": "ab_copy", "value": "sideways"})["ok"] is False


def test_handle_command_preset_loads_and_rejects(window) -> None:
    win, _controller = window
    win._add_band()
    win.state.bands[0].gain = 4.0
    win.presets.save_state("Work", win.state)
    reply = win.handle_command({"command": "preset", "value": "Work"})
    assert reply["ok"] is True
    assert win.state.name == "Work"
    assert win.state.bands[0].gain == pytest.approx(4.0)
    assert win.preset_drawer.selected_preset() == "Work"
    assert win.handle_command({"command": "preset", "value": "Missing"})["ok"] is False
    assert win.handle_command({"command": "preset", "value": ""})["ok"] is False


def test_handle_command_status_reports_the_window(window) -> None:
    win, _controller = window
    win._add_band()
    reply = win.handle_command({"command": "status"})
    assert reply["ok"] is True
    assert "preset=" in reply["detail"]
    status = reply["status"]
    assert status["slot"] == "A"
    assert status["bands"] == 1
    assert status["device"] == "alsa_output.test"
    assert status["chain_running"] is True


def test_handle_command_device_reload_and_unknown(window) -> None:
    win, _controller = window
    assert win.handle_command({"command": "device", "value": "alsa_output.test"})["ok"] is True
    assert win._target == "alsa_output.test"
    assert win.handle_command({"command": "device", "value": ""})["ok"] is False
    assert win.handle_command({"command": "reload"})["ok"] is True
    unknown = win.handle_command({"command": "shutdown-everything"})
    assert unknown["ok"] is False


def _send_with_pump(qapp, payload: dict, socket_path, timeout: float = 6.0) -> dict | None:
    """Send from a worker thread while the GUI thread runs its event loop."""
    box: dict[str, dict | None] = {}

    def worker() -> None:
        box["reply"] = send_command(payload, socket_path=socket_path)

    thread = threading.Thread(target=worker)
    thread.start()
    deadline = time.monotonic() + timeout
    while thread.is_alive() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.005)
    thread.join(timeout)
    qapp.processEvents()
    return box.get("reply")


def test_window_serves_commands_over_the_socket(qapp, paths) -> None:
    controller = FakeController(paths)
    win = MainWindow(
        paths=paths,
        settings=Settings(),
        controller=controller,
        presets=PresetManager(paths.preset_dir),
        autostart=False,
        enable_metering=False,
    )
    try:
        socket_path = default_socket_path(paths)
        assert socket_path.exists()
        reply = _send_with_pump(qapp, {"command": "status"}, socket_path)
        assert reply is not None
        assert reply["ok"] is True
        assert reply["status"]["preset"]
        reply = _send_with_pump(qapp, {"command": "bypass", "value": "on"}, socket_path)
        assert reply is not None and reply["ok"] is True
        assert win.state.bypass is True
        assert win._bypass_switch.isChecked() is True
    finally:
        win._quitting = True
        win._shutdown()
    assert not default_socket_path(paths).exists()


def test_command_from_a_worker_thread_is_marshalled_to_the_gui_thread(window, qapp) -> None:
    win, _controller = window
    box: dict[str, dict] = {}

    def worker() -> None:
        box["reply"] = win.handle_command({"command": "ab", "value": "b"})

    thread = threading.Thread(target=worker)
    thread.start()
    deadline = time.monotonic() + 6.0
    while thread.is_alive() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.005)
    thread.join(6.0)
    assert box["reply"]["ok"] is True
    assert win._slot == "B"
    assert win._ab_control.current_text() == "B"


# --------------------------------------------------------------------------- #
# loudness-matched bypass
# --------------------------------------------------------------------------- #
def test_canvas_solo_and_overlay_toggles_are_wired(window, qapp) -> None:
    win, _controller = window
    win._add_band()
    band = win.state.bands[0]
    win.canvas.bandSoloChanged.emit(band.id, True)
    qapp.processEvents()
    assert win._solo_id == band.id
    assert all(item.enabled for item in win._effective_state().bands)
    win.canvas.bandSoloChanged.emit("", False)
    qapp.processEvents()
    assert win._solo_id == ""

    win._phase_action.setChecked(True)
    assert "Phase overlay on" in win._status
    win._phase_action.setChecked(False)
    assert "Phase overlay off" in win._status
    win._delay_action.setChecked(True)
    assert "Group delay overlay on" in win._status
    win._delay_action.setChecked(False)


def test_loudness_matched_bypass_uses_the_measured_delta(window) -> None:
    win, _controller = window
    win.settings.loudness_match = True
    win._on_in_frame(_frame(-24.0))
    win._on_out_frame(_frame(-18.0))
    win._apply_bypass_match()
    assert win.state.bypass_match_db == pytest.approx(6.0)
    win._set_bypass(True)
    assert win.state.bypass_match_db == pytest.approx(6.0)
    win._refresh_all()
    assert win.state.bypass_match_db == pytest.approx(6.0)
    assert win.settings.loudness_match_db == pytest.approx(6.0)
    win._set_loudness_match(False)
    assert win.state.bypass_match_db == pytest.approx(0.0)


def test_loudness_match_without_meter_frames_is_silent(window) -> None:
    win, _controller = window
    win.settings.loudness_match = True
    win._apply_bypass_match()
    assert win.state.bypass_match_db == pytest.approx(0.0)


# --------------------------------------------------------------------------- #
# CLI fallback (no running window)
# --------------------------------------------------------------------------- #
@pytest.fixture
def offline_cli(paths, monkeypatch):
    controller = FakeController(paths)
    monkeypatch.setattr(app_module, "send_command", lambda *args, **kwargs: None)
    monkeypatch.setattr(app_module, "_make_controller", lambda _paths: controller)
    return controller


def test_cli_bypass_runs_headless(offline_cli, capsys) -> None:
    code = app_module.run(action={"command": "bypass", "value": "on"})
    assert code == 0
    assert "bypass on" in capsys.readouterr().out
    assert offline_cli.applied
    assert offline_cli.applied[-1].bypass is True


def test_cli_status_runs_headless(offline_cli, paths, capsys) -> None:
    from copper_eq.settings import save_settings

    save_settings(paths.settings_file, Settings(target_sink="alsa_output.test", preset="Work"))
    code = app_module.run(action={"command": "status"})
    assert code == 0
    out = capsys.readouterr().out
    assert "chain: running" in out
    assert "target sink: alsa_output.test" in out
    assert "preset: Work" in out


def test_cli_device_runs_headless(offline_cli, paths, capsys) -> None:
    code = app_module.run(action={"command": "device", "value": "alsa_output.test"})
    assert code == 0
    assert "output device alsa_output.test" in capsys.readouterr().out
    assert "alsa_output.test" in offline_cli.conf
    assert load_settings(paths.settings_file).target_sink == "alsa_output.test"


def test_cli_ab_reports_that_it_needs_the_window(offline_cli, capsys) -> None:
    code = app_module.run(action={"command": "ab", "value": "b"})
    assert code == 1
    assert "needs a running Copper EQ window" in capsys.readouterr().out


def test_cli_preset_headless_selects_it(paths, monkeypatch, capsys) -> None:
    presets = PresetManager(paths.preset_dir)
    presets.ensure_directory()
    presets.save_state("Headless", EQState(name="Headless"))
    monkeypatch.setattr(app_module, "send_command", lambda *args, **kwargs: None)
    code = app_module.run_headless_action(paths, {"command": "preset", "value": "Headless"})
    assert code == 0
    assert "preset Headless selected" in capsys.readouterr().out
    assert load_settings(paths.settings_file).preset == "Headless"


def test_cli_uses_the_running_instance(paths, monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        app_module,
        "send_command",
        lambda *args, **kwargs: {"ok": True, "detail": "bypass on (live)"},
    )
    assert app_module.run(action={"command": "bypass", "value": "on"}) == 0
    assert "bypass on (live)" in capsys.readouterr().out


def test_main_parses_status_and_exits(offline_cli, capsys) -> None:
    assert app_module.main(["--status"]) == 0
    assert "chain:" in capsys.readouterr().out


def test_main_rejects_bad_values() -> None:
    with pytest.raises(SystemExit) as excinfo:
        app_module.main(["--bypass", "loud"])
    assert excinfo.value.code == 2
    with pytest.raises(SystemExit) as excinfo:
        app_module.main(["--preset", "A", "--ab", "b"])
    assert excinfo.value.code == 2


# --------------------------------------------------------------------------- #
# tray actions
# --------------------------------------------------------------------------- #
def test_tray_setters_and_signals(qapp) -> None:
    tray = TrayIcon(QIcon())
    events: list[tuple[str, object]] = []
    tray.slotSelected.connect(lambda slot: events.append(("slot", slot)))
    tray.matchToggled.connect(lambda value: events.append(("match", value)))
    tray.autoSwitchToggled.connect(lambda value: events.append(("auto", value)))
    tray.preampLockToggled.connect(lambda value: events.append(("lock", value)))
    tray.limiterToggled.connect(lambda value: events.append(("limiter", value)))
    tray.loudnessToggled.connect(lambda value: events.append(("loudness", value)))
    tray.presetSelected.connect(lambda name: events.append(("preset", name)))

    tray.set_presets(["Flat", "Work"], "Work")
    tray.set_bypass(True)
    tray.set_slot("B")
    tray.set_match(True)
    tray.set_auto_switch(True)
    tray.set_preamp_lock(True)
    tray.set_limiter(True)
    tray.set_loudness(True)
    tray.set_device("alsa_output.test")
    tray.set_status("Ready")
    tray.set_visible_window(True)
    tray.set_shortcut_hint("Ctrl+Shift+P")

    assert tray._bypass_action.isChecked() is True
    assert tray._ab_actions["B"].isChecked() is True
    assert tray._match_action.isChecked() is True
    assert tray._auto_switch_action.isChecked() is True
    assert tray._preamp_lock_action.isChecked() is True
    assert tray._limiter_action.isChecked() is True
    assert tray._loudness_action.isChecked() is True
    assert "alsa_output.test" in tray._device_action.text()
    assert "Ready" in tray.toolTip()

    # User gestures reach the window through these signals.
    tray._limiter_action.setChecked(False)
    tray._loudness_action.setChecked(False)
    tray._ab_actions["A"].trigger()
    assert ("limiter", False) in events
    assert ("loudness", False) in events
    assert ("slot", "A") in events


def test_tray_is_optional(qapp) -> None:
    assert isinstance(TrayIcon.available(), bool)


def test_second_launch_hands_off_to_the_running_window(paths, capsys) -> None:
    """A second start must not open a second engine next to the first."""
    seen: list[dict] = []

    def handler(command: dict) -> dict:
        seen.append(command)
        return {"ok": True, "detail": "window raised"}

    server = CommandServer(handler, socket_path=default_socket_path(paths))
    assert server.start() is True
    try:
        assert app_module.run(argv=["copper-eq"]) == 0
    finally:
        server.stop()

    assert seen == [{"command": "show"}]
    assert "already running" in capsys.readouterr().out


def test_command_channel_can_raise_the_window(window) -> None:
    win, _controller = window
    reply = win.handle_command({"command": "show"})
    assert reply["ok"] is True


def test_chain_reload_moves_playing_apps_into_the_chain(window) -> None:
    """An app left on another output must still get equalised."""
    from copper_eq.dsp import filter_chain

    win, controller = window
    steps = win._chain_work()
    assert (f"route default output through {filter_chain.SINK_NODE_NAME}", True) in steps
    assert ("move playing apps into the chain", True) in steps
    assert controller.moved_to == [filter_chain.SINK_NODE_NAME]


def test_active_output_guess_cannot_move_an_enabled_chain(window) -> None:
    """A chain restart drops the default sink; the guess must not win."""
    win, _controller = window
    win._enabled = True
    win._target = "alsa_output.pci-0000_05_00.1.hdmi-stereo"
    win._on_output_changed("alsa_output.usb-Generic_USB_Audio-00.HiFi__SPDIF__sink")
    assert win._target == "alsa_output.pci-0000_05_00.1.hdmi-stereo"
    assert win.settings.target_sink == "alsa_output.test"


def test_default_sink_fallback_cannot_move_an_enabled_chain(window) -> None:
    """A chain restart drops the default sink; the fallback must not win."""
    from copper_eq.dsp.devices import SinkInfo

    win, controller = window
    win._target = "alsa_output.pci-0000_05_00.1.hdmi-stereo"
    fallback = SinkInfo(
        id=9,
        name="alsa_output.usb-spdif",
        description="USB S/PDIF",
        priority=9000,
        is_hardware=True,
    )
    win._enabled = True
    win._on_default_sink_changed(fallback)
    assert win._target == "alsa_output.pci-0000_05_00.1.hdmi-stereo"

    # With the chain released, a default change is a real pick again.
    win._enabled = False
    controller.current_default = "alsa_output.test"
    win._on_default_sink_changed(fallback)
    assert win._target == "alsa_output.usb-spdif"


def test_chain_default_keeps_the_saved_output(window) -> None:
    """A busy device guess must not steal the output the user chose."""
    from copper_eq.dsp import filter_chain

    win, controller = window
    controller.current_default = filter_chain.SINK_NODE_NAME
    before = win._target
    win._on_output_changed("alsa_output.pci-0000_00_1f.3.analog-stereo")
    assert win._target == before

    controller.set_default_sink("alsa_output.test")
    win._on_output_changed("alsa_output.pci-0000_00_1f.3.analog-stereo")
    assert win._target == "alsa_output.pci-0000_00_1f.3.analog-stereo"


# --------------------------------------------------------------------------- #
# Settings reach the disk without a clean exit
# --------------------------------------------------------------------------- #
def _wait_for(qapp, milliseconds: int) -> None:
    """Let the event loop run so the debounce timer can fire."""
    deadline = time.monotonic() + milliseconds / 1000.0
    while time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.005)
    qapp.processEvents()


def test_settings_survive_a_kill_after_a_change(window, qapp, paths) -> None:
    """A kill keeps the preset, output, pins and per-app routes."""
    win, _controller = window
    win._settings_saver.set_delay(20)
    win._switch_target("alsa_output.hdmi")
    win._load_preset(win.state.name, apply=False)
    win._schedule_settings_save()
    win.settings.app_routing["spotify"] = "bypass"
    win._schedule_settings_save()
    _wait_for(qapp, 200)

    saved = load_settings(paths.settings_file)
    assert saved.target_sink == "alsa_output.hdmi"
    assert saved.preset == win.state.name
    assert saved.app_routing == {"spotify": "bypass"}


def test_settings_writes_are_debounced(window, qapp, paths, monkeypatch) -> None:
    """Several changes inside one delay cost a single write."""
    from copper_eq.ui import main_window as main_window_module

    win, _controller = window
    win._settings_saver.set_delay(20)
    writes: list[str] = []
    real = main_window_module.save_settings

    def _count(path, settings) -> None:
        writes.append(str(path))
        real(path, settings)

    monkeypatch.setattr(main_window_module, "save_settings", _count)
    win._set_spectrum_mode("Pre")
    win._set_spectrum_mode("Post")
    win._set_auto_switch(False)
    assert writes == []
    _wait_for(qapp, 200)
    assert len(writes) == 1
    saved = load_settings(paths.settings_file)
    assert saved.spectrum_mode == "post"
    assert saved.auto_switch is False
