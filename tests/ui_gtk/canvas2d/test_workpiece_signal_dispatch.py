"""ViewManager signals are sent per workpiece (the sender is the uid) and
each WorkPieceElement connects for its own uid only, so one send is one
receiver call, not N. Receivers are released with the element. The doc's
workpiece checks do not list every workpiece."""

from unittest.mock import MagicMock

import pytest
from gi.repository import Gtk
from raygeo.geo import Geometry

from swiftcut.core.doc import Doc
from swiftcut.core.layer import Layer
from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.editor import DocEditor
from swiftcut.machine.models.machine import Machine
from swiftcut.pipeline.view.view_manager import ViewManager
from swiftcut.ui_gtk.canvas2d.elements.workpiece import WorkPieceElement
from swiftcut.ui_gtk.canvas2d.surface import WorkSurface

pytestmark = pytest.mark.ui

SIGNALS = (
    "source_artifact_ready",
    "view_artifact_updated",
    "view_artifact_created",
    "generation_finished",
)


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
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    machine = Machine(ui_context_initializer)
    machine.set_axis_extents(200, 200)
    s = WorkSurface(editor, Gtk.Window(), machine)
    s.get_width = lambda: 800
    s.get_height = lambda: 600
    s._rebuild_view_transform()
    yield editor, s
    editor.cleanup()


def _add(editor, surf, n):
    wps = []
    for i in range(n):
        wp = WorkPiece(name=f"s{i}")
        wp._edited_boundaries = _square()
        wp.set_size(10, 10)
        editor.doc.active_layer.add_child(wp)
        wps.append(wp)
    surf.update_from_doc()
    return wps


def _receivers(vm):
    """Connections of all four signals, counted per (receiver, sender)."""
    return sum(
        len(ids)
        for name in SIGNALS
        for ids in getattr(vm, name)._by_sender.values()
    )


def test_one_send_reaches_only_the_matching_element(surface):
    editor, surf = surface
    wps = _add(editor, surf, 5)
    vm = editor.view_manager
    els = [surf.find_by_data(wp) for wp in wps]
    assert all(isinstance(e, WorkPieceElement) for e in els)
    for sig_name in SIGNALS:
        sig = getattr(vm, sig_name)
        for wp, el in zip(wps, els):
            owners = [r.__self__ for r in sig.receivers_for(wp.uid)]
            assert owners == [el]
        assert list(sig.receivers_for("no-such-uid")) == []

    # A real send through the ViewManager reaches one element only.
    for e in els:
        e._composited_dirty = False
    vm._send_view_artifact_created_signals("st", wps[1].uid, MagicMock())
    assert [e._composited_dirty for e in els] == [
        False,
        True,
        False,
        False,
        False,
    ]


def test_receivers_do_not_accumulate_on_remove_and_readd(surface):
    editor, surf = surface
    vm = editor.view_manager
    layer = editor.doc.active_layer
    base = _receivers(vm)
    wps = _add(editor, surf, 6)
    assert _receivers(vm) == base + 6 * 4
    for wp in wps[:2]:
        layer.remove_child(wp)
    surf.update_from_doc()
    assert _receivers(vm) == base + 4 * 4
    # Undo-like: put them back; no double connections.
    for wp in wps[:2]:
        layer.add_child(wp)
    surf.update_from_doc()
    assert _receivers(vm) == base + 6 * 4
    layer.remove_children(list(wps))
    surf.update_from_doc()
    assert _receivers(vm) == base


def test_viewmanager_sends_use_the_uid_as_sender():
    vm = ViewManager.__new__(ViewManager)
    vm.view_artifact_created = __import__("blinker").Signal()
    seen = []
    vm.view_artifact_created.connect(
        lambda s, **k: seen.append(s), sender="u1", weak=False
    )
    vm._send_view_artifact_created_signals("st", "u1", MagicMock())
    vm._send_view_artifact_created_signals("st", "u2", MagicMock())
    assert seen == ["u1"]


def test_has_workpiece_and_iter_stay_correct():
    doc = Doc()
    assert not doc.has_workpiece()
    layer = Layer("B")
    doc.add_layer(layer)
    wp = WorkPiece(name="a")
    layer.add_child(wp)
    assert doc.has_workpiece()
    assert list(doc.iter_workpieces()) == [wp]
    layer.remove_child(wp)
    assert not doc.has_workpiece()
    assert list(doc.iter_workpieces()) == []
