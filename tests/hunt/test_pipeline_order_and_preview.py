"""
The order things are cut in, and the job preview that shows it.

The preview is the student's last look before Start. It is compared
here with the strokes in the bytes, not with the ops both come from.
"""

import math

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st
from pipeline_harness import (
    F_SHAPE,
    MACHINES,
    add_shape,
    add_step,
    cold_ops,
    commands,
    empty_doc,
    job_strokes,
    lab_machine,
    place,
    strokes,
)

from swiftcut.core.layer import Layer
from swiftcut.machine.driver.ruida.ruida_encoder import build_rd_bytes
from swiftcut.machine.driver.ruida.ruida_util import decode35
from swiftcut.pipeline.job_preview import CUT, JobPreviewModel

# The preview draws a curve as a polyline of its own, the encoder as
# another: both keep to the curve, neither to the other's corners.
TOLERANCE_MM = 0.05

SHAPES = {
    "F": F_SHAPE,
    "disc": tuple(
        (0.5 + 0.5 * float(np.cos(a)), 0.5 + 0.5 * float(np.sin(a)))
        for a in np.linspace(0.0, 2.0 * np.pi, 72, endpoint=False)
    ),
}


def _previewed_strokes(ops, machine) -> list[np.ndarray]:
    model = JobPreviewModel.from_ops(ops, machine)
    lines: list[list] = []
    end = None
    for segment in model.segments:
        if segment.kind == CUT:
            # An arc's polyline ends within rounding of its end point.
            if end is None or math.dist(end, segment.points[0]) > 1e-6:
                lines.append([segment.points[0]])
            lines[-1].extend(segment.points[1:])
            end = segment.points[-1]
        else:
            end = None
    return [np.array(line) for line in lines]


@st.composite
def parts(draw):
    box = place(
        draw(st.floats(0.0, 500.0)),
        draw(st.floats(0.0, 500.0)),
        draw(st.floats(5.0, 200.0)) * draw(st.sampled_from([1.0, -1.0])),
        draw(st.floats(5.0, 200.0)),
        draw(st.floats(0.0, 360.0)),
    )
    return draw(st.sampled_from(sorted(SHAPES))), box


@pytest.mark.asyncio
@pytest.mark.parametrize("name", MACHINES)
async def test_the_preview_runs_the_strokes_in_the_bytes(
    context_initializer, name
):
    machine = lab_machine(context_initializer, name)

    @given(
        layers=st.lists(
            st.lists(parts(), min_size=1, max_size=3), min_size=1, max_size=3
        ),
        kinds=st.lists(
            st.sampled_from(["ContourStep", "FrameStep"]),
            min_size=1,
            max_size=2,
        ),
    )
    def check(layers, kinds):
        doc = empty_doc()
        for i, shapes in enumerate(layers):
            layer = doc.active_layer if i == 0 else Layer(name=str(i))
            if i:
                doc.add_child(layer)
                layer.workflow.set_steps([])
            for kind in kinds:
                add_step(context_initializer, layer, kind)
            for shape, box in shapes:
                add_shape(layer, SHAPES[shape], box)
        ops = cold_ops(doc, machine)

        shown = _previewed_strokes(ops, machine)
        sent = strokes(build_rd_bytes(ops, machine, doc))

        assert len(shown) == len(sent)
        corner = np.concatenate(shown).min(0) - np.concatenate(sent).min(0)
        for a, b in zip(shown, sent, strict=True):
            for end in (0, -1):
                gap = np.abs(a[end] - corner - b[end]).max()
                assert gap < TOLERANCE_MM

    check()


@pytest.mark.asyncio
async def test_layers_steps_and_passes_run_as_listed(context_initializer):
    """Each step has its own speed, so the speeds spell the order."""
    machine = lab_machine(context_initializer, "ilab-614")
    doc = empty_doc()
    second = Layer(name="second")
    doc.add_child(second)
    second.workflow.set_steps([])
    speeds = {}
    for i, layer in enumerate((doc.active_layer, second)):
        add_shape(layer, F_SHAPE, place(20.0 + 100.0 * i, 20.0, 40.0, 50.0))
        for j, passes in enumerate((1, 3, 1)):
            step = add_step(context_initializer, layer)
            step.set_cut_speed(600 + 600 * (3 * i + j))
            for item in step.per_step_transformers_dicts:
                if item["name"] == "MultiPassTransformer":
                    item.update(enabled=passes > 1, passes=passes)
            speeds[step.uid] = (10.0 + 10.0 * (3 * i + j), passes)
    hidden = second.workflow.steps[0]
    hidden.set_visible(False)
    expected = [
        speed for uid, (speed, _n) in speeds.items() if uid != hidden.uid
    ]
    strokes_expected = sum(
        n for uid, (_speed, n) in speeds.items() if uid != hidden.uid
    )

    blob = build_rd_bytes(cold_ops(doc, machine), machine, doc)

    sent = [
        decode35(c[2:7]) / 1000.0
        for c in commands(blob)
        if c[:2] == b"\xc9\x02"
    ]
    assert [round(s, 3) for s in dict.fromkeys(sent)] == expected
    assert len(job_strokes(doc, machine)) == strokes_expected
