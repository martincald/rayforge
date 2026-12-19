"""A pan, zoom or drag that ends re-renders a workpiece bitmap only for a
higher resolution than the one it already has: not once more at the same
one (that put every workpiece's render on the worker pool, holding the
GIL, after the first interaction on a document of a thousand shapes).
"""

import pytest
from gi.repository import Gtk
from raygeo.geo import Geometry

from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.editor import DocEditor
from swiftcut.machine.models.machine import Machine
from swiftcut.ui_gtk.canvas2d.elements.workpiece import WorkPieceElement
from swiftcut.ui_gtk.canvas2d.surface import WorkSurface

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
def element(ui_context_initializer, ui_task_mgr, monkeypatch):
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    machine = Machine(ui_context_initializer)
    machine.set_axis_extents(200, 200)
    s = WorkSurface(editor, Gtk.Window(), machine)
    s.get_width = lambda: 800
    s.get_height = lambda: 600
    s._rebuild_view_transform()
    wp = WorkPiece(name="wp")
    wp._edited_boundaries = _square()
    wp.set_size(10, 10)
    wp.pos = (20, 20)
    editor.doc.active_layer.add_child(wp)
    s.update_from_doc()
    elem = s.find_by_data(wp)
    renders = []
    monkeypatch.setattr(
        WorkPieceElement,
        "render_to_surface",
        lambda self, w, h: renders.append((w, h)),
    )
    yield s, elem, renders
    editor.cleanup()


def _render_now(elem):
    elem.invalidate_and_rerender()  # debounced or immediate
    elem._start_update()


def test_a_render_at_the_view_scale_is_current(element):
    s, elem, _renders = element
    _render_now(elem)
    ppm = s.get_view_scale()[0]
    assert elem._rendered_view_scale == pytest.approx(ppm)
    assert elem.trigger_view_update(ppm) is False
    assert elem.trigger_view_update(ppm * 0.5) is False


def test_a_higher_resolution_renders_once(element):
    s, elem, _renders = element
    _render_now(elem)
    ppm = s.get_view_scale()[0]
    assert elem.trigger_view_update(ppm * 2) is True
    # Not again for the same, nor a lower one.
    assert elem.trigger_view_update(ppm * 2) is False
    assert elem.trigger_view_update(ppm) is False


def test_an_invalidation_forgets_the_resolution(element):
    s, elem, _renders = element
    _render_now(elem)
    ppm = s.get_view_scale()[0]
    elem.invalidate_and_rerender()
    assert elem._rendered_view_scale == 0.0
    assert elem.trigger_view_update(ppm) is True


def test_a_render_after_a_zoom_records_the_new_scale(element):
    s, elem, _renders = element
    _render_now(elem)
    s.set_zoom(3.0)
    ppm = s.get_view_scale()[0]
    assert elem._rendered_view_scale < ppm
    elem._start_update()
    assert elem._rendered_view_scale == pytest.approx(ppm)
    assert elem.trigger_view_update(ppm) is False


def test_a_zoomed_in_render_stays_under_the_pixel_budget(element):
    """
    At the largest zoom a 120 mm part asked for an 8192 x 8192 buffer
    (256 MB) per shape; twenty of them took the process past 30 GB.
    """
    s, elem, renders = element
    elem.data.set_size(120, 80)
    s.set_zoom(1e6)  # clamped to the pixel-density ceiling
    renders.clear()

    elem._start_update()
    elem._update_future.result(5)

    assert renders, "no render was started"
    width, height = renders[-1]
    assert width * height <= 4096 * 4096
    assert width >= 1 and height >= 1
    # and it is known to be below the screen's resolution, so a later
    # call for the same resolution does not render it again
    assert elem._rendered_view_scale < s.get_view_scale()[0]


def test_a_zoomed_in_render_is_no_larger_than_the_view(element):
    """
    A buffer larger than the canvas holds pixels nobody can see: at the
    largest zoom each shape took up to 4096 x 4096 (64 MB), and a few
    hundred zoom levels' worth of them took the process past 30 GB.
    """
    s, elem, renders = element
    elem.data.set_size(120, 80)
    s.set_zoom(1e6)
    renders.clear()

    elem._start_update()
    elem._update_future.result(5)

    width, height = renders[-1]
    assert width <= 800 and height <= 600
    assert max(width, height) >= 400  # not shrunk to nothing
    assert width / height == pytest.approx(120 / 80, rel=0.01)
