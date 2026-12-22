"""Tabs: bridges are left out of the cut, and nothing else changes.

The reference is the job of the same document without tabs: with tabs
the laser must burn only where that job burns, and leave out one tab
width at each tab.
"""

import numpy as np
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
    strokes,
)

from swiftcut.core.tab import Tab
from swiftcut.core.vectorization_spec import PassthroughSpec

WIDTH = 3.0
CIRCLE = '<circle cx="30" cy="30" r="20" fill="none" stroke="#000"/>'
RECT = '<rect x="5" y="5" width="50" height="50" fill="none" stroke="#000"/>'
PLATE = '<path fill="#000" d="M5 5H55V55H5Z M15 15H45V45H15Z"/>'
FROM_CORNER = '<path fill="none" stroke="#000" d="M10 50L50 45L30 10Z"/>'
FROM_TOP = '<path fill="none" stroke="#000" d="M30 10L10 50L50 45Z"/>'
HOLE = ((0.25, 0.25), (0.75, 0.25), (0.75, 0.75), (0.25, 0.75))


@pytest.fixture
def bench(doc_editor, context_initializer):
    """The editor, a lab machine and one layer with one Contour step."""
    machine = lab_machine(context_initializer)
    layer = doc_editor.doc.layers[0]
    layer.workflow.set_steps([])
    add_step(context_initializer, layer)
    return doc_editor, machine, layer


def _left_out(whole, job) -> float:
    """
    How many mm of the whole cut the job leaves out. The ends of a gap,
    0.2 mm each, count as burnt.
    """
    return burnt_apart(whole, job)


async def _import(editor, tmp_path, drawing):
    path = tmp_path / "drawing.svg"
    path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="60mm" height="60mm"'
        f' viewBox="0 0 60 60">{drawing}</svg>'
    )
    await editor.import_file_from_path(
        path,
        mime_type="image/svg+xml",
        vectorization_spec=PassthroughSpec(),
    )
    await editor.wait_until_settled(timeout=20)
    (workpiece,) = editor.doc.all_workpieces
    return workpiece


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "drawing",
    [
        pytest.param(CIRCLE, id="circle"),
        pytest.param(RECT, id="rectangle"),
        pytest.param(PLATE, id="plate with a hole"),
        pytest.param(FROM_TOP, id="triangle"),
        pytest.param(FROM_CORNER, id="path from the lower left corner"),
    ],
)
async def test_tabs_only_leave_gaps_in_an_imported_drawing(
    bench, context_initializer, tmp_path, drawing
):
    editor, machine, _layer = bench
    workpiece = await _import(editor, tmp_path, drawing)
    for layer in editor.doc.layers:
        layer.workflow.set_steps([])
        add_step(context_initializer, layer)
    whole = job_bytes(editor.doc, machine)

    editor.tab.add_tabs(workpiece, 4, WIDTH)

    assert len(workpiece.tabs) == 4
    job = job_bytes(editor.doc, machine)
    stray = burnt_apart(job, whole)
    assert stray == 0
    assert _left_out(whole, job) == pytest.approx(4 * WIDTH, abs=2)


@pytest.mark.xfail(
    strict=True, reason="Merge Lines cuts a tabbed curve into 1141 strokes"
)
@pytest.mark.asyncio
async def test_a_circle_with_tabs_is_cut_in_whole_arcs(
    bench, context_initializer, tmp_path
):
    editor, machine, _layer = bench
    workpiece = await _import(editor, tmp_path, CIRCLE)
    for layer in editor.doc.layers:
        layer.workflow.set_steps([])
        add_step(context_initializer, layer)

    editor.tab.add_tabs(workpiece, 4, WIDTH)

    count = len(strokes(job_bytes(editor.doc, machine)))
    assert count <= 6


@pytest.mark.parametrize("side", [1, 2, 3])
def test_a_tab_on_any_side_leaves_the_first_corner(bench, side):
    editor, machine, layer = bench
    shape = add_shape(
        layer,
        "sail",
        place(200, 100, 100, 100),
        polygons(((0.1, 0.0), (1.0, 0.1), (0.0, 1.0))),
    )
    whole = job_bytes(editor.doc, machine)

    shape.tabs = [Tab(width=WIDTH, segment_index=side, pos=0.5)]

    job = job_bytes(editor.doc, machine)
    stray = burnt_apart(job, whole)
    assert stray == 0
    assert _left_out(whole, job) == pytest.approx(WIDTH, abs=0.5)


@pytest.mark.asyncio
async def test_perforation_only_leaves_gaps(
    bench, context_initializer, tmp_path
):
    editor, machine, _layer = bench
    await _import(editor, tmp_path, CIRCLE)
    for layer in editor.doc.layers:
        layer.workflow.set_steps([])
        step = add_step(context_initializer, layer)
    whole = job_bytes(editor.doc, machine)
    (perforation,) = (
        d
        for d in step.per_workpiece_transformers_dicts
        if d["name"] == "PerforationTransformer"
    )

    perforation.update(enabled=True, cut_length=5.0, skip_length=2.0)

    job = job_bytes(editor.doc, machine)
    stray = burnt_apart(job, whole)
    assert stray == 0
    assert _left_out(whole, job) == pytest.approx(
        burnt_length(whole) * 2 / 7, rel=0.3
    )


def _plate(layer):
    return add_shape(
        layer, "plate", place(100, 100, 100, 100), polygons(SQUARE, HOLE)
    )


@pytest.mark.parametrize(
    ("deleted", "tabbed"),
    [
        pytest.param({1, 2, 3, 4}, 6, id="outline deleted"),
        pytest.param({6, 7, 8, 9}, 2, id="hole deleted"),
        pytest.param({2}, 3, id="side before it deleted"),
    ],
)
def test_a_tab_stays_where_it_is_when_lines_are_deleted(
    bench, deleted, tabbed
):
    """Outline: segments 1-4. Hole: 6-9."""
    editor, _machine, layer = bench
    plate = _plate(layer)
    plate.tabs = [Tab(width=WIDTH, segment_index=tabbed, pos=0.5)]
    where = plate.boundaries.get_point_at(tabbed, 0.5)

    editor.edit.delete_segments(plate, deleted)

    (kept,) = plate.tabs
    there = plate.boundaries.get_point_at(kept.segment_index, kept.pos)
    assert there is not None
    assert there == pytest.approx(where)


def test_a_hole_keeps_its_tab_when_the_outline_is_deleted(bench):
    editor, machine, layer = bench
    plate = _plate(layer)
    plate.tabs = [Tab(width=WIDTH, segment_index=6, pos=0.5)]

    editor.edit.delete_segments(plate, {1, 2, 3, 4})

    assert burnt_length(job_bytes(editor.doc, machine)) == pytest.approx(
        4 * 50 - WIDTH, abs=0.2
    )


@pytest.mark.parametrize("how", ["split", "ungroup"])
def test_the_pieces_of_a_split_shape_keep_the_tabs(bench, how):
    editor, _machine, layer = bench
    left = ((0.0, 0.0), (0.4, 0.0), (0.4, 1.0), (0.0, 1.0))
    right = ((0.6, 0.0), (1.0, 0.0), (1.0, 1.0), (0.6, 1.0))
    pair = add_shape(
        layer, "pair", place(100, 100, 100, 100), polygons(left, right)
    )
    pair.tabs = [
        Tab(width=WIDTH, segment_index=1, pos=0.5),
        Tab(width=WIDTH, segment_index=6, pos=0.5),
    ]

    def places(shapes):
        return sorted(
            shape.get_world_transform().transform_point(
                shape.boundaries.get_point_at(tab.segment_index, tab.pos)[:2]
            )
            for shape in shapes
            for tab in shape.tabs
        )

    before = places([pair])

    if how == "split":
        pieces = editor.split.split_items([pair])
    else:
        pieces = editor.group.ungroup_items([pair])

    assert len(pieces) == 2
    assert [len(piece.tabs) for piece in pieces] == [1, 1]
    assert np.allclose(places(pieces), before)


@pytest.mark.parametrize("tabbed", ["left", "right"])
def test_a_tab_on_a_shared_edge_stays_with_its_own_outline(bench, tabbed):
    """Two plates side by side, drawn both up along the edge they share.
    The one with the tab has to stay held once they are apart."""
    editor, machine, layer = bench
    left = ((0.5, 0.0), (0.5, 1.0), (0.0, 1.0), (0.0, 0.0))
    right = ((0.5, 0.0), (0.5, 1.0), (1.0, 1.0), (1.0, 0.0))
    pair = add_shape(
        layer, "pair", place(100, 100, 100, 100), polygons(left, right)
    )
    edge = {"left": 1, "right": 6}[tabbed]
    pair.tabs = [Tab(width=WIDTH, segment_index=edge, pos=0.5)]

    pieces = editor.group.ungroup_items([pair])

    assert len(pieces) == 2
    held = {}
    for name, piece in zip(("left", "right"), sorted(pieces, key=_left_edge)):
        layer.set_children([layer.workflow, piece])
        held[name] = 2 * (50 + 100) - burnt_length(
            job_bytes(editor.doc, machine)
        )
    expected = {"left": 0.0, "right": 0.0} | {tabbed: WIDTH}
    assert held == pytest.approx(expected, abs=0.2)


def _left_edge(shape) -> float:
    return shape.pos[0]
