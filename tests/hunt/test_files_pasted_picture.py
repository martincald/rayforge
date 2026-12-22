"""A picture pasted into another project is in that project's file."""

import cairo
import pytest
from files_harness import (
    add_step,
    an_editor,
    job_bytes,
    lab_machine,
    names,
    project_of,
)

from swiftcut.core.doc import Doc
from swiftcut.core.vectorization_spec import TraceSpec


def _photo(path):
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 100, 100)
    ctx = cairo.Context(surface)
    ctx.set_source_rgb(1, 1, 1)
    ctx.paint()
    ctx.set_source_rgb(0, 0, 0)
    ctx.rectangle(20, 20, 60, 60)
    ctx.fill()
    surface.write_to_png(str(path))
    return path


@pytest.mark.xfail(strict=True, reason="pasted without its picture")
@pytest.mark.asyncio
async def test_a_picture_pasted_into_a_new_project_is_saved_with_it(
    context_initializer, task_mgr, tmp_path
):
    machine = lab_machine(context_initializer)
    path = tmp_path / "second.ryp"
    with an_editor(task_mgr, context_initializer) as editor:
        await editor.import_file_from_path(
            _photo(tmp_path / "photo.png"),
            mime_type="image/png",
            vectorization_spec=TraceSpec(),
        )
        editor.edit.copy_items(editor.doc.all_workpieces)

        editor.set_doc(Doc())  # File > New.
        editor.edit.paste_items()
        layer = editor.doc.active_layer
        layer.workflow.set_steps([])
        engrave = add_step(context_initializer, layer, "EngraveStep")
        engrave.line_interval_mm = 1.0
        assert editor.file.save_project_to_path(path)
        assert editor.file.load_project_from_path(path)

        assert names(editor.doc) == ["photo"]
        assert "photo.png" in str(project_of(path)["assets"])
        assert job_bytes(editor.doc, machine)
