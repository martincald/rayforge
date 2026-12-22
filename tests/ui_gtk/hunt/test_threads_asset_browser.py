"""
The asset browser follows the assets, not the drawing.

With a few dozen imports in a project, every shape added, duplicated,
deleted or brought back by undo took the whole grid of cards apart and
built it again on the main thread (hangs of 10 to 30 s in the monkey
runs). Counted here in cards put into the grid, not in seconds.
"""

import pytest
from gi.repository import Gtk
from raygeo.geo import Geometry

from swiftcut.core.stock_asset import StockAsset
from swiftcut.core.undo import ListItemCommand
from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.editor import DocEditor
from swiftcut.ui_gtk.doceditor.asset_browser import AssetBrowser

pytestmark = pytest.mark.ui

ASSETS = 40
SHAPES = 25


@pytest.fixture
def grid(ui_context_initializer, ui_task_mgr, monkeypatch):
    """A project with 40 assets, and the cards put in the grid."""
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    for n in range(ASSETS):
        asset = StockAsset(name=f"Sheet {n}")
        asset.geometry = Geometry()
        asset.geometry.move_to(0, 0)
        asset.geometry.line_to(10, 5)
        editor.doc.add_asset(asset)
    browser = AssetBrowser(editor)
    assert len(browser._cards) == ASSETS
    placed = []
    append = Gtk.FlowBox.append

    def counting(self, child):
        placed.append(child)
        append(self, child)

    monkeypatch.setattr(Gtk.FlowBox, "append", counting)
    yield editor, browser, placed
    editor.cleanup()


def _add_shapes(editor):
    """25 shapes, one undo step each: Ctrl+D held for a second."""
    for n in range(SHAPES):
        editor.history_manager.execute(
            ListItemCommand(
                owner_obj=editor.doc.active_layer,
                item=WorkPiece(name=f"shape {n}"),
                undo_command="remove_child",
                redo_command="add_child",
                name="Add shape",
            )
        )


def test_adding_shapes_leaves_the_cards_alone(grid):
    editor, _browser, placed = grid
    _add_shapes(editor)
    if len(editor.doc.active_layer.all_workpieces) != SHAPES:
        raise RuntimeError("the shapes were not added")
    assert len(placed) == 0


def test_undoing_shapes_leaves_the_cards_alone(grid):
    editor, _browser, placed = grid
    _add_shapes(editor)
    placed.clear()
    while editor.doc.active_layer.all_workpieces:
        editor.history_manager.undo()
    assert len(placed) == 0


def test_a_new_asset_gets_its_card(grid):
    """What the grid must go on doing, whatever it no longer does."""
    editor, browser, _placed = grid
    asset = StockAsset(name="New sheet")
    editor.doc.add_asset(asset)
    assert asset.uid in browser._cards
    editor.doc.remove_asset(asset)
    assert asset.uid not in browser._cards
