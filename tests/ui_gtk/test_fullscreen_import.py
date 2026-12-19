# flake8: noqa: E402
"""
An import done in a window as large as a full-screen one leaves the
shapes inside the visible view, however the view was zoomed before.
"""

import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
    pytest.skip(
        "DISPLAY not set on Linux, skipping UI tests. Run with xvfb-run.",
        allow_module_level=True,
    )

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib

from swiftcut.context import get_context
from swiftcut.ui_gtk.doceditor import import_handler
from swiftcut.ui_gtk.mainwindow import MainWindow

pytestmark = pytest.mark.ui

SVG = Path(__file__).parent.parent / "image" / "svg" / "circle.svg"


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

    name = request.node.name.replace("_", "-").replace("[", "-")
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


def _surface_inside(win, wps):
    surface = win.surface
    width, height = surface.get_width(), surface.get_height()
    for wp in wps:
        x, y, w, h = wp.bbox
        px, py = surface.view_transform.transform_point((x + w / 2, y + h / 2))
        if not (0 <= px <= width and 0 <= py <= height):
            return False
    return True


def test_import_while_full_screen_sized_leaves_the_shapes_in_view(win):
    """
    The window is made as large as a full-screen one and the view is
    zoomed into a corner; an import that lands elsewhere is brought into
    view, not left outside the canvas.
    """
    machine = get_context().machine
    machine.set_axis_extents(1400, 900)
    win.set_default_size(1920, 1080)
    win.fullscreen()
    win.set_size_request(1920, 1080)
    _iterate(0.8)
    surface = win.surface
    assert surface.get_width() > 1000

    surface.set_zoom(8.0)
    surface.set_pan(0.0, 0.0)
    _iterate(0.3)

    gfile = Gio.File.new_for_path(str(SVG))
    with patch.object(
        import_handler,
        "_start_interactive_import",
        side_effect=lambda w, ed, path, mime, pos=None: (
            import_handler._on_import_dialog_response(
                None,
                "import",
                __import__(
                    "swiftcut.core.vectorization_spec",
                    fromlist=["PassthroughSpec"],
                ).PassthroughSpec(),
                w,
                ed,
                path,
                mime,
                pos,
            )
        ),
    ):
        import_handler.import_files(win, win.doc_editor, [gfile])
    deadline = time.monotonic() + 20
    while not list(win.doc_editor.doc.all_workpieces):
        assert time.monotonic() < deadline, "import did not finish"
        _iterate(0.1)
    _iterate(1.0)

    wps = list(win.doc_editor.doc.all_workpieces)
    assert wps
    assert _surface_inside(win, wps)
    win.unfullscreen()
