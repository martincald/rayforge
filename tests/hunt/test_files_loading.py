"""Opening a project that cannot be opened leaves the open one alone."""

import pytest
from files_harness import (
    add_shape,
    add_step,
    an_editor,
    lab_machine,
    names,
    project_of,
    write_ryp,
)

from swiftcut.core.undo import ChangePropertyCommand


@pytest.mark.asyncio
async def test_a_project_that_fails_to_open_does_not_take_the_open_ones_place(
    context_initializer, task_mgr, tmp_path
):
    lab_machine(context_initializer)
    mine, broken = tmp_path / "mine.ryp", tmp_path / "broken.ryp"
    with an_editor(task_mgr, context_initializer) as editor:
        layer = editor.doc.active_layer
        add_step(context_initializer, layer)
        shape = add_shape(layer, "someone else's")
        assert editor.file.save_project_to_path(broken)
        project = project_of(broken)
        workflow = project["children"][0]["children"][0]
        workflow["children"][0]["selected_head_uid"] = []
        write_ryp(broken, project)
        shape.name = "mine"
        assert editor.file.save_project_to_path(mine)

        assert not editor.file.load_project_from_path(broken)

        assert editor.said[-1].startswith("Load failed")
        # Ctrl+S now writes what the editor holds to editor.file_path.
        assert (editor.file_path, names(editor.doc)) == (mine, ["mine"])


@pytest.mark.asyncio
async def test_a_notice_that_fails_does_not_make_an_open_project_a_failed_one(
    context_initializer, task_mgr, tmp_path, monkeypatch
):
    """Open said "Load failed" with the new project already in place. No
    file is known to do it: the error is made up."""
    path = tmp_path / "other.ryp"
    with an_editor(task_mgr, context_initializer) as editor:
        add_shape(editor.doc.active_layer, "other")
        assert editor.file.save_project_to_path(path)
        add_shape(editor.doc.active_layer, "mine")

        def fail():
            raise ValueError("bed")

        monkeypatch.setattr(editor.file, "check_machine_fit", fail)

        opened = editor.file.load_project_from_path(path)

        assert (opened, names(editor.doc)) == (True, ["other"])
        assert (editor.file_path, editor.is_saved) == (path, True)
        assert not any(said.startswith("Load failed") for said in editor.said)


@pytest.mark.xfail(
    strict=True, reason="the open project no longer knows its saved state"
)
@pytest.mark.asyncio
async def test_undo_reaches_the_saved_state_after_a_failed_open(
    context_initializer, task_mgr, tmp_path
):
    """Change, a failed Open, Undo: the project is as it was saved, and
    still counts as changed."""
    lab_machine(context_initializer)
    broken = tmp_path / "broken.ryp"
    with an_editor(task_mgr, context_initializer) as editor:
        layer = editor.doc.active_layer
        add_step(context_initializer, layer)
        shape = add_shape(layer, "saved")
        assert editor.file.save_project_to_path(broken)
        project = project_of(broken)
        workflow = project["children"][0]["children"][0]
        workflow["children"][0]["selected_head_uid"] = []
        write_ryp(broken, project)
        assert editor.file.save_project_to_path(tmp_path / "mine.ryp")
        history = editor.history_manager
        history.execute(ChangePropertyCommand(shape, "name", "changed"))
        assert not editor.file.load_project_from_path(broken)

        history.undo()

        assert (shape.name, editor.is_saved) == ("saved", True)
