"""Undo puts back exactly what was there: the order of the shapes (it
is the cutting order), the active layer, sizes and the asset list.
"""

from types import SimpleNamespace

import numpy as np
import pytest
from edits_harness import (
    add_shape,
    add_step,
    burnt_length,
    job_bytes,
    lab_machine,
    names,
    place,
)
from raster_harness import send
from raygeo.geo import Matrix

from swiftcut.core.asset_registry import asset_type_registry
from swiftcut.core.group import Group
from swiftcut.core.layer import Layer
from swiftcut.core.undo import command as command_module
from swiftcut.doceditor.asset_cmd import UpdateAssetCommand


@pytest.fixture
def bench(doc_editor, context_initializer):
    """Four shapes A to D of different sizes on the first of two layers."""
    machine = lab_machine(context_initializer)
    doc = doc_editor.doc
    layer = doc.layers[0]
    layer.workflow.set_steps([])
    other = Layer("other")
    doc.add_layer(other)
    for each in (layer, other):
        add_step(context_initializer, each)
    for index, name in enumerate("ABCD"):
        add_shape(layer, name, place(50 + 60 * index, 100, 20 + 5 * index, 30))
    doc.active_layer = layer
    return doc_editor, machine, layer, other


def _sketch(name="sketch"):
    """A 100 x 50 mm rectangle with the parameters W and H."""
    sketch = asset_type_registry.get("sketch")(name=name)
    sketch.set_param("W", 100)
    sketch.set_param("H", 50)
    a = sketch.origin_id
    b, c, d = (sketch.add_point(*xy) for xy in ((100, 0), (100, 50), (0, 50)))
    for start, end in ((a, b), (b, c), (c, d), (d, a)):
        sketch.add_line(start, end)
    sketch.constrain_horizontal(a, b)
    sketch.constrain_vertical(b, c)
    sketch.constrain_horizontal(d, c)
    sketch.constrain_vertical(a, d)
    sketch.constrain_distance(a, b, "W")
    sketch.constrain_distance(a, d, "H")
    sketch.solve()
    return sketch


def test_undo_of_move_to_layer_restores_the_cutting_order(bench):
    editor, machine, layer, other = bench
    before = job_bytes(editor.doc, machine)
    editor.layer.move_items_to_layer(layer.get_content_items()[:1], other)

    editor.history_manager.undo()

    assert names(layer.get_content_items()) == list("ABCD")
    assert job_bytes(editor.doc, machine) == before


@pytest.mark.asyncio
async def test_undo_of_combine_restores_the_cutting_order(bench):
    editor, machine, layer, _other = bench
    before = job_bytes(editor.doc, machine)
    editor.group.combine_items(layer, layer.get_content_items()[:2])
    await editor.wait_until_settled(timeout=5)
    assert names(layer.get_content_items())[:2] == ["C", "D"]

    editor.history_manager.undo()

    assert names(layer.get_content_items()) == list("ABCD")
    assert job_bytes(editor.doc, machine) == before


def test_undo_of_an_asset_delete_restores_the_order(bench):
    editor, machine, layer, _other = bench
    first, second = _sketch("first"), _sketch("second")
    for sketch, x in ((first, 100), (second, 300)):
        editor.doc.add_asset(sketch)
        editor.edit.add_geometry_provider_instance(sketch.uid, (x, 300))
    order = names(layer.get_content_items())
    assets = names(editor.doc.get_all_assets())
    before = job_bytes(editor.doc, machine)
    editor.asset.delete_asset(first)

    editor.history_manager.undo()

    assert names(layer.get_content_items()) == order
    assert names(editor.doc.get_all_assets()) == assets
    assert job_bytes(editor.doc, machine) == before


@pytest.mark.xfail(strict=True, reason="another layer stays active")
def test_undo_of_deleting_the_active_layer_makes_it_active_again(bench):
    editor, _machine, _layer, other = bench
    editor.layer.set_active_layer(other)
    editor.layer.delete_layer(other)

    editor.history_manager.undo()

    assert editor.doc.active_layer is other


def test_undo_of_a_sketch_parameter_restores_a_resized_sketch(bench):
    from sketcher.ui_gtk.sketch_cmd import SketchCmd

    editor, machine, _layer, _other = bench
    sketch = _sketch()
    editor.doc.add_asset(sketch)
    shape = editor.edit.add_geometry_provider_instance(sketch.uid, (300, 300))
    editor.transform.set_size([shape], 200, 100)
    before = job_bytes(editor.doc, machine)
    SketchCmd(editor).set_workpiece_parameters([shape], {"W": 60})
    changed = job_bytes(editor.doc, machine)

    editor.history_manager.undo()

    assert shape.size == pytest.approx((200, 100))
    assert job_bytes(editor.doc, machine) == before

    editor.history_manager.redo()

    assert job_bytes(editor.doc, machine) == changed


def test_a_new_name_leaves_a_sketch_at_its_size(bench):
    """Finish, also when another sketch is opened, writes back the sketch:
    with the same lines the part stays as large as it was made."""
    editor, machine, _layer, _other = bench
    sketch = _sketch()
    editor.doc.add_asset(sketch)
    shape = editor.edit.add_geometry_provider_instance(sketch.uid, (300, 300))
    editor.transform.set_size([shape], 200, 100)
    before = job_bytes(editor.doc, machine)

    editor.history_manager.execute(
        UpdateAssetCommand(
            editor.doc, sketch.uid, sketch.to_dict() | {"name": "Lid"}
        )
    )

    assert editor.doc.get_asset_by_uid(sketch.uid).name == "Lid"
    assert shape.size == pytest.approx((200, 100))
    assert job_bytes(editor.doc, machine) == before


def test_a_fill_taken_out_of_a_sketch_is_not_engraved(doc_editor):
    """The lines are the same, so the part keeps its size, not its fill."""
    from sketcher.core.sketch import Fill

    doc = doc_editor.doc
    machine = lab_machine(doc_editor.context)
    doc.active_layer.workflow.set_steps([])
    step = add_step(doc_editor.context, doc.active_layer, "EngraveStep")
    step.engrave_mode = "OUTLINE"
    sketch = _sketch()
    loop = [(line.id, True) for line in sketch.registry.entities]
    sketch.fills.append(Fill("fill", loop, color=(0, 0, 0, 1)))
    doc.add_asset(sketch)
    doc_editor.edit.add_geometry_provider_instance(sketch.uid, (300, 300))
    filled = sum(burn.length for burn in send(doc, machine)[1])

    doc_editor.history_manager.execute(
        UpdateAssetCommand(doc, sketch.uid, sketch.to_dict() | {"fills": []})
    )

    lines = sum(burn.length for burn in send(doc, machine)[1])
    assert lines < filled / 10


def test_undo_of_duplicating_stock_removes_its_material_entry(bench):
    editor, _machine, _layer, _other = bench
    editor.stock.add_stock()
    editor.edit.duplicate_items(editor.doc.stock_items)

    editor.history_manager.undo()

    assert len(editor.doc.stock_items) == 1
    assert len(editor.doc.stock_assets) == 1


@pytest.mark.parametrize(
    "matrix",
    [
        pytest.param(place(200, 200, 100, 20), id="plain"),
        pytest.param(place(200, 200, 100, 20, shear=20), id="sheared"),
        pytest.param(place(200, 200, 100, 20, angle=30), id="turned"),
        pytest.param(
            Matrix.translation(300, 300) @ Matrix.scale(-100, 20),
            id="mirrored",
        ),
    ],
)
def test_convert_to_stock_keeps_the_place(bench, matrix):
    editor, _machine, layer, _other = bench
    shape = add_shape(layer, "sheet", matrix)
    corners = [
        matrix.transform_point(p) for p in ((0, 0), (1, 0), (1, 1), (0, 1))
    ]
    xs, ys = zip(*corners, strict=True)

    stock = editor.stock.convert_to_stock(shape)

    assert stock.get_world_geometry().rect() == pytest.approx(
        (min(xs), min(ys), max(xs), max(ys)), abs=0.01
    )


def test_a_part_on_a_mirrored_sheet_is_cut_with_crop_to_stock(bench):
    editor, machine, layer, _other = bench
    for item in layer.get_content_items():
        layer.remove_child(item)
    sheet = add_shape(
        layer, "sheet", Matrix.translation(300, 300) @ Matrix.scale(-100, 100)
    )
    add_shape(layer, "part", place(230, 320, 30, 30))
    (step,) = layer.workflow.steps
    for settings in step.per_workpiece_transformers_dicts:
        if settings["name"] == "CropTransformer":
            settings["enabled"] = True

    editor.stock.convert_to_stock(sheet)

    burnt = burnt_length(job_bytes(editor.doc, machine))
    assert burnt == pytest.approx(4 * 30, abs=0.1)


@pytest.mark.xfail(
    strict=True, reason="steps merge by time and are not checked for a change"
)
@pytest.mark.parametrize("action", ["eye twice", "same order", "flip after"])
def test_every_action_is_one_undo_step(bench, action, monkeypatch):
    """Quick actions, all within the half second in which steps merge."""
    editor, _machine, layer, _other = bench
    monkeypatch.setattr(command_module, "time", SimpleNamespace(time=float))
    shape = layer.get_content_items()[0]
    if action == "eye twice":
        editor.layer.set_layer_visibility(layer, False)
        editor.layer.set_layer_visibility(layer, True)
        expected = 0
    elif action == "same order":
        editor.layer.reorder_content_items(layer, layer.get_content_items())
        expected = 0
    else:
        editor.transform.nudge_items([shape], 1, 0)
        editor.transform.flip_horizontal([shape])
        expected = 2

    assert len(editor.history_manager.undo_stack) == expected


@pytest.mark.asyncio
async def test_combine_and_ungroup_leave_every_point_in_place(bench):
    """Also with turned, sheared and mirrored shapes, and combined twice."""
    editor, _machine, layer, _other = bench
    add_shape(layer, "turned", place(100, 300, 40, 30, 25, 15))
    add_shape(
        layer, "mirrored", Matrix.translation(300, 300) @ Matrix.scale(-50, 20)
    )
    shapes = layer.get_content_items()
    corners = ((0, 0), (1, 0), (1, 1), (0, 1))

    def points():
        return np.array(
            [
                shape.get_world_transform().transform_point(corner)
                for shape in shapes
                for corner in corners
            ]
        )

    before = points()
    for items in (shapes[:2], [*shapes[2:4], shapes[5]]):
        editor.group.combine_items(layer, items)
        await editor.wait_until_settled(timeout=5)
    editor.group.combine_items(layer, layer.get_content_items())
    await editor.wait_until_settled(timeout=5)

    (outer,) = layer.get_content_items()
    assert np.allclose(points(), before, atol=1e-6)
    editor.transform.set_angle([outer], 30)
    editor.history_manager.undo()
    for _depth in range(2):
        editor.group.ungroup_items(
            [i for i in layer.get_content_items() if isinstance(i, Group)]
        )
    assert {*names(layer.get_content_items())} == {*names(shapes)}
    assert np.allclose(points(), before, atol=1e-6)
