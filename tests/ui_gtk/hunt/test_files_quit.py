# flake8: noqa: E402
"""Unsaved work, and every way a window can lose it."""

import os
import sys
import time
from types import SimpleNamespace

import pytest

if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
    pytest.skip("needs a display", allow_module_level=True)

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib

from swiftcut.core.doc import Doc
from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor import recovery
from swiftcut.ui_gtk.mainwindow import MainWindow
from swiftcut.ui_gtk.recovery_offer import offer_recovery

pytestmark = pytest.mark.ui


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

    name = request.node.name.replace("_", "-").replace("[", "-")
    app = TestApp(application_id=f"org.swiftcut.swiftcut.test.{name[:40]}")
    app.register(None)
    app.set_default()
    app.activate()
    window = app.win
    window.present()
    _iterate(0.5)
    yield window
    window.doc_editor.cleanup()
    window.destroy()
    app.quit()
    _iterate()


def _unsaved_shape(win):
    editor = win.doc_editor
    shape = WorkPiece(name="an hour of work")
    shape.set_size(40, 30)
    editor.edit.add_items([shape])
    assert not editor.is_saved


@pytest.mark.parametrize(
    "settings",
    [
        "written",
        pytest.param(
            "not written",
            marks=pytest.mark.xfail(
                strict=True, reason="the failed write ends in a plain close"
            ),
        ),
    ],
)
def test_quit_asks_before_unsaved_work_is_dropped(
    win, ui_context_initializer, settings
):
    config_file = ui_context_initializer.config_mgr.filepath
    _unsaved_shape(win)
    win.set_default_size(1200, 760)  # The window was resized.
    _iterate(0.3)

    if settings == "not written":
        if os.geteuid() == 0:
            pytest.skip("root writes anywhere")
        config_file.parent.chmod(0o500)
    try:
        win.close()
        _iterate(0.5)
        asked = win.get_visible_dialog()
        shown = win.get_visible()
    finally:
        config_file.parent.chmod(0o700)

    assert shown, "the window closed with unsaved work and no question"
    assert isinstance(asked, Adw.AlertDialog)
    asked.force_close()
    _iterate()


@pytest.mark.xfail(strict=True, reason="set outside the undo history")
def test_a_new_layer_colour_is_an_unsaved_change(win, ui_context_initializer):
    from swiftcut.ui_gtk.doceditor.layer_settings_dialog import (
        LayerSettingsDialog,
    )

    editor = win.doc_editor
    layer = editor.doc.active_layer
    editor.mark_as_saved()
    dialog = LayerSettingsDialog(layer, transient_for=win, editor=editor)
    dialog.present()
    _iterate()
    before = layer.color
    red = Gdk.RGBA()
    red.parse("#ff0000")

    dialog.color_button.set_rgba(red)  # What the colour chooser does.
    _iterate()
    dialog.close()
    _iterate()

    assert before != layer.color == "#ff0000"
    assert not editor.is_saved


def _a_crashed_session(directory):
    """Leaves the snapshot of unsaved work a dead SwiftCut leaves."""
    store = recovery.RecoveryStore(directory)
    meta = {"file_path": None, "saved_at": time.time(), "version": "test"}
    assert store.write(recovery.freeze(Doc().to_dict()), meta, store.epoch)
    os.close(store._fd)  # The system drops a dead process's lock.


@pytest.mark.xfail(strict=True, reason="a closed offer counts as Discard")
def test_closing_over_the_restore_offer_keeps_the_offer(win, tmp_path):
    _a_crashed_session(tmp_path)
    store = recovery.RecoveryStore(tmp_path)
    candidate = store.claim_orphan()
    assert candidate is not None
    offer_recovery(win, store, candidate)
    _iterate(0.5)
    assert isinstance(win.get_visible_dialog(), Adw.AlertDialog)

    win.close()  # Escape does the same: neither button was pressed.
    _iterate(0.5)
    store.finish()

    next_start = recovery.RecoveryStore(tmp_path)
    offered_again = next_start.claim_orphan()
    next_start.finish()
    assert offered_again is not None


@pytest.mark.xfail(strict=True, reason="no .ryp is added to the name")
def test_a_project_saved_by_a_bare_name_can_be_opened_again(win, tmp_path):
    # The Open dialog and Open Recent show *.ryp only.
    typed = Gio.File.new_for_path(str(tmp_path / "robot plate"))
    dialog = SimpleNamespace(save_finish=lambda _result: typed)

    win.project_cmd._on_save_project_response(dialog, None, win, None)

    assert win.doc_editor.is_saved
    assert [p.name for p in tmp_path.glob("*.ryp")] == ["robot plate.ryp"]


@pytest.fixture
def answers_save_as(monkeypatch, tmp_path):
    """The Save dialog, answered a moment later as a student does."""
    path = tmp_path / "robot plate.ryp"
    dialog = SimpleNamespace(
        save_finish=lambda _result: Gio.File.new_for_path(str(path))
    )

    def show(win, callback, _initial_name=None):
        GLib.idle_add(lambda: callback(dialog, None, win))

    monkeypatch.setattr(
        "swiftcut.ui_gtk.project_cmd.file_dialogs.show_save_project_dialog",
        show,
    )
    return path


@pytest.mark.xfail(strict=True, reason="the Save dialog answers too late")
def test_save_and_quit_quits_for_a_new_project_too(win, answers_save_as):
    _unsaved_shape(win)
    win.close()
    _iterate(0.5)
    question = win.get_visible_dialog()
    assert isinstance(question, Adw.AlertDialog)

    question.set_close_response("save")
    question.force_close()  # As a press on Save.
    _iterate(0.5)

    assert answers_save_as.exists()
    assert win.doc_editor.is_saved
    assert not win.get_visible(), "saved, but the window did not close"


@pytest.mark.xfail(strict=True, reason="only an opened project is noted")
def test_a_new_project_just_saved_is_the_last_project(
    win, ui_context_initializer, answers_save_as
):
    # What the startup setting "Open last project" opens.
    _unsaved_shape(win)

    win.project_cmd.on_save_project(None, None)
    _iterate(0.5)

    assert answers_save_as.exists()
    config = ui_context_initializer.config
    assert config.last_opened_project == answers_save_as
