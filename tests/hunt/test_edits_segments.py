"""Deleting lines in vector edit mode: the lines that stay are cut as
they were drawn, nothing else is, and what is gone stays gone wherever
the shape is used.

The reference is the job before the delete.
"""

import re

import pytest
from edits_harness import (
    SQUARE,
    add_shape,
    add_step,
    burnt_apart,
    burnt_length,
    job_bytes,
    lab_machine,
    place,
    polygons,
)
from raygeo.geo import Geometry, Move

from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.doceditor.edit_cmd import _without_segments

HOLE = ((0.25, 0.25), (0.75, 0.25), (0.75, 0.75), (0.25, 0.75))
OUTLINE_SIDES = (1, 2, 3, 4)
HOLE_SIDES = (6, 7, 8, 9)


@pytest.fixture
def plate(doc_editor, context_initializer):
    """A 100 mm plate with a 50 mm hole: segments 1-4 and 6-9."""
    machine = lab_machine(context_initializer)
    layer = doc_editor.doc.layers[0]
    layer.workflow.set_steps([])
    add_step(context_initializer, layer)
    shape = add_shape(
        layer, "plate", place(100, 100, 100, 100), polygons(SQUARE, HOLE)
    )
    return doc_editor, machine, shape


@pytest.mark.parametrize("side", OUTLINE_SIDES + HOLE_SIDES)
def test_deleting_one_side_adds_no_cut(plate, side):
    editor, machine, shape = plate
    before = job_bytes(editor.doc, machine)
    length = 100 if side in OUTLINE_SIDES else 50

    editor.edit.delete_segments(shape, {side})

    after = job_bytes(editor.doc, machine)
    stray = burnt_apart(after, before)
    assert stray == 0
    assert burnt_length(after) == pytest.approx(600 - length, abs=0.2)


def test_curves_stay_where_they_are():
    """Each kept command starts and ends where it did, whatever it is."""
    outline = Geometry()
    outline.move_to(0, 0)
    outline.line_to(10, 0)
    outline.arc_to(10, 10, 0, 5)
    outline.bezier_to(0, 10, 7, 12, 3, 12)
    outline.line_to(0, 0)
    outline.move_to(2, 2)
    outline.arc_to(4, 2, 1, 0, clockwise=False)
    outline.line_to(2, 2)
    drawn = [i for i, c in enumerate(outline.data) if not isinstance(c, Move)]

    def pieces(geometry, indices):
        return [
            [geometry.get_point_at(i, t)[:2] for t in (0.0, 0.3, 1.0)]
            for i in indices
        ]

    for mask in range(1 << len(drawn)):
        gone = {i for n, i in enumerate(drawn) if mask >> n & 1}
        kept = [i for i in drawn if i not in gone]
        left, new_index = _without_segments(outline, gone)
        assert pieces(left, [new_index[i] for i in kept]) == pieces(
            outline, kept
        )
        assert sum(not isinstance(c, Move) for c in left.data) == len(kept)


@pytest.mark.parametrize("sides", [OUTLINE_SIDES, HOLE_SIDES])
def test_deleting_a_whole_contour_leaves_the_other_one(plate, sides):
    editor, machine, shape = plate

    editor.edit.delete_segments(shape, set(sides))

    burnt = burnt_length(job_bytes(editor.doc, machine))
    assert burnt == pytest.approx(200 if 1 in sides else 400, abs=0.2)


async def _import_plate(editor, tmp_path):
    """The same plate, 50 mm with a 30 mm hole, from an SVG file."""
    path = tmp_path / "plate.svg"
    path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="60mm" height="60mm"'
        ' viewBox="0 0 60 60"><path fill="#000"'
        ' d="M5 5H55V55H5Z M15 15H45V45H15Z"/></svg>'
    )
    await editor.import_file_from_path(
        path,
        mime_type="image/svg+xml",
        vectorization_spec=PassthroughSpec(),
    )
    await editor.wait_until_settled(timeout=20)
    (shape,) = editor.doc.all_workpieces
    return shape


@pytest.mark.xfail(
    strict=True, reason="get_world_geometry takes the imported geometry"
)
@pytest.mark.asyncio
@pytest.mark.parametrize("use", ["export", "stock"])
async def test_a_deleted_hole_stays_deleted(
    doc_editor, context_initializer, tmp_path, use
):
    lab_machine(context_initializer)
    shape = await _import_plate(doc_editor, tmp_path)
    doc_editor.edit.delete_segments(shape, set(HOLE_SIDES))
    assert len(shape.boundaries.split_into_contours()) == 1

    if use == "export":
        exported = tmp_path / "exported.svg"
        doc_editor.file.export_object_to_path(exported, shape)
        contours = len(re.findall(r"[Mm]", _paths(exported)))
    else:
        stock = doc_editor.stock.convert_to_stock(shape)
        contours = len(stock.geometry.split_into_contours())

    assert contours == 1


@pytest.mark.asyncio
async def test_a_piece_of_a_split_drawing_is_exported_alone(
    doc_editor, context_initializer, tmp_path
):
    lab_machine(context_initializer)
    shape = await _import_plate(doc_editor, tmp_path)

    pieces = doc_editor.group.ungroup_items([shape])

    sizes = sorted(piece.size[0] for piece in pieces)
    assert sizes == pytest.approx([30, 50], abs=0.01)
    for piece in pieces:
        left, _bottom, right, _top = piece.get_world_geometry().rect()
        assert right - left == pytest.approx(piece.size[0], abs=0.01)


@pytest.mark.xfail(
    strict=True, reason="the imported picture is traced and cut"
)
@pytest.mark.asyncio
async def test_a_shape_without_lines_is_not_cut(
    doc_editor, context_initializer, tmp_path
):
    machine = lab_machine(context_initializer)
    shape = await _import_plate(doc_editor, tmp_path)
    for layer in doc_editor.doc.layers:
        layer.workflow.set_steps([])
        add_step(context_initializer, layer)

    doc_editor.edit.delete_segments(shape, {*OUTLINE_SIDES, *HOLE_SIDES})

    assert shape.boundaries.is_empty()
    burnt = burnt_length(job_bytes(doc_editor.doc, machine))
    assert burnt == 0


def _paths(path) -> str:
    return " ".join(re.findall(r'\bd="([^"]*)"', path.read_text()))
