"""
Auto Layout is worked out by another process. When that process dies
(out of memory, a crash in the packer) the shapes stay where they are;
the student has to be told, as for an import that failed.
"""

import asyncio
import os
import signal

import pytest
from pipeline_harness import F_SHAPE, add_shape, lab_machine, place

from swiftcut.doceditor.editor import DocEditor


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="a failed Auto Layout is written to the log only",
)
@pytest.mark.asyncio
async def test_a_layout_that_dies_is_reported(
    context_initializer, task_mgr, monkeypatch
):
    context_initializer.config.set_machine(
        lab_machine(context_initializer, "ilab-614")
    )
    editor = DocEditor(task_manager=task_mgr, context=context_initializer)
    told, ended = [], []

    def on_notice(sender, message=None, **kwargs):
        told.append(message)

    editor.notification_requested.connect(on_notice)
    run_process = task_mgr.run_process

    def noting_the_end(*args, when_done, **kwargs):
        def done(task):
            ended.append(task.get_status())
            when_done(task)

        return run_process(*args, when_done=done, **kwargs)

    monkeypatch.setattr(task_mgr, "run_process", noting_the_end)
    for n in range(150):
        add_shape(editor.doc.active_layer, F_SHAPE, place(n, 5, 30, 30))
    editor.layout.layout_pixel_perfect([])
    killed = False
    for _ in range(3000):
        await asyncio.sleep(0.01)
        pool = task_mgr._pool
        if ended:
            break
        if killed or pool is None:
            continue
        for worker in list(pool._workers):
            # Set by the worker as it takes the task.
            if pool._shared_state.get(f"_wpool:{worker.pid}") is not None:
                os.kill(worker.pid, signal.SIGKILL)
                killed = True
    editor.cleanup()
    if ended != ["failed"]:
        raise RuntimeError(f"the layout did not fail: {ended}, {killed}")
    assert told
