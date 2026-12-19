"""Ungrouping shapes into hundreds of pieces with the Layers tab shown
makes each piece's row once (monkey seed 44 hung here: every split
shape rebuilt every row of its layer, and of the Groups card).
"""

import time

import pytest
from gi.repository import GLib
from raygeo.geo import Geometry

from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.array import (
    ArrayMode,
    ArrayParams,
    GridArrayParams,
)
from swiftcut.doceditor.editor import DocEditor
from swiftcut.ui_gtk.doceditor import groups_column, layer_column
from swiftcut.ui_gtk.doceditor.layers_tab import LayersTab

pytestmark = pytest.mark.ui

SHAPES = 50
PATHS = 10


def _settle(timeout=60.0):
    """Runs the main loop until nothing is pending."""
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + timeout
    while ctx.pending():
        assert time.monotonic() < deadline, "the main loop did not settle"
        ctx.iteration(False)


def _shape(n) -> WorkPiece:
    """A shape of PATHS disjoint squares in a row."""
    geo = Geometry()
    for k in range(PATHS):
        x0 = k / PATHS
        x1 = x0 + 0.5 / PATHS
        geo.move_to(x0, 0.0)
        geo.line_to(x1, 0.0)
        geo.line_to(x1, 1.0)
        geo.line_to(x0, 1.0)
        geo.close_path()
    wp = WorkPiece(name=f"shape{n}")
    wp._edited_boundaries = geo
    wp.set_size(20, 2)
    wp.pos = (0, 3 * n)
    return wp


@pytest.fixture
def rows_made(monkeypatch):
    """The items of every workpiece row made, in either column."""
    made = []

    class CountingRow(layer_column.WorkpieceRow):
        def __init__(self, item, *args, **kwargs):
            made.append(item)
            super().__init__(item, *args, **kwargs)

    monkeypatch.setattr(layer_column, "WorkpieceRow", CountingRow)
    monkeypatch.setattr(groups_column, "WorkpieceRow", CountingRow)
    return made


def test_ungroup_into_hundreds_makes_each_row_once(
    ui_context_initializer, ui_task_mgr, rows_made
):
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    tab = LayersTab(editor)
    layer = editor.doc.active_layer
    shapes = [_shape(n) for n in range(SHAPES)]
    layer.add_children(shapes)
    _settle()
    rows_made.clear()

    pieces = editor.group.ungroup_items(shapes)
    _settle()

    assert len(pieces) == SHAPES * PATHS
    # Each new piece's row once, give or take a few: not every row
    # again for each shape split.
    assert len(rows_made) <= len(pieces) + SHAPES
    (column,) = [c for c in tab._columns if c.layer is layer]
    shown = []
    row = column.listbox.get_first_child()
    while row:
        shown.append(column._row_items[row])
        row = row.get_next_sibling()
    assert shown == layer.get_content_items()
    editor.cleanup()


@pytest.fixture
def syncs(monkeypatch):
    """Every row sync of a card, in either column."""
    from swiftcut.ui_gtk.doceditor import row_sync

    made = []
    real = row_sync.RowSync.sync

    def counting(self, keys):
        made.append(len(keys))
        return real(self, keys)

    monkeypatch.setattr(row_sync.RowSync, "sync", counting)
    return made


def test_a_command_syncs_each_card_once(
    ui_context_initializer, ui_task_mgr, syncs
):
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    LayersTab(editor)
    layer = editor.doc.active_layer
    shapes = [_shape(n) for n in range(SHAPES)]
    layer.add_children(shapes)
    _settle()
    # As the array dialog has them: grouped first.
    editor.group.group_items(shapes[:20])
    _settle()

    syncs.clear()
    params = ArrayParams(
        mode=ArrayMode.GRID,
        grid=GridArrayParams(
            rows=5, cols=5, col_spacing_mm=2.0, row_spacing_mm=2.0
        ),
    )
    editor.array.create_array(shapes[:20], params)
    _settle()
    array = len(syncs)

    syncs.clear()
    editor.group.group_items(list(layer.get_content_items()))
    _settle()
    group = len(syncs)

    syncs.clear()
    editor.group.ungroup_items(list(layer.get_content_items()))
    _settle()
    ungroup = len(syncs)

    # The layer's card and the Groups card, once each per command:
    # not once per item or per group touched.
    assert max(array, group, ungroup) <= 2, (array, group, ungroup)
    editor.cleanup()


def test_a_small_command_leaves_the_editor_idle(
    ui_context_initializer, ui_task_mgr
):
    """
    The cards' sync after a command is no job of the idle scheduler:
    a group of three shapes never makes the document busy (a busy
    period ends with document_settled, which refreshes the previews).
    """
    from swiftcut.shared.util.idle_scheduler import idle_scheduler

    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    LayersTab(editor)
    layer = editor.doc.active_layer
    shapes = [_shape(n) for n in range(3)]
    layer.add_children(shapes)
    _settle()
    seen = []

    def on_busy(sender, busy):
        seen.append(busy)

    idle_scheduler.busy_changed.connect(on_busy)
    try:
        editor.group.group_items(shapes)
        _settle()
    finally:
        idle_scheduler.busy_changed.disconnect(on_busy)

    assert seen == []
    assert len(editor.doc.item_groups) == 1
    editor.cleanup()


def test_a_press_or_drop_on_a_card_completes_its_rows(
    ui_context_initializer, ui_task_mgr
):
    """
    Rows still coming when the user presses a card or drags onto it:
    they are all there first, so the press or the drop's place is a
    row of the layer as it is.
    """
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    tab = LayersTab(editor)
    layer = editor.doc.active_layer
    (column,) = [c for c in tab._columns if c.layer is layer]

    def shown():
        rows = []
        row = column.listbox.get_first_child()
        while row:
            rows.append(column._row_items[row])
            row = row.get_next_sibling()
        return rows

    layer.add_children([_shape(n) for n in range(200)])
    assert len(shown()) < 200, "rows still coming"
    column._on_drop_enter(None, 0, 0)
    assert shown() == layer.get_content_items()

    layer.add_children([_shape(n) for n in range(200, 400)])
    assert len(shown()) < 400, "rows still coming"
    column._on_column_clicked(None, 1, -1, -1)
    assert shown() == layer.get_content_items()
    editor.cleanup()
