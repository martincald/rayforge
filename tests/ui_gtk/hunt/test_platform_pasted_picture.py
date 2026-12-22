"""A picture pasted from the system clipboard waits in the import dialog
for as long as the student needs.

The app writes it to a temporary file and opens the import dialog on
it. The timers that would run while the dialog is open are run here by
hand instead of waiting for them.
"""

import time
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.ui

#: Seconds a student spends in the import dialog.
THINKING_S = 30


@pytest.fixture
def paste(ui_context_initializer, ui_task_mgr, monkeypatch):
    """Pastes a picture; gives the editor, the dialog and the timers."""
    import gi

    gi.require_version("Gtk", "4.0")
    from gi.repository import Adw, Gdk, GLib, Gtk

    from swiftcut.doceditor.editor import DocEditor
    from swiftcut.ui_gtk.canvas2d import drag_drop_cmd
    from swiftcut.ui_gtk.doceditor import import_handler

    timers, dialogs = [], []

    class Timers:
        def __getattr__(self, name):
            return getattr(GLib, name)

        def timeout_add_seconds(self, seconds, function, *args):
            timers.append((seconds, function, args))
            return len(timers)

    class Dialog(import_handler.ImportDialog):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            dialogs.append(self)

    monkeypatch.setattr(drag_drop_cmd, "GLib", Timers())
    monkeypatch.setattr(import_handler, "ImportDialog", Dialog)

    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    window = Gtk.Window()
    window.doc_editor = editor
    window.toast_overlay = Adw.ToastOverlay()
    window.item_revealer = Gtk.Revealer()
    window.set_child(window.toast_overlay)
    window.present()

    size = 60
    red = bytes([200, 0, 0, 255])
    texture = Gdk.MemoryTexture.new(
        size,
        size,
        Gdk.MemoryFormat.R8G8B8A8,
        GLib.Bytes.new(red * size * size),
        size * 4,
    )
    command = drag_drop_cmd.DragDropCmd(window, SimpleNamespace())
    path = command._save_texture_to_temp_file(texture)
    command._import_temp_file_and_cleanup(path)

    def wait_until(ready):
        loop = GLib.main_context_default()
        deadline = time.monotonic() + 30
        settled = 0
        while settled < 5:
            assert time.monotonic() < deadline, "nothing settled"
            while loop.pending():
                loop.iteration(False)
            done = ready() and not ui_task_mgr.has_tasks()
            settled = settled + 1 if done else 0
            time.sleep(0.02)

    (dialog,) = dialogs
    wait_until(dialog.import_button.get_sensitive)
    yield SimpleNamespace(
        editor=editor, dialog=dialog, timers=timers, wait_until=wait_until
    )
    dialog.force_close()
    window.destroy()
    editor.cleanup()
    path.unlink(missing_ok=True)


@pytest.mark.parametrize("seconds", [0, THINKING_S])
def test_a_pasted_picture_is_imported_when_the_dialog_is_confirmed(
    paste, seconds
):
    for due, function, args in paste.timers:
        if due <= seconds:
            function(*args)

    paste.dialog._on_import_clicked(None)
    paste.wait_until(lambda: True)

    assert len(paste.editor.doc.all_workpieces) == 1


@pytest.mark.parametrize("answer", ["import", "cancel"])
def test_the_file_of_a_pasted_picture_goes_with_the_dialog(paste, answer):
    path = paste.dialog.file_path
    assert path.exists()

    if answer == "import":
        paste.dialog._on_import_clicked(None)
    else:
        paste.dialog._on_cancel_clicked(None)
    paste.wait_until(lambda: not path.exists())

    imported = len(paste.editor.doc.all_workpieces)
    assert imported == (1 if answer == "import" else 0)
