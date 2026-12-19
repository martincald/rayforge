# flake8: noqa: E402
"""
State fixes from the Astra playtest (PT-06, PT-07, PT-17): File > New
clears the selection, a move into a hidden layer says so, a group is
named once and its selection is titled a group.
"""

import os
import sys
import time
from unittest.mock import patch

import cairo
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

from swiftcut.core.layer import Layer
from swiftcut.core.workpiece import WorkPiece
from swiftcut.ui_gtk.canvas import canvas as canvas_module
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


def test_a_move_into_a_hidden_layer_says_so(win):
    doc = win.doc_editor.doc
    doc.active_layer.set_name("A")
    hidden = Layer(name="Back")
    doc.add_child(hidden)
    hidden.set_visible(False)
    _iterate()
    wp = _square(win, doc.layers[0])
    win.surface.select_items([wp])
    _iterate()

    messages = []
    with patch.object(
        win,
        "_on_editor_notification",
        side_effect=lambda sender, message, **kw: messages.append(message),
    ):
        win.action_manager.get_action("layer-move-down").activate(None)
        _iterate()

    assert wp.layer is hidden
    assert len(messages) == 1 and '"Back"' in messages[0]

    messages.clear()
    hidden.set_visible(True)
    _iterate()
    win.surface.select_items([wp])
    _iterate()
    with patch.object(
        win,
        "_on_editor_notification",
        side_effect=lambda sender, message, **kw: messages.append(message),
    ):
        win.action_manager.get_action("layer-move-up").activate(None)
        _iterate()

    assert wp.layer is doc.layers[0]
    assert messages == []


def test_a_whole_group_is_titled_group_not_multiple_items(win):
    doc = win.doc_editor.doc
    wps = [_square(win, doc.layers[0], (10 + 30 * i, 10)) for i in range(3)]
    win.surface.select_items(wps)
    _iterate()
    assert (
        win.item_props_widget._main_expander.title_label.get_text()
        == "Multiple Items"
    )

    win.doc_editor.group.group_items(wps[:2])
    win.surface.select_items(wps[:2])
    _iterate()
    assert (
        win.item_props_widget._main_expander.title_label.get_text()
        == "Group Properties"
    )

    # Part of a group, or a group and a stranger, is still a mix.
    win.surface.select_items(wps)
    _iterate()
    assert (
        win.item_props_widget._main_expander.title_label.get_text()
        == "Multiple Items"
    )


def _selection_drawings(win) -> list[str]:
    """What the canvas draws of a selection now: frames and handles."""
    drawn = []
    target = cairo.ImageSurface(cairo.FORMAT_ARGB32, 64, 64)
    with (
        patch.object(
            canvas_module,
            "render_selection_frame",
            side_effect=lambda *a, **k: drawn.append("frame"),
        ),
        patch.object(
            canvas_module,
            "render_selection_handles",
            side_effect=lambda *a, **k: drawn.append("handles"),
        ),
    ):
        win.surface._render_overlays(cairo.Context(target))
    return drawn


def test_new_project_leaves_no_selection_frame_behind(win):
    """The frame around several selected shapes went with them."""
    doc = win.doc_editor.doc
    wps = [_square(win, doc.active_layer, (10 + 30 * i, 10)) for i in range(3)]
    win.surface.select_items(wps)
    _iterate()
    assert "handles" in _selection_drawings(win)

    win.project_cmd._do_create_new_project()
    _iterate()

    assert _selection_drawings(win) == []


def test_new_project_leaves_no_empty_preview_box(win):
    """The Preview and estimate box shows only with an estimate."""
    overlay = win._time_estimate_overlay
    assert not overlay.get_visible()

    win._on_job_time_updated(None, total_seconds=142.0)
    assert overlay.get_visible()

    win.project_cmd._do_create_new_project()
    _iterate()

    assert not overlay.get_visible()
