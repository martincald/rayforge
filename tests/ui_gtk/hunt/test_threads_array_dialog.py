# flake8: noqa: E402
"""
The array dialogs do not lock the window: the document can change, or
be another one, before Apply is clicked. The monkey opens them and
closes them two seconds later, and makes its arrays without a dialog.
"""

import json

import gi
import pytest

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import GLib, Gtk

from swiftcut.core.doc import Doc
from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.editor import DocEditor
from swiftcut.machine.models.machine import Machine
from swiftcut.ui_gtk.array_dialog import GridArrayDialog
from swiftcut.ui_gtk.canvas2d.elements.outline import OutlineElement
from swiftcut.ui_gtk.canvas2d.surface import WorkSurface

pytestmark = pytest.mark.ui


def drain():
    context = GLib.main_context_default()
    while context.pending():
        context.iteration(False)


def shape(name, x):
    piece = WorkPiece(name=name)
    piece.set_size(10, 10)
    piece.pos = (x, 0)
    return piece


class Env:
    def __init__(self, context, task_mgr):
        self.editor = DocEditor(task_manager=task_mgr, context=context)
        self.layer = self.editor.doc.active_layer
        self.items = [shape("one", 0), shape("two", 20)]
        for item in self.items:
            self.layer.add_child(item)
        machine = Machine(context)
        machine.set_axis_extents(200, 200)
        self.window = Gtk.Window()
        self.surface = WorkSurface(self.editor, self.window, machine)
        # As the main window does (mainwindow.on_doc_changed).
        self.editor.document_changed.connect(self._shown)
        self.surface.update_from_doc()

    def _shown(self, sender=None, **kwargs):
        self.surface.update_from_doc()

    def open(self):
        dialog = GridArrayDialog(
            self.window, self.editor, self.surface, self.items
        )
        dialog.present()
        drain()
        return dialog

    def shapes(self, doc=None):
        return len((doc or self.editor.doc).all_workpieces)

    def undo_steps(self):
        return len(self.editor.history_manager.undo_stack)

    def outlines(self):
        return [
            child
            for child in self.surface.root.children
            if isinstance(child, OutlineElement)
        ]


@pytest.fixture
def env(ui_context_initializer, ui_task_mgr):
    env = Env(ui_context_initializer, ui_task_mgr)
    yield env
    env.editor.document_changed.disconnect(env._shown)
    env.editor.cleanup()


def another_project():
    doc = Doc.from_dict(json.loads(json.dumps(Doc().to_dict())))
    doc.active_layer.add_child(shape("of the other project", 50))
    return doc


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Apply fills the project that is gone, and dirties this one",
)
def test_an_array_applied_after_another_project_opened(env):
    dialog = env.open()
    old = env.editor.doc
    env.editor.set_doc(another_project())
    env.editor.mark_as_saved()
    drain()
    before = env.shapes(), env.undo_steps(), env.shapes(old)
    dialog._on_apply_clicked(None)
    drain()
    assert (env.shapes(), env.undo_steps(), env.shapes(old)) == before
    assert env.editor.is_saved


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="the dialog and its outlines outlive their project",
)
def test_the_preview_goes_with_its_project(env):
    env.open()
    env.editor.set_doc(another_project())
    drain()
    assert not env.outlines()


def test_an_array_of_deleted_shapes(env):
    dialog = env.open()
    env.editor.edit.remove_items(list(env.items))
    drain()
    before = env.shapes(), env.undo_steps()
    dialog._on_apply_clicked(None)
    drain()
    assert (env.shapes(), env.undo_steps()) == before


def test_an_array_of_what_is_left(env):
    """One of the two is deleted: the other gets its three copies."""
    dialog = env.open()
    env.editor.edit.remove_items([env.items[0]])
    drain()
    dialog._on_apply_clicked(None)
    drain()
    assert env.shapes() == 4
