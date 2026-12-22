"""Where a job lands for each start corner, on both bundled machines.

The machine's calibration (test_ruida_start_corner.py): the jog
panel's west is machine +X and its south is +Y, and the controller puts
a job's 0,0 at the head. So a head on the job's left edge is at its
largest X, and a head on its bottom edge at its largest Y. What a job
measures is its cuts, not the travel or the raster run-up around them.
"""

import asyncio

import pytest
from encoder_production import ClientSpy, bundled_machine
from encoder_rd_decode import read_job
from raygeo.ops import Ops

from swiftcut.core.doc import Doc
from swiftcut.machine.driver.ruida.ruida_encoder import RuidaEncoder
from swiftcut.machine.models.machine import StartCorner

HEAD_UM = (450_000, 400_000)


def _outline(ops: Ops) -> None:
    ops.move_to(110.0, 90.0, 0.0)
    for x, y in ((160.0, 90.0), (160.0, 120.0), (110.0, 120.0)):
        ops.line_to(x, y, 0.0)
    ops.line_to(110.0, 90.0, 0.0)


def _travel_outside(ops: Ops) -> None:
    ops.move_to(70.0, 60.0, 0.0)
    _outline(ops)
    ops.move_to(230.0, 170.0, 0.0)


def _raster_across(ops: Ops) -> None:
    for n in range(7):
        ops.move_to(110.0, 90.0 + 5 * n, 0.0)
        ops.scan_to(160.0, 90.0 + 5 * n, 0.0, bytearray([200] * 50))


def _raster_down(ops: Ops) -> None:
    for n in range(11):
        ops.move_to(110.0 + 5 * n, 120.0, 0.0)
        ops.scan_to(110.0 + 5 * n, 90.0, 0.0, bytearray([200] * 30))


SHAPES = {
    "outline": _outline,
    "travel outside": _travel_outside,
    "raster across": _raster_across,
    "raster down": _raster_down,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", list(SHAPES))
@pytest.mark.parametrize("corner", list(StartCorner))
@pytest.mark.parametrize("name", ["ilab-614", "ilab-626"])
async def test_the_head_is_on_the_named_corner_of_the_cuts(
    name, corner, shape, context_initializer
):
    machine = bundled_machine(context_initializer, name)
    machine.set_start_corner(corner)
    ops = Ops()
    ops.job_start()
    ops.layer_start("L")
    ops.set_power(0.5)
    ops.set_feed_rate(12_000)  # 20 mm of raster run-up
    SHAPES[shape](ops)
    ops.layer_end("L")
    ops.job_end()
    driver = machine.driver
    driver._client = spy = ClientSpy(HEAD_UM)
    try:
        doc = Doc()
        encoded = RuidaEncoder().encode(ops, machine, doc)
        await asyncio.wait_for(driver.run(encoded, doc, ops), 20)
    finally:
        driver._client = None
    (blob,) = spy.blobs
    job = read_job(blob)
    points = [p for m in job.cuts for p in (m.start, (m.x, m.y))]
    xs = [spy.head[0] + x for x, _ in points]
    ys = [spy.head[1] + y for _, y in points]
    assert max(xs) - min(xs) == 50_000
    assert max(ys) - min(ys) == 30_000
    left = corner in (StartCorner.TOP_LEFT, StartCorner.BOTTOM_LEFT)
    bottom = corner in (StartCorner.BOTTOM_LEFT, StartCorner.BOTTOM_RIGHT)
    assert HEAD_UM[0] == (max(xs) if left else min(xs))
    assert HEAD_UM[1] == (max(ys) if bottom else min(ys))
