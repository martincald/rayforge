"""Jobs of the real step types on the two bundled machines, from the
document to the bytes, read back by a decoder of our own."""

import math

import pytest
from encoder_production import bundled_machine, document, job_ops
from encoder_rd_decode import read_job

from swiftcut.machine.driver.ruida.ruida_encoder import build_rd_bytes

ACCELERATION = 1000  # mm/s2, both bundled profiles


@pytest.fixture(params=["ilab-614", "ilab-626"])
def machine(request, context_initializer):
    return bundled_machine(context_initializer, request.param)


def _bytes(doc, machine):
    return read_job(build_rd_bytes(job_ops(doc, machine), machine, doc))


CUTTING = {"cut_speed": 1320, "power": 0.62, "min_power": 0.21}
STEPS = {
    "contour": ("ContourStep", CUTTING),
    "contour with air": ("ContourStep", {**CUTTING, "air_assist": True}),
    "engrave": ("EngraveStep", {**CUTTING, "cut_speed": 9000}),
    "engrave down": (
        "EngraveStep",
        {**CUTTING, "cut_speed": 9000, "scan_angle": 90.0},
    ),
    "cross hatch": (
        "EngraveStep",
        {**CUTTING, "cut_speed": 9000, "cross_hatch": True},
    ),
    "dither": (
        "EngraveStep",
        {**CUTTING, "cut_speed": 9000, "depth_mode": "DITHER"},
    ),
    "frame": ("FrameStep", CUTTING),
}


OVERSHOOT = pytest.mark.xfail(
    strict=True,
    reason="the power levels are spread over 0-100 %, not over 0 to the "
    "step's power, so black rounds up to the next level",
)


@pytest.mark.parametrize("name", list(STEPS))
def test_a_step_reaches_the_bytes_as_it_was_set(
    name, machine, context_initializer
):
    """Speed, powers and air of the step on every cut, and every
    motion and raster run-up inside the bounds the job declares."""
    kind, values = STEPS[name]
    doc = document(context_initializer, (kind, values), workpieces=2)
    job = _bytes(doc, machine)
    assert job.cuts
    raster = kind == "EngraveStep"
    for cut in job.cuts:
        assert cut.speed == values["cut_speed"] * 1000 // 60
        assert cut.air == values.get("air_assist", False)
        assert abs(cut.max_power / 16383 - 0.62) < 1e-3
        assert abs(cut.min_power / 16383 - 0.21) < 1e-3
        assert cut.device == 0
        assert (cut.imd_power is not None) == raster
    pad = (values["cut_speed"] / 60) ** 2 / 2 / ACCELERATION * 1000
    x0, y0, x1, y1 = job.bounds["process"]
    for m in job.motions:
        assert x0 <= m.x <= x1 and y0 <= m.y <= y1
        if raster and m.cut:
            across = m.start[1] == m.y
            assert (x0 if across else y0) <= -pad + 1
    cut_x = [m.x for m in job.cuts]
    cut_y = [m.y for m in job.cuts]
    # Two 50 x 30 mm pictures, 60 mm apart, plus the run-up and no more.
    assert max(cut_x) - min(cut_x) <= 110_200
    assert max(cut_y) - min(cut_y) <= 30_200
    slack = 2 * pad if raster else 0
    assert x1 - x0 <= 110_200 + slack
    assert y1 - y0 <= 30_200 + slack


# What the student picks: dither or constant power, or the default mode
# with its default 25 power levels, with 2, and with all 256.
@pytest.mark.parametrize(
    "values",
    [
        {"power": 0.51, "depth_mode": "DITHER"},
        {"power": 0.51, "depth_mode": "CONSTANT_POWER"},
        {"power": 0.51, "num_power_levels": 256},
        pytest.param({}, marks=OVERSHOOT, id="as created"),
        pytest.param(
            {"power": 0.51, "num_power_levels": 2},
            marks=OVERSHOOT,
            id="51 percent, 2 levels",
        ),
    ],
)
def test_no_pixel_is_burnt_above_the_power_that_was_set(
    values, machine, context_initializer
):
    doc = document(context_initializer, ("EngraveStep", values))
    (step,) = doc.active_layer.workflow.steps
    job = _bytes(doc, machine)
    peak = max(c.imd_power for c in job.cuts if c.imd_power is not None)
    # One 8-bit sample step above is rounding.
    assert peak / 16383 <= step.power + 1 / 255


def test_a_vector_step_after_a_raster_step_is_a_part_of_its_own(
    machine, context_initializer
):
    """The last pixel's power does not reach the contour after it."""
    doc = document(
        context_initializer,
        ("EngraveStep", {"cut_speed": 9000, "power": 0.2}),
        ("ContourStep", {"cut_speed": 600, "power": 0.7}),
    )
    job = _bytes(doc, machine)
    contour = [c for c in job.cuts if c.speed == 10_000]
    engraved = {c.part for c in job.cuts if c.imd_power is not None}
    assert contour and engraved
    assert engraved.isdisjoint({c.part for c in contour})
    assert all(
        math.isclose(c.max_power, 0.7 * 16383, abs_tol=1) for c in contour
    )


@pytest.mark.xfail(
    strict=True,
    reason="a step's Travel Speed is never written into a job's ops, so "
    "no C9 03 is sent",
)
def test_the_travel_speed_of_a_step_reaches_its_part(
    machine, context_initializer
):
    """C9 03, the speed between cuts, as the Travel Speed row sets it.

    3000 mm/min is 50 mm/s; without it the rapids of a job run at
    whatever the job before it left in the controller.
    """
    doc = document(
        context_initializer,
        ("ContourStep", {"travel_speed": 3000}),
        workpieces=2,
    )
    job = _bytes(doc, machine)
    rapids = [m for m in job.motions if not m.cut]
    assert len(rapids) > 1
    assert {m.axis_speed for m in rapids} == {50_000}


@pytest.mark.parametrize(
    "size",
    [
        (11, 11),
        pytest.param(
            (12, 12),
            marks=pytest.mark.xfail(
                strict=True,
                reason="145 parts: a part index above 127 is written as a "
                "byte the controller reads as an opcode",
            ),
        ),
    ],
    ids=["11 x 11", "12 x 12"],
)
def test_a_material_test_grid_is_a_readable_job_or_none(
    size, machine, context_initializer
):
    """The grid's page allows up to 20 x 20; every cell is a part."""
    doc = document(
        context_initializer, ("MaterialTestStep", {"grid_dimensions": size})
    )
    ops = job_ops(doc, machine)
    try:
        blob = build_rd_bytes(ops, machine, doc)
    except ValueError:
        return  # refused is right too
    assert len(read_job(blob).parts) >= size[0] * size[1]
