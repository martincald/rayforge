"""Multi-Pass on a bundled machine: every pass is a part of the job."""

import pytest
from raster_harness import (
    add_picture,
    add_step,
    bundled_machine,
    empty_doc,
    send,
)


@pytest.mark.parametrize(
    "passes",
    [
        64,
        pytest.param(
            65,
            marks=pytest.mark.xfail(
                strict=True,
                reason="130 parts: a part number above 127 is written as "
                "one byte with the top bit set, which starts a new command",
            ),
        ),
    ],
)
def test_two_steps_with_many_passes_are_a_readable_job(
    passes, context_initializer
):
    """Multi-Pass goes up to 100 in each step's settings."""
    machine = bundled_machine(context_initializer, "ilab-614")
    doc = empty_doc()
    add_picture(doc, [[0] * 20] * 20, (20, 20))
    for _ in range(2):
        step = add_step(context_initializer, doc, "ContourStep")
        (multi_pass,) = (
            t
            for t in step.per_step_transformers_dicts
            if t["name"] == "MultiPassTransformer"
        )
        multi_pass.update(enabled=True, passes=passes)
    _, burns = send(doc, machine)
    assert sum(b.length for b in burns) == pytest.approx(
        80 * 2 * passes, rel=0.01
    )
