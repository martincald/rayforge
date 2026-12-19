"""The asset browser makes an asset's thumbnail once: adding or removing
shapes does not make every thumbnail again."""

import pytest
from raygeo.geo import Geometry

from swiftcut.core.doc import Doc
from swiftcut.core.stock_asset import StockAsset
from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.editor import DocEditor
from swiftcut.ui_gtk.doceditor.asset_browser import AssetBrowser

pytestmark = pytest.mark.ui


def test_adding_shapes_keeps_the_thumbnails(
    ui_context_initializer, ui_task_mgr, monkeypatch
):
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    asset = StockAsset(name="Sheet")
    geo = Geometry()
    geo.move_to(0, 0)
    geo.line_to(10, 0)
    geo.line_to(10, 10)
    geo.close_path()
    asset.geometry = geo
    editor.doc.add_asset(asset)
    browser = AssetBrowser(editor)
    made = []
    thumbnail = StockAsset.get_thumbnail

    def counting(self, size):
        made.append(self)
        return thumbnail(self, size)

    monkeypatch.setattr(StockAsset, "get_thumbnail", counting)

    for n in range(5):
        editor.doc.active_layer.add_child(WorkPiece(name=f"wp{n}"))

    assert made == []
    assert asset.uid in browser._cards
    editor.cleanup()


@pytest.mark.parametrize("how", ["asset removed", "new document"])
def test_a_dropped_card_is_freed(how, ui_context_initializer, ui_task_mgr):
    """
    The card's thumbnail draw function is its own bound method, held by
    GTK: a dropped card stayed alive, with its asset (an import's
    source keeps the file's bytes) and thumbnail, for the session.
    """
    import gc
    import weakref

    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    asset = StockAsset(name="Sheet")
    editor.doc.add_asset(asset)
    browser = AssetBrowser(editor)
    card = weakref.ref(browser._cards[asset.uid][0])
    held = weakref.ref(asset)

    if how == "asset removed":
        editor.doc.remove_asset(asset)
    else:
        browser.set_doc(Doc())
    del asset
    gc.collect()

    assert card() is None, "the dropped card is still alive"
    if how == "asset removed":
        assert held() is None
    editor.cleanup()
