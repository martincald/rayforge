# flake8: noqa: E402
"""
State fixes from the Astra playtest (PT-06, PT-07, PT-17): File > New
clears the selection, a move into a hidden layer says so, a group is
named once and its selection is titled a group.
"""

import os
import sys
import time

import pytest

if sys.platform.startswith("linux"):
    os.environ.setdefault("PYOPENGL_PLATFORM", "egl")
    if not os.environ.get("DISPLAY"):
        pytest.skip(
            "DISPLAY not set on Linux, skipping UI tests. Run with xvfb-run.",
            allow_module_level=True,
        )

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib
from raygeo.geo import Geometry

from swiftcut.core.workpiece import WorkPiece
from swiftcut.ui_gtk.mainwindow import MainWindow

pytestmark = pytest.mark.ui


def _iterate(duration: float = 0.2):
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
            self.win.set_default_size(1280, 800)

    name = request.node.name.replace("_", "-")
    app = TestApp(application_id=f"org.swiftcut.swiftcut.test.{name}")
    app.register(None)
    app.activate()
    window = app.win
    window.present()
    _iterate(0.5)
    yield window
    window.doc_editor.cleanup()
    window.destroy()
    app.quit()
    _iterate()


def _square(win, layer, pos=(50, 50)) -> WorkPiece:
    geo = Geometry()
    geo.move_to(0.0, 0.0)
    geo.line_to(1.0, 0.0)
    geo.line_to(1.0, 1.0)
    geo.line_to(0.0, 1.0)
    geo.close_path()
    wp = WorkPiece(name="square")
    wp._edited_boundaries = geo
    wp.set_size(20, 20)
    wp.pos = pos
    layer.add_child(wp)
    _iterate()
    return wp


def test_new_project_clears_the_selection(win):
    doc = win.doc_editor.doc
    wps = [_square(win, doc.active_layer, (10 + 30 * i, 10)) for i in range(2)]
    win.surface.select_items(wps)
    _iterate()
    assert len(win.surface.get_selected_items()) == 2

    win._on_job_time_updated(None, total_seconds=142.0)
    assert win._time_estimate_overlay._label.get_visible()

    win.project_cmd._do_create_new_project()
    _iterate()

    assert win.surface.get_selected_items() == []
    assert win.item_props_widget.items == []
    assert not win._time_estimate_overlay._label.get_visible()
