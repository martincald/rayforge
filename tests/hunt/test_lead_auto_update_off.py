"""
Recalculate (F5) without Auto-update. After an edit Start is greyed out
with "Pipeline needs recalculation before sending. Press F5 to
recalculate."; it must come back once F5 has done that.
"""

import asyncio

import pytest
from test_threads_edit_during_build import Bench


@pytest.fixture(autouse=True)
def _no_debounce(zero_debounce_delay):
    pass


async def _built(pipeline):
    for _ in range(1000):
        await asyncio.sleep(0.01)
        if not pipeline.is_busy:
            return
    raise RuntimeError("the build does not end")


@pytest.mark.asyncio
async def test_a_recalculated_job_is_not_stale(task_mgr, context_initializer):
    bench = Bench(task_mgr, context_initializer, "ContourStep")
    pipeline = bench.editor.pipeline
    context_initializer.config.set_auto_pipeline(False)
    await _built(pipeline)
    bench.set("power", 0.35)
    assert pipeline.is_data_stale

    pipeline.recalculate()
    await _built(pipeline)

    assert not pipeline.is_data_stale
    bench.set("power", 0.50)
    assert pipeline.is_data_stale
