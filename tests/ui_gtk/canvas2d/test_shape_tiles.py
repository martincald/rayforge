"""
A shape zoomed in past the view is drawn as tiles of the part in view,
at the device's resolution, none larger than a tile; a tile not there
yet shows a coarser one; when the tiles of a frame would not fit the
render budget they are drawn a level coarser, and settle.

Before, such a shape had one buffer of up to 4096 x 4096 px, the whole
shape, and its ops one bitmap of up to 16 Mpx.
"""

import time
from pathlib import Path

import cairo
import numpy as np
import pytest
from gi.repository import GLib, Gtk
from raygeo.geo import Geometry
from raygeo.ops import Ops

from swiftcut.core.source_asset import SourceAsset
from swiftcut.core.source_asset_segment import SourceAssetSegment
from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.editor import DocEditor
from swiftcut.image import SVG_RENDERER
from swiftcut.machine.models.machine import Machine
from swiftcut.pipeline.artifact import RenderContext, WorkPieceArtifact
from swiftcut.pipeline.view.view_compute import (
    render_workpiece_view_in_process,
)
from swiftcut.shared.util.render_budget import budget
from swiftcut.ui_gtk.canvas2d.elements import tiles as tiles_module
from swiftcut.ui_gtk.canvas2d.elements.tiles import TILE_PX, TilePlan
from swiftcut.ui_gtk.canvas2d.elements.workpiece import (
    WorkPieceElement,
    _render_ops_tile,
)
from swiftcut.ui_gtk.canvas2d.surface import WorkSurface

pytestmark = pytest.mark.ui

SVG = b"""<svg width="40mm" height="30mm" viewBox="0 0 40 30"
xmlns="http://www.w3.org/2000/svg">
<rect x="2" y="2" width="36" height="26" fill="none" stroke="black"
stroke-width="0.6"/>
<circle cx="14" cy="15" r="7" fill="#c03020"/>
<path d="M24 6 L36 24 L24 24 Z" fill="#2050c0"/></svg>"""

WIDTH, HEIGHT = 800, 600


@pytest.fixture
def scene(ui_context_initializer, ui_task_mgr):
    """A 200 x 200 mm bed in an 800 x 600 canvas; add(pos) puts a
    40 x 30 mm workpiece rendered from an SVG there."""
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    layer = editor.doc.active_layer
    assert layer.workflow is not None
    layer.workflow.set_steps([])
    machine = Machine(ui_context_initializer)
    machine.set_axis_extents(200, 200)
    s = WorkSurface(editor, Gtk.Window(), machine)
    s.get_width = lambda: WIDTH
    s.get_height = lambda: HEIGHT
    s._rebuild_view_transform()
    source = SourceAsset(
        Path("t.svg"), original_data=SVG, renderer=SVG_RENDERER
    )
    editor.doc.add_asset(source)

    def add(pos):
        wp = WorkPiece(name="t.svg")
        wp.source_segment = SourceAssetSegment(
            source_asset_uid=source.uid,
            pristine_geometry=Geometry(),
            vectorization_spec=PassthroughSpec(),
        )
        wp.set_size(40.0, 30.0)
        wp.pos = pos
        layer.add_child(wp)
        s.update_from_doc()
        return wp, s.find_by_data(wp)

    yield editor, s, add
    budget.reset_limit()
    editor.cleanup()


def _frame(s):
    """A frame as GTK has the widget draw it (snapshot)."""
    snapshot = Gtk.Snapshot.new()
    s._snapshot(snapshot)
    snapshot.to_node()


def _busy(s) -> bool:
    for elem in s.find_by_type(WorkPieceElement):
        future = elem._update_future
        if (
            elem._debounce_timer_id is not None
            or (future is not None and not future.done())
            or elem._base_tiles._pending
            or elem._ops_tiles._pending
        ):
            return True
    return False


def _settle(s, seconds=20.0):
    """Frames and the main loop until nothing renders any more."""
    deadline = time.monotonic() + seconds
    quiet = 0
    while time.monotonic() < deadline and quiet < 3:
        _frame(s)
        busy = False
        context = GLib.MainContext.default()
        while context.iteration(False):
            busy = True
        busy = busy or _busy(s)
        quiet = 0 if busy else quiet + 1
        time.sleep(0.02)
    assert quiet >= 3, "the canvas never settled"


def _center_on(s, x, y):
    """Pans world point (x, y) to the canvas centre."""
    for _ in range(6):
        sx, sy = s.view_transform.transform_point((x, y))
        dx, dy = sx - WIDTH / 2, sy - HEIGHT / 2
        if abs(dx) < 2 and abs(dy) < 2:
            return
        s._pan_by_scroll_delta(dx, dy)


def _zoom_on(s, elem, local_x, local_y, zoom):
    s.set_zoom(zoom)
    x, y = elem.get_world_transform().transform_point((local_x, local_y))
    _center_on(s, x, y)
    ppm = s.get_view_scale()[0]
    elem.trigger_view_update(ppm)


def _screen_width(s, elem) -> float:
    """How many pixels wide the view shows the shape."""
    return (s.view_transform @ elem.get_world_transform()).get_abs_scale()[0]


def _tile_keys(uid):
    return [
        k
        for k in budget._entries
        if isinstance(k, tuple) and k[0] == "tile" and k[1] == uid
    ]


def test_zoomed_in_a_shape_is_drawn_as_tiles_no_larger_than_one(scene):
    _editor, s, add = scene
    wp, elem = add((80.0, 80.0))
    _settle(s)
    _zoom_on(s, elem, 0.4, 0.6, 1e6)
    _settle(s)

    assert _screen_width(s, elem) > 4 * WIDTH
    exact, coarser, missing = elem._base_tiles.drawn
    assert exact > 0
    assert (coarser, missing) == (0, 0)
    for surface, _x, _y in elem._base_tiles._tiles.values():
        if surface is not None:
            assert surface.get_width() <= TILE_PX
            assert surface.get_height() <= TILE_PX
    assert elem.surface.get_width() <= WIDTH
    assert elem.surface.get_height() <= HEIGHT
    assert len(_tile_keys(wp.uid)) == len(elem._base_tiles)
    assert budget.total_bytes <= budget.limit_bytes


def _draw_element(s, elem) -> np.ndarray:
    image = cairo.ImageSurface(cairo.FORMAT_ARGB32, WIDTH, HEIGHT)
    ctx = cairo.Context(image)
    ctx.transform(cairo.Matrix(*s.view_transform.for_cairo()))
    elem.render(ctx)
    image.flush()
    return np.ndarray(
        (HEIGHT, WIDTH, 4), dtype=np.uint8, buffer=image.get_data()
    ).copy()


def test_the_tiles_draw_the_picture_a_whole_render_draws(scene, monkeypatch):
    _editor, s, add = scene
    wp, elem = add((80.0, 80.0))
    _settle(s)
    zoom = 1.0
    while _screen_width(s, elem) < 1.3 * WIDTH:
        zoom *= 1.25
        _zoom_on(s, elem, 0.5, 0.5, zoom)
    _settle(s)
    assert elem._base_tiles.drawn[0] > 0
    tiled = _draw_element(s, elem)

    # The same frame from one render of the whole shape at the tiles'
    # resolution, drawn as a whole buffer.
    level = max(key[1] for key in elem._base_tiles._tiles)
    tile_ppm = 2.0**level
    whole = wp.render_to_pixels(round(40 * tile_ppm), round(30 * tile_ppm))
    monkeypatch.setattr(elem, "_draw_base_tiles", lambda *a: False)
    elem.surface = whole
    reference = _draw_element(s, elem)

    assert tiled[..., 3].sum() > 0
    diff = np.abs(tiled.astype(int) - reference.astype(int)).max(axis=2)
    assert (diff > 48).mean() < 0.003, (diff > 48).mean()
    assert diff.mean() < 1.5, diff.mean()


def test_a_tile_not_there_yet_shows_a_coarser_one_then_the_exact(scene):
    _editor, s, add = scene
    _wp, elem = add((80.0, 80.0))
    _settle(s)
    zoom = 1.0
    while _screen_width(s, elem) < 1.5 * WIDTH:
        zoom *= 1.25
        _zoom_on(s, elem, 0.5, 0.5, zoom)
    _settle(s)
    assert elem._base_tiles.drawn[0] > 0

    _zoom_on(s, elem, 0.5, 0.5, zoom * 2.0)
    _frame(s)
    exact, coarser, missing = elem._base_tiles.drawn
    assert coarser > 0
    assert missing == 0

    _settle(s)
    exact, coarser, missing = elem._base_tiles.drawn
    assert exact > 0
    assert (coarser, missing) == (0, 0)


def test_tiles_drawn_a_level_coarser_when_they_would_not_fit(
    scene, monkeypatch
):
    """Four shapes meeting at the centre, each larger than the view:
    with a budget too small for their tiles, the canvas draws them
    coarser until they fit, and then renders nothing more."""
    _editor, s, add = scene
    elems = [
        add((x, y))[1] for x, y in ((60, 60), (100, 60), (60, 90), (100, 90))
    ]
    _settle(s)
    zoom = 1.0
    while _screen_width(s, elems[0]) < 3 * WIDTH:
        zoom *= 1.25
        _zoom_on(s, elems[0], 1.0, 1.0, zoom)
    for elem in elems:
        elem.trigger_view_update(s.get_view_scale()[0])
    _settle(s)
    assert s.tile_coarsen == 0
    demand = s.tile_demand
    assert demand > 0

    budget.set_limit(demand)
    _settle(s)
    assert s.tile_coarsen > 0
    assert s.tile_demand <= s.TILE_DEMAND_HIGH * budget.limit_bytes

    submits = []
    original = tiles_module.TileLayer._submit

    def counting(self, *args):
        submits.append(args[0])
        return original(self, *args)

    monkeypatch.setattr(tiles_module.TileLayer, "_submit", counting)
    for _ in range(10):
        _frame(s)
        context = GLib.MainContext.default()
        while context.iteration(False):
            pass
    assert submits == []
    assert budget.total_bytes <= budget.limit_bytes


def test_the_level_holds_when_coarser_needs_no_tiles(scene):
    """Four shapes a little larger than the view, their tiles more than
    fit: one level coarser their whole buffers are as sharp as tiles and
    none are needed. The canvas must not go back to the finer level
    (which goes coarser again) frame after frame, while the zoom holds."""
    _editor, s, add = scene
    elems = [
        add((x, y))[1] for x, y in ((60, 60), (100, 60), (60, 90), (100, 90))
    ]
    _settle(s)
    zoom = 1.0
    while not 21 * 40 < _screen_width(s, elems[0]) <= 31 * 40:
        zoom *= 1.03
        _zoom_on(s, elems[0], 1.0, 1.0, zoom)
    for elem in elems:
        elem.trigger_view_update(s.get_view_scale()[0])
    _settle(s)
    assert s.tile_coarsen == 0
    assert all(e._base_tiles.drawn[0] > 0 for e in elems)

    share = s.tile_demand / budget.limit_bytes
    s.TILE_DEMAND_HIGH = share / 2
    s.TILE_DEMAND_LOW = share / 8
    levels = []
    for _ in range(20):
        _frame(s)
        context = GLib.MainContext.default()
        while context.iteration(False):
            pass
        levels.append(s.tile_coarsen)
    assert levels[-10:] == [1] * 10, levels


def test_the_level_goes_finer_again_where_it_fits(scene):
    """At one zoom: over four stacked shapes the tiles do not fit and
    are drawn a level coarser; panned to a shape alone, where the finer
    level fits, they are drawn at it again."""
    _editor, s, add = scene
    stack = [add((40.0, 40.0))[1] for _ in range(4)]
    _wp, alone = add((140.0, 140.0))
    _settle(s)
    zoom = 1.0
    while not 21 * 40 < _screen_width(s, alone) <= 31 * 40:
        zoom *= 1.03
        _zoom_on(s, alone, 0.5, 0.5, zoom)
    for elem in stack + [alone]:
        elem.trigger_view_update(s.get_view_scale()[0])
    _settle(s)
    one = s.tile_demand
    assert one > 0 and s.tile_coarsen == 0
    s.TILE_DEMAND_HIGH = 3 * one / budget.limit_bytes
    s.TILE_DEMAND_LOW = 2 * one / budget.limit_bytes

    _center_on(s, *stack[0].get_world_transform().transform_point((0.5, 0.5)))
    _settle(s)
    assert s.tile_coarsen == 1

    _center_on(s, *alone.get_world_transform().transform_point((0.5, 0.5)))
    _settle(s)
    assert s.tile_coarsen == 0


def test_a_tile_slot_freed_draws_a_waiting_canvas(scene, monkeypatch):
    """With every tile render slot taken, a canvas whose tiles wait is
    drawn again when a slot frees, even when what held it was dropped
    (its shape changed): else it shows the coarse picture until
    something else redraws it."""
    import threading

    monkeypatch.setattr(tiles_module, "MAX_PENDING_TILES", 3)
    _editor, s, add = scene
    _wp, elem = add((80.0, 80.0))
    _settle(s)
    _zoom_on(s, elem, 0.5, 0.5, 1e6)
    gate = threading.Event()
    render = elem._base_tiles._render

    def held(plan, rect, job):
        gate.wait(10)
        return render(plan, rect, job)

    elem._base_tiles._render = held
    _frame(s)
    assert len(tiles_module._in_flight) == 3
    elem._base_tiles.invalidate()
    draws = []
    monkeypatch.setattr(s, "queue_draw", lambda: draws.append(1))
    monkeypatch.setattr(s, "queue_draw_coalesced", lambda: draws.append(1))
    gate.set()
    deadline = time.monotonic() + 10
    context = GLib.MainContext.default()
    while tiles_module._in_flight and time.monotonic() < deadline:
        context.iteration(False)
        time.sleep(0.01)
    assert not tiles_module._in_flight
    assert draws


def test_tile_renders_in_flight_are_bounded(scene, monkeypatch):
    """However many tiles a frame needs, only so many renders are out
    at once; the rest follow as those arrive, and the drawing settles."""
    monkeypatch.setattr(tiles_module, "MAX_PENDING_TILES", 3)
    _editor, s, add = scene
    _wp, elem = add((80.0, 80.0))
    _settle(s)
    _zoom_on(s, elem, 0.5, 0.5, 1e6)
    _frame(s)
    assert 0 < len(tiles_module._in_flight) <= 3
    _settle(s)
    exact, coarser, missing = elem._base_tiles.drawn
    assert exact > 3
    assert (coarser, missing) == (0, 0)
    assert not tiles_module._in_flight


def test_a_drop_in_another_thread_changes_the_element_on_the_main_one(
    scene,
):
    """The budget lets go of a render in the thread that evicts; the
    element drawn on the main thread is changed only there."""
    import threading

    _editor, s, add = scene
    _wp, elem = add((80.0, 80.0))
    _settle(s)
    assert elem.surface is not None
    worker = threading.Thread(target=budget.set_limit, args=(0,))
    worker.start()
    worker.join()
    assert elem.surface is not None
    # Frames keep the main loop from being idle: what was dropped is
    # still freed at once.
    busy = GLib.idle_add(lambda: True, priority=GLib.PRIORITY_HIGH_IDLE)
    try:
        context = GLib.MainContext.default()
        for _ in range(5):
            context.iteration(False)
    finally:
        GLib.source_remove(busy)
    assert elem.surface is None


def test_tiles_leave_the_budget_with_their_shape(scene):
    editor, s, add = scene
    wp, elem = add((80.0, 80.0))
    _settle(s)
    _zoom_on(s, elem, 0.5, 0.5, 1e6)
    _settle(s)
    assert _tile_keys(wp.uid)

    editor.doc.active_layer.remove_child(wp)
    s.update_from_doc()
    _settle(s)
    assert _tile_keys(wp.uid) == []


def _artifact():
    ops = Ops()
    ops.set_power(1.0)
    ops.move_to(5.0, 5.0, 0.0)
    ops.line_to(15.0, 5.0, 0.0)
    ops.line_to(15.0, 15.0, 0.0)
    ops.line_to(5.0, 12.0, 0.0)
    ops.line_to(5.0, 5.0, 0.0)
    return WorkPieceArtifact(
        ops=ops,
        is_scalable=True,
        generation_size=(20.0, 20.0),
        generation_id=0,
    )


@pytest.mark.parametrize("grown", [1.0, 2.0])
def test_an_ops_tile_is_its_part_of_the_whole_view(grown):
    """An ops tile holds what the whole view holds at its place, also
    for a shape grown since its ops were made."""
    from swiftcut.core.color import ColorSet

    lut = np.zeros((256, 4), dtype=np.float32)
    lut[:, 0] = np.linspace(0, 1, 256)
    lut[:, 3] = 1.0
    colors = ColorSet(_data={"cut": lut, "engrave": lut})
    artifact = _artifact()
    ppm = 8.0
    context = RenderContext(
        pixels_per_mm=(ppm * grown, ppm * grown),
        show_travel_moves=False,
        margin_px=0,
        color_set_dict=colors.to_dict(),
    )
    bitmap, bbox, _size = render_workpiece_view_in_process(artifact, context)
    # The whole view's pixel (c, r) is at mm (x + c / ppm, top - r / ppm)
    # of the artifact, which the grown shape shows at grown times that.
    x, y, _w, h = bbox
    top = y + h
    world = (20.0 * grown, 20.0 * grown)
    plan = TilePlan(3, ppm, (world[0] * ppm, world[1] * ppm), (0, 0, 1, 1))
    # The tile whose corner is the whole view's pixel (8, 4).
    tx = round(x * grown * ppm) + 8
    ty = round((world[1] - top * grown) * ppm) + 4
    job = (None, context, world, [(artifact, None, None)])
    tile = _render_ops_tile(plan, (tx, ty, 48, 40), job)

    assert tile is not None
    tile.flush()
    got = np.ndarray(
        (40, tile.get_stride() // 4, 4),
        dtype=np.uint8,
        buffer=tile.get_data(),
    )[:, :48]
    want = bitmap[4:44, 8:56]
    assert want.any()
    assert np.array_equal(got, want)
