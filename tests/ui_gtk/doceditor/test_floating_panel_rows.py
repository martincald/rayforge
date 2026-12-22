"""The two panels over the canvas hold no empty space: a hidden
property takes its row with it, and a workflow without steps says what
to do instead of showing an empty box.
"""

import pytest
from gi.repository import Gtk

from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.editor import DocEditor
from swiftcut.ui_gtk.doceditor.item_properties import DocItemPropertiesWidget
from swiftcut.ui_gtk.doceditor.property_providers import (
    property_provider_registry,
    register_builtin_providers,
)
from swiftcut.ui_gtk.doceditor.workflow_view import WorkflowView

pytestmark = pytest.mark.ui


@pytest.fixture
def editor(ui_context_initializer, ui_task_mgr, monkeypatch):
    # The main window registers these; the addons' own stay out.
    monkeypatch.setattr(property_provider_registry, "_providers", [])
    monkeypatch.setattr(property_provider_registry, "_addon_map", {})
    register_builtin_providers()
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    yield editor
    editor.cleanup()


def test_a_hidden_property_leaves_no_gap(editor):
    workpiece = WorkPiece(name="sign")
    editor.doc.active_layer.add_child(workpiece)
    panel = DocItemPropertiesWidget(editor)
    panel.set_items([workpiece])

    rows = [
        (row, row.get_child())
        for row in panel._rows_container
        if type(row) is Gtk.ListBoxRow
    ]
    hidden = [row for row, child in rows if not child.get_visible()]

    # With one layer there is no layer to choose, so that row is empty.
    assert hidden
    assert not any(row.get_visible() for row in hidden)
    assert all(row.get_visible() for row, child in rows if child.get_visible())


def test_a_workflow_without_steps_says_how_to_add_one(editor):
    workflow = editor.doc.active_layer.workflow
    view = WorkflowView(editor, workflow)
    steps = list(workflow.steps)
    assert view.empty_label.get_visible() is (not steps)

    for step in steps:
        workflow.remove_step(step)
    view.on_workflow_changed(workflow)

    assert view.empty_label.get_visible()
    assert not view.scroller.get_visible()
