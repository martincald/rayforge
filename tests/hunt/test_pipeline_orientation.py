"""
Which way round a job comes out on the bed.

The bytes carry canvas coordinates: x right and y up become the
controller's +X and +Y. What those two mean on the bed is not in the
bytes. The one place in the app that says it is the arrow keys'
mapping, MachinePanel.calculate_jog, which the owner corrected against
the shop's laser (commits 5289f52bc, e4e5f6dd3, 821647097) and which
Start, Home, Go Scale and Test Cut already place by. These tests look
at the job through that same mapping.
"""

from pathlib import Path

import numpy as np
import pytest
from pipeline_harness import (
    F_SHAPE,
    MACHINES,
    add_shape,
    add_step,
    canvas_strokes,
    cold_ops,
    difference,
    empty_doc,
    job_strokes,
    lab_machine,
    place,
    strokes,
)

from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.image.ruida.importer import RuidaImporter
from swiftcut.machine.driver.ruida.ruida_encoder import build_rd_bytes
from swiftcut.machine.models.machine import Axis, JogDirection, StartCorner

TOLERANCE_MM = 0.01


def _bed_view(machine) -> np.ndarray:
    """Controller (dx, dy) to what is seen on the bed: right and up."""
    columns = []
    for direction in (JogDirection.EAST, JogDirection.NORTH):
        delta = machine.panel.calculate_jog(direction, 1.0)
        columns.append([delta.get(Axis.X, 0.0), delta.get(Axis.Y, 0.0)])
    return np.linalg.inv(np.array(columns).T)


def _letter_f(context, machine):
    doc = empty_doc()
    add_step(context, doc.active_layer)
    return doc, add_shape(doc.active_layer, F_SHAPE, place(20, 30, 40, 50))


@pytest.mark.asyncio
@pytest.mark.parametrize("name", MACHINES)
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="job content and jog/Test Cut placement disagree by 180 deg",
)
async def test_a_letter_f_is_cut_the_way_it_is_drawn(
    context_initializer, name
):
    machine = lab_machine(context_initializer, name)
    doc, letter = _letter_f(context_initializer, machine)

    view = _bed_view(machine)
    on_bed = [line @ view.T for line in job_strokes(doc, machine)]

    assert difference(canvas_strokes([letter]), on_bed) < TOLERANCE_MM


@pytest.mark.asyncio
@pytest.mark.parametrize("name", MACHINES)
@pytest.mark.parametrize("corner", StartCorner)
async def test_the_start_corner_tells_which_way_the_job_axes_run(
    context_initializer, name, corner
):
    """
    A job that lands beside the head as its start corner says (the owner
    saw it on both lasers) runs along the axes the jog keys move. Were a
    job axis the other way round, the job would be a whole width or
    height away from there. So the box of a job is where the screen
    shows it, and what is in it is turned.
    """
    machine = lab_machine(context_initializer, name)
    doc, _letter = _letter_f(context_initializer, machine)
    points = np.vstack(job_strokes(doc, machine))
    points -= points.min(axis=0)
    size = points.max(axis=0)
    head = np.array(machine.panel.start_corner_offset(corner, *size))
    view = _bed_view(machine)
    right, up = corner.value.endswith("left"), corner.value[:3] == "bot"
    expected = np.array(
        [
            [0 if right else -size[0], 0 if up else -size[1]],
            [size[0] if right else 0, size[1] if up else 0],
        ]
    )

    def box(axes):
        on_bed = (head + points * axes) @ view.T
        return np.array([on_bed.min(axis=0), on_bed.max(axis=0)])

    assert np.abs(box((1, 1)) - expected).max() < TOLERANCE_MM
    for other in ((-1, 1), (1, -1), (-1, -1)):
        off = np.abs(box(other) - expected).max()
        assert off > min(size) - TOLERANCE_MM


@pytest.mark.asyncio
@pytest.mark.parametrize("name", MACHINES)
async def test_a_letter_f_is_never_cut_as_its_mirror_image(
    context_initializer, name
):
    """
    Turned round it still reads as an F; mirrored it is scrap. The
    machine-transform node's ops, which look like the ones to send,
    are the mirrored ones on both shop profiles.
    """
    machine = lab_machine(context_initializer, name)
    doc, letter = _letter_f(context_initializer, machine)
    view = _bed_view(machine)
    drawn = canvas_strokes([letter])

    on_bed = [line @ view.T for line in job_strokes(doc, machine)]
    assert np.linalg.det(view) > 0
    assert (
        min(
            difference(drawn, on_bed),
            difference(drawn, [-line for line in on_bed]),
        )
        < TOLERANCE_MM
    )

    transformed = cold_ops(doc, machine, "job:machinexform")
    mirrored = [
        line @ view.T
        for line in strokes(build_rd_bytes(transformed, machine, doc))
    ]
    assert difference(drawn, mirrored) > 1.0
    assert difference(drawn, [-line for line in mirrored]) > 1.0


@pytest.mark.asyncio
@pytest.mark.parametrize("name", MACHINES)
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="an imported .rd is cut as its mirror image",
)
async def test_an_imported_rd_cuts_the_job_that_is_in_the_file(
    context_initializer, name
):
    """
    The file's own bytes are the reference, so this needs no laser:
    a part cut from the imported file is the file's part, turned
    round at most, and never its mirror image.
    """
    machine = lab_machine(context_initializer, name)
    doc, _letter = _letter_f(context_initializer, machine)
    blob = build_rd_bytes(cold_ops(doc, machine), machine, doc)

    result = RuidaImporter(blob, Path("f.rd")).get_doc_items(PassthroughSpec())
    assert result is not None and result.payload is not None
    reopened = empty_doc()
    add_step(context_initializer, reopened.active_layer)
    reopened.add_asset(result.payload.source)
    for item in result.payload.items:
        reopened.active_layer.add_child(item)

    in_file = strokes(blob)
    recut = job_strokes(reopened, machine)
    assert (
        min(
            difference(in_file, recut),
            difference(in_file, [-line for line in recut]),
        )
        < TOLERANCE_MM
    )
