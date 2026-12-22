"""
The two Start buttons without Auto-update.

Preferences > "Auto-update operations" off: after an edit the toolbar's
Start is greyed out with "Pipeline needs recalculation before sending.
Press F5 to recalculate.". The jog panel has a Start of its own, which
must not send the job from before the edit either.

The real main window, its real pipeline and document, a real MachineCmd
and RuidaDriver; a controller stand-in below the client.
"""

import asyncio
import re
import time

import gi
import pytest

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib  # noqa: E402

from swiftcut.context import get_context  # noqa: E402
from swiftcut.machine.driver.ruida import ruida_client  # noqa: E402
from tests.hunt.link_fakes import (  # noqa: E402
    READ_X,
    Controller,
    lab_axes,
    quick,
    usb_driver,
)
from tests.hunt.pipeline_harness import (  # noqa: E402
    F_SHAPE,
    add_shape,
    add_step,
    place,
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


@pytest.mark.ui
def test_the_panel_start_sends_no_job_from_before_the_edit(
    ui_context_initializer, ui_task_mgr, monkeypatch, request
):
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

    config = get_context().config
    machine = config.machine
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
    try:
        _wait(machine.is_connected, "the link")
        _wait(lambda: READ_X in fake.sent, "a poll")

        pipeline = win.doc_editor.pipeline
        layer = win.doc_editor.doc.active_layer
        add_shape(layer, F_SHAPE, place(20, 30, 40, 50))
        step = add_step(ui_context_initializer, layer, "ContourStep")
        step.set_power(0.80)
        _pump(0.4)
        _wait(lambda: not pipeline.is_busy, "the first job")
        config.set_auto_pipeline(False)
        step.set_power(0.20)
        _pump(0.4)
        send = win.action_manager.get_action("machine-send")
        assert pipeline.is_data_stale
        assert not send.get_enabled(), "the toolbar's Start is on offer"

        start = win.bottom_panel.jog_widget.start_btn
        if start.is_sensitive():
            start.emit("clicked")
        _pump(1.5)

        blob = b"".join(fake.chunks())
        powers = {
            round((c[-2] << 7 | c[-1]) / 16383 * 100)
            for c in re.findall(rb"\xc6[\x02\x32][\x00-\x7f]+", blob)
        }
        # The window's own default step cuts the shape too.
        assert 80 not in powers, (
            "the jog panel's Start cut at 80 %; the step says 20 %"
        )
    finally:
        config.set_auto_pipeline(True)
        fake.finish_job()
        _pump(0.3)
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
