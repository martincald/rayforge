"""
View tiles: a frame asked for by a moved view only is composited from
textures (canvas/view_tiles.py), and shows what drawing the canvas
directly shows. Anything else redrawn draws directly.
"""

import cairo
import numpy as np
import pytest
from gi.repository import GLib, Gtk

from swiftcut.ui_gtk.canvas.element import CanvasElement

pytestmark = pytest.mark.ui

WIDGET = (800, 600)
SCALE = 2


@pytest.fixture
def surface(world_surface_factory):
    """A WorldSurface on a scale-2 screen, with something on it."""
    s = world_surface_factory(widget_w=WIDGET[0], widget_h=WIDGET[1])
    s.get_scale_factor = lambda: SCALE
    s.add(CanvasElement(30.0, 40.0, 50.0, 25.0, background=(1, 0, 0, 1)))
    s.add(CanvasElement(120.0, 20.0, 10.0, 90.0, background=(0, 0, 1, 0.5)))
    return s


def _frame(surface) -> np.ndarray:
    """
    One frame of the surface, as device pixels (RGBA rows), drawn as
    GTK's cairo renderer draws it on a scale-2 display: the snapshot
    taken in widget pixels, played onto a device-scaled target.
    """
    snapshot = Gtk.Snapshot.new()
    surface.do_snapshot(snapshot)
    node = snapshot.to_node()
    width, height = WIDGET[0] * SCALE, WIDGET[1] * SCALE
    image = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    image.set_device_scale(SCALE, SCALE)
    if node is not None:
        node.draw(cairo.Context(image))
    image.flush()
    rows = np.frombuffer(image.get_data(), np.uint8).reshape(
        height, image.get_stride()
    )
    bgra = rows[:, : width * 4].reshape(height, width, 4)
    return bgra[..., [2, 1, 0, 3]].reshape(height, width * 4).astype(int)


class _Label(CanvasElement):
    """Text, as axis labels are drawn: at a size in widget pixels."""

    def draw(self, ctx):
        super().draw(ctx)
        ctx.save()
        corners = (
            ctx.user_to_device(0.0, 0.0),
            ctx.user_to_device(self.width, self.height),
        )
        x = min(c[0] for c in corners)
        y = min(c[1] for c in corners)
        ctx.identity_matrix()
        ctx.set_source_rgb(1, 1, 1)
        ctx.set_font_size(12)
        for i, text in enumerate(("800", "1200", "60", "4000")):
            ctx.move_to(round(x) + 4, round(y) + 16 * (i + 1))
            ctx.show_text(text)
        ctx.restore()


@pytest.mark.xfail(
    strict=True,
    reason="pan and zoom tiles draw straight onto device pixels, so text "
    "is laid out at twice the widget's size and sits a pixel or two off "
    "a direct frame (as before the drag work; recorded tiles, as the "
    "drag and band frames use, would fix it but change the shots)",
)
def test_a_panned_frame_draws_text_as_a_direct_frame(surface):
    surface.add(_Label(60.0, 70.0, 40.0, 40.0))
    _frame(surface)
    surface._pan_by_scroll_delta(37.0, -23.0)

    tiled = _frame(surface)
    assert len(surface._view_tiles) > 0
    surface.queue_draw()
    direct = _frame(surface)
    assert len(surface._view_tiles) == 0
    assert np.abs(tiled - direct).max() <= 2


def test_a_panned_frame_is_composited_from_tiles_and_matches(surface):
    _frame(surface)  # the frame before the pan, drawn directly
    surface._pan_by_scroll_delta(37.0, -23.0)
    surface._on_pinned_labels_due()  # the view is at rest

    tiled = _frame(surface)
    assert len(surface._view_tiles) > 0

    surface.queue_draw()  # anything else: drawn directly
    direct = _frame(surface)
    assert len(surface._view_tiles) == 0

    assert np.abs(tiled - direct).max() <= 2


def test_a_second_pan_reuses_the_tiles(surface):
    _frame(surface)
    surface._pan_by_scroll_delta(10.0, 0.0)
    _frame(surface)
    tiles = dict(surface._view_tiles._tiles)

    surface._pan_by_scroll_delta(10.0, 0.0)
    _frame(surface)

    assert all(
        surface._view_tiles._tiles[ij] is texture
        for ij, texture in tiles.items()
        if ij in surface._view_tiles._tiles
    )


def test_a_content_change_with_the_pan_draws_directly(surface):
    _frame(surface)
    surface._pan_by_scroll_delta(10.0, 0.0)
    surface.root.children[-1].set_visible(False)

    _frame(surface)

    assert len(surface._view_tiles) == 0


def test_a_zoom_scales_the_tiles_then_settles_sharp(surface):
    _frame(surface)
    # The first moved frame draws its tiles at its own view: sharp.
    surface._zoom_about_point_live(400.0, 300.0, surface.zoom_level * 1.2)
    _frame(surface)
    assert surface._view_settle_id is None

    # The next shows them scaled, and asks for a sharp frame at rest.
    surface._zoom_about_point_live(400.0, 300.0, surface.zoom_level * 1.2)
    _frame(surface)
    assert len(surface._view_tiles) > 0
    assert surface._view_settle_id is not None

    surface._on_view_settled()
    _frame(surface)
    assert len(surface._view_tiles) == 0


def _zoomed_in(surface):
    """The bed's edges, where the axis labels stand, are out of view."""
    surface.set_zoom(4.0)
    surface.set_pan(60.0, 40.0)
    surface.queue_draw()
    return _frame(surface)


def _changed(one, other):
    """The device pixels that differ: (rows, columns)."""
    differ = np.abs(one - other).reshape(one.shape[0], -1, 4).max(axis=2) > 2
    rows, columns = np.nonzero(differ)
    return rows, columns


#: The strips of the pinned labels along the bottom and the left edge,
#: in device pixels: a row of digits, and four digits.
ROW, COLUMN = 14 * SCALE, 40 * SCALE


def test_labels_pinned_to_the_edge_stay_out_of_the_tiles(surface):
    _zoomed_in(surface)
    # Far enough to bring a new row and a new column of tiles into view.
    for _ in range(3):
        surface._pan_by_scroll_delta(-90.0, -110.0)
        moving = _frame(surface)
    assert len(surface._view_tiles) > 0

    surface.queue_draw()
    direct = _frame(surface)

    # A moving frame leaves them out, and shows none of them elsewhere.
    rows, columns = _changed(moving, direct)
    assert len(rows) > 0
    bottom = WIDGET[1] * SCALE - ROW
    assert ((rows >= bottom) | (columns < COLUMN)).all()


def test_labels_pinned_to_the_edge_are_back_at_rest(surface):
    _zoomed_in(surface)
    surface._pan_by_scroll_delta(-90.0, -110.0)
    _frame(surface)
    assert surface._pinned_labels_id is not None

    GLib.source_remove(surface._pinned_labels_id)
    surface._on_pinned_labels_due()
    rested = _frame(surface)
    assert len(surface._view_tiles) > 0  # composited, not drawn again

    surface.queue_draw()
    rows, _columns = _changed(rested, _frame(surface))
    assert len(rows) == 0


def test_a_number_cut_by_the_canvas_edge_is_whole_at_rest(surface):
    _zoomed_in(surface)
    # The bed's left edge a little inside the canvas's.
    left = surface.view_transform.transform_point((0.0, 0.0))[0]
    surface._pan_by_scroll_delta(left - 14.0, 0.0)
    surface._on_pinned_labels_due()
    rested = _frame(surface)
    assert len(surface._view_tiles) > 0

    surface.queue_draw()
    rows, _columns = _changed(rested, _frame(surface))
    assert len(rows) == 0


def test_a_pan_that_resumes_before_the_frame_shows_no_pinned_labels(
    surface, monkeypatch
):
    _zoomed_in(surface)
    surface._pan_by_scroll_delta(-90.0, -110.0)
    _frame(surface)
    surface._on_pinned_labels_due()  # asks for the frame at rest ...
    surface._pan_by_scroll_delta(-9.0, -11.0)  # ... and the pan goes on

    drawn = []
    monkeypatch.setattr(
        surface, "_draw_pinned_labels", lambda *args: drawn.append(args)
    )
    _frame(surface)
    assert drawn == []
    assert surface._pinned_labels_id is not None


def test_edit_mode_never_uses_tiles(surface):
    _frame(surface)
    surface.edit_context = surface.root.children[-1]
    surface._pan_by_scroll_delta(10.0, 0.0)

    _frame(surface)

    assert len(surface._view_tiles) == 0
