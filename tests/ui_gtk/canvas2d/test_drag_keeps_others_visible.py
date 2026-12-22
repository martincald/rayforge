"""Nothing vanishes while the canvas is worked: a moved selection and
every other object keep drawing the ops composite they have, and so
does everything during a pan or zoom. What waits for idle is only
rebuilding that composite, for the moved elements during a drag and
for every element during a pan or zoom.
"""

from unittest.mock import MagicMock

import cairo
import numpy as np
import pytest
from gi.repository import Gdk, GLib, Gtk
from raygeo.geo import Geometry

from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.editor import DocEditor
from swiftcut.machine.models.machine import Machine
from swiftcut.ui_gtk.canvas2d.surface import WorkSurface

pytestmark = pytest.mark.ui


def _square():
    """A closed square filling the workpiece's box."""
    geo = Geometry()
    geo.move_to(0.0, 0.0)
    geo.line_to(1.0, 0.0)
    geo.line_to(1.0, 1.0)
    geo.line_to(0.0, 1.0)
    geo.close_path()
    return geo


@pytest.fixture
def surface(ui_context_initializer, ui_task_mgr):
    """A real editor and an 800x600 surface; returns them with a
    function adding a workpiece with a path, on top of the rest."""
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    machine = Machine(ui_context_initializer)
    machine.set_axis_extents(200, 200)
    s = WorkSurface(editor, Gtk.Window(), machine)
    s.get_width = lambda: 800
    s.get_height = lambda: 600
    s._rebuild_view_transform()

    def add(geometry, pos, size):
        wp = WorkPiece(name="wp")
        wp._edited_boundaries = geometry
        wp.set_size(*size)
        wp.pos = pos
        editor.doc.active_layer.add_child(wp)
        s.update_from_doc()
        elem = s.find_by_data(wp)
        assert elem is not None
        return wp, elem

    yield editor, s, add

    editor.cleanup()


def _screen(s, elem, local_x, local_y):
    """A point in an element's local space, on screen."""
    to_screen = s.view_transform @ elem.get_world_transform()
    return to_screen.transform_point((local_x, local_y))


def _select(s, elem):
    elem.selected = True
    s._finalize_selection_state()


def _press(s, x, y):
    gesture = MagicMock()
    gesture.get_current_event.return_value = None
    gesture.get_button.return_value = Gdk.BUTTON_PRIMARY
    gesture.get_start_point.return_value = (True, x, y)
    s._drag_gesture = gesture
    s.on_button_press(gesture, 1, x, y)
    return gesture


@pytest.fixture
def dragging(surface):
    """Two objects, A and B; A is selected and mid-drag."""
    _, s, add = surface
    _, elem_a = add(_square(), (20, 20), (40, 30))
    _, elem_b = add(_square(), (120, 100), (40, 30))
    _select(s, elem_a)

    gesture = _press(s, *_screen(s, elem_a, 0.5, 0.5))
    s.on_mouse_drag(gesture, 30, -20)
    assert s._moving
    return s, elem_a, elem_b, gesture


def test_a_move_drag_suppresses_only_the_moving_element(dragging):
    s, elem_a, elem_b, _ = dragging

    assert s.ops_suppressed_for(elem_a) is True
    assert s.ops_suppressed_for(elem_b) is False
    assert s.ops_suppressed is False


def _render(s):
    target = cairo.ImageSurface(cairo.FORMAT_ARGB32, 800, 600)
    ctx = cairo.Context(target)
    ctx.transform(cairo.Matrix(*s.view_transform.for_cairo()))
    s.root.render(ctx)


def test_every_element_draws_its_ops_mid_drag_and_only_the_moved_one_waits(
    dragging, monkeypatch
):
    """Both reach the ops stage; the moved one skips rebuilding."""
    s, elem_a, elem_b, _ = dragging
    ops_a, ops_b = MagicMock(), MagicMock()
    monkeypatch.setattr(elem_a, "_draw_ops", ops_a)
    monkeypatch.setattr(elem_b, "_draw_ops", ops_b)

    _render(s)

    ops_a.assert_called_once()
    assert ops_a.call_args.kwargs == {"rebuild": False}
    ops_b.assert_called_once()
    assert ops_b.call_args.kwargs == {"rebuild": True}


def test_every_element_still_draws_its_ops_mid_pan(surface, monkeypatch):
    _, s, add = surface
    _, elem_a = add(_square(), (20, 20), (40, 30))
    _, elem_b = add(_square(), (120, 100), (40, 30))
    ops_a, ops_b = MagicMock(), MagicMock()
    monkeypatch.setattr(elem_a, "_draw_ops", ops_a)
    monkeypatch.setattr(elem_b, "_draw_ops", ops_b)
    s.on_pan_begin(MagicMock(), 400, 300)

    _render(s)

    assert ops_a.call_args.kwargs == {"rebuild": False}
    assert ops_b.call_args.kwargs == {"rebuild": False}


def test_a_stale_composite_is_painted_as_it_is_while_rebuilding_waits(
    surface, monkeypatch
):
    _, _, add = surface
    _, elem = add(_square(), (20, 20), (40, 30))
    rebuild = MagicMock()
    monkeypatch.setattr(elem, "_rebuild_composited_surface", rebuild)
    elem._composited_dirty = True
    elem._composited_surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 8, 6)
    elem._composited_bbox_mm = (0.0, 0.0, 40.0, 30.0)
    ctx = MagicMock()

    elem._draw_ops(ctx, rebuild=False)

    rebuild.assert_not_called()
    ctx.paint.assert_called_once()

    elem._draw_ops(ctx, rebuild=True)

    rebuild.assert_called_once()


def test_a_resized_shape_keeps_its_old_composite_on_it(surface):
    """
    Undoing a resize left the preview at the size and place it had, a
    grey copy beside the shape, until the pipeline was done.
    """
    _, _, add = surface
    wp, elem = add(_square(), (20, 20), (40, 30))
    white = cairo.ImageSurface(cairo.FORMAT_ARGB32, 40, 30)
    paint = cairo.Context(white)
    paint.set_source_rgb(1, 1, 1)
    paint.paint()
    elem._composited_surface = white
    elem._composited_bbox_mm = (0.0, 0.0, 40.0, 30.0)
    elem._composited_wp_size_mm = (40.0, 30.0)

    wp.set_size(20, 15)

    # The shape's own 1x1 box, with as much again around it.
    target = cairo.ImageSurface(cairo.FORMAT_A8, 30, 30)
    ctx = cairo.Context(target)
    ctx.translate(10, 10)
    ctx.scale(10, 10)
    elem._paint_composite(ctx)
    target.flush()
    rows = np.frombuffer(target.get_data(), np.uint8).reshape(30, -1)
    ys, xs = np.nonzero(rows[:, :30] > 127)
    assert (xs.min(), xs.max(), ys.min(), ys.max()) == (10, 19, 10, 19)


def test_after_the_drag_ends_nothing_is_suppressed(dragging):
    """A move leaves the ops as they were: they show again with the
    release's frame, not with a full frame later that would meet the
    pipeline's rebuild of the moved job."""
    s, elem_a, elem_b, gesture = dragging
    s.on_drag_end(gesture, 30, -20)

    assert s.ops_suppressed_for(elem_a) is False
    assert s.ops_suppressed_for(elem_b) is False
    assert s._ops_restore_timer_id is None


def test_the_release_frame_rebuilds_no_buffer(dragging, monkeypatch):
    """The first frame after a move paints what the elements hold: the
    release dirties no composite and asks for no buffer render."""
    s, elem_a, elem_b, gesture = dragging
    rebuilds, updates = MagicMock(), MagicMock()
    for elem in (elem_a, elem_b):
        elem._composited_dirty = False  # as on a settled canvas
        monkeypatch.setattr(elem, "_rebuild_composited_surface", rebuilds)
        monkeypatch.setattr(elem, "trigger_update", updates)

    s.on_drag_end(gesture, 30, -20)
    _render(s)

    rebuilds.assert_not_called()
    updates.assert_not_called()


def test_after_a_pan_the_restore_waits_for_idle(surface):
    _, s, add = surface
    _, elem_a = add(_square(), (20, 20), (40, 30))
    s.on_pan_begin(MagicMock(), 400, 300)
    s.on_pan_end(MagicMock(), 400, 300)

    assert s.ops_suppressed_for(elem_a) is True
    assert s._ops_restore_timer_id is not None
    GLib.source_remove(s._ops_restore_timer_id)
    s._restore_ops()

    assert s.ops_suppressed_for(elem_a) is False


def test_pan_holds_every_element_from_rebuilding(surface):
    _, s, add = surface
    _, elem_a = add(_square(), (20, 20), (40, 30))
    _, elem_b = add(_square(), (120, 100), (40, 30))

    s.on_pan_begin(MagicMock(), 400, 300)

    assert s.ops_suppressed is True
    assert s.ops_suppressed_for(elem_a) is True
    assert s.ops_suppressed_for(elem_b) is True
