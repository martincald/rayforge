"""Copy and cut in the window: what was copied last is what is pasted,
and a shape on the canvas does not lose what it is made of.
"""

import copy
import io
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

pytestmark = pytest.mark.ui


@pytest.fixture
def editor(ui_context_initializer, ui_task_mgr):
    from swiftcut.doceditor.editor import DocEditor

    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    yield editor
    editor.cleanup()


@pytest.fixture
def picture_on_clipboard():
    """A picture another program copied earlier."""
    import cairo
    from gi.repository import Gdk, GLib

    png = io.BytesIO()
    cairo.ImageSurface(cairo.FORMAT_ARGB32, 4, 4).write_to_png(png)
    clipboard = Gdk.Display.get_default().get_clipboard()
    clipboard.set_content(
        Gdk.ContentProvider.new_for_bytes(
            "image/png", GLib.Bytes.new(png.getvalue())
        )
    )
    yield clipboard
    clipboard.set_content(None)


@pytest.mark.xfail(strict=True, reason="the system clipboard goes first")
def test_a_shape_copied_after_a_picture_is_what_is_pasted(
    editor, picture_on_clipboard
):
    from swiftcut.core.workpiece import WorkPiece
    from swiftcut.ui_gtk.canvas2d.drag_drop_cmd import DragDropCmd
    from swiftcut.ui_gtk.mainwindow import MainWindow

    layer = editor.doc.active_layer
    shape = WorkPiece(name="shape")
    layer.add_child(shape)
    window = SimpleNamespace(
        doc_editor=editor,
        surface=MagicMock(),
        get_clipboard=lambda: picture_on_clipboard,
        _update_actions_and_ui=lambda: None,
    )
    window.drag_drop_cmd = DragDropCmd(window, window.surface)
    window.drag_drop_cmd._import_image_from_clipboard = MagicMock()

    MainWindow.on_copy_requested(window, None, [shape])
    MainWindow.on_paste_requested(window, None)

    window.drag_drop_cmd._import_image_from_clipboard.assert_not_called()
    assert [w.name for w in layer.workpieces] == ["shape", "shape"]


@pytest.mark.xfail(strict=True, reason="Cut takes the asset, not its shapes")
def test_cutting_an_asset_leaves_no_empty_shape_behind(editor):
    from sketcher.core import Sketch

    from swiftcut.core.doc import Doc
    from swiftcut.ui_gtk.doceditor.asset_browser import AssetBrowser

    sketch = Sketch(name="sketch")
    a = sketch.origin_id
    b = sketch.add_point(100, 0)
    c = sketch.add_point(100, 50)
    for start, end in ((a, b), (b, c), (c, a)):
        sketch.add_line(start, end)
    editor.doc.add_asset(sketch)
    editor.edit.add_geometry_provider_instance(sketch.uid, (100, 100))
    browser = AssetBrowser(editor)
    browser._selected_uids = {sketch.uid}

    browser.cut_selected_assets()

    reopened = Doc.from_dict(copy.deepcopy(editor.doc.to_dict()))
    for shape in reopened.all_workpieces:
        assert shape.boundaries is not None
