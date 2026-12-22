"""Documents, jobs and byte decoding shared by the test_pipeline_* files.

Not a test file. The bytes are read back with a small decoder of its
own, so what a test compares never comes from the code under test.
"""

import asyncio
import copy
import math
from itertools import pairwise
from pathlib import Path

import numpy as np
from raygeo.geo import Geometry, Matrix
from raygeo.pipeline.execute import execute_stages

from swiftcut.core.doc import Doc
from swiftcut.core.source_asset import SourceAsset
from swiftcut.core.source_asset_segment import SourceAssetSegment
from swiftcut.core.step_registry import step_registry
from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.core.workpiece import WorkPiece
from swiftcut.image import SVG_RENDERER
from swiftcut.machine.driver.ruida.ruida_encoder import build_rd_bytes
from swiftcut.machine.driver.ruida.ruida_util import (
    build_swizzle_lut,
    decode14,
    decode35,
)
from swiftcut.machine.models.default_profile import BUNDLED_PROFILES
from swiftcut.machine.models.machine import Machine
from swiftcut.pipeline.intent_builder import IntentBuilder

MACHINES = ("ilab-614", "ilab-626")

# A letter F in the unit square, y up: no symmetry at all.
F_SHAPE = (
    (0.0, 0.0),
    (0.0, 1.0),
    (0.8, 1.0),
    (0.8, 0.8),
    (0.2, 0.8),
    (0.2, 0.6),
    (0.6, 0.6),
    (0.6, 0.4),
    (0.2, 0.4),
    (0.2, 0.0),
)


def lab_machine(context, name: str) -> Machine:
    """A shop machine from its bundled profile, never connecting."""
    (profile,) = (p for p in BUNDLED_PROFILES if p["machine"]["name"] == name)
    data = copy.deepcopy(profile)
    data["machine"]["auto_connect"] = False
    machine = Machine.from_dict(data, context=context)
    context.machine_mgr.add_machine(machine)
    context.config.set_machine(machine)
    return machine


def polygon(points) -> Geometry:
    geo = Geometry()
    geo.move_to(*points[0])
    for x, y in points[1:]:
        geo.line_to(x, y)
    geo.close_path()
    return geo


def place(x, y, w, h, angle=0.0) -> Matrix:
    """The unit square as a w x h box, turned about its corner."""
    return (
        Matrix.translation(x, y) @ Matrix.rotation(angle) @ Matrix.scale(w, h)
    )


def empty_doc() -> Doc:
    doc = Doc()
    assert doc.active_layer.workflow is not None
    doc.active_layer.workflow.set_steps([])
    return doc


def add_shape(parent, points=F_SHAPE, matrix=None, name="shape") -> WorkPiece:
    workpiece = WorkPiece(name=name)
    workpiece._edited_boundaries = polygon(points)
    workpiece.matrix = matrix if matrix is not None else place(20, 30, 40, 50)
    parent.add_child(workpiece)
    return workpiece


def add_svg(doc, parent, svg: bytes, matrix, name="art.svg") -> WorkPiece:
    workpiece = WorkPiece(name=name)
    source = SourceAsset(Path(name), original_data=svg, renderer=SVG_RENDERER)
    doc.add_asset(source)
    workpiece.source_segment = SourceAssetSegment(
        source_asset_uid=source.uid,
        pristine_geometry=Geometry(),
        vectorization_spec=PassthroughSpec(),
    )
    parent.add_child(workpiece)
    workpiece.matrix = matrix
    return workpiece


def add_step(context, layer, kind="ContourStep", name=None, **values):
    step = step_registry.get(kind).create(context, name=name or kind)
    for key, value in values.items():
        setter = getattr(step, f"set_{key}", None)
        if setter is not None:
            setter(value)
        else:
            setattr(step, key, value)
    layer.workflow.add_step(step)
    return step


def cold_ops(doc, machine, key="job"):
    """One node's ops from an uncached run of the intent."""
    nodes = IntentBuilder(machine=machine, generation_id=1).build(doc)
    completed = []
    execute_stages(nodes, completed.append)
    result = next((c for c in completed if c.key == key), None)
    if result is None:
        return None
    assert result.error is None, result.error
    return getattr(result.output, "ops", result.output)


async def sent_ops(pipeline):
    """The ops a Start sends: the pipeline's current job artifact."""
    handle = await asyncio.wait_for(
        pipeline.generate_job_artifact_async(), timeout=60
    )
    with pipeline.artifact_store.checkout_handle(handle) as artifact:
        assert artifact is not None
        return artifact.ops.copy()


def commands(blob: bytes) -> list[bytes]:
    _swizzle, unswizzle = build_swizzle_lut(0x88)
    out, current = [], bytearray()
    for byte in (unswizzle[b] for b in blob):
        if byte & 0x80 and current:
            out.append(bytes(current))
            current = bytearray()
        current.append(byte)
    out.append(bytes(current))
    return out


def strokes(blob: bytes) -> list[np.ndarray]:
    """Every burnt stroke as (n, 2) points in mm, in the job's frame."""
    result, current = [], []
    x = y = 0
    for c in commands(blob):
        op = c[0]
        if op in (0x88, 0xA8):
            nx, ny = decode35(c[1:6]), decode35(c[6:11])
        elif op in (0x89, 0xA9):
            nx, ny = x + decode14(c[1:3]), y + decode14(c[3:5])
        elif op in (0x8A, 0xAA):
            nx, ny = x + decode14(c[1:3]), y
        elif op in (0x8B, 0xAB):
            nx, ny = x, y + decode14(c[1:3])
        else:
            continue
        if op < 0xA0:
            if len(current) > 1:
                result.append(np.array(current) / 1000.0)
            current = [(nx, ny)]
        else:
            current = current or [(x, y)]
            current.append((nx, ny))
        x, y = nx, ny
    if len(current) > 1:
        result.append(np.array(current) / 1000.0)
    return result


def job_strokes(doc, machine) -> list[np.ndarray]:
    return strokes(build_rd_bytes(cold_ops(doc, machine), machine, doc))


def canvas_strokes(items) -> list[np.ndarray]:
    """The outlines the canvas draws: shape x world transform."""
    result = []
    for item in items:
        world = item.get_world_transform()
        for ring in item.boundaries.to_polygons(0.001):
            points = [world.transform_point(p) for p in ring]
            result.append(np.array([*points, points[0]]))
    return result


def _sampled(lines, step) -> np.ndarray:
    out = []
    for line in lines:
        for a, b in pairwise(line):
            n = max(1, math.ceil(float(np.hypot(*(b - a))) / step))
            t = np.linspace(0.0, 1.0, n + 1)[:, None]
            out.append(a + (b - a) * t)
    return np.concatenate(out)


def _worst_distance(points, lines) -> float:
    """The largest distance from any of points to the nearest line."""
    a = np.concatenate([line[:-1] for line in lines])
    b = np.concatenate([line[1:] for line in lines])
    d = b - a
    length2 = np.maximum((d**2).sum(axis=1), 1e-18)
    worst = 0.0
    for chunk in np.array_split(points, max(1, len(points) // 500)):
        rel = chunk[:, None, :] - a[None]
        t = np.clip((rel * d[None]).sum(axis=2) / length2, 0.0, 1.0)
        gap = rel - t[..., None] * d[None]
        worst = max(worst, float(np.sqrt((gap**2).sum(2)).min(1).max()))
    return worst


def difference(seen, sent) -> float:
    """
    How far two drawings are apart, in mm, after moving each to its
    own minimum corner: the Hausdorff distance between them.
    """
    if not seen or not sent:
        return 0.0 if not seen and not sent else math.inf
    seen, sent = (
        [line - np.concatenate(side).min(axis=0) for line in side]
        for side in (seen, sent)
    )
    size = float(np.concatenate(seen).max())
    step = max(size / 200, 0.05)
    return max(
        _worst_distance(_sampled(seen, step), sent),
        _worst_distance(_sampled(sent, step), seen),
    )
