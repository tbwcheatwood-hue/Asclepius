"""The debounced settings writer."""

from __future__ import annotations

import time

from copper_eq.ui.settings_saver import SettingsSaver


class _Recorder:
    """Writer stub that counts its calls."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> None:
        self.calls += 1


def _wait(qapp, milliseconds: int) -> None:
    """Let the event loop run for *milliseconds*."""
    deadline = time.monotonic() + milliseconds / 1000.0
    while time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.005)
    qapp.processEvents()


def test_a_burst_of_changes_writes_once(qapp) -> None:
    writer = _Recorder()
    saver = SettingsSaver(writer, delay_ms=40)
    for _ in range(5):
        saver.schedule()
    assert saver.pending is True
    assert writer.calls == 0
    _wait(qapp, 200)
    assert writer.calls == 1
    assert saver.pending is False


def test_nothing_is_written_without_a_change(qapp) -> None:
    writer = _Recorder()
    saver = SettingsSaver(writer, delay_ms=20)
    _wait(qapp, 80)
    saver.flush()
    assert writer.calls == 0


def test_flush_writes_at_once_and_drops_the_delay(qapp) -> None:
    writer = _Recorder()
    saver = SettingsSaver(writer, delay_ms=200)
    saver.schedule()
    saver.flush()
    assert writer.calls == 1
    _wait(qapp, 300)
    assert writer.calls == 1


def test_cancel_forgets_a_pending_write(qapp) -> None:
    writer = _Recorder()
    saver = SettingsSaver(writer, delay_ms=20)
    saver.schedule()
    saver.cancel()
    _wait(qapp, 100)
    assert writer.calls == 0


def test_a_later_change_is_written_after_the_first(qapp) -> None:
    writer = _Recorder()
    saver = SettingsSaver(writer, delay_ms=20)
    saver.schedule()
    saver.flush()
    saver.schedule()
    _wait(qapp, 150)
    assert writer.calls == 2
