"""An engraving on a bundled machine, from the picture to the bytes.

What is expected is the picture itself: the darker the pixel, the more
power on the spot it lies on.
"""

import numpy as np
import pytest
from raster_harness import (
    add_grid,
    add_picture,
    add_step,
    bundled_machine,
    empty_doc,
    rows,
    send,
)

from swiftcut.image.dither import DitherAlgorithm


@pytest.fixture
def machine(context_initializer):
    return bundled_machine(context_initializer, "ilab-614")


# 20 x 2 mm, black on the left, light gray on the right.
GRADIENT = np.kron(
    np.linspace(0, 240, 20).astype(np.uint8), np.ones((20, 10), np.uint8)
)


@pytest.mark.parametrize(
    "values",
    [
        pytest.param({}, id="as created"),
        pytest.param({"scan_angle": 180.0}, id="upside down rows"),
        pytest.param({"scan_mode": "FULL_SWEEP"}, id="full sweep"),
    ],
)
def test_every_row_is_darker_where_the_picture_is(
    values, machine, context_initializer
):
    doc = empty_doc()
    add_picture(doc, GRADIENT, (20, 2), pos=(100, 200))
    add_step(context_initializer, doc, "EngraveStep", **values)
    _, burns = send(doc, machine)
    halves = [
        (
            sum(b.power * b.length for b in row if b.x0 + b.x1 < 220),
            sum(b.power * b.length for b in row if b.x0 + b.x1 > 220),
        )
        for row in rows(burns).values()
    ]
    assert len(halves) >= 20
    mirrored = [n for n, (left, right) in enumerate(halves) if left < right]
    assert not mirrored, halves[:4]


@pytest.mark.parametrize(
    "values",
    [
        pytest.param({}, id="as created"),
        pytest.param({"scan_angle": 45.0}, id="45 degrees"),
        pytest.param({"scan_angle": 90.0}, id="90 degrees"),
        pytest.param({"cross_hatch": True}, id="cross hatch"),
        pytest.param({"scan_mode": "FULL_SWEEP"}, id="full sweep"),
    ],
)
def test_the_dose_follows_the_picture(values, machine, context_initializer):
    """Blocks of 1 mm in random grays, every fourth one white: the
    power burnt on each block against its gray."""
    rng = np.random.default_rng(5)
    blocks = rng.integers(0, 256, (12, 20)).astype(np.uint8)
    blocks[rng.random(blocks.shape) < 0.25] = 255
    doc = empty_doc()
    add_picture(doc, np.kron(blocks, np.ones((10, 10), np.uint8)), (20, 12))
    add_step(context_initializer, doc, "EngraveStep", **values)
    _, burns = send(doc, machine)

    dose = np.zeros(blocks.shape)
    for b in burns:
        steps = max(1, round(b.length / 0.05))
        at = (np.arange(steps) + 0.5) / steps
        col = (b.x0 + (b.x1 - b.x0) * at - 100).astype(int).clip(0, 19)
        row = 11 - (b.y0 + (b.y1 - b.y0) * at - 200).astype(int).clip(0, 11)
        np.add.at(dose, (row, col), b.power * b.length / steps)
    match = np.corrcoef(dose.ravel(), 255.0 - blocks.ravel())[0, 1]
    assert match > 0.98


@pytest.mark.parametrize(
    "values",
    [
        pytest.param({}, id="as created"),
        pytest.param({"num_power_levels": 256}, id="256 levels"),
        pytest.param({"depth_mode": "CONSTANT_POWER"}, id="constant power"),
    ],
)
def test_black_is_engraved_at_a_low_power(
    values, machine, context_initializer
):
    doc = empty_doc()
    add_picture(doc, np.zeros((20, 100)), (10, 2))
    add_step(context_initializer, doc, "EngraveStep", power=0.02, **values)
    _, burns = send(doc, machine)
    assert burns


GHOSTS = pytest.mark.xfail(
    strict=True,
    reason="scaling the picture down leaves a 253 beside every black "
    "edge, and all but 255 is burnt",
)


@pytest.mark.parametrize(
    "values",
    [
        pytest.param({"depth_mode": "CONSTANT_POWER"}, marks=GHOSTS),
        pytest.param({"depth_mode": "MULTI_PASS"}, marks=GHOSTS),
        pytest.param({"depth_mode": "CONSTANT_POWER", "threshold": 200}),
    ],
    ids=["constant power", "multiple depths", "threshold 200"],
)
def test_pure_white_beside_a_bar_is_not_burnt(
    values, machine, context_initializer
):
    """A bar 0.3 mm high, black on white, at 20 pixels per mm.

    One line interval, 0.1 mm, on either side is the raster's grain.
    """
    picture = np.full((200, 200), 255)
    picture[83:89] = 0
    top, bottom = 210 - 83 / 20, 210 - 89 / 20
    doc = empty_doc()
    add_picture(doc, picture, (10, 10), pos=(100, 200))
    add_step(context_initializer, doc, "EngraveStep", **values)
    _, burns = send(doc, machine)
    assert burns
    outside = [y for y in rows(burns) if not bottom - 0.1 < y < top + 0.1]
    assert not outside, f"bar {bottom:.2f} to {top:.2f}, rows {outside}"


@pytest.mark.parametrize(
    ("gray", "algorithm"),
    [
        pytest.param(
            180,
            DitherAlgorithm.FLOYD_STEINBERG,
            marks=pytest.mark.xfail(
                strict=True,
                reason="a dither dot is one spot wide and the default Dot "
                "Width Correction trims one spot off every run",
            ),
            id="29 percent, floyd steinberg",
        ),
        pytest.param(
            128,
            DitherAlgorithm.BAYER4,
            marks=pytest.mark.xfail(
                strict=True,
                reason="the same trim leaves nothing of a Bayer pattern",
            ),
            id="50 percent, bayer 4",
        ),
        pytest.param(
            128,
            DitherAlgorithm.FLOYD_STEINBERG,
            id="50 percent, floyd steinberg",
        ),
    ],
)
def test_a_dithered_gray_covers_its_share_of_the_area(
    gray, algorithm, machine, context_initializer
):
    """Within half and one and a half times the share of dots that a
    gray stands for, each burnt run being a 0.1 mm spot wider."""
    doc = empty_doc()
    add_picture(doc, np.full((100, 100), gray), (10, 10))
    add_step(
        context_initializer,
        doc,
        "EngraveStep",
        depth_mode="DITHER",
        dither_algorithm=algorithm,
    )
    _, burns = send(doc, machine)
    covered = sum((b.length + 0.1) * 0.1 for b in burns) / 100
    share = 1 - gray / 255
    assert 0.5 * share < covered < 1.5 * share


NO_RUN_UP = pytest.mark.xfail(
    strict=True,
    reason="these rows are plain cuts: the app's own overscan is off for "
    "this driver and the encoder only declares one for scan rows",
)


@pytest.mark.parametrize(
    ("kind", "values"),
    [
        ("EngraveStep", {}),
        ("EngraveStep", {"depth_mode": "DITHER"}),
        pytest.param(
            "EngraveStep", {"depth_mode": "MULTI_PASS"}, marks=NO_RUN_UP
        ),
        pytest.param(
            "MaterialTestStep",
            {
                "test_type": "Engrave",
                "speed_range": (3000.0, 18000.0),
                "include_labels": False,
            },
            marks=NO_RUN_UP,
        ),
    ],
    ids=["photo", "dither", "multiple depths", "material grid"],
)
def test_every_engraved_row_has_a_run_up(
    kind, values, machine, context_initializer
):
    """Moved over or declared: v * v / 2a, 45 mm at 300 mm/s."""
    doc = empty_doc()
    if kind == "MaterialTestStep":
        add_grid(context_initializer, doc, **values)
    else:
        add_picture(doc, np.zeros((50, 100)), (10, 5))
        add_step(context_initializer, doc, kind, **values)
    job, burns = send(doc, machine)
    assert max(b.speed for b in burns) == pytest.approx(300)
    first = min(m.x for m in job.cuts)
    head = min(min(m.x for m in job.motions), job.bounds["process"][0])
    assert head <= first - 44_000


def _levels(burns) -> list[float]:
    return sorted({round(b.power, 3) for b in burns})


@pytest.mark.parametrize("count", [2, 5, 25])
def test_power_levels_divide_the_power_that_was_set(
    count, machine, context_initializer
):
    """Power Levels: "Number of discrete power steps" -- off is one of
    them, the darkest is the step's power, and they are evenly spaced."""
    doc = empty_doc()
    add_picture(doc, np.tile(np.arange(256), (20, 1)), (51.2, 4.0))
    add_step(
        context_initializer,
        doc,
        "EngraveStep",
        power=0.4,
        num_power_levels=count,
        auto_levels=False,
    )
    _, burns = send(doc, machine)
    expected = [0.4 * k / (count - 1) for k in range(1, count)]
    assert _levels(burns) == pytest.approx(expected, abs=1 / 255)


def test_a_light_gray_keeps_the_floor_that_was_set(
    machine, context_initializer
):
    """With Min Power Level above 0, only pure white is off."""
    doc = empty_doc()
    pixels = np.full((20, 40), 253, dtype=np.uint8)
    pixels[:, :10] = 0
    add_picture(doc, pixels, (8.0, 4.0))
    add_step(
        context_initializer,
        doc,
        "EngraveStep",
        power=0.4,
        min_power_level=0.5,
        auto_levels=False,
    )
    _, burns = send(doc, machine)
    assert _levels(burns)[0] == pytest.approx(0.2, abs=1 / 255)
    assert max(b.x1 for b in burns) > 107.5
