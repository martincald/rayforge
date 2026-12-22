# flake8: noqa: E402
"""
Home with no laser connected (monkey seeds 101, 102 and 103): the
button can be pressed, the task fails with "Not connected", and all the
student reads is that something unexpected went wrong. Send and the jog
pad are grey then.
"""

import time

import gi
import pytest

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib

from swiftcut.context import get_context
from swiftcut.machine.driver.driver import DeviceStatus
from swiftcut.machine.transport.transport import TransportStatus
from swiftcut.ui_gtk.mainwindow import MainWindow

pytestmark = pytest.mark.ui


def _iterate(duration=0.2):
    context = GLib.main_context_default()
    end = time.monotonic() + duration
    while time.monotonic() < end:
        while context.pending():
            context.iteration(False)
        time.sleep(0.01)


@pytest.fixture
def win(ui_context_initializer, request):
    class TestApp(Adw.Application):
        def do_activate(self):
            self.win = MainWindow(application=self)

    name = request.node.name.replace("_", "-")
    app = TestApp(application_id=f"org.swiftcut.swiftcut.test.{name[:40]}")
    app.register(None)
    app.set_default()
    app.activate()
    window = app.win
    window.present()
    _iterate(0.5)
    yield window
    window.doc_editor.cleanup()
    window.destroy()
    app.quit()
    _iterate()


def _home_enabled(win, monkeypatch, status):
    machine = get_context().machine
    if machine is None:
        raise RuntimeError("no machine: Home is grey for another reason")
    monkeypatch.setattr(machine, "connection_status", status)
    monkeypatch.setattr(machine.device_state, "status", DeviceStatus.IDLE)
    win._update_actions_and_ui()
    return win.action_manager.get_action("machine-home").get_enabled()


def test_home_can_be_pressed_with_a_laser(win, monkeypatch):
    assert _home_enabled(win, monkeypatch, TransportStatus.CONNECTED)


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Home is enabled whether or not a laser is there",
)
def test_home_is_grey_without_a_laser(win, monkeypatch):
    assert not _home_enabled(win, monkeypatch, TransportStatus.DISCONNECTED)
