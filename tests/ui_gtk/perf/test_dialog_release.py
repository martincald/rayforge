# flake8: noqa: E402
"""
A closed import dialog is freed.

Its child widgets' signal handlers are its own bound methods: GTK
holds them, and they hold the dialog, a cycle through C that Python's
collector cannot see. Before the fix every import dialog stayed alive
for the rest of the session with its file's bytes, its preview and the
preview's workpiece (the monkey's seed 1: 43 dialogs after 30 imports,
glibc in use growing about 7 MB per import).
"""

import asyncio
import gc
import os
import sys
import time
import weakref
from pathlib import Path

import pytest

if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
    pytest.skip("DISPLAY not set on Linux", allow_module_level=True)

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib

from swiftcut.doceditor.editor import DocEditor
from swiftcut.image.svg.importer import SvgImporter
from swiftcut.ui_gtk.doceditor.import_dialog import ImportDialog

pytestmark = pytest.mark.ui

FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "import"
    / "illustrator_two_layers.svg"
)


def pump(seconds=0.2):
    end = time.monotonic() + seconds
    ctx = GLib.main_context_default()
    while time.monotonic() < end:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.01)


def settle(task_mgr, timeout=30.0):
    end = time.monotonic() + timeout
    while task_mgr.has_tasks():
        assert time.monotonic() < end, "tasks did not finish"
        pump(0.05)
    pump()


@pytest.mark.parametrize("how", ["cancel", "import", "while previewing"])
def test_a_closed_import_dialog_is_freed(
    how, ui_context_initializer, ui_task_mgr, caplog, monkeypatch
):
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    if how == "while previewing":
        make_preview = editor.file.generate_preview

        async def slow_preview(*args, **kwargs):
            await asyncio.sleep(0.5)
            return await make_preview(*args, **kwargs)

        monkeypatch.setattr(editor.file, "generate_preview", slow_preview)
    window = Adw.Window()
    window.present()
    refs = []
    for _ in range(3):
        dialog = ImportDialog(
            parent=window,
            editor=editor,
            file_path=FIXTURE,
            mime_type=SvgImporter.mime_types[0],
            features=SvgImporter.features,
        )
        dialog.response.connect(lambda sender, **kw: None, weak=False)
        dialog.present(window)
        if how == "while previewing":
            # Closed while its preview is still being made: the preview
            # ends without error and the dialog is freed after it.
            assert ui_task_mgr.has_tasks()
            dialog.close()
            pump(0.1)  # the release runs at idle, the preview still waits
        else:
            settle(ui_task_mgr)
            assert dialog._preview_result is not None
        if how == "while previewing":
            pass
        elif how == "import":
            dialog._on_import_clicked(None)
        else:
            dialog.close()
        refs.append(weakref.ref(dialog))
        del dialog
        settle(ui_task_mgr)
        pump(0.5)
    gc.collect()
    pump()
    gc.collect()
    alive = sum(r() is not None for r in refs)
    window.destroy()
    editor.cleanup()
    assert alive == 0, f"{alive} of 3 closed import dialogs still alive"
    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert not errors, errors[0].getMessage()
