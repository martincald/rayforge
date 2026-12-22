"""Shapes dragged to another place in a layer card's list.

The order of the list is the cutting order. The drag marks the gap a
drop goes to (_potential_drop_index, the row the gap is above); the
shapes must land in that gap, in the order they had.
"""

import pytest

pytestmark = pytest.mark.ui


@pytest.fixture
def card(ui_context_initializer, ui_task_mgr):
    from swiftcut.core.workpiece import WorkPiece
    from swiftcut.doceditor.editor import DocEditor
    from swiftcut.ui_gtk.doceditor.layer_column import LayerColumn

    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    layer = editor.doc.layers[0]
    for name in "ABCD":
        layer.add_child(WorkPiece(name=name))
    card = LayerColumn(editor.doc, layer, editor)
    card._finish_rows()
    yield card
    editor.cleanup()


shifted = pytest.mark.xfail(
    strict=True, reason="the gap is not counted without the dragged rows"
)


@pytest.mark.parametrize(
    ("dragged", "gap", "expected"),
    [
        ("D", 1, "ADBC"),
        ("A", 4, "BCDA"),
        pytest.param("A", 2, "BACD", marks=shifted),
        pytest.param("A", 1, "ABCD", marks=shifted),
        pytest.param("AB", 4, "CDAB", marks=shifted),
        pytest.param("AB", 3, "CABD", marks=shifted),
        ("CD", 0, "CDAB"),
    ],
)
def test_dragged_shapes_land_in_the_marked_gap(card, dragged, gap, expected):
    shapes = {i.name: i for i in card.layer.get_content_items()}
    card._selected_uids = {shapes[name].uid for name in dragged}
    card._potential_drop_index = gap

    card._on_drop(None, shapes[dragged[0]].uid, 0, 0)

    order = "".join(i.name for i in card.layer.get_content_items())
    assert order == expected
