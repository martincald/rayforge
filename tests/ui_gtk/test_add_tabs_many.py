# flake8: noqa: E402
"""
Add Cardinal Tabs and Convert to Stock on many shapes are one undo step
each, announced once.

Both ran one command per shape: as many undo steps and history changes,
and each change sent the selection again to the whole window (the
Layers tab marked every row, the actions recounted every shape). On
1000 shapes that was a million row updates: monkey seed 61 (zoom
profile) hung there for 19 s in add-tabs-cardinal.
"""

import os
import re
import sys
import time

import pytest

if sys.platform.startswith("linux"):
    os.environ.setdefault("PYOPENGL_PLATFORM", "egl")
    if not os.environ.get("DISPLAY"):
        pytest.skip(
            "DISPLAY not set on Linux, skipping UI tests. Run with xvfb-run.",
            allow_module_level=True,
        )

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib
from raygeo.geo import Geometry

from swiftcut.core.stock import StockItem
from swiftcut.core.tab import Tab
from swiftcut.core.workpiece import WorkPiece
from swiftcut.ui_gtk.canvas2d.surface import WorkSurface
from swiftcut.ui_gtk.doceditor.layers_tab import LayersTab
from swiftcut.ui_gtk.mainwindow import MainWindow

pytestmark = pytest.mark.ui

SHAPES = 120


def _iterate(duration: float = 0.2):
    context = GLib.main_context_default()
    end = time.monotonic() + duration
    while time.monotonic() < end:
        while context.pending():
            context.iteration(False)
        time.sleep(0.01)


@pytest.fixture
def win(ui_context_initializer, request):
    class TestApp(Adw.Application):
        def do_activate(self):
            self.win = MainWindow(application=self)
            self.win.set_default_size(1280, 800)

    test_name = re.sub(r"[^A-Za-z0-9]", "-", request.node.name)
    app = TestApp(application_id=f"org.swiftcut.swiftcut.test.{test_name}")
    app.register(None)
    app.activate()
    window = app.win
    window.present()
    _iterate(0.5)
    yield window
    window.doc_editor.cleanup()
    window.destroy()
    app.quit()
    _iterate()


def _shapes(win, n) -> list[WorkPiece]:
    layer = win.doc_editor.doc.active_layer
    shapes = []
    for i in range(n):
        geo = Geometry()
        geo.move_to(0.0, 0.0)
        geo.line_to(1.0, 0.0)
        geo.line_to(1.0, 1.0)
        geo.line_to(0.0, 1.0)
        geo.close_path()
        wp = WorkPiece(name=f"shape{i}")
        wp._edited_boundaries = geo
        wp.set_size(4, 4)
        wp.pos = (5 + 6 * (i % 20), 5 + 6 * (i // 20))
        shapes.append(wp)
    with win.doc_editor.doc.batch():
        for wp in shapes:
            layer.add_child(wp)
    _iterate(0.5)
    return shapes


class _Counts:
    """
    History changes, selection passes of the Layers tab and the window's
    syncs with the document (each a pass over every shape).
    """

    def __init__(self, win, monkeypatch):
        self.changes = 0
        self.row_passes = 0
        history = win.doc_editor.history_manager
        history.changed.connect(self._changed)
        self._history = history
        mark = LayersTab.update_row_selection

        def counting(tab, selected_uids):
            self.row_passes += 1
            return mark(tab, selected_uids)

        monkeypatch.setattr(LayersTab, "update_row_selection", counting)
        self.doc_syncs = 0
        sync = WorkSurface.update_from_doc

        def counting_sync(surface):
            self.doc_syncs += 1
            return sync(surface)

        monkeypatch.setattr(WorkSurface, "update_from_doc", counting_sync)

    def _changed(self, sender, **kwargs):
        self.changes += 1


def _activate(win, name):
    win.action_manager.get_action(name).activate(None)


@pytest.mark.parametrize("selected", [True, False])
def test_add_cardinal_tabs_is_one_step(win, monkeypatch, selected):
    shapes = _shapes(win, SHAPES)
    if selected:
        win.surface.select_items(shapes)
        _iterate()
    history = win.doc_editor.history_manager
    depth = len(history.undo_stack)
    counts = _Counts(win, monkeypatch)

    _activate(win, "add-tabs-cardinal")
    _iterate()

    assert all(wp.tabs for wp in shapes)
    steps = len(history.undo_stack) - depth
    assert (steps, counts.changes, counts.row_passes) == (1, 1, 1)
    assert counts.doc_syncs <= 2
    assert history.undo_stack[-1].name == "Add Cardinal Tabs"

    counts.doc_syncs = 0
    history.undo()
    _iterate()
    assert counts.doc_syncs == 1
    assert not any(wp.tabs for wp in shapes)
    assert len(history.undo_stack) == depth
    history.redo()
    assert all(len(wp.tabs) == 4 for wp in shapes)


def test_a_batch_outside_the_history_syncs_the_window_once(win, monkeypatch):
    shapes = _shapes(win, SHAPES)
    doc = win.doc_editor.doc
    counts = _Counts(win, monkeypatch)

    with doc.batch():
        for wp in shapes:
            wp.tabs = [*wp.tabs, Tab(width=1.0, segment_index=0, pos=0.5)]
        assert counts.doc_syncs == 0
    _iterate()

    assert counts.doc_syncs == 1


def test_convert_to_stock_is_one_step(win, monkeypatch):
    shapes = _shapes(win, SHAPES)
    win.surface.select_items(shapes)
    _iterate()
    history = win.doc_editor.history_manager
    doc = win.doc_editor.doc
    depth = len(history.undo_stack)
    counts = _Counts(win, monkeypatch)

    _activate(win, "convert-to-stock")
    _iterate()

    assert not doc.all_workpieces
    assert len(doc.get_descendants(StockItem)) == SHAPES
    steps = len(history.undo_stack) - depth
    assert (steps, counts.changes, counts.row_passes) == (1, 1, 1)
    assert history.undo_stack[-1].name == "Convert to Stock"

    history.undo()
    assert len(doc.all_workpieces) == SHAPES
    assert not doc.get_descendants(StockItem)


def test_a_sync_still_due_when_the_window_goes_is_dropped(win, monkeypatch):
    # Inside a batch the window's sync waits: an idle call that finds the
    # batch still open looks again 50 ms later. A window destroyed
    # meanwhile neither syncs nor keeps that timer (Codex review of P2-R).
    shapes = _shapes(win, SHAPES)
    doc = win.doc_editor.doc
    counts = _Counts(win, monkeypatch)

    with doc.batch():
        shapes[0].tabs = [Tab(width=1.0, segment_index=0, pos=0.5)]
        _iterate(0.1)  # the idle call: the batch is open, a timer is set
        assert win._doc_change_due
        win.destroy()
        assert not win._doc_change_due
    _iterate(0.3)

    assert counts.doc_syncs == 0
