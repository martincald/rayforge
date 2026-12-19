# flake8: noqa: E402
"""
Enter on a tour card is the card's Next: it does not press the toolbar
button that holds the keyboard focus under the card.
"""

import time
from unittest.mock import patch

import gi
import pytest

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk

from swiftcut.ui_gtk.tour.runner import Step, Tour, TourRunner

pytestmark = pytest.mark.ui

TOUR = Tour(
    id="keys",
    title="Keys",
    steps=(
        Step("One", "First."),
        Step("Two", "Second."),
    ),
)


def _pump(seconds: float) -> None:
    context = GLib.main_context_default()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        while context.pending():
            context.iteration(False)
        time.sleep(0.01)


@pytest.fixture
def main_window(ui_context_initializer):
    from swiftcut.ui_gtk.mainwindow import MainWindow

    class App(Adw.Application):
        def do_activate(self):
            self.win = MainWindow(application=self)
            self.win.set_default_size(1280, 800)

    app = App(application_id="org.swiftcut.swiftcut.test.tour-keys")
    app.register(None)
    app.activate()
    win = app.win
    win.present()
    _pump(0.3)
    yield win
    win.doc_editor.cleanup()
    win.destroy()
    app.quit()
    _pump(0.2)


def test_enter_is_next_and_never_reaches_the_toolbar(main_window):
    win = main_window
    runner = TourRunner(win, TOUR)
    runner.start()
    _pump(0.3)
    pressed = []
    button = win.toolbar.open_button
    button.connect("clicked", lambda b: pressed.append(b))
    win.set_focus(button)
    no_mods = Gdk.ModifierType(0)

    assert runner.keys.emit("key-pressed", Gdk.KEY_Return, 0, no_mods) is True
    _pump(0.1)

    assert runner.index == 1
    assert pressed == []
    assert runner.keys.emit("key-pressed", Gdk.KEY_KP_Enter, 0, no_mods)
    _pump(0.1)
    # Enter on the last card is Done.
    assert win.tour is None


def test_enter_in_a_text_field_stays_the_fields(main_window):
    win = main_window
    runner = TourRunner(win, TOUR)
    runner.start()
    _pump(0.3)
    no_mods = Gdk.ModifierType(0)
    with patch.object(win, "get_focus", return_value=Gtk.Entry()):
        assert (
            runner.keys.emit("key-pressed", Gdk.KEY_Return, 0, no_mods)
            is False
        )
    runner.stop()
