"""
The offer, once the main window is up, to restore the unsaved changes
of a session that did not close normally (doceditor/recovery.py).
Restored or declined, it is not made again.
"""

import logging
from datetime import datetime, timezone
from gettext import gettext as _
from pathlib import Path
from typing import TYPE_CHECKING

from gi.repository import Adw, GLib

from ..doceditor import recovery

if TYPE_CHECKING:
    from .mainwindow import MainWindow

logger = logging.getLogger(__name__)


def offer_recovery(
    win: "MainWindow",
    store: recovery.RecoveryStore,
    candidate: recovery.Candidate,
) -> Adw.AlertDialog | None:
    """
    Asks whether to restore the candidate; the dialog, or None when the
    snapshot cannot be read (it is set aside and the user told).
    """
    if candidate.damaged:
        _set_aside(win, store, candidate)
        return None
    name = (
        Path(candidate.file_path).name
        if candidate.file_path
        else _("Untitled")
    )
    saved_at = datetime.fromtimestamp(candidate.saved_at or 0, timezone.utc)
    when = saved_at.astimezone().strftime("%Y-%m-%d %H:%M")
    dialog = Adw.AlertDialog(
        heading=_("Restore Unsaved Changes?"),
        body=_(
            "SwiftCut did not close normally. Restore the unsaved changes "
            'to "{name}" from {time}?'
        ).format(name=name, time=when),
    )
    dialog.add_response("discard", _("_Discard"))
    dialog.add_response("restore", _("_Restore"))
    dialog.set_default_response("restore")
    dialog.set_close_response("discard")
    dialog.set_response_appearance("restore", Adw.ResponseAppearance.SUGGESTED)
    dialog.set_response_appearance(
        "discard", Adw.ResponseAppearance.DESTRUCTIVE
    )

    answered = []

    def on_response(_dialog, response: str):
        if answered:
            return
        answered.append(response)
        if response == "restore":
            _restore(win, store, candidate)
        else:
            _decline(store, candidate)

    dialog.connect("response", on_response)
    dialog.present(win)
    return dialog


def _restore(win, store, candidate) -> None:
    editor = win.doc_editor

    def again_when_loaded() -> bool:
        _restore(win, store, candidate)
        return GLib.SOURCE_REMOVE

    if editor.file.loading:
        # A project still loading (given at startup, or opened while the
        # offer was up) would replace the restored document when it
        # lands, marked saved, and the adopted snapshot would go with it.
        # Once it is in, start over: the question about unsaved work is
        # asked about the document then (work done meanwhile included).
        GLib.timeout_add(100, again_when_loaded)
        return

    # The document the question about unsaved work is asked about: an
    # answer is for it only.
    asked_about = editor.doc

    def restore_now():
        if editor.file.loading or editor.doc is not asked_about:
            # A load began while the question was up, or another
            # document came in meanwhile: start over, so the question is
            # asked about the document there is now.
            GLib.timeout_add(100, again_when_loaded)
            return
        try:
            restored = recovery.restore(editor, store, candidate)
        except OSError as e:
            logger.warning(f"Could not keep the restored snapshot: {e}")
            restored = True
        if not restored:
            _set_aside(win, store, candidate)
            return
        win.on_doc_changed(editor.doc)
        editor.notification_requested.send(
            win, message=_("Unsaved changes restored")
        )

    if editor.is_saved:
        restore_now()
        return

    def saved(success: bool):
        if success and editor.is_saved:
            restore_now()
        else:
            # Not saved (Save As dismissed, or the save failed): the
            # offer is made again, nothing is lost.
            offer_recovery(win, store, candidate)

    def on_unsaved_changes(response: str):
        if response == "cancel":
            return
        if editor.doc is not asked_about:
            # Saving or discarding would be about another document.
            GLib.timeout_add(100, again_when_loaded)
            return
        if response == "save":
            # Untitled, it saves once the Save As dialog answers.
            win.project_cmd.on_save_project(None, None, then=saved)
            return
        restore_now()

    win.project_cmd.show_unsaved_changes_dialog(on_unsaved_changes)


def _decline(store, candidate) -> None:
    try:
        store.decline(candidate)
    except OSError as e:
        logger.warning(f"Could not set the declined snapshot aside: {e}")


def _set_aside(win, store, candidate) -> None:
    try:
        kept = store.set_aside(candidate)
    except OSError as e:
        logger.warning(f"Could not set the damaged snapshot aside: {e}")
        kept = candidate.snapshot
    win.doc_editor.notification_requested.send(
        win,
        message=_(
            "The unsaved changes from the last session could not be "
            "read. The file was kept as {path}."
        ).format(path=kept),
        persistent=True,
    )
