"""
What a canvas element keeps after the model it shows moved on (Codex
adversarial review of the wave-1 merge, findings 4, 5 and 6):

- a step removed from the workflow must leave the ops of grouped
  workpieces too, not only those of the layer's direct children (4);
- the element's per-step artifacts go with the step (5);
- a base render that finishes after its element left the canvas must
  not write the model's cache or the render budget, where an element
  made since for the same workpiece holds its own (6).
"""

import gc
import time
import weakref
from concurrent.futures import Future
from pathlib import Path

import cairo
import pytest
from gi.repository import GLib, Gtk
from raygeo.geo import Geometry

from swiftcut.core.group import Group
from swiftcut.core.source_asset import SourceAsset
from swiftcut.core.source_asset_segment import SourceAssetSegment
from swiftcut.core.step_registry import step_registry
from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.editor import DocEditor
from swiftcut.image import SVG_RENDERER
from swiftcut.machine.models.machine import Machine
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
    """A 200 x 200 mm bed in an 800 x 600 canvas; add(pos) makes a
    workpiece rendered from an SVG (not yet in the document)."""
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

    def make(pos):
        wp = WorkPiece(name="r.svg")
        wp.source_segment = SourceAssetSegment(
            source_asset_uid=source.uid,
            pristine_geometry=Geometry(),
            vectorization_spec=PassthroughSpec(),
        )
        wp.set_size(10.0, 10.0)
        wp.pos = pos
        return wp

    yield editor, s, make, ui_context_initializer
    budget.reset_limit()
    editor.cleanup()


def _iterate(seconds=0.2):
    context = GLib.MainContext.default()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        while context.iteration(False):
            pass
        time.sleep(0.01)


def _frame(s):
    image = cairo.ImageSurface(cairo.FORMAT_ARGB32, WIDTH, HEIGHT)
    s.draw_content(cairo.Context(image))


def _surface(size: int) -> cairo.ImageSurface:
    return cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)


class _Artifact:
    """Stands in for a step's WorkPieceArtifact (weakly referable)."""


def _fake_clean_ops(elem: WorkPieceElement, steps) -> None:
    """The element as after its ops were rendered: a clean composite of
    the steps, and their artifacts kept."""
    elem._composited_surface = _surface(16)
    elem._composited_bbox_mm = (0.0, 0.0, 10.0, 10.0)
    elem._composited_wp_size_mm = (10.0, 10.0)
    elem._composited_dirty = False
    for step in steps:
        elem._artifact_cache[step.uid] = _Artifact()
    elem._update_model_view_cache()


def _grouped_scene(scene, steps: int):
    editor, s, make, context = scene
    layer = editor.doc.active_layer
    made = []
    for _ in range(steps):
        step = step_registry.get("ContourStep").create(context)
        layer.workflow.add_step(step)
        made.append(step)
    loose = make((20, 20))
    layer.add_child(loose)
    group = Group(name="g")
    layer.add_child(group)
    inside = [make((60, 20)), make((90, 20))]
    for wp in inside:
        group.add_child(wp)
    s.update_from_doc()
    _iterate()
    elems = [s.find_by_data(wp) for wp in [loose, *inside]]
    assert all(isinstance(e, WorkPieceElement) for e in elems)
    for elem in elems:
        _fake_clean_ops(elem, made)
    return layer, made, elems


@pytest.mark.parametrize("steps", [1, 2])
def test_a_removed_step_leaves_the_ops_of_grouped_workpieces(scene, steps):
    """
    Finding 4: only the layer's direct WorkPieceElements were told to
    drop the removed step; grouped ones kept their clean composite and
    went on painting operations that no longer exist.
    """
    layer, made, elems = _grouped_scene(scene, steps)
    layer.workflow.remove_step(made[0])
    _iterate()
    dirty = [elem._composited_dirty for elem in elems]
    assert dirty == [True, True, True], "loose, then the two grouped"


def test_a_removed_step_lets_go_of_its_artifacts(scene):
    """
    Finding 5: the element (and the model's view cache, which an
    element made later copies from) kept the removed step's artifact,
    outside the render budget, for every workpiece.
    """
    layer, made, elems = _grouped_scene(scene, 1)
    step = made[0]
    refs = [weakref.ref(elem._artifact_cache[step.uid]) for elem in elems]
    layer.workflow.remove_step(step)
    _iterate()
    for elem in elems:
        assert step.uid not in elem._artifact_cache
        assert step.uid not in elem.data._view_cache.get("artifact_cache", {})
    gc.collect()
    assert [ref() for ref in refs] == [None, None, None]


def test_a_step_removed_after_an_element_was_rebuilt_leaves_the_model(
    scene,
):
    """An element made from the model's cache holds a copy of it: the
    model's own entry must go as well."""
    editor, s, make, context = scene
    layer = editor.doc.active_layer
    step = step_registry.get("ContourStep").create(context)
    layer.workflow.add_step(step)
    wp = make((20, 20))
    artifact = _Artifact()
    wp._view_cache["artifact_cache"] = {step.uid: artifact}
    layer.add_child(wp)
    s.update_from_doc()
    _iterate()
    elem = s.find_by_data(wp)
    assert elem._artifact_cache is not wp._view_cache["artifact_cache"]
    ref = weakref.ref(artifact)
    del artifact
    layer.workflow.remove_step(step)
    _iterate()
    assert step.uid not in wp._view_cache.get("artifact_cache", {})
    assert step.uid not in elem._artifact_cache
    gc.collect()
    assert ref() is None


def test_a_render_finishing_after_its_element_left_writes_nothing(scene):
    """
    Finding 6: the render's generation is checked on the worker, the
    surface applied from the main loop later. An element removed in
    between (delete, regroup, undo) still wrote the model's cache and
    replaced the budget entry of the element made since for the same
    workpiece, which then held a surface nobody counted.
    """
    editor, s, make, _context = scene
    layer = editor.doc.active_layer
    wp = make((20, 20))
    layer.add_child(wp)
    s.update_from_doc()
    _iterate()
    old = s.find_by_data(wp)
    late = _surface(20)
    future: Future = Future()
    future.set_result(late)
    # Finished on the worker: passes the generation check, queued.
    old._on_update_complete(future, old._update_generation)

    layer.remove_child(wp)
    layer.add_child(wp)
    s.update_from_doc()
    new = s.find_by_data(wp)
    assert new is not old and old.canvas is None
    mine = _surface(40)
    new._apply_surface(mine)
    _iterate()

    assert wp._view_cache.get("surface") is mine
    assert new.surface is mine
    assert budget.size_of(("base", wp.uid)) == (
        mine.get_stride() * mine.get_height()
    )
    _frame(s)


def test_an_artifact_landing_after_its_step_left_is_not_kept(scene):
    """
    The artifact of a step is queued for the main loop; the step is
    removed before it lands: it must not come back into the element's
    and the model's caches (Codex review of these fixes).
    """
    layer, made, elems = _grouped_scene(scene, 1)
    step = made[0]
    layer.workflow.remove_step(step)
    _iterate()
    elem = elems[1]
    late = _Artifact()
    elem._on_source_artifact_ready_main_thread(step, elem.data, late)
    assert step.uid not in elem._artifact_cache
    assert step.uid not in elem.data._view_cache.get("artifact_cache", {})


def test_an_artifact_landing_after_its_element_left_writes_nothing(scene):
    """Queued before its element was replaced (regroup, undo): the old
    element must not write the model's cache, which the new one owns."""
    editor, s, make, context = scene
    layer = editor.doc.active_layer
    step = step_registry.get("ContourStep").create(context)
    layer.workflow.add_step(step)
    wp = make((20, 20))
    layer.add_child(wp)
    s.update_from_doc()
    _iterate()
    old = s.find_by_data(wp)
    layer.remove_child(wp)
    layer.add_child(wp)
    s.update_from_doc()
    new = s.find_by_data(wp)
    mine = _surface(40)
    new._apply_surface(mine)
    old._on_source_artifact_ready_main_thread(step, wp, _Artifact())
    assert wp._view_cache.get("surface") is mine
    assert step.uid not in wp._view_cache.get("artifact_cache", {})


def test_a_failed_view_render_is_asked_for_again_when_next_drawn(
    scene, monkeypatch
):
    """
    After a failed view render the element asks for its views again on
    its next draw (its own request key held it back until the zoom or
    the artifact changed); the failure itself queues no redraw.
    """
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from swiftcut.pipeline.artifact import (
        RenderContext,
        WorkPieceArtifactHandle,
    )

    editor, s, make, _context = scene
    wp = make((20, 20))
    editor.doc.active_layer.add_child(wp)
    s.update_from_doc()
    _iterate()
    elem = s.find_by_data(wp)
    vm = elem.view_manager
    vm._source_artifact_handles[(wp.uid, "st")] = WorkPieceArtifactHandle(
        key="src",
        handle_class_name="WorkPieceArtifactHandle",
        artifact_type_name="WorkPieceArtifact",
        is_scalable=True,
        source_dimensions=(10, 10),
        generation_size=(10, 10),
        generation_id=0,
    )
    vm._current_view_context = RenderContext(
        pixels_per_mm=(10.0, 10.0),
        show_travel_moves=False,
        margin_px=0,
        color_set_dict={},
    )
    monkeypatch.setattr(vm, "_store", MagicMock())
    run_thread = MagicMock()
    monkeypatch.setattr(vm._task_manager, "run_thread", run_thread)
    workflow = SimpleNamespace(steps=[SimpleNamespace(uid="st")])
    elem._views_key = None
    elem._ensure_views(workflow)
    assert run_thread.call_count == 1
    failed = MagicMock()
    failed.get_status.return_value = "failed"
    failed.result.side_effect = MemoryError("bitmap allocation failed")
    draws = []
    monkeypatch.setattr(s, "queue_draw_coalesced", lambda: draws.append(1))
    run_thread.call_args.kwargs["when_done"](failed)
    assert draws == [], "a failure queues no redraw (no loop)"
    elem._ensure_views(workflow)
    assert run_thread.call_count == 2
    vm._source_artifact_handles.pop((wp.uid, "st"), None)
