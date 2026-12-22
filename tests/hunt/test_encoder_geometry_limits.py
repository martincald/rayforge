"""Where the byte format has an edge: long runs of relative moves, the
14-bit boundary, coordinates below zero, NaN and infinity."""

import itertools
import math
import random

import pytest
from encoder_rd_decode import read_job
from raygeo.ops import Ops
from test_encoder_random_jobs import DOC, MACHINE

from swiftcut.machine.driver.ruida.ruida_encoder import build_rd_bytes


def _job(points) -> Ops:
    """One layer: a move to the first point, cuts through the rest."""
    ops = Ops()
    ops.job_start()
    ops.layer_start("L0")
    ops.set_power(0.5)
    ops.set_feed_rate(600)
    for n, (x, y) in enumerate(points):
        if n == 0:
            ops.move_to(x, y, 0.0)
        else:
            ops.line_to(x, y, 0.0)
    ops.layer_end("L0")
    ops.job_end()
    return ops


def _decoded(points):
    ops = _job(points)
    return read_job(build_rd_bytes(ops, MACHINE, DOC)), ops.rect()[:2]


def test_twenty_thousand_short_cuts_end_where_they_should():
    """Relative cuts are deltas of rounded positions, so the error of
    one never adds to the next."""
    rng = random.Random(614)
    points = [(700.0, 450.0)]
    # At least 2 um: a cut that rounds to no distance is not sent.
    for _ in range(20_000):
        x, y = points[-1]
        dx, dy = rng.uniform(0.002, 0.05), rng.uniform(0.002, 0.05)
        points.append(
            (x + rng.choice((-1, 1)) * dx, y + rng.choice((-1, 1)) * dy)
        )
    job, (ox, oy) = _decoded(points)
    assert sum(m.relative for m in job.motions) > 19_000
    assert len(job.motions) == len(points)
    for got, (x, y) in zip(job.motions, points, strict=True):
        assert abs(got.x - (x - ox) * 1000) < 1.001
        assert abs(got.y - (y - oy) * 1000) < 1.001


def test_steps_below_the_formats_resolution_add_up():
    """20,000 cuts of 0.4 um are 8 mm, not nothing."""
    points = [(100.0 + 0.0004 * n, 100.0) for n in range(20_001)]
    job, _ = _decoded(points)
    assert abs(job.motions[-1].x - 8000) <= 1


EDGE = (-8193, -8192, -8191, -1, 0, 1, 8190, 8191, 8192, 8193)


@pytest.mark.parametrize("kind", ["cut", "move"])
def test_the_14_bit_boundary_on_both_axes(kind):
    """0x2000 um does not fit a signed 14-bit delta: it must not be
    sent as one, or 8.192 mm right becomes 8.192 mm left."""
    for dx, dy in itertools.product(EDGE, EDGE):
        if dx == dy == 0:
            continue
        points = [(20.0, 20.0), (50.0, 50.0)]
        points.append((50.0 + dx / 1000, 50.0 + dy / 1000))
        points.append((20.0, 20.0))
        ops = Ops()
        ops.job_start()
        ops.layer_start("L0")
        ops.set_power(0.5)
        ops.set_feed_rate(600)
        for n, (x, y) in enumerate(points):
            if n == 0 or (n == 2 and kind == "move"):
                ops.move_to(x, y, 0.0)
            else:
                ops.line_to(x, y, 0.0)
        ops.layer_end("L0")
        ops.job_end()
        job = read_job(build_rd_bytes(ops, MACHINE, DOC))
        got = job.motions[2]
        assert abs(got.x - 30_000 - dx) <= 1, (dx, dy, got)
        assert abs(got.y - 30_000 - dy) <= 1, (dx, dy, got)
        if got.relative:
            assert max(abs(dx), abs(dy)) <= 8192


@pytest.mark.parametrize(
    "points",
    [
        [(-1400.0, -900.0), (0.0, 0.0), (1400.0, 900.0)],
        [(-0.0004, 0.0004), (12.0, -3.5), (-7.25, 8.0)],
        [(0.0, 0.0), (16_000.0, 0.0), (16_000.0, 16_000.0)],
        [(5.0, 5.0), (5.001, 5.0), (5.001, 5.001)],
    ],
    ids=["negative", "around zero", "far", "one micrometre"],
)
def test_coordinates_far_below_and_around_zero(points):
    job, (ox, oy) = _decoded(points)
    assert len(job.motions) == len(points)
    for got, (x, y) in zip(job.motions, points, strict=True):
        assert abs(got.x - (x - ox) * 1000) < 2.001
        assert abs(got.y - (y - oy) * 1000) < 2.001


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
@pytest.mark.parametrize("axis", [0, 1])
def test_a_coordinate_that_is_no_number_never_becomes_bytes(bad, axis):
    point = [30.0, 30.0]
    point[axis] = bad
    ops = _job([(10.0, 10.0), (20.0, 10.0), tuple(point), (10.0, 10.0)])
    with pytest.raises((ValueError, OverflowError)):
        build_rd_bytes(ops, MACHINE, DOC)
