"""
What the path post-processing switches do to the strokes in the bytes.

Every case switches one option on or off on a plain cut and reads the
burnt strokes back out of the .rd bytes. What to expect is worked out
from the drawing: its perimeter, its nesting, its tab widths.
"""

import numpy as np
import pytest
from pipeline_harness import (
    F_SHAPE,
    add_shape,
    add_step,
    cold_ops,
    commands,
    empty_doc,
    job_strokes,
    lab_machine,
    place,
    polygon,
)

from swiftcut.core.tab import Tab
from swiftcut.machine.driver.ruida.ruida_encoder import build_rd_bytes

SQUARE = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))


@pytest.fixture
def shop(context_initializer):
    machine = lab_machine(context_initializer, "ilab-614")
    doc = empty_doc()
    step = add_step(context_initializer, doc.active_layer)
    return machine, doc, step


def switch(step, transformer: str, on: bool = True) -> None:
    found = [
        item
        for item in (
            step.per_workpiece_transformers_dicts
            + step.per_step_transformers_dicts
        )
        if item["name"] == transformer
    ]
    assert found
    for item in found:
        item["enabled"] = on


def square(size: float, x: float = 0.5, y: float = 0.5):
    return tuple(
        (x + (px - 0.5) * size, y + (py - 0.5) * size) for px, py in SQUARE
    )


def plate(layer, *holes, x=20.0):
    """A 40 mm square plate with square holes, drawn plate first."""
    outline = polygon(SQUARE)
    for hole in holes:
        outline.extend(polygon(hole))
    part = add_shape(layer, SQUARE, place(x, 20.0, 40.0, 40.0))
    part._edited_boundaries = outline
    return part


def length(lines) -> float:
    return float(
        sum(np.hypot(*np.diff(line, axis=0).T).sum() for line in lines)
    )


def widths(lines) -> list[float]:
    return [round(float(np.ptp(line[:, 0])), 1) for line in lines]


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Optimize undoes the Inside-Outside cut order",
)
async def test_the_holes_are_cut_before_the_plate_falls_out(shop):
    """
    Cut Order "Inside-Outside", the default, on a new Cut: once the
    outline is through, the plate can drop or shift under the rest.
    """
    machine, doc, _step = shop
    holes = [square(0.2, x, y) for x in (0.2, 0.5, 0.8) for y in (0.2, 0.8)]
    plate(doc.active_layer, *holes)

    assert widths(job_strokes(doc, machine)) == [8.0] * 6 + [40.0]


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Inside-Outside looks at one level of nesting only",
)
async def test_a_part_inside_a_hole_is_cut_before_the_hole(shop):
    """
    Three rings in each other, Optimize off: the innermost has to be
    first, or its material has already dropped out with the slug.
    """
    machine, doc, step = shop
    plate(doc.active_layer, square(0.5), square(0.2))
    switch(step, "Optimize", False)

    assert widths(job_strokes(doc, machine)) == [8.0, 20.0, 40.0]


@pytest.mark.asyncio
async def test_without_optimize_the_holes_come_first(shop):
    machine, doc, step = shop
    holes = [square(0.2, x, y) for x in (0.2, 0.5, 0.8) for y in (0.2, 0.8)]
    plate(doc.active_layer, *holes)
    switch(step, "Optimize", False)

    assert widths(job_strokes(doc, machine)) == [8.0] * 6 + [40.0]


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Merge Lines cuts a smoothed outline into pieces",
)
async def test_a_smoothed_outline_is_one_stroke(shop):
    """One closed outline: the beam goes on once and off once."""
    machine, doc, step = shop
    plate(doc.active_layer)
    switch(step, "Smooth")

    assert len(job_strokes(doc, machine)) == 1


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="one tab turns the perforation off",
)
async def test_a_perforated_line_stays_perforated_with_a_tab(shop):
    machine, doc, step = shop
    part = add_shape(doc.active_layer, F_SHAPE, place(20, 30, 40, 50))
    switch(step, "PerforationTransformer")
    perforated = job_strokes(doc, machine)
    if len(perforated) <= 20:
        raise RuntimeError("nothing was perforated to begin with")

    part.tabs = [Tab(width=3.0, segment_index=1, pos=0.5)]
    part.tabs_enabled = True
    with_tab = job_strokes(doc, machine)

    assert len(with_tab) > 20
    assert length(with_tab) <= length(perforated)


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 12])
async def test_a_cut_is_one_part_however_many_shapes_it_has(shop, count):
    machine, doc, _step = shop
    for i in range(count):
        plate(doc.active_layer, x=20.0 + 50.0 * i)

    assert _part_count(doc, machine) == 1


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="a lead-in makes three parts of every outline",
)
async def test_lead_ins_do_not_split_a_cut_into_parts(shop):
    """
    The part number is one 7-bit byte: a job that spends three parts
    on every outline runs out of numbers at 43 shapes.
    """
    machine, doc, step = shop
    switch(step, "LeadInOutTransformer")
    for i in range(12):
        plate(doc.active_layer, x=20.0 + 50.0 * i)

    assert _part_count(doc, machine) == 1


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    raises=ValueError,
    reason="256 parts do not fit the part number byte",
)
async def test_eighty_six_shapes_with_lead_ins_make_a_job(shop):
    """An ordinary sheet of small parts; it must at least encode."""
    machine, doc, step = shop
    switch(step, "LeadInOutTransformer")
    for i in range(86):
        add_shape(
            doc.active_layer,
            SQUARE,
            place(20.0 + 30.0 * (i % 20), 20.0 + 30.0 * (i // 20), 20, 20),
        )

    blob = build_rd_bytes(cold_ops(doc, machine), machine, doc)

    assert commands(blob)


def _part_count(doc, machine) -> int:
    """From the file's own header: CA 22 is the last part's number."""
    blob = build_rd_bytes(cold_ops(doc, machine), machine, doc)
    (last,) = [c for c in commands(blob) if c[:2] == b"\xca\x22"]
    return last[2] + 1
