"""Pictures, engravings and what they burn, for the test_raster_* files.

Not a test file. A document goes through the real pipeline to the bytes
of a send, and the bytes are read back by encoder_rd_decode, which
shares no code with the encoder. Coordinates are canvas mm, y up.
"""

import io
from dataclasses import dataclass

import numpy as np
from encoder_production import bundled_machine, document, job_ops
from encoder_rd_decode import Job, read_job
from PIL import Image

from swiftcut.core.doc import Doc
from swiftcut.core.step_registry import step_registry
from swiftcut.core.vectorization_spec import TraceSpec
from swiftcut.core.workpiece import WorkPiece
from swiftcut.image.png.importer import PngImporter
from swiftcut.machine.driver.ruida.ruida_encoder import build_rd_bytes

__all__ = ["bundled_machine", "document", "job_ops", "read_job"]

FULL = 16383


@dataclass
class Burn:
    """One stretch the laser is on for, in canvas mm."""

    x0: float
    y0: float
    x1: float
    y1: float
    power: float
    speed: float
    part: int | None

    @property
    def length(self) -> float:
        return float(np.hypot(self.x1 - self.x0, self.y1 - self.y0))


def empty_doc() -> Doc:
    doc = Doc()
    doc.active_layer.workflow.set_steps([])
    return doc


def add_step(context, doc: Doc, kind: str, **values):
    step = step_registry.get(kind).create(context)
    for key, value in values.items():
        setter = getattr(step, f"set_{key}", None)
        if setter is not None:
            setter(value)
        else:
            assert hasattr(step, key), key
            setattr(step, key, value)
    doc.active_layer.workflow.add_step(step)
    return step


def add_picture(doc: Doc, pixels, size_mm, pos=(100.0, 200.0)) -> WorkPiece:
    """A gray image (rows top down, 0 black) imported as a photo is."""
    image = Image.fromarray(np.asarray(pixels, dtype=np.uint8), "L")
    data = io.BytesIO()
    image.save(data, "PNG", dpi=(254, 254))
    result = PngImporter(data.getvalue()).get_doc_items(
        TraceSpec(threshold=1.0, auto_threshold=False)
    )
    assert result is not None and result.payload is not None
    doc.add_asset(result.payload.source)
    (workpiece,) = result.payload.items
    assert isinstance(workpiece, WorkPiece)
    doc.active_layer.add_workpiece(workpiece)
    workpiece.set_size(*size_mm)
    workpiece.pos = pos
    return workpiece


def send(doc: Doc, machine) -> tuple[Job, list[Burn]]:
    """The job as the controller reads it, and every stretch it burns."""
    ops = job_ops(doc, machine)
    job = read_job(build_rd_bytes(ops, machine, doc))
    ox, oy = ops.rect()[:2]
    burns = []
    for m in job.cuts:
        raw = m.imd_power if m.imd_power is not None else m.max_power
        assert m.start is not None and raw is not None
        assert m.speed is not None
        if raw:
            burns.append(
                Burn(
                    m.start[0] / 1000 + ox,
                    m.start[1] / 1000 + oy,
                    m.x / 1000 + ox,
                    m.y / 1000 + oy,
                    raw / FULL,
                    m.speed / 1000,
                    m.part,
                )
            )
    return job, burns


def rows(burns: list[Burn]) -> dict[float, list[Burn]]:
    """The burns of each horizontal row, by its y rounded to 1 um."""
    result: dict[float, list[Burn]] = {}
    for burn in burns:
        assert abs(burn.y0 - burn.y1) < 1e-6, burn
        result.setdefault(round(burn.y0, 3), []).append(burn)
    return dict(sorted(result.items()))


def add_grid(context, doc: Doc, pos=(100.0, 100.0), **values):
    """A material test grid as Tools > Create Material Test Grid makes
    it: the step, and a workpiece of the grid's own size."""
    from laser_essentials.material_test_helpers import (
        get_material_test_proportional_size,
    )

    step = add_step(context, doc, "MaterialTestStep", **values)
    keys = ("grid_dimensions", "shape_size", "spacing", "include_labels")
    size = get_material_test_proportional_size(
        {key: getattr(step, key) for key in keys}
    )
    workpiece = WorkPiece(name="grid")
    doc.active_layer.add_workpiece(workpiece)
    workpiece.set_size(*size)
    workpiece.pos = pos
    step.generated_workpiece_uid = workpiece.uid
    return step
