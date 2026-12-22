"""
Move layers and band tiles (canvas/move_layers.py, canvas/view_tiles.py):
a drag of the selection is composited from layers of tiles, one per run
of still or moving drawing in z-order, the moving ones shifted; a
rubber band from tiles of the content with its overlays drawn on top.
Either frame shows what drawing the canvas directly shows.
"""

from unittest.mock import MagicMock

import cairo
import numpy as np
import pytest
from gi.repository import Gdk, Gtk

from swiftcut.shared.util.render_budget import budget
from swiftcut.ui_gtk.canvas.element import CanvasElement
from swiftcut.ui_gtk.canvas.region import ElementRegion
from swiftcut.ui_gtk.canvas.shrinkwrap import ShrinkWrapGroup

pytestmark = pytest.mark.ui

WIDGET = (800, 600)
SCALE = 2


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


def _direct(surface) -> np.ndarray:
    """The same state drawn directly: a content change forces it."""
    surface.queue_draw()
    frame = _frame(surface)
    assert len(surface._view_tiles) == 0
    return frame


def _screen(surface, elem, local_x=0.5, local_y=0.5):
    to_screen = surface.view_transform @ elem.get_world_transform()
    return to_screen.transform_point(
        (local_x * elem.width, local_y * elem.height)
    )


def _press(surface, x, y):
    gesture = MagicMock()
    gesture.get_current_event.return_value = None
    gesture.get_button.return_value = Gdk.BUTTON_PRIMARY
    gesture.get_start_point.return_value = (True, x, y)
    surface._drag_gesture = gesture
    surface.on_button_press(gesture, 1, x, y)
    # No snapping: each step moves by whole pixels.
    surface._snap_override = True
    return gesture


def _select(surface, *elems):
    surface.root.unselect_all()
    for elem in elems:
        elem.selected = True
    surface._finalize_selection_state()


@pytest.fixture
def surface(world_surface_factory):
    """A WorldSurface on a scale-2 screen with three overlapping boxes:
    a still one, a moving one over it, a still one over that."""
    s = world_surface_factory(widget_w=WIDGET[0], widget_h=WIDGET[1])
    s.get_scale_factor = lambda: SCALE
    below = CanvasElement(30.0, 40.0, 50.0, 25.0, background=(1, 0, 0, 1))
    moving = CanvasElement(50.0, 45.0, 30.0, 30.0, background=(0, 0, 1, 0.7))
    above = CanvasElement(65.0, 50.0, 25.0, 40.0, background=(0, 1, 0, 0.6))
    for elem in (below, moving, above):
        s.add(elem)
    return s, below, moving, above


def _drag(surface, elem, steps, at=(0.25, 0.3)):
    """Presses on elem's body at a point of it (where nothing above it
    lies), drags it step by step, a frame after each; returns the
    gesture and the last frame."""
    gesture = _press(surface, *_screen(surface, elem, *at))
    assert surface._drag_target is elem
    assert surface._active_region == ElementRegion.BODY
    frames = []
    for dx, dy in steps:
        surface.on_mouse_drag(gesture, dx, dy)
        frames.append(_frame(surface))
    return gesture, frames[-1]


def test_a_drag_frame_comes_from_move_layers_and_matches(surface):
    s, _below, moving, _above = surface
    _select(s, moving)
    before = _frame(s)

    _gesture, layered = _drag(s, moving, [(6, 4), (12, 8), (23, -9)])

    # Still under it, the moving box, still over it, its frame on top.
    assert s._view_tiles.layer_count == 4
    assert s._move_offset != s._move_base  # shifted since drawn
    direct = _direct(s)
    assert np.abs(layered - direct).max() <= 2
    assert np.abs(layered - before).max() > 100  # it did move


def test_a_shape_moved_below_a_still_one_stays_below_it(surface):
    s, _below, moving, above = surface
    _select(s, moving)

    _gesture, layered = _drag(s, moving, [(4, 2), (8, 4), (14, 10)])

    assert s._view_tiles.layer_count == 4
    # Where the boxes overlap, the still one is composited over the
    # moving one, as drawn directly.
    x, y = _screen(s, above, 0.3, 0.2)
    px, py = round(x * SCALE), round(y * SCALE)
    direct = _direct(s)
    assert (
        np.abs(
            layered[py, px * 4 : px * 4 + 4] - direct[py, px * 4 : px * 4 + 4]
        ).max()
        <= 2
    )
    green_over_blue = direct[py, px * 4 : px * 4 + 4]
    assert green_over_blue[1] > green_over_blue[2] > 0
    assert np.abs(layered - direct).max() <= 2


def test_a_drag_step_is_no_new_content(surface):
    s, _below, moving, _above = surface
    _select(s, moving)
    gesture, _ = _drag(s, moving, [(6, 4), (12, 8)])
    version = s._content_version

    s.on_mouse_drag(gesture, 20, 12)

    assert s._content_version == version
    tiles = dict(s._view_tiles._layers[1])
    _frame(s)
    # Not drawn again: shifted.
    assert all(
        s._view_tiles._layers[1][ij] is texture
        for ij, texture in tiles.items()
    )


def test_layers_hold_their_bytes_in_the_render_budget(surface):
    s, _below, moving, _above = surface
    _select(s, moving)
    _drag(s, moving, [(6, 4), (12, 8)])
    key = s._view_tiles._budget_key

    tw, th = s._view_tiles._size
    composited = sum(
        s._view_tiles.textures(i) for i in range(s._view_tiles.layer_count)
    )
    assert key in budget
    assert budget.size_of(key) == composited * tw * th * SCALE * SCALE * 4
    # Clear tiles cost nothing: the moving box covers a few tiles only.
    assert s._view_tiles.textures(1) < len(s._view_tiles._layers[1])

    # Let go by the budget: the next frame draws them again, still right.
    budget.drop_where(lambda k: k == key)
    s.on_mouse_drag(s._drag_gesture, 18, 10)
    layered = _frame(s)
    assert key in budget
    assert np.abs(layered - _direct(s)).max() <= 2


def test_an_interleaved_selection_past_the_bound_draws_directly(
    world_surface_factory,
):
    s = world_surface_factory(widget_w=WIDGET[0], widget_h=WIDGET[1])
    s.get_scale_factor = lambda: SCALE
    boxes = [
        CanvasElement(
            20.0 + 8 * i,
            30.0 + 4 * i,
            20.0,
            20.0,
            background=(i / 9, 0.5, 1 - i / 9, 0.8),
        )
        for i in range(10)
    ]
    for box in boxes:
        s.add(box)
    selected = boxes[::2]  # every other: 5 runs of moving drawing
    _select(s, *selected)
    assert len(selected) > s.MAX_MOVING_RUNS

    _gesture, frame = _drag(
        s, selected[2], [(5, 3), (10, 6), (16, 9)], at=(0.2, 0.5)
    )

    assert len(s._view_tiles) == 0
    assert s._run_plan is not None and s._run_plan[1] is None
    assert np.abs(frame - _direct(s)).max() == 0


def test_two_interleaved_runs_are_layered(world_surface_factory):
    s = world_surface_factory(widget_w=WIDGET[0], widget_h=WIDGET[1])
    s.get_scale_factor = lambda: SCALE
    boxes = [
        CanvasElement(
            20.0 + 8 * i,
            30.0 + 4 * i,
            20.0,
            20.0,
            background=(i / 4, 0.5, 1 - i / 4, 0.8),
        )
        for i in range(5)
    ]
    for box in boxes:
        s.add(box)
    _select(s, boxes[1], boxes[3])

    _gesture, frame = _drag(
        s, boxes[3], [(5, 3), (10, 6), (16, 9)], at=(0.2, 0.5)
    )

    # still, moving, still, moving, still, then the frames.
    assert s._view_tiles.layer_count == 6
    assert np.abs(frame - _direct(s)).max() <= 2


def test_the_release_frame_is_drawn_directly_and_matches(surface):
    s, _below, moving, _above = surface
    _select(s, moving)
    gesture, _ = _drag(s, moving, [(6, 4), (12, 8), (23, -9)])

    s.on_drag_end(gesture, 23, -9)
    released = _frame(s)

    assert len(s._view_tiles) == 0
    assert not s._move_layered
    assert np.abs(released - _direct(s)).max() == 0


def test_a_zoom_mid_drag_draws_the_layers_anew(surface):
    s, _below, moving, _above = surface
    _select(s, moving)
    gesture, _ = _drag(s, moving, [(6, 4), (12, 8)])

    s._zoom_about_point_live(400.0, 300.0, s.zoom_level * 1.3)
    s.on_mouse_drag(gesture, 20, 10)
    s._on_pinned_labels_due()  # the view is at rest
    frame = _frame(s)

    assert s._move_base == s._move_offset
    assert np.abs(frame - _direct(s)).max() <= 2


def test_a_rubber_band_reuses_the_content_tiles(surface):
    s, below, _moving, above = surface
    _select(s)
    x0, y0 = 10.0, 10.0
    gesture = _press(s, x0, y0)
    assert s._framing_selection
    _frame(s)
    x1, y1 = _screen(s, below, 0.5, 0.5)
    s.on_mouse_drag(gesture, (x1 - x0) / 2, (y1 - y0) / 2)
    _frame(s)
    tiles = dict(s._view_tiles._tiles)
    version = s._content_version
    assert tiles

    s.on_mouse_drag(gesture, x1 - x0, y1 - y0)
    band = _frame(s)

    assert below.selected and not above.selected
    assert s._content_version == version
    assert all(s._view_tiles._tiles[ij] is t for ij, t in tiles.items())
    assert np.abs(band - _direct(s)).max() <= 2


def test_a_rubber_band_over_a_group_redraws_its_box(world_surface_factory):
    """A group draws its box while unselected: that is content."""
    s = world_surface_factory(widget_w=WIDGET[0], widget_h=WIDGET[1])
    s.get_scale_factor = lambda: SCALE
    group = ShrinkWrapGroup()
    s.add(group)
    group.add(CanvasElement(60.0, 50.0, 30.0, 20.0, background=(0, 0, 1, 1)))
    group.update_bounds()
    gesture = _press(s, 10.0, 10.0)
    _frame(s)
    s.on_mouse_drag(gesture, 5, 5)
    _frame(s)

    x1, y1 = _screen(s, group, 0.5, 0.5)
    s.on_mouse_drag(gesture, x1 - 10.0, y1 - 10.0)
    band = _frame(s)

    assert group.selected
    assert np.abs(band - _direct(s)).max() <= 2


def test_a_still_shape_selected_mid_drag_draws_directly(surface):
    """Its frame would not move with the layers: no plan for it."""
    s, below, moving, _above = surface
    _select(s, moving)
    gesture, _ = _drag(s, moving, [(6, 4), (12, 8)])

    below.selected = True
    s._sync_selection_state()
    s.on_mouse_drag(gesture, 20, 12)
    frame = _frame(s)

    assert len(s._view_tiles) == 0
    assert np.abs(frame - _direct(s)).max() == 0


def test_a_layered_group_move_sets_the_transforms_apply_move_sets(
    world_surface_factory,
):
    def drag(layered: bool):
        s = world_surface_factory(widget_w=WIDGET[0], widget_h=WIDGET[1])
        s.get_scale_factor = lambda: SCALE
        boxes = [
            CanvasElement(
                20.0 + 30 * i, 30.0, 20.0, 20.0, background=(1, 0, 0, 1)
            )
            for i in range(3)
        ]
        for box in boxes:
            s.add(box)
        if not layered:
            s.layered_frames_allowed = lambda: False
        _select(s, boxes[0], boxes[2])
        gesture = _press(s, *_screen(s, boxes[0]))
        for dx, dy in [(5, 3), (11, 7), (17, -4)]:
            s.on_mouse_drag(gesture, dx, dy)
        assert s._move_layered is layered
        return [b.transform.for_cairo() for b in boxes], [
            b.dirty for b in boxes
        ]

    assert drag(True) == drag(False)


def test_elements_taken_away_after_a_drag_and_a_band_are_freed(
    world_surface_factory,
):
    """
    Fable review: the overlay walk and the rubber band's hit boxes kept
    strong lists of every element until the next drag or band, so after
    File > New or Open the old document's elements (and their models'
    caches) stayed reachable. The content changing lets them go.
    """
    import gc
    import weakref

    s = world_surface_factory(widget_w=WIDGET[0], widget_h=WIDGET[1])
    s.get_scale_factor = lambda: SCALE
    elems = [
        CanvasElement(30.0, 40.0, 50.0, 25.0, background=(1, 0, 0, 1)),
        CanvasElement(50.0, 45.0, 30.0, 30.0, background=(0, 0, 1, 0.7)),
        CanvasElement(65.0, 50.0, 25.0, 40.0, background=(0, 1, 0, 0.6)),
    ]
    for elem in elems:
        s.add(elem)
    _select(s, elems[1])
    gesture, _last = _drag(s, elems[1], [(6, 4), (12, 8)])
    s.on_drag_end(gesture, 12, 8)
    _frame(s)
    _select(s)
    band = _press(s, 10.0, 10.0)
    s.on_mouse_drag(band, 40.0, 40.0)
    _frame(s)
    s.on_drag_end(band, 40.0, 40.0)
    _frame(s)
    refs = [weakref.ref(e) for e in elems]

    for elem in elems:
        elem.remove()
    del elem, elems, gesture, band, _last
    _frame(s)
    gc.collect()

    assert [r() for r in refs] == [None, None, None]
