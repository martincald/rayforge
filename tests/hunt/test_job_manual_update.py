"""
Without Auto-update ("Auto-update operations" off in Preferences) Start
is greyed out after an edit until F5 has worked the drawing out again.
An edit made during a pipeline pause must grey it out as well: a resize
on the canvas is one (WorkSurface._on_resize_begin pauses,
_on_transform_end commits and then resumes), and group, ungroup and
combine are others.
"""

import asyncio

import pytest
from pipeline_harness import place, sent_ops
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
async def test_a_resize_without_auto_update_greys_start_out(
    task_mgr, context_initializer
):
    """The part is 50 mm high, then 60: no Start may send the 50."""
    bench = Bench(task_mgr, context_initializer, "ContourStep")
    pipeline = bench.editor.pipeline
    context_initializer.config.set_auto_pipeline(False)
    pipeline.recalculate()
    await _built(pipeline)
    if pipeline.is_data_stale:
        raise RuntimeError("stale right after F5")

    pipeline.pause()
    bench.editor.transform.create_transform_transaction(
        [
            (s, s.matrix.copy(), place(20 + 60 * i, 30, 40, 60))
            for i, s in enumerate(bench.shapes)
        ]
    )
    pipeline.resume()
    await _built(pipeline)

    # Greyed out ("Press F5 to recalculate") or worked out: either is
    # right. Start on offer with the old outline is not.
    if pipeline.is_data_stale:
        return
    _x0, y0, _x1, y1 = (await sent_ops(pipeline)).rect()
    assert y1 - y0 == pytest.approx(60, abs=0.5), (
        f"Start is on offer and cuts a part {y1 - y0:.1f} mm high; the "
        f"canvas shows 60"
    )


@pytest.mark.asyncio
async def test_a_job_is_never_of_the_drawing_before_the_edit(
    task_mgr, context_initializer
):
    """The jog panel's Start, Export and Go Scale stay on offer without
    Auto-update; what they get must be the drawing as it is."""
    bench = Bench(task_mgr, context_initializer, "ContourStep")
    pipeline = bench.editor.pipeline
    context_initializer.config.set_auto_pipeline(False)
    pipeline.recalculate()
    await _built(pipeline)

    for i, shape in enumerate(bench.shapes):
        shape.matrix = place(20 + 60 * i, 30, 40, 60)
    assert pipeline.is_data_stale

    _x0, y0, _x1, y1 = (await sent_ops(pipeline)).rect()
    assert y1 - y0 == pytest.approx(60, abs=0.5)
    assert not pipeline.is_data_stale
