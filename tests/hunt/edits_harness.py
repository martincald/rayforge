"""Documents, snapshots and job bytes shared by the test_edits_* files.

Not a test file. A snapshot is a deep copy: Step.to_dict and
WorkPiece.to_dict hand out live dictionaries, so a plain to_dict()
kept from before a change shows the change too.
"""

import copy
import itertools
import math

import numpy as np
from raygeo.geo import Geometry, Matrix
from raygeo.pipeline.execute import execute_stages
from scipy.spatial import cKDTree

from swiftcut.core.doc import Doc
from swiftcut.core.step_registry import step_registry
from swiftcut.core.workpiece import WorkPiece
from swiftcut.machine.driver.ruida.ruida_encoder import build_rd_bytes
from swiftcut.machine.driver.ruida.ruida_util import (
    build_swizzle_lut,
    decode14,
    decode35,
)
from swiftcut.machine.models.default_profile import BUNDLED_PROFILES
from swiftcut.machine.models.machine import Machine
from swiftcut.pipeline.intent_builder import IntentBuilder

SQUARE = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))


def lab_machine(context, name: str = "ilab-626") -> Machine:
    """A shop machine from its bundled profile, never connecting."""
    (profile,) = (p for p in BUNDLED_PROFILES if p["machine"]["name"] == name)
    data = copy.deepcopy(profile)
    data["machine"]["auto_connect"] = False
    machine = Machine.from_dict(data, context=context)
    context.machine_mgr.add_machine(machine)
    context.config.set_machine(machine)
    return machine


def polygons(*rings) -> Geometry:
    geo = Geometry()
    for points in rings:
        geo.move_to(*points[0])
        for x, y in points[1:]:
            geo.line_to(x, y)
        geo.close_path()
    return geo


def place(x, y, w, h, angle=0.0, shear=0.0) -> Matrix:
    return Matrix.compose(x, y, angle, w, h, shear)


def add_shape(parent, name, matrix, geometry=None) -> WorkPiece:
    workpiece = WorkPiece(name=name)
    workpiece._edited_boundaries = geometry or polygons(SQUARE)
    workpiece.matrix = matrix
    workpiece.natural_width_mm, workpiece.natural_height_mm = workpiece.size
    parent.add_child(workpiece)
    return workpiece


def add_step(context, layer, kind="ContourStep", name=None):
    step = step_registry.get(kind).create(context, name=name or kind)
    layer.workflow.add_step(step)
    return step


def names(items) -> list[str]:
    return [item.name for item in items]


def snapshot(doc: Doc) -> dict:
    return copy.deepcopy(doc.to_dict())


def job_bytes(doc: Doc, machine: Machine) -> bytes:
    """The bytes a send of the document makes, from an uncached build."""
    nodes = IntentBuilder(machine=machine, generation_id=1).build(doc)
    completed = []
    execute_stages(nodes, completed.append)
    result = next((c for c in completed if c.key == "job"), None)
    if result is None:
        return b""
    assert result.error is None, result.error
    ops = getattr(result.output, "ops", result.output)
    return build_rd_bytes(ops, machine, doc)


def strokes(blob: bytes) -> list[list[tuple[float, float]]]:
    """Every burnt stroke as points in mm, in the job's own frame."""
    _swizzle, unswizzle = build_swizzle_lut(0x88)
    commands, current = [], bytearray()
    for byte in (unswizzle[b] for b in blob):
        if byte & 0x80 and current:
            commands.append(bytes(current))
            current = bytearray()
        current.append(byte)
    commands.append(bytes(current))

    result, line = [], []
    x = y = 0
    for c in commands:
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
            if len(line) > 1:
                result.append(line)
            line = [(nx / 1000, ny / 1000)]
        else:
            line = line or [(x / 1000, y / 1000)]
            line.append((nx / 1000, ny / 1000))
        x, y = nx, ny
    if len(line) > 1:
        result.append(line)
    return result


def _points(blob: bytes, step: float = 0.1) -> tuple[np.ndarray, np.ndarray]:
    """Points along everything that is burnt, and the mm each stands for."""
    points, lengths = [np.empty((0, 2))], [np.empty(0)]
    for line in strokes(blob):
        for a, b in itertools.pairwise(np.array(line)):
            length = float(np.hypot(*(b - a)))
            count = max(1, round(length / step))
            t = (np.arange(count) + 0.5) / count
            points.append(a + t[:, None] * (b - a))
            lengths.append(np.full(count, length / count))
    return np.concatenate(points), np.concatenate(lengths)


def burnt_length(blob: bytes) -> float:
    """The length of every burnt stroke together, in mm."""
    return sum(
        math.dist(a, b)
        for line in strokes(blob)
        for a, b in itertools.pairwise(line)
    )


def burnt_apart(blob: bytes, reference: bytes, tolerance=0.2) -> float:
    """How many mm *blob* burns where *reference* burns nothing."""
    points, lengths = _points(blob)
    there, _lengths = _points(reference)
    if not len(points) or not len(there):
        return float(lengths.sum())
    distance, _index = cKDTree(there).query(points)
    return float(lengths[distance > tolerance].sum())
