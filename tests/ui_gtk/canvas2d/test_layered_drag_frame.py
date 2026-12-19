"""
A drag frame composited from move layers (canvas/move_layers.py) on the
work surface shows what drawing the surface directly shows: the axis
labels, the laser dot and the moved shapes, on a scale-2 display.
"""

from unittest.mock import MagicMock

import numpy as np
import pytest
from gi.repository import Gdk, Gtk
from raygeo.geo import Geometry

from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.editor import DocEditor
from swiftcut.machine.models.machine import Machine
from swiftcut.ui_gtk.canvas2d.surface import WorkSurface
from tests.ui_gtk.canvas.test_move_layers import SCALE, WIDGET, _direct, _frame

pytestmark = pytest.mark.ui


def _square():
    geo = Geometry()
    geo.move_to(0.0, 0.0)
    geo.line_to(1.0, 0.0)
    geo.line_to(1.0, 1.0)
    geo.line_to(0.0, 1.0)
    geo.close_path()
    return geo


@pytest.fixture
def surface(ui_context_initializer, ui_task_mgr):
    """A work surface with a row of selected squares."""
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    machine = Machine(ui_context_initializer)
    machine.set_axis_extents(300, 200)
    s = WorkSurface(editor, Gtk.Window(), machine)
    s.get_width = lambda: WIDGET[0]
    s.get_height = lambda: WIDGET[1]
    s.get_scale_factor = lambda: SCALE
    s._rebuild_view_transform()
    for i in range(6):
        wp = WorkPiece(name=f"wp{i}")
        wp._edited_boundaries = _square()
        wp.set_size(20, 20)
        wp.pos = (40 + i * 30, 60)
        editor.doc.active_layer.add_child(wp)
    s.update_from_doc()
    s.finish_elements()
    s.select_all()
    s.finish_elements()
    yield s
    editor.cleanup()


def test_a_layered_drag_frame_draws_labels_as_a_direct_frame(surface):
    _frame(surface)
    elem = surface.get_selected_elements()[0]
    to_screen = surface.view_transform @ elem.get_world_transform()
    x, y = to_screen.transform_point((elem.width * 0.5, elem.height * 0.5))
    gesture = MagicMock()
    gesture.get_current_event.return_value = None
    gesture.get_button.return_value = Gdk.BUTTON_PRIMARY
    gesture.get_start_point.return_value = (True, x, y)
    surface._drag_gesture = gesture
    surface.on_button_press(gesture, 1, x, y)
    surface._snap_override = True

    for dx, dy in ((10.0, 4.0), (20.0, 8.0), (30.0, 12.0)):
        surface.on_mouse_drag(gesture, dx, dy)
        layered = _frame(surface)
    assert surface._view_tiles.layer_count >= 2

    direct = _direct(surface)
    assert np.abs(layered - direct).max() <= 2


def test_a_rubber_band_frame_draws_labels_as_a_direct_frame(surface):
    surface.unselect_all()
    surface.finish_elements()
    _frame(surface)
    x0, y0 = surface.view_transform.transform_point((20.0, 120.0))
    x1, y1 = surface.view_transform.transform_point((125.0, 50.0))
    gesture = MagicMock()
    gesture.get_current_event.return_value = None
    gesture.get_button.return_value = Gdk.BUTTON_PRIMARY
    gesture.get_start_point.return_value = (True, x0, y0)
    surface._drag_gesture = gesture
    surface.on_button_press(gesture, 1, x0, y0)
    assert surface._framing_selection

    for f in (0.3, 0.6, 1.0):
        surface.on_mouse_drag(gesture, (x1 - x0) * f, (y1 - y0) * f)
        band = _frame(surface)
    assert surface._view_tiles.key[0] == "band"
    assert surface.get_selected_elements()

    direct = _direct(surface)
    assert np.abs(band - direct).max() <= 2
