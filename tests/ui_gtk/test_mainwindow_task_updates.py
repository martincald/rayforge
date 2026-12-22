"""Task progress refreshes the main window's actions once per idle,
with the latest tasks, however many updates arrive before it, and at
most once per window while updates keep coming (the last one always
lands)."""

import time

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from blinker import Signal
from gi.repository import GLib, Gtk

from swiftcut.ui_gtk.mainwindow import MainWindow
from swiftcut.ui_gtk.shared.progress_bar import SHOW_AFTER_MS, ProgressBar

pytestmark = pytest.mark.ui


def _window(ms):
    end = time.monotonic() + ms / 1000
    context = GLib.main_context_default()
    while time.monotonic() < end:
        context.iteration(False)
        time.sleep(0.002)


def _drain():
    context = GLib.main_context_default()
    while context.pending():
        context.iteration(False)


def test_a_burst_of_task_updates_refreshes_once():
    win = SimpleNamespace(
        _latest_tasks=[],
        _tasks_update_pending=False,
        _tasks_ui_last=0.0,
        TASKS_UI_INTERVAL_MS=MainWindow.TASKS_UI_INTERVAL_MS,
        _update_actions_and_ui=MagicMock(),
        _update_status_message=MagicMock(),
    )
    win._on_tasks_changed_idle = lambda: MainWindow._on_tasks_changed_idle(win)

    for n in range(50):
        MainWindow.on_running_tasks_changed(
            win, None, tasks=[f"task{n}"], progress=n / 50
        )
    win._update_actions_and_ui.assert_not_called()
    _drain()

    win._update_actions_and_ui.assert_called_once_with()
    win._update_status_message.assert_called_once_with(["task49"])

    MainWindow.on_running_tasks_changed(win, None, tasks=[], progress=1.0)
    # Within the window of the last refresh: it lands when that ends.
    _drain()
    assert win._update_actions_and_ui.call_count == 1
    _window(win.TASKS_UI_INTERVAL_MS + 100)
    assert win._update_actions_and_ui.call_count == 2
    win._update_status_message.assert_called_with([])


def test_continuous_updates_refresh_once_per_window_and_end_exact():
    win = SimpleNamespace(
        _latest_tasks=[],
        _tasks_update_pending=False,
        _tasks_ui_last=0.0,
        TASKS_UI_INTERVAL_MS=60,
        _update_actions_and_ui=MagicMock(),
        _update_status_message=MagicMock(),
    )
    win._on_tasks_changed_idle = lambda: MainWindow._on_tasks_changed_idle(win)

    end = time.monotonic() + 0.35
    n = 0
    while time.monotonic() < end:
        MainWindow.on_running_tasks_changed(
            win, None, tasks=[f"task{n}"], progress=0.5
        )
        n += 1
        GLib.main_context_default().iteration(False)
        time.sleep(0.001)
    MainWindow.on_running_tasks_changed(win, None, tasks=[], progress=1.0)
    _window(150)

    # A refresh per window, not per update ...
    assert 3 <= win._update_actions_and_ui.call_count <= 8
    assert n > 100
    # ... and the last state is the one shown.
    win._update_status_message.assert_called_with([])
    assert win._tasks_update_pending is False


def test_short_work_does_not_flash_the_progress_bar(ui_context_initializer):
    """The bar lit up the whole bottom edge for a frame or two."""
    manager = SimpleNamespace(tasks_updated=Signal())
    bar = ProgressBar(manager)
    send = manager.tasks_updated.send

    for _ in range(3):
        send(manager, tasks=["short"], progress=0.5)
        assert bar.get_opacity() == 0
        send(manager, tasks=[], progress=1.0)
    _window(SHOW_AFTER_MS + 100)
    assert bar.get_opacity() == 0

    send(manager, tasks=["long"], progress=0.2)
    _window(SHOW_AFTER_MS + 100)
    assert bar.get_opacity() == 1
    send(manager, tasks=["long"], progress=0.7)
    assert (bar.get_opacity(), bar.get_fraction()) == (1, 0.7)
    send(manager, tasks=[], progress=1.0)
    assert bar.get_opacity() == 0


def test_a_closed_window_ends_the_wait_of_its_bar(ui_context_initializer):
    manager = SimpleNamespace(tasks_updated=Signal())
    bar = ProgressBar(manager)
    window = Gtk.Window(child=bar)
    window.present()
    manager.tasks_updated.send(manager, tasks=["long"], progress=0.2)
    assert bar._show_timer

    window.destroy()

    assert not bar._show_timer
    _window(SHOW_AFTER_MS + 100)
    assert bar.get_opacity() == 0
