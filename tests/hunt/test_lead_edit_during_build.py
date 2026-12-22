"""
Edits made during a build that ask for no other build at once: while the
pipeline is paused (a shape is being dragged), and without Auto-update.
What the build made of them must not reach a later job either.
"""

import asyncio

import pytest
from test_threads_edit_during_build import _start


@pytest.fixture(autouse=True)
def _no_debounce(zero_debounce_delay):
    pass


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["ContourStep", "EngraveStep"])
async def test_a_change_taken_back_during_a_pause_is_not_in_the_job(
    kind, task_mgr, context_initializer, monkeypatch
):
    """The build reads 35 % and ends before the pause does."""
    gate, bench = await _start(
        task_mgr, context_initializer, monkeypatch, kind
    )
    pipeline = bench.editor.pipeline

    def change():
        pipeline.pause()
        bench.set("power", 0.35)

    gate.before = change
    gate.after = lambda: bench.set("power", 0.80)
    bench.resize_shapes()
    await _built(pipeline)
    pipeline.resume()

    sent = await bench.powers()
    if gate.ran != 2:
        raise RuntimeError("the edits did not run during a build")
    assert sent == {80}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["ContourStep", "EngraveStep"])
async def test_without_auto_update_start_sends_what_is_on_screen(
    kind, task_mgr, context_initializer, monkeypatch
):
    gate, bench = await _start(
        task_mgr, context_initializer, monkeypatch, kind
    )
    context_initializer.config.set_auto_pipeline(False)
    bench.resize_shapes()
    gate.after = lambda: bench.set("power", 0.35)
    bench.editor.pipeline.recalculate()

    sent = await bench.powers()
    if gate.ran != 1:
        raise RuntimeError("the edit did not run during a build")
    assert sent == {35}


async def _built(pipeline):
    for _ in range(1000):
        await asyncio.sleep(0.01)
        if not pipeline.is_busy:
            return
    raise RuntimeError("the build does not end")
