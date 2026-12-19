# flake8: noqa: E402
"""
The restore offer after SwiftCut did not close normally
(ui_gtk/recovery_offer.py): an Adw.AlertDialog in the main window;
Restore opens the snapshot unsaved under its original name, Discard
sets it aside, a damaged snapshot is reported and startup goes on.

RECOVERY_SHOT_DIR=<dir> also writes a screenshot of the offer there.
"""

import os
import sys
import time
from pathlib import Path

import pytest

if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
    pytest.skip(
        "DISPLAY not set on Linux, skipping UI tests. Run with xvfb-run.",
        allow_module_level=True,
    )

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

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


def _dead_session_with(directory: Path, file_path: Path | None) -> None:
    """A session that wrote a snapshot of one shape, then died."""
    doc = Doc()
    wp = WorkPiece(name="rescued")
    wp.set_size(40, 30)
    wp.pos = (20, 20)
    doc.active_layer.add_child(wp)
    store = recovery.RecoveryStore(directory)
    stamp = None
    if file_path is not None:
        # The project as the session had it open, unchanged since.
        file_path.write_bytes(b"saved project")
        stat = file_path.stat()
        stamp = [stat.st_size, stat.st_mtime_ns]
    meta = {
        "file_path": str(file_path) if file_path else None,
        "file_stamp": stamp,
        "saved_at": time.time(),
        "version": "test",
    }
    assert store.write(recovery.freeze(doc.to_dict()), meta, store.epoch)
    os.close(store._fd)


def _claim(directory: Path):
    store = recovery.RecoveryStore(directory)
    candidate = store.claim_orphan()
    assert candidate is not None
    return store, candidate


def _names(win) -> set[str]:
    return {wp.name for wp in win.doc_editor.doc.all_workpieces}


def _title(win) -> str:
    return win.header_bar.get_title_widget().get_title()


def _shoot(win: Gtk.Widget, name: str) -> None:
    out = os.environ.get("RECOVERY_SHOT_DIR")
    if not out:
        return
    from gi.repository import Graphene

    width, height = win.get_width(), win.get_height()
    snapshot = Gtk.Snapshot()
    Gtk.WidgetPaintable.new(win).snapshot(snapshot, width, height)
    node = snapshot.to_node()
    native = win.get_native()
    assert native is not None and node is not None
    renderer = native.get_renderer()
    assert renderer is not None
    Path(out).mkdir(parents=True, exist_ok=True)
    renderer.render_texture(
        node, Graphene.Rect().init(0, 0, width, height)
    ).save_to_png(str(Path(out) / name))


def test_restore_opens_the_snapshot_unsaved_under_its_name(win, tmp_path):
    directory = tmp_path / "recovery"
    plan = tmp_path / "Lab Sign.ryp"
    _dead_session_with(directory, plan)
    store, candidate = _claim(directory)

    dialog = offer_recovery(win, store, candidate)
    _iterate(0.6)
    assert dialog is not None
    assert win.get_visible_dialog() is dialog
    assert dialog.get_heading() == "Restore Unsaved Changes?"
    assert '"Lab Sign.ryp"' in dialog.get_body()
    _shoot(win, "restore-offer.png")

    dialog.emit("response", "restore")
    dialog.force_close()
    _iterate(0.5)
    assert _names(win) == {"rescued"}
    assert win.doc_editor.file_path == plan
    assert not win.doc_editor.is_saved
    assert _title(win) == "Lab Sign.ryp* - SwiftCut"
    assert store.snapshot_path.exists()
    store.finish()


def test_a_project_changed_since_is_restored_as_recovered(win, tmp_path):
    """
    Codex finding 1: the project was saved again after the snapshot
    (another instance, a sync service). Restored under its path, Save
    wrote over the newer project; restored without one, Save asks
    where, and the title says the document is recovered.
    """
    directory = tmp_path / "recovery"
    plan = tmp_path / "Lab Sign.ryp"
    _dead_session_with(directory, plan)
    plan.write_bytes(b"a newer project, saved elsewhere")
    store, candidate = _claim(directory)

    dialog = offer_recovery(win, store, candidate)
    _iterate(0.3)
    assert dialog is not None
    assert '"Lab Sign.ryp"' in dialog.get_body()
    dialog.emit("response", "restore")
    dialog.force_close()
    _iterate(0.5)
    assert _names(win) == {"rescued"}
    assert win.doc_editor.file_path is None
    assert not win.doc_editor.is_saved
    assert _title(win) == "Lab Sign.ryp (recovered)* - SwiftCut"
    assert plan.read_bytes() == b"a newer project, saved elsewhere"
    store.finish()


def test_discard_sets_it_aside_and_it_is_not_offered_again(win, tmp_path):
    directory = tmp_path / "recovery"
    _dead_session_with(directory, None)
    store, candidate = _claim(directory)

    dialog = offer_recovery(win, store, candidate)
    _iterate(0.3)
    assert dialog is not None
    assert '"Untitled"' in dialog.get_body()
    dialog.emit("response", "discard")
    dialog.force_close()
    _iterate(0.3)
    assert _names(win) == set()
    assert win.doc_editor.is_saved
    assert (directory / recovery.DECLINED_NAME).exists()
    store.finish()

    again = recovery.RecoveryStore(directory)
    assert again.claim_orphan() is None
    again.finish()


def test_restore_over_unsaved_work_asks_about_it_first(win, tmp_path):
    directory = tmp_path / "recovery"
    _dead_session_with(directory, None)
    store, candidate = _claim(directory)
    fresh = WorkPiece(name="fresh")
    fresh.set_size(10, 10)
    win.doc_editor.edit.add_items([fresh])
    assert not win.doc_editor.is_saved

    dialog = offer_recovery(win, store, candidate)
    _iterate(0.3)
    assert dialog is not None
    dialog.emit("response", "restore")
    dialog.force_close()
    _iterate(0.4)
    question = win.get_visible_dialog()
    assert isinstance(question, Adw.AlertDialog)
    assert question.get_heading() == "Unsaved Changes"
    assert _names(win) == {"fresh"}

    question.emit("response", "discard")
    question.force_close()
    _iterate(0.4)
    assert _names(win) == {"rescued"}
    assert not win.doc_editor.is_saved
    store.finish()


class _SaveAs:
    """Stands in for the Save As dialog: answers when told to."""

    def __init__(self, monkeypatch):
        from swiftcut.ui_gtk.doceditor import file_dialogs

        self.answer = None
        monkeypatch.setattr(
            file_dialogs, "show_save_project_dialog", self._show
        )

    def _show(self, win, callback, initial_name=None):
        self.answer = callback

    def save_to(self, path: Path):
        from gi.repository import Gio

        class Dialog:
            def save_finish(self, _result):
                return Gio.File.new_for_path(str(path))

        assert self.answer is not None, "Save As was not asked"
        self.answer(Dialog(), None, None)

    def dismiss(self):
        class Dialog:
            def save_finish(self, _result):
                raise GLib.Error.new_literal(
                    Gtk.dialog_error_quark(),
                    "Dismissed by user",
                    int(Gtk.DialogError.DISMISSED),
                )

        assert self.answer is not None, "Save As was not asked"
        self.answer(Dialog(), None, None)


def _restore_over_untitled_work(win, tmp_path, monkeypatch):
    directory = tmp_path / "recovery"
    _dead_session_with(directory, None)
    store, candidate = _claim(directory)
    fresh = WorkPiece(name="fresh")
    fresh.set_size(10, 10)
    win.doc_editor.edit.add_items([fresh])
    save_as = _SaveAs(monkeypatch)
    dialog = offer_recovery(win, store, candidate)
    _iterate(0.3)
    assert dialog is not None
    dialog.emit("response", "restore")
    dialog.force_close()
    _iterate(0.4)
    question = win.get_visible_dialog()
    assert isinstance(question, Adw.AlertDialog)
    assert question.get_heading() == "Unsaved Changes"
    question.emit("response", "save")
    question.force_close()
    _iterate(0.4)
    return store, save_as


def test_restore_goes_on_once_save_as_saved_the_untitled_work(
    win, tmp_path, monkeypatch
):
    """
    Codex finding 7: Restore, then Save in the unsaved-changes question,
    on an untitled document: the save waits for the Save As dialog, and
    the restore asked for was dropped. It goes on once the work is
    saved.
    """
    store, save_as = _restore_over_untitled_work(win, tmp_path, monkeypatch)
    assert _names(win) == {"fresh"}, "nothing replaced before the save"
    kept = tmp_path / "kept.ryp"
    save_as.save_to(kept)
    _iterate(0.5)
    assert kept.exists()
    assert _names(win) == {"rescued"}
    assert not win.doc_editor.is_saved
    assert store.snapshot_path.exists(), "adopted as this session's"
    store.finish()


def test_the_offer_comes_back_when_save_as_is_dismissed(
    win, tmp_path, monkeypatch
):
    """Save As dismissed: nothing is lost, the offer is made again."""
    store, save_as = _restore_over_untitled_work(win, tmp_path, monkeypatch)
    save_as.dismiss()
    _iterate(0.5)
    assert _names(win) == {"fresh"}
    again = win.get_visible_dialog()
    assert isinstance(again, Adw.AlertDialog)
    assert again.get_heading() == "Restore Unsaved Changes?"
    again.emit("response", "discard")
    again.force_close()
    _iterate(0.3)
    store.finish()


def test_the_offer_comes_back_when_save_as_cannot_open(
    win, tmp_path, monkeypatch
):
    """The Save As chooser fails to open (it will never answer): the
    offer is made again, the restore is not left hanging."""
    from swiftcut.ui_gtk.doceditor import file_dialogs

    def cannot_open(*args, **kwargs):
        raise RuntimeError("no file chooser")

    monkeypatch.setattr(file_dialogs, "show_save_project_dialog", cannot_open)
    directory = tmp_path / "recovery"
    _dead_session_with(directory, None)
    store, candidate = _claim(directory)
    fresh = WorkPiece(name="fresh")
    fresh.set_size(10, 10)
    win.doc_editor.edit.add_items([fresh])
    dialog = offer_recovery(win, store, candidate)
    _iterate(0.3)
    assert dialog is not None
    dialog.emit("response", "restore")
    dialog.force_close()
    _iterate(0.4)
    question = win.get_visible_dialog()
    assert isinstance(question, Adw.AlertDialog)
    question.emit("response", "save")
    question.force_close()
    _iterate(0.4)
    again = win.get_visible_dialog()
    assert isinstance(again, Adw.AlertDialog)
    assert again.get_heading() == "Restore Unsaved Changes?"
    again.emit("response", "discard")
    again.force_close()
    _iterate(0.3)
    store.finish()


def test_a_damaged_snapshot_does_not_block_startup(win, tmp_path):
    directory = tmp_path / "recovery"
    directory.mkdir()
    (directory / "dead-1.lock").write_bytes(b"")
    (directory / "dead-1.ryp").write_bytes(b"PK\x03\x04 truncated")
    store, candidate = _claim(directory)
    assert candidate.damaged

    assert offer_recovery(win, store, candidate) is None
    _iterate(0.4)
    assert win.get_visible_dialog() is None
    assert (directory / "dead-1.ryp.corrupt").exists()
    toasts = [t.get_title() for t in win._active_toasts]
    assert any("could not be read" in t for t in toasts), toasts

    # The window carries on as usual.
    wp = WorkPiece(name="after")
    wp.set_size(10, 10)
    win.doc_editor.edit.add_items([wp])
    assert _names(win) == {"after"}
    store.finish()


def test_restore_waits_for_a_project_still_loading(win, tmp_path, monkeypatch):
    """
    Codex review of the final diff: a project given at startup loads in
    the background while the offer is up; restored before it landed, the
    load then replaced the recovered document (marked saved, so the
    adopted snapshot went too). Restore waits until the load is in.
    """
    directory = tmp_path / "recovery"
    _dead_session_with(directory, tmp_path / "Lab Sign.ryp")
    store, candidate = _claim(directory)
    state = {"loading": True}
    monkeypatch.setattr(
        type(win.doc_editor.file),
        "loading",
        property(lambda self: state["loading"]),
    )

    dialog = offer_recovery(win, store, candidate)
    _iterate(0.6)
    dialog.emit("response", "restore")
    dialog.force_close()
    _iterate(0.5)
    assert _names(win) != {"rescued"}, "not while a project is loading"

    state["loading"] = False
    _iterate(0.6)
    assert _names(win) == {"rescued"}
    store.finish()


def test_work_done_while_restore_waited_for_a_load_is_asked_about(
    win, tmp_path, monkeypatch
):
    """
    Astra review: Restore accepted on a saved document while a project
    loaded, then an edit (an import that waited for the load) made the
    document unsaved before the restore ran: the restore replaced it
    without asking. Once the load is in, Restore asks again about
    unsaved work.
    """
    directory = tmp_path / "recovery"
    _dead_session_with(directory, None)
    store, candidate = _claim(directory)
    state = {"loading": True}
    monkeypatch.setattr(
        type(win.doc_editor.file),
        "loading",
        property(lambda self: state["loading"]),
    )
    assert win.doc_editor.is_saved

    dialog = offer_recovery(win, store, candidate)
    _iterate(0.6)
    dialog.emit("response", "restore")
    dialog.force_close()
    _iterate(0.3)

    late = WorkPiece(name="late")
    late.set_size(10, 10)
    win.doc_editor.edit.add_items([late])
    assert not win.doc_editor.is_saved
    state["loading"] = False
    _iterate(0.6)

    assert _names(win) == {"late"}, "unsaved work is not replaced unasked"
    question = win.get_visible_dialog()
    assert isinstance(question, Adw.AlertDialog)
    assert question.get_heading() == "Unsaved Changes"
    question.emit("response", "cancel")
    question.force_close()
    _iterate(0.3)
    assert _names(win) == {"late"}
    store.finish()


def test_an_answer_about_a_replaced_document_is_not_applied(
    win, tmp_path, monkeypatch
):
    """
    Codex review of the review fixes: Restore asked about unsaved work
    in document A; before the answer, another project replaced A (a
    background load) and was edited. "Don't Save" then replaced that
    project with the snapshot, unasked. An answer applies only to the
    document it was asked about; otherwise Restore starts over.
    """
    directory = tmp_path / "recovery"
    _dead_session_with(directory, None)
    store, candidate = _claim(directory)
    mine = WorkPiece(name="mine")
    mine.set_size(10, 10)
    win.doc_editor.edit.add_items([mine])
    assert not win.doc_editor.is_saved

    dialog = offer_recovery(win, store, candidate)
    _iterate(0.6)
    dialog.emit("response", "restore")
    dialog.force_close()
    _iterate(0.3)
    question = win.get_visible_dialog()
    assert isinstance(question, Adw.AlertDialog)

    other = Doc()
    win.doc_editor.set_doc(other)
    theirs = WorkPiece(name="theirs")
    theirs.set_size(10, 10)
    win.doc_editor.edit.add_items([theirs])
    _iterate(0.3)
    question.emit("response", "discard")
    question.force_close()
    _iterate(0.6)

    assert _names(win) == {"theirs"}, "the other project is not replaced"
    again = win.get_visible_dialog()
    assert isinstance(again, Adw.AlertDialog), "asked about this document"
    again.emit("response", "cancel")
    again.force_close()
    _iterate(0.3)
    assert _names(win) == {"theirs"}
    store.finish()
