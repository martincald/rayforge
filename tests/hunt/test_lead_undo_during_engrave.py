"""
Undo of a resize while the engraving of the resized shape is being made.

Reported by the UI session: the shape is back at its size on screen, and
the job engraves it at the other one until the next edit.
"""

import asyncio

import pytest
from pipeline_harness import (
    add_step,
    add_svg,
    cold_ops,
    empty_doc,
    lab_machine,
    place,
    sent_ops,
)

from swiftcut.core.undo import ChangePropertyCommand
from swiftcut.doceditor.editor import DocEditor
from swiftcut.machine.driver.ruida.ruida_encoder import build_rd_bytes

HEXAGON = (
    b'<svg width="200mm" height="240mm" viewBox="0 0 200 240" '
    b'xmlns="http://www.w3.org/2000/svg">'
    b'<path d="M100 0 L200 60 V180 L100 240 L0 180 V60 Z"/></svg>'
)


@pytest.mark.asyncio
@pytest.mark.parametrize("wait", [0.1, 0.4])
async def test_the_job_has_the_size_on_screen(
    wait, task_mgr, context_initializer
):
    machine = lab_machine(context_initializer, "ilab-614")
    doc = empty_doc()
    editor = DocEditor(task_mgr, context_initializer, doc=doc)
    layer = doc.active_layer
    shape = add_svg(doc, layer, HEXAGON, place(600, 320, 200, 240))
    add_step(context_initializer, layer, "EngraveStep")
    pipeline = editor.pipeline
    before = build_rd_bytes(await sent_ops(pipeline), machine, doc)
    assert before == build_rd_bytes(cold_ops(doc, machine), machine, doc)

    editor.history_manager.execute(
        ChangePropertyCommand(
            target=shape,
            property_name="matrix",
            new_value=place(600, 320, 290, 300),
            name="Resize",
        )
    )
    await asyncio.sleep(wait)
    editor.history_manager.undo()

    after = build_rd_bytes(await sent_ops(pipeline), machine, doc)
    assert len(after) == len(before)
    assert after == before
