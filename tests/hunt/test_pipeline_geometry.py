"""
The outline on the canvas is the outline in the bytes.

The canvas draws a shape's boundaries through its world transform.
That drawing is the reference here, compared with the strokes decoded
from the .rd bytes, both moved to their own minimum corner.
"""

import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from pipeline_harness import (
    F_SHAPE,
    MACHINES,
    add_shape,
    add_step,
    canvas_strokes,
    difference,
    empty_doc,
    job_strokes,
    lab_machine,
    place,
)

from swiftcut.core.group import Group
from swiftcut.doceditor.editor import DocEditor

# The wire carries whole micrometres, so 0.01 mm is generous. Shapes
# stay above a size where the profile's 0.03 mm arc tolerance may turn
# a whole stroke of the letter into an arc.
TOLERANCE_MM = 0.01

angles = st.one_of(
    st.sampled_from([0.0, 90.0, 180.0, 270.0, 45.0]),
    st.floats(-360.0, 360.0),
)
sizes = st.one_of(st.floats(2.0, 10.0), st.floats(10.0, 600.0))
signs = st.sampled_from([1.0, -1.0])


@st.composite
def boxes(draw):
    """A shape moved, sized, turned and mirrored either way."""
    return place(
        draw(st.floats(-50.0, 700.0)),
        draw(st.floats(-50.0, 700.0)),
        draw(sizes) * draw(signs),
        draw(sizes) * draw(signs),
        draw(angles),
    )


@st.composite
def similarities(draw):
    """What dragging a whole group with its ratio locked can make."""
    scale = draw(st.floats(0.5, 3.0))
    return place(
        draw(st.floats(-50.0, 300.0)),
        draw(st.floats(-50.0, 300.0)),
        scale * draw(signs),
        scale * draw(signs),
        draw(angles),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("name", MACHINES)
async def test_the_cut_is_the_drawing_wherever_shapes_and_groups_sit(
    context_initializer, name
):
    machine = lab_machine(context_initializer, name)

    @given(
        boxes=st.lists(boxes(), min_size=1, max_size=3),
        groups=st.lists(similarities(), max_size=2),
    )
    @example(boxes=[place(0, 0, -1.0, -900, 33.0)], groups=[])
    def check(boxes, groups):
        doc = empty_doc()
        add_step(context_initializer, doc.active_layer)
        parent = doc.active_layer
        for matrix in groups:
            group = Group(name="group")
            parent.add_child(group)
            group.matrix = matrix
            parent = group
        items = [add_shape(parent, F_SHAPE, matrix) for matrix in boxes]

        sent = job_strokes(doc, machine)

        assert difference(canvas_strokes(items), sent) < TOLERANCE_MM

    check()


@pytest.fixture
def lab_editor(task_mgr, context_initializer):
    """An editor on the ilab-614, with a cut step and no parts."""
    machine = lab_machine(context_initializer, "ilab-614")
    doc = empty_doc()
    add_step(context_initializer, doc.active_layer)
    editor = DocEditor(task_mgr, context_initializer, doc=doc)
    yield editor, doc, machine
    editor.cleanup()


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="the placement drops the shear",
)
async def test_a_sheared_part_is_cut_as_it_is_drawn(lab_editor):
    """The Shear field of the item's properties."""
    editor, doc, machine = lab_editor
    part = add_shape(doc.active_layer, F_SHAPE, place(100, 100, 40, 50))

    editor.transform.set_shear([part], 20.0)

    drawn = canvas_strokes([part])
    assert difference(drawn, job_strokes(doc, machine)) < TOLERANCE_MM


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="the placement drops the shear",
)
async def test_a_turned_part_in_a_stretched_selection_is_cut_as_drawn(
    lab_editor,
):
    """No shear asked for: two parts selected, one turned, and the
    selection made twice as wide."""
    editor, doc, machine = lab_editor
    layer = doc.active_layer
    turned = add_shape(layer, F_SHAPE, place(100, 100, 40, 50, 30.0))
    straight = add_shape(layer, F_SHAPE, place(160, 100, 40, 50))
    items = [turned, straight]
    x0, _y0, x1, _y1 = editor.transform.group_bbox_world(items)

    editor.transform.set_size_group(items, width=2 * (x1 - x0))

    drawn = canvas_strokes(items)
    assert difference(drawn, job_strokes(doc, machine)) < TOLERANCE_MM


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="the placement drops the shear",
)
async def test_a_turned_part_in_a_stretched_group_is_cut_as_drawn(
    lab_editor,
):
    editor, doc, machine = lab_editor
    layer = doc.active_layer
    turned = add_shape(layer, F_SHAPE, place(100, 100, 40, 50, 30.0))
    straight = add_shape(layer, F_SHAPE, place(160, 100, 40, 50))
    assert editor.group.group_items([turned, straight]) is not None

    # One member's Width field; the group is stretched as one.
    editor.transform.set_size([straight], width=80.0)

    drawn = canvas_strokes([turned, straight])
    assert difference(drawn, job_strokes(doc, machine)) < TOLERANCE_MM
