# flake8: noqa: E402
"""An open sketch and the project around it: closing, Cancel, Undo."""

import copy
import math
import os
import sys
import time

import pytest

if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
    pytest.skip("needs a display", allow_module_level=True)

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib
from raygeo.pipeline.execute import execute_stages

from swiftcut.core.step_registry import step_registry
from swiftcut.pipeline.intent_builder import IntentBuilder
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


@pytest.fixture
def studio(win):
    """The sketch editor of this window, as the app sets it up."""
    from sketcher import ui_gtk as sketch_page

    if sketch_page.get_sketch_studio() is not None:
        sketch_page.teardown_sketch_page()  # An earlier test's window.
    yield sketch_page.setup_sketch_page(win)
    sketch_page.teardown_sketch_page()


@pytest.fixture
def saved_sketch(win, studio, tmp_path):
    """A project with a 100 x 50 triangle sketch, just saved."""
    from sketcher.core import Sketch

    sketch = Sketch(name="triangle")
    a = sketch.origin_id
    b = sketch.add_point(100, 0)
    c = sketch.add_point(100, 50)
    for start, end in ((a, b), (b, c), (c, a)):
        sketch.add_line(start, end)
    editor = win.doc_editor
    editor.doc.add_asset(sketch)
    editor.edit.add_geometry_provider_instance(sketch.uid, (150, 100))
    assert editor.file.save_project_to_path(tmp_path / "robot.ryp")
    assert editor.is_saved
    return sketch.uid


def _sketch(win, uid) -> dict:
    return copy.deepcopy(win.doc_editor.doc.get_asset_by_uid(uid).to_dict())


def _lines(sketch: dict) -> int:
    kinds = [e.get("type") for e in sketch["registry"]["entities"]]
    return kinds.count("line")


def _open_and_draw_a_rectangle(win, studio):
    """Edit Sketch, then what two clicks with the rectangle tool do."""
    from sketcher.core.commands import RectangleCommand
    from sketcher.ui_gtk import get_sketch_mode_cmd

    (shape,) = win.doc_editor.doc.all_workpieces
    get_sketch_mode_cmd().enter_sketch_mode(shape)
    _iterate()
    element = studio.canvas.sketch_element
    corner = element.sketch.add_point(20, 60)
    element.execute_command(RectangleCommand(element.sketch, corner, (40, 80)))
    _iterate()
    assert studio.canvas.sketch_editor.history_manager.can_undo()


@pytest.mark.xfail(strict=True, reason="an open sketch is no unsaved change")
def test_closing_asks_about_an_open_sketch(win, studio, saved_sketch):
    _open_and_draw_a_rectangle(win, studio)

    win.close()
    _iterate(0.5)

    assert win.get_visible(), "the window closed and the drawing is lost"
    dialog = win.get_visible_dialog()
    assert isinstance(dialog, Adw.AlertDialog)
    dialog.force_close()
    _iterate()


@pytest.mark.xfail(strict=True, reason="an open sketch is no unsaved change")
def test_new_project_asks_about_an_open_sketch(win, studio, saved_sketch):
    _open_and_draw_a_rectangle(win, studio)
    old = win.doc_editor.doc

    win.action_manager.get_action("new").activate(None)
    _iterate(0.5)

    dialog = win.get_visible_dialog()
    assert (win.doc_editor.doc is old, dialog is not None) == (True, True)
    dialog.force_close()
    _iterate()


@pytest.mark.xfail(strict=True, reason="nothing ends the sketch editor")
def test_new_project_ends_the_sketch_editor(win, studio, saved_sketch):
    _open_and_draw_a_rectangle(win, studio)

    win.action_manager.get_action("new").activate(None)
    _iterate(0.5)
    if dialog := win.get_visible_dialog():
        dialog.set_close_response("discard")
        dialog.force_close()
        _iterate(0.5)

    # On the page of a sketch the project has not, Finish does nothing.
    assert win.doc_editor.doc.get_asset_by_uid(saved_sketch) is None
    assert win.main_stack.get_visible_child_name() == "main"


def _cut_length(doc, context) -> float:
    """The mm a job of the document cuts, from an uncached build."""
    nodes = IntentBuilder(machine=context.machine, generation_id=1).build(doc)
    completed = []
    execute_stages(nodes, completed.append)
    (job,) = (c for c in completed if c.key == "job")
    assert job.error is None, job.error
    return getattr(job.output, "ops", job.output).cut_distance()


def test_cancel_leaves_the_sketch_as_it_was(
    win, studio, saved_sketch, ui_context_initializer
):
    doc = win.doc_editor.doc
    step = step_registry.get("ContourStep").create(ui_context_initializer)
    doc.active_layer.workflow.set_steps([step])
    triangle = 100 + 50 + math.hypot(100, 50)
    length = _cut_length(doc, ui_context_initializer)
    assert length == pytest.approx(triangle)
    _open_and_draw_a_rectangle(win, studio)

    studio._on_cancel_clicked(None)
    _iterate()

    length = _cut_length(doc, ui_context_initializer)
    assert (length, _lines(_sketch(win, saved_sketch))) == (
        pytest.approx(triangle),
        3,
    )


def test_undo_takes_a_finished_sketch_edit_back(win, studio, saved_sketch):
    before = _sketch(win, saved_sketch)
    _open_and_draw_a_rectangle(win, studio)

    studio._on_finish_clicked(None)
    _iterate()
    assert _lines(_sketch(win, saved_sketch)) == 7
    win.doc_editor.history_manager.undo()
    _iterate()

    assert _lines(before) == 3
    assert _lines(_sketch(win, saved_sketch)) == 3


@pytest.mark.parametrize("way", ["the shape", "the asset"])
def test_a_sketch_opened_again_keeps_what_was_drawn(
    win, studio, saved_sketch, way
):
    """Edit Sketch, or a double click in the assets, on the open sketch."""
    from sketcher.ui_gtk import get_sketch_mode_cmd

    _open_and_draw_a_rectangle(win, studio)
    cmd = get_sketch_mode_cmd()
    if way == "the shape":
        cmd.enter_sketch_mode(win.doc_editor.doc.all_workpieces[0])
    else:
        cmd.on_activate_sketch(None, GLib.Variant("s", saved_sketch))
    _iterate()

    assert _lines(studio.canvas.sketch_element.sketch.to_dict()) == 7
    studio._on_finish_clicked(None)
    _iterate()
    assert _lines(_sketch(win, saved_sketch)) == 7
    assert win.main_stack.get_visible_child_name() == "main"


@pytest.mark.parametrize("other", ["another sketch", "a new sketch"])
@pytest.mark.parametrize("drawn", [True, False])
def test_opening_another_sketch_keeps_what_was_drawn(
    win, studio, saved_sketch, other, drawn
):
    """As Finish does: one undo step, and none for a sketch only looked at.
    Cancel of the second takes back the second."""
    from sketcher.core import Sketch
    from sketcher.ui_gtk import get_sketch_mode_cmd

    doc, history = win.doc_editor.doc, win.doc_editor.history_manager
    second = Sketch(name="second")
    doc.add_asset(second)
    count, steps = len(doc.assets), len(history.undo_stack)
    cmd = get_sketch_mode_cmd()
    if drawn:
        _open_and_draw_a_rectangle(win, studio)
    else:
        cmd.enter_sketch_mode(doc.all_workpieces[0])
        _iterate()
    if other == "a new sketch":
        cmd.on_new_sketch()
    else:
        cmd.on_activate_sketch(None, GLib.Variant("s", second.uid))
    _iterate()

    assert _lines(_sketch(win, saved_sketch)) == (7 if drawn else 3)
    assert studio.canvas.sketch_element.sketch.uid != saved_sketch
    studio._on_cancel_clicked(None)
    _iterate()
    assert len(doc.assets) == count
    assert _lines(_sketch(win, saved_sketch)) == (7 if drawn else 3)
    assert len(history.undo_stack) == steps + drawn
    if drawn:
        history.undo()
        assert _lines(_sketch(win, saved_sketch)) == 3
