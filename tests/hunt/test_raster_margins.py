"""
Where an engraving lands on the material.

A job is anchored at the head by the corner of its box (ops.rect(): the
start-corner move, the encoder's origin, Go Scale and Cut Scale all use
it). The box must therefore not depend on how the rows are scanned: the
white paper round a drawing is not burnt, whatever Depth Mode or Scan
Angle says.
"""

import numpy as np
import pytest
from encoder_production import job_ops
from raster_harness import (
    add_picture,
    add_step,
    bundled_machine,
    empty_doc,
    send,
)

INTERVAL = 0.1


def _box_and_ink(context, **values):
    """The job's box and what is burnt, both as x0, y0, x1, y1 in mm."""
    machine = bundled_machine(context, "ilab-614")
    pixels = np.full((200, 400), 255, np.uint8)
    # 40 x 20 mm of white with 5 x 4 mm of black in it.
    pixels[80:120, 250:300] = 0
    doc = empty_doc()
    add_picture(doc, pixels, (40, 20), pos=(100, 200))
    add_step(context, doc, "EngraveStep", line_interval_mm=INTERVAL, **values)
    box = job_ops(doc, machine).rect()
    _job, burns = send(doc, machine)
    xs = [x for b in burns for x in (b.x0, b.x1)]
    ys = [b.y0 for b in burns] + [b.y1 for b in burns]
    return box, (min(xs), min(ys), max(xs), max(ys))


@pytest.mark.parametrize(
    "values",
    [
        {"depth_mode": "CONSTANT_POWER"},
        {},
        {"scan_angle": 90.0},
        {"cross_hatch": True},
    ],
    ids=["constant power", "as created", "turned rows", "cross hatch"],
)
def test_the_ink_starts_at_the_jobs_corner(context_initializer, values):
    box, ink = _box_and_ink(context_initializer, **values)
    assert ink == pytest.approx((125, 208, 130, 212), abs=3 * INTERVAL)

    offset = (ink[0] - box[0], ink[1] - box[1])
    assert offset == pytest.approx((0, 0), abs=3 * INTERVAL), (
        f"the 5 x 4 mm drawing is burnt {offset[0]:.1f} mm and "
        f"{offset[1]:.1f} mm away from the job's corner, in a box of "
        f"{box[2] - box[0]:.0f} x {box[3] - box[1]:.0f} mm"
    )
