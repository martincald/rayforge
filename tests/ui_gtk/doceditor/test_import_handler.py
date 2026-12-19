"""
The file dialog and the canvas drop share one import entry,
import_handler.import_files, so the same file imports the same way.
"""

import asyncio
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from gi.repository import Adw, Gio, Gtk
from raygeo.geo import Matrix

from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.doceditor.import_materializer import (
    ImportGrouping,
    ImportOptions,
)
from swiftcut.ui_gtk.canvas2d.drag_drop_cmd import DragDropCmd
from swiftcut.ui_gtk.doceditor import import_handler

TESTS_DIR = Path(__file__).parent.parent.parent
SWITCH_PLATE = (
    TESTS_DIR / "image" / "lightburn" / "assets" / "switch_plate.lbrn2"
)
ARC_DXF = TESTS_DIR / "image" / "dxf" / "acdbarc.dxf"


def _accept_import_dialog(win, editor, file_path, mime_type, position_mm=None):
    """Stands in for the ImportDialog: the user clicks Import."""
    import_handler._on_import_dialog_response(
        None,
        "import",
        PassthroughSpec(),
        win,
        editor,
        file_path,
        mime_type,
        position_mm,
    )


async def _settle(editor, task_mgr, timeout=30.0):
    """Waits until the import tasks and the pipeline are done."""
    deadline = time.monotonic() + timeout
    while task_mgr.has_tasks():
        assert time.monotonic() < deadline, "import did not finish"
        await asyncio.sleep(0.01)
    await editor.wait_until_settled()


async def _import_via(editor, task_mgr, entry):
    """Runs one import entry; returns the workpieces it added."""
    before = {wp.uid for wp in editor.doc.all_workpieces}
    with patch.object(
        import_handler,
        "_start_interactive_import",
        side_effect=_accept_import_dialog,
    ):
        entry()
    await _settle(editor, task_mgr)
    return [wp for wp in editor.doc.all_workpieces if wp.uid not in before]


def _outlines(workpieces):
    """World outlines, moved so the import's bbox starts at 0, 0."""
    geos = [wp.get_world_geometry() for wp in workpieces]
    x0 = min(geo.rect()[0] for geo in geos)
    y0 = min(geo.rect()[1] for geo in geos)
    shift = Matrix.translation(-x0, -y0)
    return [geo.copy().transform(shift).to_dict()["commands"] for geo in geos]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path", [SWITCH_PLATE, ARC_DXF], ids=lambda p: p.suffix
)
async def test_dialog_and_drop_import_the_same(
    path, doc_editor, task_mgr, test_machine_and_config
):
    """
    The same file through the file dialog and through a canvas drop
    gives the same outlines at the same size. Only the position differs
    by design: the dialog targets the bed centre, the drop the drop
    point, and the second import moves off the first.
    """
    machine, _config = test_machine_and_config
    machine.set_axis_extents(1400, 900)
    win = MagicMock()
    win.doc_editor = doc_editor

    dialog = MagicMock()
    dialog.open_finish.return_value = Gio.File.new_for_path(str(path))
    from_dialog = await _import_via(
        doc_editor,
        task_mgr,
        lambda: import_handler._on_file_selected(
            dialog, None, (win, doc_editor)
        ),
    )

    surface = MagicMock()
    surface._get_world_coords.return_value = (700.0, 450.0)
    with patch.object(DragDropCmd, "_apply_drop_overlay_css"):
        drop_cmd = DragDropCmd(win, surface)
    dropped = await _import_via(
        doc_editor,
        task_mgr,
        lambda: drop_cmd._on_drop(
            None, Gio.File.new_for_path(str(path)), 10, 20
        ),
    )

    assert from_dialog
    assert [wp.size for wp in dropped] == pytest.approx(
        [wp.size for wp in from_dialog]
    )
    dialog_outlines = _outlines(from_dialog)
    drop_outlines = _outlines(dropped)
    assert len(drop_outlines) == len(dialog_outlines)
    for expected, actual in zip(dialog_outlines, drop_outlines, strict=True):
        assert [cmd[0] for cmd in actual] == [cmd[0] for cmd in expected]
        assert [cmd[1:] for cmd in actual] == [
            pytest.approx(cmd[1:], abs=1e-6) for cmd in expected
        ]


def _frame_centre(workpieces):
    """The centre of the union of the workpieces' frames."""
    x0 = min(wp.bbox[0] for wp in workpieces)
    y0 = min(wp.bbox[1] for wp in workpieces)
    x1 = max(wp.bbox[0] + wp.bbox[2] for wp in workpieces)
    y1 = max(wp.bbox[1] + wp.bbox[3] for wp in workpieces)
    return (x0 + x1) / 2, (y0 + y1) / 2


@pytest.mark.asyncio
async def test_dialog_import_centres_on_an_empty_bed(
    doc_editor, task_mgr, test_machine_and_config
):
    machine, _config = test_machine_and_config
    machine.set_axis_extents(1400, 900)
    win = MagicMock()
    win.doc_editor = doc_editor
    dialog = MagicMock()
    dialog.open_finish.return_value = Gio.File.new_for_path(str(SWITCH_PLATE))

    added = await _import_via(
        doc_editor,
        task_mgr,
        lambda: import_handler._on_file_selected(
            dialog, None, (win, doc_editor)
        ),
    )

    assert len(added) == 2
    assert _frame_centre(added) == pytest.approx((700, 450))


@pytest.mark.asyncio
async def test_drop_on_a_free_spot_lands_on_the_drop_point(
    doc_editor, task_mgr, test_machine_and_config
):
    machine, _config = test_machine_and_config
    machine.set_axis_extents(1400, 900)
    win = MagicMock()
    win.doc_editor = doc_editor
    surface = MagicMock()
    with patch.object(DragDropCmd, "_apply_drop_overlay_css"):
        drop_cmd = DragDropCmd(win, surface)

    def drop_at(x, y):
        surface._get_world_coords.return_value = (x, y)
        return _import_via(
            doc_editor,
            task_mgr,
            lambda: drop_cmd._on_drop(
                None, Gio.File.new_for_path(str(SWITCH_PLATE)), 10, 20
            ),
        )

    first = await drop_at(700.0, 450.0)
    second = await drop_at(300.0, 250.0)

    assert _frame_centre(first) == pytest.approx((700, 450))
    assert _frame_centre(second) == pytest.approx((300, 250))


@pytest.fixture
def file_cmd_editor(context_initializer):
    """A DocEditor whose task manager is a mock (nothing runs)."""
    from swiftcut.core.doc import Doc
    from swiftcut.doceditor.editor import DocEditor
    from swiftcut.shared.tasker.manager import TaskManager

    editor = DocEditor(MagicMock(spec=TaskManager), context_initializer, Doc())
    yield editor
    editor.cleanup()


def test_unsupported_files_are_skipped(file_cmd_editor, tmp_path):
    """
    Files no importer supports are skipped, and reported as such. On
    macOS an unknown suffix must not reach the Ruida importer through
    application/octet-stream.
    """
    path = tmp_path / "notes.xyz"
    path.write_bytes(b"\x00\x01not a drawing")
    win = MagicMock()

    with patch.object(import_handler, "import_file_at_position") as route:
        imported = import_handler.import_files(
            win, file_cmd_editor, [Gio.File.new_for_path(str(path))]
        )

    assert imported is False
    route.assert_not_called()


def _dialog_response_handler(start):
    """Runs an import entry with a stand-in ImportDialog; returns the
    handler it connected to the dialog's response."""
    with patch.object(import_handler, "ImportDialog") as dialog_cls:
        start()
    return dialog_cls.return_value.response.connect.call_args.args[0]


PIECES = ImportOptions(grouping=ImportGrouping.PIECES)


@pytest.mark.parametrize(
    "kwargs, split_paths, options",
    [
        ({}, False, None),
        ({"split_paths": False}, False, None),
        ({"split_paths": True}, True, None),
        ({"split_paths": False, "options": PIECES}, False, PIECES),
    ],
)
def test_the_import_as_choice_reaches_the_import(kwargs, split_paths, options):
    editor = MagicMock()
    editor.file.get_importer_info.return_value = (None, set())
    spec = PassthroughSpec()
    handler = _dialog_response_handler(
        lambda: import_handler._start_interactive_import(
            MagicMock(), editor, ARC_DXF, "image/vnd.dxf"
        )
    )

    handler(None, response_id="import", spec=spec, **kwargs)

    editor.file.load_file_from_path.assert_called_once_with(
        ARC_DXF,
        "image/vnd.dxf",
        spec,
        None,
        split_paths=split_paths,
        options=options,
    )


def test_a_reimport_takes_the_import_as_choice_without_using_it():
    editor = MagicMock()
    editor.doc.all_workpieces = []
    source = MagicMock()
    source.metadata = {"_importer_class": "DxfImporter"}
    spec = PassthroughSpec()
    handler = _dialog_response_handler(
        lambda: import_handler.start_reimport(MagicMock(), editor, source)
    )

    handler(
        None,
        response_id="import",
        spec=spec,
        split_paths=False,
        options=ImportOptions(keep_images=False),
    )

    editor.file.reimport_from_source_asset.assert_called_once_with(
        source, spec, None, None
    )


def _message_dialogs():
    return [
        window
        for window in Gtk.Window.list_toplevels()
        if isinstance(window, Adw.MessageDialog)
    ]


@pytest.mark.ui
@pytest.mark.parametrize(
    "response, scale", [("scale", True), ("cancel", False)]
)
def test_oversize_dialog_answers_scale_or_cancel(response, scale):
    """The dialog offers Scale to fit and Cancel; closing it cancels.
    It returns at once and answers on the response."""
    answers = []
    import_handler.ask_scale_to_fit(
        None,
        Path("big.svg"),
        (2000.0, 1000.0),
        (1400.0, 900.0),
        answers.append,
    )
    (dialog,) = _message_dialogs()
    try:
        assert answers == []
        assert dialog.has_response("scale")
        assert dialog.has_response("cancel")
        assert dialog.get_close_response() == "cancel"
        assert "2000 x 1000 mm" in dialog.get_body()
        assert "1400 x 900 mm" in dialog.get_body()

        dialog.response(response)

        assert answers == [scale]
    finally:
        dialog.destroy()


@pytest.mark.parametrize("kind", ["folder", "broken-link", "missing", "type"])
def test_a_file_that_cannot_be_imported_says_so(kind, tmp_path):
    """
    A folder named like a drawing, a link to nothing, a file gone since
    it was chosen and a file of no known type used to be skipped in
    silence, or (the first three) to raise in the dialog's constructor.
    """
    target = tmp_path / ("thing.svg" if kind != "type" else "thing.xyz")
    if kind == "folder":
        target.mkdir()
    elif kind == "broken-link":
        target.symlink_to(tmp_path / "nothing.svg")
    elif kind == "type":
        target.write_bytes(b"x")
    editor = MagicMock()
    editor.file.get_importer_info.return_value = (None, None)
    messages = []
    editor.notification_requested.send.side_effect = (
        lambda sender, message: messages.append(message)
    )

    infos = import_handler._get_file_infos(
        editor, [Gio.File.new_for_path(str(target))]
    )

    assert infos == []
    assert len(messages) == 1
    assert "thing" in messages[0]


def test_pressing_cancel_in_a_file_dialog_is_not_an_error(caplog):
    """GTK reports Cancel as an error; it is not logged as one."""
    import logging

    from gi.repository import GLib

    from swiftcut.ui_gtk.doceditor import file_dialogs

    dismissed = GLib.Error.new_literal(
        Gtk.dialog_error_quark(),
        "Dismissed by user",
        int(Gtk.DialogError.DISMISSED),
    )
    failed = GLib.Error.new_literal(
        Gtk.dialog_error_quark(), "disk full", int(Gtk.DialogError.FAILED)
    )

    with caplog.at_level(logging.INFO):
        file_dialogs.log_dialog_error("Error saving file", dismissed)
        file_dialogs.log_dialog_error("Error saving file", failed)

    levels = {r.getMessage(): r.levelno for r in caplog.records}
    assert levels["Error saving file: dismissed by the user"] == logging.INFO
    assert levels["Error saving file: disk full"] == logging.ERROR
