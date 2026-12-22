"""
Start, when working out the job fails.

The failure is put in by hand (the machine runs out of memory while a
shape is read): no document a student can make was found that raises
there. What Start does then is the point: it must end with an error, and
must not go off by itself later.
"""

import asyncio

import pytest
from pipeline_harness import (
    F_SHAPE,
    add_shape,
    add_step,
    empty_doc,
    lab_machine,
    place,
)

from swiftcut.doceditor.editor import DocEditor
from swiftcut.pipeline.intent_builder import IntentBuilder


@pytest.fixture
def failing_start(
    task_mgr, context_initializer, monkeypatch, zero_debounce_delay
):
    """A document, and what Start's request for its job was told."""
    lab_machine(context_initializer, "ilab-614")
    doc = empty_doc()
    editor = DocEditor(task_mgr, context_initializer, doc=doc)
    shape = add_shape(doc.active_layer, F_SHAPE, place(20, 30, 40, 50))
    add_step(context_initializer, doc.active_layer)
    memory = {"left": False}
    original = IntentBuilder._wp_stage

    def stage(builder, step, wp):
        if not memory["left"]:
            raise MemoryError
        return original(builder, step, wp)

    monkeypatch.setattr(IntentBuilder, "_wp_stage", stage)
    answers = []
    editor.pipeline.generate_job_artifact(
        lambda handle, error: answers.append((handle, error))
    )
    yield editor, shape, memory, answers
    editor.cleanup()


async def _settled(editor):
    for _ in range(3):
        while editor.pipeline.is_busy:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_start_ends_when_the_job_cannot_be_worked_out(failing_start):
    editor, _shape, _memory, answers = failing_start
    await _settled(editor)
    assert answers, "nothing is running any more and Start still waits"
    assert answers[0][0] is None
    assert answers[0][1] is not None


@pytest.mark.asyncio
async def test_an_edit_long_after_does_not_start_the_laser(failing_start):
    """
    The student gave up on Start and goes on drawing. The answer to the
    old request is what the laser starts on (MachineCmd._start_job).
    """
    editor, shape, memory, answers = failing_start
    await _settled(editor)
    memory["left"] = True
    shape.matrix = place(200, 300, 40, 50)
    await _settled(editor)
    jobs = [handle for handle, _error in answers if handle is not None]
    assert not jobs
