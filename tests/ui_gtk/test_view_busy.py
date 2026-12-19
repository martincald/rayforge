"""While the canvas makes many elements in idle slices the document is
busy, like while the pipeline works, and an action on a selection
still waiting for its elements acts on all of it."""

import time
from unittest.mock import patch

import pytest
from gi.repository import Adw, GLib
from raygeo.geo import Geometry

from swiftcut.core.workpiece import WorkPiece
from swiftcut.ui_gtk.canvas2d.elements.workpiece import WorkPieceElement
from swiftcut.ui_gtk.mainwindow import MainWindow

pytestmark = pytest.mark.ui

MANY = 300


def _iterate(duration=0.2):
    ctx = GLib.main_context_default()
    end = time.monotonic() + duration
    while time.monotonic() < end:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.01)


@pytest.fixture
def win(ui_context_initializer, request):
    class TestApp(Adw.Application):
        def do_activate(self):
            self.win = MainWindow(application=self)
            self.win.set_default_size(1280, 800)

    test_name = request.node.name.replace("_", "-")
    app = TestApp(application_id=f"org.swiftcut.swiftcut.test.{test_name}")
    app.register(None)
    app.activate()
    window = app.win
    window.present()
    _iterate(0.5)
    yield window
    window.doc_editor.cleanup()
    window.destroy()
    app.quit()
    _iterate()


def _pieces(n):
    wps = []
    for i in range(n):
        geo = Geometry()
        geo.move_to(0.0, 0.0)
        geo.line_to(1.0, 0.0)
        geo.line_to(1.0, 1.0)
        geo.close_path()
        wp = WorkPiece(name=f"s{i}")
        wp._edited_boundaries = geo
        wp.set_size(4, 4)
        wp.pos = (5 * (i % 30), 5 * (i // 30))
        wps.append(wp)
    return wps


def _settle_editor(editor, timeout=60.0):
    ctx = GLib.main_context_default()
    deadline = time.monotonic() + timeout
    while editor.is_processing:
        assert time.monotonic() < deadline
        ctx.iteration(False)


def _element_count(win):
    return sum(
        isinstance(e, WorkPieceElement)
        for e in win.surface.root.get_all_children_recursive()
    )


def test_the_editor_is_busy_until_every_element_is_made(win):
    from swiftcut.shared.util.idle_scheduler import idle_scheduler

    editor = win.doc_editor
    editor.doc.active_layer.add_children(_pieces(MANY))

    assert idle_scheduler.busy and editor.is_processing
    ctx = GLib.main_context_default()
    deadline = time.monotonic() + 30
    while idle_scheduler.busy:
        assert time.monotonic() < deadline
        ctx.iteration(False)
    assert _element_count(win) == MANY
    assert editor._busy_task_count == 0


def test_an_action_acts_on_the_whole_selection_still_coming(win):
    from swiftcut.shared.util.idle_scheduler import idle_scheduler

    editor = win.doc_editor
    layer = editor.doc.active_layer
    wps = _pieces(MANY)
    layer.add_children(wps)
    win.surface.select_items(wps)
    # A slice makes (and selects) some of the elements, and the next
    # refresh of the actions enables Remove.
    while not win.surface.get_selected_elements():
        GLib.main_context_default().iteration(False)
    win._update_actions_and_ui()
    assert idle_scheduler.busy, "the elements are still coming"
    assert win.action_manager.get_action("remove").get_enabled()
    entries = len(editor.history_manager.undo_stack)

    win.activate_action("win.remove", None)

    assert layer.get_content_items() == []
    assert len(editor.history_manager.undo_stack) == entries + 1


def test_a_project_is_built_in_the_background(win, tmp_path):
    """
    Opening a project reads and builds its document in a task: the
    window keeps running meanwhile, then the document replaces the
    current one and its elements come in slices.
    """
    from swiftcut.shared.tasker import task_mgr

    editor = win.doc_editor
    editor.doc.active_layer.add_children(_pieces(MANY))
    path = tmp_path / "many.ryp"
    assert editor.file.save_project_to_path(path)
    _settle_editor(editor)
    old_doc = editor.doc

    with patch.object(win.project_cmd, "add_to_recent_manager"):
        win.load_project(path)
        assert editor.doc is old_doc, "built in the background"
        assert task_mgr.has_tasks(), "shown as a task"
        assert not win.get_sensitive(), "no edit of the old document"
        assert editor.is_processing, "scripts wait for the document"
        deadline = time.monotonic() + 30
        while editor.doc is old_doc or _element_count(win) < MANY:
            assert time.monotonic() < deadline
            GLib.main_context_default().iteration(False)

    assert editor.file_path == path
    assert len(editor.doc.all_workpieces) == MANY
    assert _element_count(win) == MANY
    assert win.get_sensitive()


SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="20mm" height="20mm"'
    ' viewBox="0 0 20 20"><rect x="2" y="2" width="16" height="16"'
    ' fill="none" stroke="black"/></svg>'
)


def test_a_load_while_elements_come_and_an_import_meanwhile(win, tmp_path):
    """
    A project opened while the canvas still makes elements of the
    current document: no element of the old document stays, nothing
    stays busy, and a file imported while the project builds goes into
    the project (as `swiftcut project.ryp shape.svg` does).
    """
    from swiftcut.shared.tasker import task_mgr
    from swiftcut.shared.util.idle_scheduler import idle_scheduler

    editor = win.doc_editor
    editor.doc.active_layer.add_children(_pieces(MANY))
    path = tmp_path / "many.ryp"
    assert editor.file.save_project_to_path(path)
    _iterate()
    svg = tmp_path / "shape.svg"
    svg.write_text(SVG)
    editor.doc.active_layer.add_children(_pieces(MANY))
    assert idle_scheduler.busy, "the old document's elements still come"
    old_doc = editor.doc

    build = type(editor.file)._build_project_doc

    def slow_build(self, file_path):
        # A big project: the import is done well before it is built.
        time.sleep(1.5)
        return build(self, file_path)

    with (
        patch.object(win.project_cmd, "add_to_recent_manager"),
        patch.object(type(editor.file), "_build_project_doc", slow_build),
    ):
        win.load_project(path)
        editor.file.load_file_from_path(svg, "image/svg+xml", None)
        deadline = time.monotonic() + 60
        while (
            editor.doc is old_doc
            or len(editor.doc.all_workpieces) < MANY + 1
            or idle_scheduler.busy
            or task_mgr.has_tasks()
        ):
            assert time.monotonic() < deadline
            GLib.main_context_default().iteration(False)
    _iterate()

    assert len(editor.doc.all_workpieces) == MANY + 1
    uids = {wp.uid for wp in editor.doc.all_workpieces}
    elements = [
        e
        for e in win.surface.root.get_all_children_recursive()
        if isinstance(e, WorkPieceElement)
    ]
    assert {e.data.uid for e in elements} == uids
    assert all(e.data.doc is editor.doc for e in elements)
    assert editor._busy_task_count == 0
    assert win.get_sensitive()


def test_an_import_placed_as_a_project_opens_goes_into_it(win, tmp_path):
    """
    A project opened while an import is being placed: the import goes
    into the project, not into the document it replaces.
    """
    from swiftcut.shared.tasker import task_mgr
    from swiftcut.shared.util.idle_scheduler import idle_scheduler

    editor = win.doc_editor
    editor.doc.active_layer.add_children(_pieces(MANY))
    path = tmp_path / "many.ryp"
    assert editor.file.save_project_to_path(path)
    _iterate()
    svg = tmp_path / "shape.svg"
    svg.write_text(SVG)
    file_cmd = type(editor.file)
    build = file_cmd._build_project_doc
    place = file_cmd._position_newly_imported_items
    opened = []

    def slow_build(self, file_path):
        time.sleep(1.5)
        return build(self, file_path)

    def place_as_it_opens(self, items, pos):
        if not opened:
            # The user opens the project while the import is placed.
            opened.append(True)
            idle_scheduler.call_soon(win.load_project, path)
            time.sleep(0.5)
        return place(self, items, pos)

    old_doc = editor.doc
    with (
        patch.object(win.project_cmd, "add_to_recent_manager"),
        patch.object(file_cmd, "_build_project_doc", slow_build),
        patch.object(
            file_cmd, "_position_newly_imported_items", place_as_it_opens
        ),
    ):
        editor.file.load_file_from_path(svg, "image/svg+xml", None)
        ctx = GLib.main_context_default()
        deadline = time.monotonic() + 60
        while not editor.file.loading:
            assert time.monotonic() < deadline
            ctx.iteration(False)
        while (
            len(editor.doc.all_workpieces) < MANY + 1
            or idle_scheduler.busy
            or task_mgr.has_tasks()
        ):
            assert time.monotonic() < deadline
            ctx.iteration(False)
    _iterate()

    assert editor.doc is not old_doc
    assert len(editor.doc.all_workpieces) == MANY + 1
    assert win.get_sensitive()
    _settle_editor(editor)  # nothing left counted busy


def test_a_missing_project_asked_for_meanwhile_keeps_the_window_still(
    win, tmp_path
):
    """
    A second project asked for while one builds, and missing: the
    window takes no input until the first is in.
    """
    editor = win.doc_editor
    editor.doc.active_layer.add_children(_pieces(3))
    path = tmp_path / "few.ryp"
    assert editor.file.save_project_to_path(path)
    _settle_editor(editor)
    build = type(editor.file)._build_project_doc

    def slow_build(self, file_path):
        time.sleep(1.0)
        return build(self, file_path)

    old_doc = editor.doc
    with (
        patch.object(win.project_cmd, "add_to_recent_manager"),
        patch.object(type(editor.file), "_build_project_doc", slow_build),
    ):
        win.load_project(path)
        win.load_project(tmp_path / "gone.ryp")
        assert not win.get_sensitive(), "no input while it builds"
        deadline = time.monotonic() + 30
        while editor.doc is old_doc:
            assert not win.get_sensitive(), "no input while it builds"
            assert time.monotonic() < deadline
            GLib.main_context_default().iteration(False)

    assert win.get_sensitive()


def test_the_canvas_keeps_the_keyboard_after_a_load(win, tmp_path):
    """
    The window takes no input while a project builds; once it is in,
    the widget that had the keyboard has it again (shortcuts work
    without a click first).
    """
    editor = win.doc_editor
    editor.doc.active_layer.add_children(_pieces(3))
    path = tmp_path / "few.ryp"
    assert editor.file.save_project_to_path(path)
    _settle_editor(editor)
    win.surface.grab_focus()
    _iterate()
    focus = win.get_focus()
    assert focus is not None

    with patch.object(win.project_cmd, "add_to_recent_manager"):
        win.load_project(path)
        deadline = time.monotonic() + 30
        while editor.file.loading:
            assert time.monotonic() < deadline
            GLib.main_context_default().iteration(False)
    _iterate()

    assert win.get_sensitive()
    assert win.get_focus() is focus


def test_a_long_batch_shows_its_progress(win, monkeypatch):
    """
    Elements made for longer than VIEW_PROGRESS_DELAY_MS show their
    progress as a task, which ends with them.
    """
    from swiftcut.shared.tasker import task_mgr
    from swiftcut.shared.util.idle_scheduler import idle_scheduler

    monkeypatch.setattr(MainWindow, "VIEW_PROGRESS_DELAY_MS", 1)
    monkeypatch.setattr(idle_scheduler, "budget_s", 0.0)  # one per slice
    _settle_editor(win.doc_editor)
    win.doc_editor.doc.active_layer.add_children(_pieces(MANY))
    seen = []
    ctx = GLib.main_context_default()
    deadline = time.monotonic() + 60
    while idle_scheduler.busy:
        assert time.monotonic() < deadline
        seen.extend(t.get_progress() for t in task_mgr)
        ctx.iteration(False)
        time.sleep(0.002)  # a slow machine: the batch lasts
    deadline = time.monotonic() + 10
    while task_mgr.has_tasks():
        assert time.monotonic() < deadline
        ctx.iteration(False)

    assert any(0.0 < p < 1.0 for p in seen), "progress shown"
    assert not win._view_progress_shown
