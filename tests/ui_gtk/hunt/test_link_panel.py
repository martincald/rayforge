"""
The machine controls while a job runs, from the main window's own
buttons to the wire: a real MachineCmd and a real RuidaDriver with its
connection loop, and a controller stand-in below the client.
"""

import asyncio
import re
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import gi
import pytest

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk  # noqa: E402

from swiftcut.context import get_context  # noqa: E402
from swiftcut.machine.driver.ruida import ruida_client  # noqa: E402
from swiftcut.pipeline.artifact import JobArtifact  # noqa: E402
from tests.hunt.link_fakes import (  # noqa: E402
    MOTION,
    PAUSE,
    READ_X,
    RESUME,
    STATUS,
    Controller,
    encoded,
    lab_axes,
    quick,
    square_job,
    usb_driver,
)


def _pump(seconds: float = 0.1) -> None:
    end = time.monotonic() + seconds
    context = GLib.main_context_default()
    while time.monotonic() < end:
        while context.pending():
            context.iteration(False)
        time.sleep(0.005)


def _wait(condition, what: str, timeout: float = 10.0) -> None:
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, f"timed out: {what}"
        _pump(0.02)


@pytest.fixture
def rig(ui_context_initializer, ui_task_mgr, monkeypatch, request):
    """The main window, its machine connected, a job cutting."""
    from swiftcut.ui_gtk.mainwindow import MainWindow

    quick(monkeypatch)
    monkeypatch.setattr(ruida_client, "JOB_STREAM_REPLY_WINDOW", 0.05)

    class App(Adw.Application):
        def do_activate(self):
            self.win = MainWindow(application=self)
            self.win.set_default_size(1280, 800)

    name = re.sub(r"[^a-z]+", "-", request.node.name)
    app = App(application_id=f"org.swiftcut.swiftcut.test.{name}x")
    app.register(None)
    app.activate()
    win = app.win
    win.present()
    _pump(0.3)

    machine = get_context().config.machine
    lab_axes(machine)
    _wait(lambda: not ui_task_mgr.has_tasks(), "the window to settle")
    controller = machine.controller
    fake = Controller()
    driver = usb_driver(ui_context_initializer, machine, fake)
    driver.did_setup = True
    controller._disconnect_driver_signals()
    old_driver, controller.driver = controller.driver, driver
    controller._connect_driver_signals()
    fake.is_connected = False
    asyncio.run_coroutine_threadsafe(
        driver._connect_implementation(), ui_task_mgr.loop
    )
    _wait(lambda: machine.is_connected(), "the link")
    _wait(lambda: READ_X in fake.sent, "a poll")
    _wait(lambda: not ui_task_mgr.has_tasks(), "the first reads")

    ops = square_job()
    artifact = JobArtifact(
        ops=ops,
        distance=ops.distance(),
        generation_id=1,
        encoded_output=encoded(),
    )
    pipeline = win.doc_editor.pipeline
    store = MagicMock()
    store.checkout_handle.return_value.__enter__.return_value = artifact
    with (
        patch.object(
            pipeline,
            "generate_job_artifact_async",
            AsyncMock(return_value=MagicMock()),
        ),
        patch.object(type(pipeline), "artifact_store", new=store, create=True),
    ):
        win.machine_cmd.run_send_job(machine)
        _wait(fake.chunks, "the upload")
        seen = len(fake.sent)
        _wait(lambda: STATUS in fake.sent[seen:], "the status wait")
        _pump(0.2)
        yield SimpleNamespace(
            win=win,
            panel=win.bottom_panel,
            jog=win.bottom_panel.jog_widget,
            fake=fake,
            machine=machine,
        )
        fake.finish_job()
        fake.finish_homing()
        _wait(lambda: not ui_task_mgr.has_tasks(), "the job to end")
    asyncio.run_coroutine_threadsafe(
        driver.cleanup(), ui_task_mgr.loop
    ).result(5)
    controller._disconnect_driver_signals()
    controller.driver = old_driver
    controller._connect_driver_signals()
    win.doc_editor.cleanup()
    win.destroy()
    app.quit()
    _pump(0.2)


def _press(button: Gtk.Button) -> None:
    """A click, which an insensitive button does not get."""
    if button.is_sensitive():
        button.emit("clicked")
    _pump(0.2)


@pytest.mark.ui
@pytest.mark.parametrize(
    "button",
    [
        "home_all_btn",
        "move_origin_btn",
        "zero_here_btn",
        "zero_x_btn",
    ],
)
def test_the_panel_sends_nothing_into_a_running_job(rig, button):
    """
    The menu's Home and Zero Here are off while a job runs, and nothing
    but the job may go out then (MOTION_AUDIT.md, "No traffic but the
    job while it runs"). The panel's own copies of them are the same.
    """
    actions = rig.win.action_manager
    assert rig.win.machine_cmd.is_job_running
    assert not actions.get_action("machine-home").get_enabled()
    assert not actions.get_action("zero-here").get_enabled()
    assert not rig.panel.wcs_row.is_sensitive()
    owner = rig.jog if button == "home_all_btn" else rig.panel
    before = len(rig.fake.sent)

    _press(getattr(owner, button))

    during = rig.fake.sent[before:]
    assert [c for c in during if c.startswith(MOTION)] == []
    assert set(during) <= {STATUS}


@pytest.mark.ui
@pytest.mark.xfail(
    strict=True,
    reason="nothing in the app sends Resume to a Ruida",
)
def test_a_paused_job_can_be_resumed(rig):
    """
    Pause, then every control the window has for going on: the panel's
    Pause again, and Job > "Pause / Resume Job". One of them must send
    the controller its D8 03.
    """
    _press(rig.jog.pause_btn)
    assert PAUSE in rig.fake.sent

    _press(rig.jog.pause_btn)
    hold = rig.win.action_manager.get_action("machine-hold")
    if hold.get_enabled():
        rig.win.activate_action("win.machine-hold", None)
        _pump(0.2)

    assert RESUME in rig.fake.sent
