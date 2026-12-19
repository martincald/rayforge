"""Many new shapes get their canvas elements in idle slices, in model
order, so the window never freezes for the whole batch; the few of an
everyday edit still at once. An element made after the pipeline
delivered ends as one made before (pull-on-create). A selection asked
for while elements are still coming is complete when they are, and a
click or select all first makes every element still to come.
"""

import time
from types import SimpleNamespace

import pytest
from gi.repository import GLib, Gtk
from raygeo.geo import Geometry

from swiftcut.core.step_registry import step_registry
from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.editor import DocEditor
from swiftcut.machine.models.machine import Machine
from swiftcut.ui_gtk.canvas2d.elements.layer import LayerElement
from swiftcut.ui_gtk.canvas2d.elements.workpiece import WorkPieceElement
from swiftcut.ui_gtk.canvas2d.surface import WorkSurface

pytestmark = pytest.mark.ui

MANY = 300


def _square():
    geo = Geometry()
    geo.move_to(0.0, 0.0)
    geo.line_to(1.0, 0.0)
    geo.line_to(1.0, 1.0)
    geo.line_to(0.0, 1.0)
    geo.close_path()
    return geo


def _pieces(n, start=0):
    wps = []
    for i in range(start, start + n):
        wp = WorkPiece(name=f"s{i}")
        wp._edited_boundaries = _square()
        wp.set_size(4, 4)
        wp.pos = (5 * (i % 30), 5 * (i // 30))
        wps.append(wp)
    return wps


def _iterate_once():
    GLib.MainContext.default().iteration(False)


def _settle(timeout=30.0):
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + timeout
    while ctx.pending():
        assert time.monotonic() < deadline, "the main loop did not settle"
        ctx.iteration(False)


@pytest.fixture
def surface(ui_context_initializer, ui_task_mgr):
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    machine = Machine(ui_context_initializer)
    machine.set_axis_extents(200, 200)
    s = WorkSurface(editor, Gtk.Window(), machine)
    s.get_width = lambda: 800
    s.get_height = lambda: 600
    s._rebuild_view_transform()
    s.update_from_doc()
    _settle()
    yield editor, s
    editor.cleanup()


def _elements(surf):
    (layer_elem,) = [
        e for e in surf.root.children if isinstance(e, LayerElement)
    ]
    return [
        e.data for e in layer_elem.children if isinstance(e, WorkPieceElement)
    ]


def test_many_new_shapes_come_in_slices_in_model_order(surface):
    editor, surf = surface
    layer = editor.doc.active_layer
    wps = _pieces(MANY)

    layer.add_children(wps)
    made_at_once = len(_elements(surf))
    _iterate_once()
    after_one_slice = len(_elements(surf))
    _settle()

    assert made_at_once == 0
    assert 0 < after_one_slice < MANY
    assert _elements(surf) == wps


def test_a_few_new_shapes_come_at_once(surface):
    editor, surf = surface
    wps = _pieces(3)
    editor.doc.active_layer.add_children(wps)
    assert _elements(surf) == wps


def test_removed_shapes_go_at_once(surface):
    editor, surf = surface
    layer = editor.doc.active_layer
    wps = _pieces(MANY)
    layer.add_children(wps)
    _settle()

    layer.remove_children(wps[: MANY - 10])

    assert _elements(surf) == wps[MANY - 10 :]


def test_shapes_removed_while_coming_never_appear(surface):
    editor, surf = surface
    layer = editor.doc.active_layer
    wps = _pieces(MANY)
    layer.add_children(wps)
    _iterate_once()

    layer.remove_children(wps[::2])
    _settle()

    assert _elements(surf) == wps[1::2]


def test_a_selection_asked_for_meanwhile_is_complete_at_the_end(surface):
    editor, surf = surface
    wps = _pieces(MANY)
    editor.doc.active_layer.add_children(wps)
    reports = []
    surf.selection_changed.connect(
        lambda sender, **kw: reports.append(1), weak=False
    )

    surf.select_items(wps)
    _settle()

    assert set(surf.get_selected_items()) == set(wps)
    assert reports, "the selection was reported"


def test_a_click_or_select_all_first_makes_every_element(surface):
    editor, surf = surface
    wps = _pieces(MANY)
    editor.doc.active_layer.add_children(wps)

    surf.select_all()

    assert set(surf.get_selected_items()) == set(wps)


def test_a_selection_then_a_click_finishes_both(surface):
    editor, surf = surface
    wps = _pieces(MANY)
    editor.doc.active_layer.add_children(wps)
    surf.select_items(wps[:5])

    surf.finish_elements()  # what a press does first

    assert len(_elements(surf)) == MANY
    assert set(surf.get_selected_items()) == set(wps[:5])


class _Store:
    def __init__(self):
        self.artifacts = {}

    def get(self, handle):
        return self.artifacts[handle]

    def release(self, handle):
        self.artifacts.pop(handle, None)


def _deliver(editor, wp, step, store, send=True):
    """What the view manager does when a shape's step result comes."""
    handle = f"h-{wp.uid}-{step.uid}"
    store.artifacts[handle] = SimpleNamespace(name=handle)
    vm = editor.view_manager
    vm._source_artifact_handles[(wp.uid, step.uid)] = handle
    if send:
        vm.source_artifact_ready.send(
            wp.uid, step=step, workpiece=wp, handle=handle
        )


def test_an_element_made_after_delivery_ends_as_one_made_before(
    surface, ui_context_initializer, monkeypatch
):
    editor, surf = surface
    layer = editor.doc.active_layer
    if not layer.workflow.steps:
        layer.workflow.add_step(
            step_registry.get("ContourStep").create(ui_context_initializer)
        )
    steps = list(layer.workflow.steps)
    store = _Store()
    monkeypatch.setattr(editor.view_manager, "_store", store)
    early, late = _pieces(2)

    layer.add_child(early)
    for step in steps:
        _deliver(editor, early, step, store)
    for step in steps:
        _deliver(editor, late, step, store)  # no element to hear it
    layer.add_child(late)
    _settle()

    early_elem = surf.find_by_data(early)
    late_elem = surf.find_by_data(late)
    assert {k: v.name for k, v in early_elem._artifact_cache.items()} == {
        s.uid: f"h-{early.uid}-{s.uid}" for s in steps
    }
    assert {k: v.name for k, v in late_elem._artifact_cache.items()} == {
        s.uid: f"h-{late.uid}-{s.uid}" for s in steps
    }
    assert set(late._view_cache["artifact_cache"]) == set(
        early._view_cache["artifact_cache"]
    )


def test_removed_elements_leave_nothing_in_the_view_signals(surface):
    """
    Blinker kept an empty entry per removed element's receiver and
    uid; collecting each element then walked every uid's entry (N x N
    for a delete all).
    """
    import gc

    editor, _surf = surface
    layer = editor.doc.active_layer
    vm = editor.view_manager
    signals = [
        vm.source_artifact_ready,
        vm.view_artifact_updated,
        vm.view_artifact_created,
        vm.generation_finished,
    ]
    before = [len(s._by_sender) for s in signals]
    wps = _pieces(MANY)
    layer.add_children(wps)
    _settle()

    layer.remove_children(wps)
    _settle()
    gc.collect()

    uids = {wp.uid for wp in wps}
    for signal, count in zip(signals, before):
        assert not uids & set(signal._by_sender)
        assert all(signal._by_receiver.values())
        assert len(signal._by_sender) == count


def test_the_busy_period_ends_after_the_last_elements(surface, monkeypatch):
    """
    Most shapes removed while their elements still come: the few left
    are made at once, and only then does the busy period end (its end
    is document_settled, which a script takes as the canvas done).
    """
    from swiftcut.shared.util.idle_scheduler import idle_scheduler

    editor, surf = surface
    # One element per slice.
    monkeypatch.setattr(idle_scheduler, "budget_s", 0.0)
    layer = editor.doc.active_layer
    wps = _pieces(MANY)
    layer.add_children(wps)
    while not _elements(surf):
        _iterate_once()
    assert len(_elements(surf)) < 40
    at_end = []

    def on_busy(sender, busy):
        if not busy:
            at_end.append(list(_elements(surf)))

    idle_scheduler.busy_changed.connect(on_busy)
    try:
        layer.remove_children(wps[40:])
    finally:
        idle_scheduler.busy_changed.disconnect(on_busy)

    assert at_end == [wps[:40]]


def test_a_released_artifact_does_not_stop_the_elements(
    surface, ui_context_initializer, monkeypatch
):
    """
    A handle whose artifact the store no longer has (released
    meanwhile): the element is made without it, and so are the rest.
    """
    editor, surf = surface
    layer = editor.doc.active_layer
    if not layer.workflow.steps:
        layer.workflow.add_step(
            step_registry.get("ContourStep").create(ui_context_initializer)
        )
    store = _Store()
    monkeypatch.setattr(editor.view_manager, "_store", store)

    def gone(handle):
        raise RuntimeError(f"Artifact '{handle}' not found in store.")

    store.get = gone
    wps = _pieces(MANY)
    for wp in wps:
        for step in layer.workflow.steps:
            editor.view_manager._source_artifact_handles[
                (wp.uid, step.uid)
            ] = f"h-{wp.uid}"
    layer.add_children(wps)
    _settle()

    assert _elements(surf) == wps
