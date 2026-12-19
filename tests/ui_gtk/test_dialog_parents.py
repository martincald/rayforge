# flake8: noqa: E402
"""
Every dialog the app opens belongs to the main window.

A dialog with no parent is a toplevel of its own; on macOS, over a
full-screen window, it can open on another Space or behind it, and the
app looks frozen or empty. So each dialog is either an Adw.Dialog
presented inside the main window, or a window transient for it.
"""

import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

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

from swiftcut.ui_gtk.doceditor import import_handler
from swiftcut.ui_gtk.mainwindow import MainWindow
from swiftcut.ui_gtk.settings.settings_dialog import SettingsWindow

pytestmark = pytest.mark.ui

SVG = Path(__file__).parent.parent / "image" / "svg" / "circle.svg"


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


def _toplevels() -> set[Gtk.Window]:
    return set(Gtk.Window.list_toplevels())


def _owned_by(win: MainWindow, dialog) -> bool:
    """An Adw.Dialog is inside the window; a window is transient for it."""
    if isinstance(dialog, Adw.Dialog):
        return dialog.get_root() is win
    return dialog.get_transient_for() is win


# Opened from the menu or a shortcut: (name, how, modal?). Windows the
# user may keep open beside the main window are not modal.
WINDOW_ENTRIES = [
    ("about", lambda w: w.show_about_dialog(None, None), False),
    ("job history", lambda w: w.show_job_history(None, None), False),
    ("getting started", lambda w: w.show_getting_started(None, None), False),
    ("tours", lambda w: w.show_tours(None, None), False),
    ("settings", lambda w: w.show_settings(None, None), False),
    ("machine settings", lambda w: w.show_machine_settings(None, None), False),
    ("debug log", lambda w: w.on_save_debug_log(None, None), True),
]


@pytest.mark.parametrize(
    "name, open_it, modal", WINDOW_ENTRIES, ids=[e[0] for e in WINDOW_ENTRIES]
)
def test_window_dialogs_are_transient_for_the_main_window(
    win, name, open_it, modal
):
    before = _toplevels()
    open_it(win)
    _iterate(0.5)
    new = [t for t in _toplevels() - before if t.get_visible()]
    assert new, f"{name} opened nothing"
    try:
        for dialog in new:
            assert _owned_by(win, dialog), f"{name}: {type(dialog)} orphan"
            if modal:
                assert dialog.get_modal(), f"{name} should be modal"
    finally:
        for dialog in new:
            dialog.destroy()
        _iterate()


def test_import_dialogs_are_attached_inside_the_main_window(win):
    editor = win.doc_editor
    from swiftcut.image.registry import importer_registry

    importer_cls = importer_registry.get_by_name("SvgImporter")
    import_handler._start_interactive_import(
        win, editor, SVG, importer_cls.mime_types[0]
    )
    _iterate(0.5)
    dialog = win.get_visible_dialog()
    assert isinstance(dialog, Adw.Dialog)
    assert dialog.get_root() is win
    assert _owned_by(win, dialog)
    dialog.force_close()
    _iterate()


def test_oversize_and_unsaved_changes_dialogs_are_inside_the_window(win):
    import_handler.ask_scale_to_fit(
        win, SVG, (2000.0, 1000.0), (1400.0, 900.0), lambda scale: None
    )
    _iterate(0.3)
    dialog = win.get_visible_dialog()
    assert isinstance(dialog, Adw.AlertDialog)
    assert _owned_by(win, dialog)
    dialog.force_close()
    _iterate()

    win.project_cmd.show_unsaved_changes_dialog(lambda response: None)
    _iterate(0.3)
    dialog = win.get_visible_dialog()
    assert isinstance(dialog, Adw.AlertDialog)
    assert _owned_by(win, dialog)
    dialog.force_close()
    _iterate()


def test_file_choosers_are_given_the_main_window():
    """Gtk.FileDialog gets its parent from the call; each is passed it."""
    from swiftcut.ui_gtk.doceditor import file_dialogs

    noop = lambda *args: None
    entries = [
        ("open", lambda w: file_dialogs.show_import_dialog(w, None, noop)),
        ("save", lambda w: file_dialogs.show_export_rd_dialog(w, noop)),
        ("save", lambda w: file_dialogs.show_export_object_dialog(w, noop)),
        ("save", lambda w: file_dialogs.show_export_document_dialog(w, noop)),
        ("open", lambda w: file_dialogs.show_open_project_dialog(w, noop)),
        ("save", lambda w: file_dialogs.show_save_project_dialog(w, noop)),
    ]
    sentinel = object()
    for method, call in entries:
        with patch.object(Gtk.FileDialog, "new") as new:
            call(sentinel)
        chooser = new.return_value
        assert getattr(chooser, method).call_args[0][0] is sentinel, method


def test_dialog_parent_resolves_when_called_not_from_a_stale_widget(win):
    from swiftcut.ui_gtk.shared.dialog_parent import dialog_parent

    assert dialog_parent(win.surface) is win
    orphan = Gtk.Button()
    app = win.get_application()
    assert dialog_parent(orphan) is app.get_active_window() or (
        dialog_parent(orphan) is win
    )
    assert dialog_parent(None) is not None


def test_dialog_windows_are_sized_to_fit_inside_a_small_parent(win):
    """
    A window made for a roomy desktop (Settings asks for 800 x 800)
    opens inside a small main window or screen, not past its edges.
    """
    win.set_default_size(900, 600)
    win.set_size_request(900, 600)
    _iterate(0.6)
    parent_w, parent_h = win.get_width(), win.get_height()
    assert parent_h <= 700

    dialog = SettingsWindow(transient_for=win)
    dialog.present()
    _iterate(0.5)
    try:
        width, height = dialog.get_default_size()
        assert width <= parent_w
        assert height <= parent_h
    finally:
        dialog.destroy()
        _iterate()
