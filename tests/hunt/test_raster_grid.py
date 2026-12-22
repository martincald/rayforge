"""The material test grid (Tools > Create Material Test Grid) on a
bundled machine, from the settings on its page to the bytes."""

import numpy as np
import pytest
from encoder_production import job_ops
from encoder_rd_decode import read_job
from raster_harness import add_grid, bundled_machine, empty_doc, send
from raygeo.ops.types import CommandType

from swiftcut.machine.driver.ruida.ruida_encoder import build_rd_bytes

# One 8-bit sample step above the setting is rounding.
SLACK = 1 / 255


@pytest.fixture
def machine(context_initializer):
    return bundled_machine(context_initializer, "ilab-614")


SCALED = pytest.mark.xfail(
    strict=True,
    reason="Speed vs Offset multiplies the Fixed Power by the cell's speed "
    "over the slowest speed",
)


@pytest.mark.parametrize(
    "values",
    [
        pytest.param({"grid_mode": "Speed vs Passes"}, id="speed vs passes"),
        pytest.param(
            {"grid_mode": "Speed vs Offset", "test_type": "Engrave"},
            marks=SCALED,
            id="speed vs offset",
        ),
    ],
)
def test_a_grid_burns_at_the_fixed_power_that_was_set(
    values, machine, context_initializer
):
    """Fixed Power (%): "Constant power for all cells". 10 % here."""
    doc = empty_doc()
    add_grid(
        context_initializer,
        doc,
        fixed_power=10.0,
        speed_range=(3000.0, 18000.0),
        include_labels=False,
        line_interval_mm=0.5,
        **values,
    )
    _, burns = send(doc, machine)
    powers = {round(b.speed): round(b.power, 3) for b in burns}
    assert len(powers) == 5  # five speeds, 50 to 300 mm/s
    assert max(powers.values()) <= 0.10 + SLACK, powers


def _curve_points(ops):
    """Points on every curve of the ops, from its control points."""
    points = []
    position = (0.0, 0.0)
    for i in range(ops.len()):
        kind = ops.command_type(i)
        if kind == CommandType.BEZIER_TO:
            c1, c2 = ops.bezier_params(i)
            p = np.array([position, c1[:2], c2[:2], ops.endpoint(i)[:2]])
            for t in (0.25, 0.5, 0.75, 1.0):
                u = 1 - t
                w = np.array([u**3, 3 * u * u * t, 3 * u * t * t, t**3])
                points.append(w @ p)
        if kind in (
            CommandType.MOVE_TO,
            CommandType.LINE_TO,
            CommandType.ARC_TO,
            CommandType.BEZIER_TO,
        ):
            position = ops.endpoint(i)[:2]
    return np.array(points)


def _distance_to_burns(point, burns):
    a = np.array([(b.x0, b.y0) for b in burns])
    d = np.array([(b.x1, b.y1) for b in burns]) - a
    along = ((point - a) * d).sum(axis=1) / (d * d).sum(axis=1)
    nearest = a + np.clip(along, 0, 1)[:, None] * d
    return np.hypot(*(nearest - point).T).min()


@pytest.mark.xfail(
    strict=True,
    reason="the encoder skips Bezier commands, so the round parts of the "
    "labels are not engraved and the next line starts at the wrong place",
)
def test_the_labels_of_a_grid_are_engraved_whole(machine, context_initializer):
    """The job's own label curves, against what the laser burns."""
    doc = empty_doc()
    add_grid(context_initializer, doc)
    curves = _curve_points(job_ops(doc, machine))
    assert len(curves) > 100
    _, burns = send(doc, machine)
    off = np.array([_distance_to_burns(p, burns) for p in curves])
    assert off.max() < 0.1, f"{(off >= 0.1).mean():.0%} of the curve points"


UNREADABLE = pytest.mark.xfail(
    strict=True,
    reason="a part number above 127 is written as one byte with the top "
    "bit set, which starts a new command",
)


@pytest.mark.parametrize(
    "size",
    [
        pytest.param((7, 18), id="126 cells, 127 parts"),
        pytest.param((8, 16), marks=UNREADABLE, id="128 cells, 129 parts"),
    ],
)
def test_every_part_of_a_grid_is_named_in_the_stream(
    size, machine, context_initializer
):
    """Columns and rows go up to 20 each; a part is a cell or the
    labels, and C9 04 states its speed in the header."""
    doc = empty_doc()
    add_grid(context_initializer, doc, grid_dimensions=size)
    job = read_job(build_rd_bytes(job_ops(doc, machine), machine, doc))
    assert len(job.parts) == size[0] * size[1] + 1
