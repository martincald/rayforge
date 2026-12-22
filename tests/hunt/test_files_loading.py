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


@pytest.mark.xfail(strict=True, reason="the document is swapped first")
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
