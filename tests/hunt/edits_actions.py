"""The editor's own commands as (name, seed) actions for random tests.

Not a test file. An action picks what it works on from the document as
it is, by the seed, so any list of (name, seed) pairs can be replayed
and shortened. Work the app does in a background task before it issues
the command (Combine, the alignments) is done here in line; the command
is the same.
"""

import random
from gettext import gettext as _

from swiftcut.core.group import Group
from swiftcut.core.item_group import ItemGroup
from swiftcut.core.step_registry import step_registry
from swiftcut.core.undo import ListItemCommand, ReorderListCommand
from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.array import (
    ArrayMode,
    ArrayParams,
    CircularArrayParams,
    GridArrayParams,
    PointRotationParams,
)
from swiftcut.doceditor.group_cmd import _CreateGroupCommand
from swiftcut.doceditor.layout import (
    BboxAlignBottomStrategy,
    BboxAlignLeftStrategy,
    BboxAlignMiddleStrategy,
    SpreadHorizontallyStrategy,
)
from swiftcut.doceditor.split_cmd import PathSplitStrategy


def content(doc):
    return [
        item
        for layer in doc.layers
        if layer.visible
        for item in layer.get_content_items()
    ]


def _pick(rng, items, least=1):
    if len(items) < least:
        return []
    return rng.sample(items, rng.randint(least, min(len(items), 3)))


def _workpieces(items):
    """What the canvas hands the shape commands: also those in Groups."""
    found = []
    for item in items:
        if isinstance(item, WorkPiece):
            found.append(item)
        elif isinstance(item, Group):
            found.extend(item.get_descendants(WorkPiece))
    return found


def _on_items(action, least=1):
    def run(editor, rng):
        items = _pick(rng, content(editor.doc), least)
        if items:
            action(editor, rng, items)

    return run


def _on_shape(action):
    def run(editor, rng):
        shapes = _workpieces(content(editor.doc))
        if shapes:
            action(editor, rng, rng.choice(shapes))

    return run


def _on_layer(action):
    def run(editor, rng):
        action(editor, rng, rng.choice(editor.doc.layers))

    return run


def _on_step(action):
    def run(editor, rng):
        steps = [s for a in editor.doc.layers for s in a.workflow.steps]
        if steps:
            action(editor, rng, rng.choice(steps))

    return run


def _combine(editor, rng, items):
    layer = items[0].parent
    items = [i for i in items if i.parent is layer]
    if len(items) < 2:
        return
    editor.history_manager.execute(
        _CreateGroupCommand(
            layer=layer,
            items_to_group=items,
            pipeline=editor.pipeline,
            precalculated_result=Group.create_from_items(items, layer),
        )
    )


def _array(editor, rng, items):
    params = ArrayParams(
        mode=rng.choice(list(ArrayMode)),
        grid=GridArrayParams(rows=rng.randint(1, 2), cols=2),
        point_rotation=PointRotationParams(count=3),
        circular=CircularArrayParams(count=3, radius_mm=40.0),
    )
    editor.array.create_array(items, params)


def _align(editor, rng, items):
    placed, followers = editor.layout._units(items, True)
    kind = rng.choice(
        [
            BboxAlignLeftStrategy,
            BboxAlignBottomStrategy,
            BboxAlignMiddleStrategy,
            SpreadHorizontallyStrategy,
        ]
    )
    strategy = kind(placed, followers=followers)
    editor.layout._apply_deltas(
        strategy.calculate_deltas(), "Align", strategy.followers
    )


def _ungroup_item_groups(editor, rng, items):
    groups = [
        g
        for g in editor.doc.item_groups.units(items)
        if isinstance(g, ItemGroup)
    ]
    editor.group.ungroup_groups(groups)


def _delete_layer(editor, rng, layer):
    if len(editor.doc.layers) > 1:
        editor.layer.delete_layer(layer)


def _reorder_layers(editor, rng, _layer):
    order = list(editor.doc.layers)
    order.insert(0, order.pop())
    if order != editor.doc.layers:
        editor.layer.reorder_layers(order)


def _reorder_items(editor, rng, layer):
    order = list(layer.get_content_items())
    if len(order) > 1:
        order.insert(0, order.pop())
        editor.layer.reorder_content_items(layer, order)


def _add_step(editor, rng, layer):
    kind = rng.choice(["ContourStep", "EngraveStep"])
    step = step_registry.get(kind).create(editor.context)
    with editor.history_manager.transaction(_("Add step")):
        editor.step.apply_best_recipe_to_step(step, layer=layer)
        editor.history_manager.execute(
            ListItemCommand(
                owner_obj=layer.workflow,
                item=step,
                undo_command="remove_step",
                redo_command="add_step",
            )
        )


def _delete_step(editor, rng, step):
    editor.history_manager.execute(
        ReorderListCommand(
            target_obj=step.parent,
            list_property_name="steps",
            new_list=[s for s in step.parent.steps if s is not step],
            setter_method_name="set_steps",
        )
    )


def _edit_step_setting(editor, rng, step):
    dicts = [
        *step.per_step_transformers_dicts,
        *step.per_workpiece_transformers_dicts,
    ]
    target = rng.choice(dicts)
    editor.step.set_step_param(
        target,
        "enabled",
        not target["enabled"],
        "Toggle",
        on_change_callback=lambda: step.updated.send(step),
    )


def _move_step(copy):
    def run(editor, rng, step):
        target = rng.choice(editor.doc.layers)
        index = rng.randint(0, len(target.workflow.steps))
        editor.layer.move_step_to_layer(step, target, index, copy=copy)

    return run


def _delete_segment(editor, rng, shape):
    if shape.boundaries is not None and len(shape.boundaries.data) > 1:
        index = rng.randrange(1, len(shape.boundaries.data))
        editor.edit.delete_segments(shape, {index})


def _stock(editor, rng):
    stock = editor.doc.stock_items
    if not stock or rng.random() < 0.4:
        editor.stock.add_stock()
        return
    item = rng.choice(stock)
    rng.choice(
        [
            lambda: editor.stock.toggle_stock_visibility(item),
            lambda: editor.stock.set_stock_thickness(item, rng.random()),
            lambda: editor.asset.rename_asset(item.stock_asset, "oak"),
            lambda: editor.asset.toggle_asset_visibility(item.stock_asset),
            lambda: editor.edit.remove_items([item]),
            lambda: editor.transform.nudge_items([item], 3, 4),
        ]
    )()


def _transform(name, *ranges, **fixed):
    def run(editor, rng, items):
        values = [rng.uniform(*r) for r in ranges]
        getattr(editor.transform, name)(items, *values, **fixed)

    return run


ACTIONS = {
    "nudge": _on_items(_transform("nudge_items", (-9, 9), (-9, 9))),
    "position": _on_items(_transform("set_position", (0, 700), (0, 700))),
    "position group": _on_items(
        _transform("set_position_group", (0, 700), (0, 700))
    ),
    "angle": _on_items(_transform("set_angle", (-180, 180))),
    "angle group": _on_items(_transform("set_angle_group", (-180, 180))),
    "shear": _on_items(_transform("set_shear", (-40, 40))),
    "shear group": _on_items(_transform("set_shear_group", (-40, 40))),
    "size": _on_items(_transform("set_size", (5, 90), (5, 90))),
    "size group": _on_items(_transform("set_size_group", (5, 200), (5, 200))),
    "flip h": _on_items(_transform("flip_horizontal")),
    "flip v": _on_items(_transform("flip_vertical")),
    "align": _on_items(_align),
    "delete": _on_items(lambda e, r, i: e.edit.remove_items(i)),
    "cut": _on_items(lambda e, r, i: e.edit.cut_items(i)),
    "copy": _on_items(lambda e, r, i: e.edit.copy_items(i)),
    "paste": lambda e, r: e.edit.paste_items(),
    "duplicate": _on_items(lambda e, r, i: e.edit.duplicate_items(i)),
    "array": _on_items(_array),
    "group": _on_items(lambda e, r, i: e.group.group_items(i), 2),
    "ungroup": _on_items(lambda e, r, i: e.group.ungroup_items(i)),
    "dissolve": _on_items(_ungroup_item_groups),
    "combine": _on_items(_combine, 2),
    "split": _on_items(lambda e, r, i: e.split.split_items(_workpieces(i))),
    "split paths": _on_items(
        lambda e, r, i: e.split.split_items(
            _workpieces(i), PathSplitStrategy()
        )
    ),
    "move to layer": _on_items(
        lambda e, r, i: e.layer.move_items_to_layer(i, r.choice(e.doc.layers))
    ),
    "reorder items": _on_layer(_reorder_items),
    "clear": lambda e, r: e.edit.clear_all_items(),
    "delete segment": _on_shape(_delete_segment),
    "tabs": _on_shape(lambda e, r, w: e.tab.add_tabs(w, 3, 2.0)),
    "cardinal tabs": _on_shape(lambda e, r, w: e.tab.add_cardinal_tabs(w, 2)),
    "clear tabs": _on_shape(lambda e, r, w: e.tab.clear_tabs(w)),
    "tab width": _on_shape(
        lambda e, r, w: e.tab.set_workpiece_tab_width(w, r.choice([1.0, 4.0]))
    ),
    "tabs on": _on_shape(
        lambda e, r, w: e.tab.set_workpiece_tabs_enabled(w, r.random() < 0.5)
    ),
    "convert to stock": _on_shape(lambda e, r, w: e.stock.convert_to_stock(w)),
    "stock": _stock,
    "add layer": lambda e, r: e.layer.add_layer_and_set_active(),
    "delete layer": _on_layer(_delete_layer),
    "reorder layers": _on_layer(_reorder_layers),
    "rename layer": _on_layer(
        lambda e, r, a: e.layer.rename_layer(a, f"n{r.randint(0, 9)}")
    ),
    "layer visible": _on_layer(
        lambda e, r, a: e.layer.set_layer_visibility(a, r.random() < 0.7)
    ),
    "active layer": _on_layer(lambda e, r, a: e.layer.set_active_layer(a)),
    "add step": _on_layer(_add_step),
    "delete step": _on_step(_delete_step),
    "move step": _on_step(_move_step(copy=False)),
    "copy step": _on_step(_move_step(copy=True)),
    "rename step": _on_step(
        lambda e, r, s: e.step.rename_step(s, f"s{r.randint(0, 9)}")
    ),
    "step setting": _on_step(_edit_step_setting),
}


def run_action(editor, name: str, seed: int) -> None:
    ACTIONS[name](editor, random.Random(seed))
