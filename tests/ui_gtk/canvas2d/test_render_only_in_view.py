"""
The canvas renders what it draws, at no more than the view's size, and
every render it keeps is an entry of the one render budget.

At 3000 shapes every zoom re-rendered every shape and every view, in
view or not, each buffer as large as 4096 x 4096 at the largest zoom;
none of it was counted, nor let go of: the zoom sweep reached 13 GB and
File > New kept 10 GB.
"""

import time
from pathlib import Path

import cairo
import numpy as np
import pytest
from gi.repository import GLib, Gtk
from raygeo.geo import Geometry

from swiftcut.core.doc import Doc
from swiftcut.core.source_asset import SourceAsset
from swiftcut.core.source_asset_segment import SourceAssetSegment
from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.editor import DocEditor
from swiftcut.image import SVG_RENDERER
from swiftcut.machine.models.machine import Machine
from swiftcut.pipeline.view.view_manager import ViewEntry
from swiftcut.shared.util.render_budget import budget
from swiftcut.ui_gtk.canvas2d.elements.workpiece import WorkPieceElement
from swiftcut.ui_gtk.canvas2d.surface import WorkSurface

pytestmark = pytest.mark.ui

SVG = b"""<svg width="10mm" height="10mm" viewBox="0 0 10 10"
xmlns="http://www.w3.org/2000/svg">
<rect x="1" y="1" width="8" height="8" fill="none" stroke="black"
stroke-width="0.5"/></svg>"""

WIDTH, HEIGHT = 800, 600


@pytest.fixture
def scene(ui_context_initializer, ui_task_mgr):
    """A 200 x 200 mm bed in an 800 x 600 canvas; add(pos, size) puts
    a workpiece rendered from an SVG there."""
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
        Path("r.svg"), original_data=SVG, renderer=SVG_RENDERER
    )
    editor.doc.add_asset(source)

    def add(pos, size=(10.0, 10.0)):
        wp = WorkPiece(name="r.svg")
        wp.source_segment = SourceAssetSegment(
            source_asset_uid=source.uid,
            pristine_geometry=Geometry(),
            vectorization_spec=PassthroughSpec(),
        )
        wp.set_size(*size)
        wp.pos = pos
        layer.add_child(wp)
        return wp

    yield editor, s, add
    budget.reset_limit()
    editor.cleanup()


def _frame(s):
    """Draws a frame, as the widget would."""
    image = cairo.ImageSurface(cairo.FORMAT_ARGB32, WIDTH, HEIGHT)
    s.draw_content(cairo.Context(image))


def _settle(s, seconds=10.0):
    """Frames and the main loop until no render is running."""
    deadline = time.monotonic() + seconds
    quiet = 0
    while time.monotonic() < deadline and quiet < 3:
        _frame(s)
        busy = False
        context = GLib.MainContext.default()
        while context.iteration(False):
            busy = True
        for elem in s.find_by_type(WorkPieceElement):
            future = elem._update_future
            if elem._debounce_timer_id is not None or (
                future is not None and not future.done()
            ):
                busy = True
        quiet = 0 if busy else quiet + 1
        time.sleep(0.02)


def _elements(s):
    return list(s.find_by_type(WorkPieceElement))


def _held_bytes(s) -> int:
    """The bytes of the renders the canvas holds."""
    total = 0
    for elem in _elements(s):
        surface = elem.surface
        if surface is not None:
            total += surface.get_stride() * surface.get_height()
        total += elem._composited_bytes
    return total


def test_only_shapes_in_view_render_after_a_zoom(scene, monkeypatch):
    _editor, s, add = scene
    for i in range(6):
        for j in range(5):
            add((10 + 30 * i, 10 + 35 * j))
    s.update_from_doc()
    _settle(s)
    renders = []
    original = WorkPieceElement.render_to_surface

    def counting(self, width, height):
        renders.append(self.data.uid)
        return original(self, width, height)

    monkeypatch.setattr(WorkPieceElement, "render_to_surface", counting)
    s.set_zoom(6.0)
    first = _elements(s)[0]
    x, y = first.get_world_transform().transform_point((0.5, 0.5))
    _center_on(s, x, y)
    ppm = s.get_view_scale()[0]
    for elem in _elements(s):
        elem.trigger_view_update(ppm)
    _settle(s)

    in_view = {e.data.uid for e in _elements(s) if _on_screen(s, e)}
    assert 0 < len(in_view) < 30
    assert set(renders) <= in_view
    assert set(renders) == in_view


def _center_on(s, x, y):
    """Pans world point (x, y) to the canvas centre (as near as the
    pan bounds allow)."""
    for _ in range(6):
        sx, sy = s.view_transform.transform_point((x, y))
        dx, dy = sx - WIDTH / 2, sy - HEIGHT / 2
        if abs(dx) < 2 and abs(dy) < 2:
            return
        s._pan_by_scroll_delta(dx, dy)
        sx2, sy2 = s.view_transform.transform_point((x, y))
        if (sx2 - WIDTH / 2) ** 2 + (
            sy2 - HEIGHT / 2
        ) ** 2 > dx * dx + dy * dy:
            s._pan_by_scroll_delta(-2 * dx, -2 * dy)


def _on_screen(s, elem) -> bool:
    m = s.view_transform @ elem.get_world_transform()
    x, y, w, h = m.transform_rectangle((0, 0, 1, 1))
    return x < WIDTH and y < HEIGHT and x + w > 0 and y + h > 0


def test_a_canvas_render_keeps_no_vips_image(scene):
    _editor, s, add = scene
    wp = add((20, 20))
    s.update_from_doc()
    _settle(s)
    elem = s.find_by_data(wp)
    assert elem.surface is not None
    assert wp._render_cache == {}


def test_every_render_kept_is_counted_and_none_is_larger_than_the_view(
    scene,
):
    _editor, s, add = scene
    for i in range(4):
        add((15 + 45 * i, 40), size=(40.0, 30.0))
    s.update_from_doc()
    zoom = 1.0
    while True:
        s.set_zoom(zoom)
        target = _elements(s)[1]
        x, y = target.get_world_transform().transform_point((0.5, 0.5))
        _center_on(s, x, y)
        ppm = s.get_view_scale()[0]
        for elem in _elements(s):
            elem.trigger_view_update(ppm)
        _settle(s)
        held = _held_bytes(s)
        counted = sum(
            n
            for kind, (_c, n) in budget.stats().items()
            if kind in ("base", "comp")
        )
        assert held <= counted, f"zoom {zoom}: {held} held, {counted} counted"
        assert budget.total_bytes <= budget.limit_bytes
        for elem in _elements(s):
            surface = elem.surface
            if surface is not None:
                assert surface.get_width() <= WIDTH
                assert surface.get_height() <= HEIGHT
        reached = s.zoom_level
        if reached < zoom * 0.999:
            break
        zoom = reached * 4.0


def test_a_removed_shape_lets_go_of_its_renders(scene):
    editor, s, add = scene
    wp = add((20, 20))
    keep = add((60, 20))
    s.update_from_doc()
    _settle(s)
    assert ("base", wp.uid) in budget
    editor.doc.active_layer.remove_child(wp)
    s.update_from_doc()
    _settle(s)
    left = [
        k
        for k in budget._entries
        if isinstance(k, tuple) and len(k) > 1 and k[1] == wp.uid
    ]
    assert left == []
    assert ("base", keep.uid) in budget


def test_a_finished_view_is_not_kept_by_a_shape_out_of_view(scene):
    """The view bitmap is the ViewManager's, in the render budget; the
    element loads it only to build its composite when drawn, so one out
    of view does not keep it after the budget lets go of it."""
    _editor, s, add = scene
    wp = add((20, 20))
    s.update_from_doc()
    elem = s.find_by_data(wp)
    vm = elem.view_manager
    bitmap = np.full((40, 40, 4), 255, dtype=np.uint8)
    vm._view_entries[(wp.uid, "step")] = ViewEntry(
        bitmap=bitmap,
        bbox_mm=(0.0, 0.0, 10.0, 10.0),
        workpiece_size_mm=(10.0, 10.0),
    )
    elem._on_view_generation_finished(
        None, key="k", workpiece_uid=wp.uid, step_uid="step"
    )
    assert elem._ops_surface_cache == {}
    assert elem._ops_surface_data_cache == {}


def test_a_view_dropped_before_it_is_drawn_is_asked_for_again(
    scene, monkeypatch
):
    """The budget let go of a finished view before the composite
    loaded it: the canvas is drawn once more, which asks for it again,
    not left without the toolpaths until something else redraws it."""
    from types import SimpleNamespace

    from swiftcut.core.workflow import Workflow

    _editor, s, add = scene
    wp = add((20, 20))
    s.update_from_doc()
    elem = s.find_by_data(wp)
    monkeypatch.setattr(
        Workflow, "steps", property(lambda w: [SimpleNamespace(uid="st")])
    )
    elem._views_key = ("asked", None, None)
    elem._composited_dirty = True
    draws = []
    s.queue_draw_coalesced = lambda: draws.append(1)
    elem._rebuild_composited_surface()
    assert elem._views_key is None
    assert draws


def test_file_new_lets_go_of_every_render(scene):
    editor, s, add = scene
    for i in range(3):
        add((20 + 30 * i, 20))
    s.update_from_doc()
    _settle(s)
    assert budget.stats().get("base", (0, 0))[0] >= 3
    editor.set_doc(Doc())
    s.update_from_doc()
    _settle(s)
    assert budget.stats().get("base", (0, 0))[0] == 0
