"""
After Add Cardinal Tabs on every shape, every canvas frame drew 4N tab
handles, and each worked its transform out again: the view scale (an
axis layout), a matrix inversion, and a set_transform that marked its
parent dirty and asked for another draw (pan frames of 200 ms at 1000
shapes, 600 ms at 3000). A frame like the last one now reuses every
transform; a handle outside the area being drawn is not drawn.
"""

from typing import Any, cast

import cairo
import pytest
from gi.repository import Gdk
from raygeo.geo import Matrix

from swiftcut.core.tab import Tab
from swiftcut.ui_gtk.canvas.element import CanvasElement
from swiftcut.ui_gtk.canvas2d.elements.tab_handle import TabHandleElement

pytestmark = pytest.mark.ui


class _Clock:
    frame = 1

    def get_frame_counter(self):
        return self.frame


class _Style:
    def lookup_color(self, name):
        return True, Gdk.RGBA(red=0.2, green=0.4, blue=0.8, alpha=0.7)


class _Canvas:
    """What a tab handle asks of the work surface while drawn."""

    def __init__(self):
        self.clock = _Clock()
        self.zoom = (4.0, 4.0)
        self.view_transform = Matrix.identity()
        self.cull_box: tuple[float, float, float, float] | None = None
        self.draws = 0
        self.scale_reads = 0

    def get_frame_clock(self):
        return self.clock

    def get_style_context(self):
        return _Style()

    def get_view_scale(self):
        self.scale_reads += 1
        return self.zoom

    def queue_draw(self):
        self.draws += 1

    def next_frame(self):
        self.clock.frame += 1

    def set_zoom(self, zoom):
        """As the work surface zooms: a new view transform."""
        self.zoom = zoom
        self.view_transform = Matrix.scale(*zoom)


def _scene(count=4):
    canvas = _Canvas()
    group = CanvasElement(0, 0, 1, 1, clip=False)
    shape = CanvasElement(0, 0, 1, 1, clip=False)
    shape.set_transform(Matrix.translation(10, 20) @ Matrix.scale(30, 15))
    shape.parent = group
    group.children.append(shape)
    handles = []
    for i in range(count):
        handle = TabHandleElement(
            tab_data=Tab(width=2.0, segment_index=0, pos=0.5),
            parent=cast(Any, shape),
        )
        handle._local_pos_norm = (i / count, 0.0)
        handle._local_tangent_norm = (1.0, 0.0)
        shape.children.append(handle)
        handles.append(handle)
    for element in (group, shape, *handles):
        element.canvas = cast(Any, canvas)
    return canvas, group, shape, handles


def _frame(canvas, handles):
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 64, 64)
    ctx = cairo.Context(surface)
    canvas.next_frame()
    for handle in handles:
        handle.render(ctx)


def _fresh(handle) -> tuple:
    """The transform worked out from nothing, as the old code did."""
    other = TabHandleElement(tab_data=handle.data, parent=handle.parent)
    other.canvas = handle.canvas
    other._local_pos_norm = handle._local_pos_norm
    other._local_tangent_norm = handle._local_tangent_norm
    other.update_transform()
    return tuple(other.transform.for_cairo())


def test_a_frame_like_the_last_reuses_every_transform():
    canvas, _group, shape, handles = _scene()
    _frame(canvas, handles)
    world = shape.get_world_transform()
    canvas.draws = 0
    canvas.scale_reads = 0

    _frame(canvas, handles)

    # No transform set again, so no draw asked for from inside a draw
    # and no parent marked dirty; the view scale read once per frame.
    assert canvas.draws == 0
    assert shape.get_world_transform() is world
    assert canvas.scale_reads == 1


@pytest.mark.parametrize(
    "change",
    ["zoom", "shape moved", "group turned", "tab moved", "set outside"],
)
def test_a_changed_input_works_the_transform_out_again(change):
    canvas, group, shape, handles = _scene()
    _frame(canvas, handles)
    if change == "zoom":
        canvas.set_zoom((9.0, 9.0))
    elif change == "shape moved":
        shape.set_transform(Matrix.translation(14, 2) @ Matrix.scale(30, 15))
    elif change == "group turned":
        group.set_transform(Matrix.rotation(30.0))
    elif change == "tab moved":
        handles[1]._local_pos_norm = (0.3, 0.7)
        handles[1]._local_tangent_norm = (0.0, 1.0)
    else:
        handles[2].set_transform(Matrix.translation(1, 1))

    _frame(canvas, handles)

    for handle in handles:
        assert tuple(handle.transform.for_cairo()) == _fresh(handle)


def test_a_zoom_reads_the_scale_once_for_all_handles():
    """WorkSurface works every handle out on a zoom; the frame after
    sets none again."""
    canvas, _group, _shape, handles = _scene()
    _frame(canvas, handles)
    canvas.set_zoom((7.0, 7.0))
    canvas.scale_reads = 0

    for handle in handles:
        handle.update_transform()

    assert canvas.scale_reads == 1
    canvas.draws = 0
    _frame(canvas, handles)
    assert canvas.draws == 0
    for handle in handles:
        assert tuple(handle.transform.for_cairo()) == _fresh(handle)


def test_a_handle_outside_the_drawn_area_is_not_drawn(monkeypatch):
    canvas, _group, _shape, handles = _scene()
    drawn = []
    monkeypatch.setattr(
        TabHandleElement, "draw", lambda self, ctx: drawn.append(self)
    )
    # Handle i sits at x = 10 + 30 * i / 4 mm, y = 20 mm; at 4 px/mm it
    # reaches about 3.5 mm around its centre.
    canvas.cull_box = (0.0, 0.0, 19.0, 40.0)

    _frame(canvas, handles)

    assert drawn == handles[:2]


def test_a_hidden_handle_works_nothing_out():
    canvas, _group, _shape, handles = _scene()
    for handle in handles:
        handle.set_visible(False)
    canvas.draws = 0
    canvas.scale_reads = 0

    _frame(canvas, handles)

    assert canvas.draws == 0
    assert canvas.scale_reads == 0
