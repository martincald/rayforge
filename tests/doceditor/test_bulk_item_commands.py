"""Actions on many items: one command, one announcement per parent,
and an undo that puts every item back where it was.

Delete, paste, duplicate, Array and the split of Ungroup ran one
history command per item (a ListItemCommand, a translated name and a
remove_child / add_child each). Undo of a delete re-appended the items
in reverse, so the document's order (z-order, cut order) came back
reversed; the split's pieces were announced with one `updated` of the
layer per split shape, outside the batch (the layers list rebuilt its
rows once per shape: monkey seed 44 hung there).
"""

import random

import pytest
from raygeo.geo import Geometry, Matrix

from swiftcut.core.doc import Doc
from swiftcut.core.group import Group
from swiftcut.core.item_group import ItemGroup, ItemGroups
from swiftcut.core.layer import Layer
from swiftcut.core.undo import command as command_module
from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.array import ArrayMode, ArrayParams, GridArrayParams
from swiftcut.doceditor.editor import DocEditor


@pytest.fixture
def doc_editor(task_mgr, context_initializer):
    editor = DocEditor(task_manager=task_mgr, context=context_initializer)
    editor.pipeline.auto_pipeline = False
    yield editor
    editor.cleanup()


def _rect(geo, x0, y0, x1, y1):
    geo.move_to(x0, y0)
    geo.line_to(x1, y0)
    geo.line_to(x1, y1)
    geo.line_to(x0, y1)
    geo.close_path()


def _square(x, y, name):
    geo = Geometry()
    _rect(geo, 0.0, 0.0, 1.0, 1.0)
    wp = WorkPiece(name=name)
    wp._edited_boundaries = geo
    wp.matrix = Matrix.translation(x, y) @ Matrix.scale(2, 2)
    return wp


def _many_paths(paths, name="paths"):
    """One shape of `paths` small squares in a row: as many pieces."""
    geo = Geometry()
    step = 1.0 / paths
    for i in range(paths):
        _rect(geo, i * step, 0.0, i * step + step / 2, 0.5)
    wp = WorkPiece(name=name)
    wp._edited_boundaries = geo
    wp.matrix = Matrix.translation(10, 10) @ Matrix.scale(paths, 2)
    return wp


def _document(editor, n=90, layers=3):
    """n squares on `layers` layers (contiguous thirds), a Group
    container on the first, and an ItemGroup of 5 for every 15."""
    doc = editor.doc
    while len(doc.layers) < layers:
        doc.add_layer(Layer(f"Layer {len(doc.layers) + 1}"))
    pieces = [_square(3 * (i % 30), 3 * (i // 30), f"s{i}") for i in range(n)]
    for i, wp in enumerate(pieces):
        doc.layers[i * layers // n].add_child(wp)
    box = Group(name="box")
    doc.layers[0].add_child(box)
    for k in range(3):
        box.add_child(_square(100 + 3 * k, 0, f"in{k}"))
    doc.item_groups.load(
        [
            ItemGroup([pieces[j].uid for j in range(i, i + 5)]).to_dict()
            for i in range(10, n - 5, 15)
        ]
    )
    editor.history_manager.clear()
    return pieces


def _content(doc):
    return [i for layer in doc.layers for i in layer.get_content_items()]


class _Commands:
    """Counts the history commands created while active."""

    def __init__(self, monkeypatch):
        self.count = 0
        original = command_module.Command.__init__

        def counting(cmd, *args, **kwargs):
            self.count += 1
            original(cmd, *args, **kwargs)

        monkeypatch.setattr(command_module.Command, "__init__", counting)


class _Announcements(list):
    """Structure announcements the document and its layers send, as
    (item, signal name, kwargs); stop() disconnects the recorder."""

    NAMES = ("descendant_added", "descendant_removed", "updated")

    def __init__(self, doc):
        super().__init__()
        self._connected = []
        for item in (doc, *doc.layers):
            for name in self.NAMES:

                def record(sender, _item=item, _name=name, **kwargs):
                    self.append((_item, _name, kwargs))

                getattr(item, name).connect(record, weak=False)
                self._connected.append((getattr(item, name), record))

    def stop(self):
        for signal, receiver in self._connected:
            signal.disconnect(receiver)


@pytest.mark.asyncio
async def test_delete_of_everything_is_one_command(doc_editor, monkeypatch):
    _document(doc_editor)
    doc = doc_editor.doc
    items = _content(doc)
    commands = _Commands(monkeypatch)
    depth = len(doc_editor.history_manager.undo_stack)

    doc_editor.edit.remove_items(items)

    assert commands.count == 1
    assert len(doc_editor.history_manager.undo_stack) == depth + 1
    assert _content(doc) == []


@pytest.mark.asyncio
async def test_delete_is_announced_once_per_layer(doc_editor):
    _document(doc_editor)
    doc = doc_editor.doc
    items = _content(doc)
    by_layer = {
        id(layer): set(layer.get_content_items()) for layer in doc.layers
    }
    sent = _Announcements(doc)
    queued = []
    original = Doc.send_bubbled

    def counting(self, sender, signal, kwargs):
        if self._batch_depth:
            queued.append(sender)
        original(self, sender, signal, kwargs)

    Doc.send_bubbled = counting
    try:
        doc_editor.edit.remove_items(items)
    finally:
        Doc.send_bubbled = original

    # One queued announcement per layer, not one per item.
    assert len(queued) == len(doc.layers)
    for layer in doc.layers:
        mine = [(n, kw) for who, n, kw in sent if who is layer]
        assert [n for n, _kw in mine] == ["descendant_removed"]
        assert set(mine[0][1]["origins"]) == by_layer[id(layer)]
    at_doc = [(n, kw) for who, n, kw in sent if who is doc]
    assert [n for n, _kw in at_doc] == ["descendant_removed"] * 3
    assert sum(len(kw["origins"]) for _n, kw in at_doc) == len(items)


def _round_trip(editor, action):
    doc = editor.doc
    before = doc.to_dict()
    order = {id(layer): list(layer.children) for layer in doc.layers}
    action()
    editor.history_manager.undo()
    assert doc.to_dict() == before
    for layer in doc.layers:
        assert list(layer.children) == order[id(layer)]
    editor.history_manager.redo()
    editor.history_manager.undo()
    assert doc.to_dict() == before


@pytest.mark.asyncio
async def test_delete_then_undo_restores_the_order(doc_editor):
    _document(doc_editor)
    items = _content(doc_editor.doc)
    _round_trip(doc_editor, lambda: doc_editor.edit.remove_items(items))


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", range(6))
async def test_delete_of_a_scattered_selection_then_undo(doc_editor, seed):
    _document(doc_editor)
    rng = random.Random(seed)
    items = _content(doc_editor.doc)
    chosen = rng.sample(items, rng.randint(1, len(items)))
    _round_trip(doc_editor, lambda: doc_editor.edit.remove_items(chosen))


@pytest.mark.asyncio
async def test_cut_then_undo_restores_the_order(doc_editor):
    _document(doc_editor)
    items = _content(doc_editor.doc)[5:40]
    _round_trip(doc_editor, lambda: doc_editor.edit.cut_items(items))


@pytest.mark.asyncio
async def test_paste_then_undo(doc_editor, monkeypatch):
    _document(doc_editor)
    doc_editor.edit.copy_items(_content(doc_editor.doc)[:40])
    commands = _Commands(monkeypatch)
    _round_trip(doc_editor, doc_editor.edit.paste_items)
    # One for the items, one per copied group (2 groups among the 40).
    assert commands.count <= 1 + 2 + 1


@pytest.mark.asyncio
async def test_duplicate_then_undo(doc_editor):
    _document(doc_editor)
    items = _content(doc_editor.doc)[20:60]
    _round_trip(doc_editor, lambda: doc_editor.edit.duplicate_items(items))


@pytest.mark.asyncio
async def test_array_then_undo(doc_editor, monkeypatch):
    _document(doc_editor)
    members = _content(doc_editor.doc)[:6]
    assert doc_editor.group.group_items(members) is not None
    params = ArrayParams(
        mode=ArrayMode.GRID,
        grid=GridArrayParams(
            rows=5, cols=5, col_spacing_mm=1.0, row_spacing_mm=1.0
        ),
    )
    commands = _Commands(monkeypatch)
    _round_trip(
        doc_editor, lambda: doc_editor.array.create_array(members, params)
    )
    # The copies in one command, then a group per instance.
    assert commands.count <= 1 + 24 + 1


@pytest.mark.asyncio
async def test_group_and_ungroup_of_everything_round_trip(doc_editor):
    _document(doc_editor)
    doc = doc_editor.doc
    before = doc.to_dict()
    group = doc_editor.group.group_items(_content(doc))
    doc_editor.group.ungroup_items(doc.item_groups.items_of(group))
    doc_editor.history_manager.undo()
    doc_editor.history_manager.undo()
    assert doc.to_dict() == before


@pytest.mark.asyncio
async def test_ungroup_of_a_container_then_undo(doc_editor):
    _document(doc_editor)
    box = next(i for i in _content(doc_editor.doc) if isinstance(i, Group))
    _round_trip(doc_editor, lambda: doc_editor.group.ungroup_items([box]))


@pytest.mark.asyncio
async def test_split_of_several_shapes_is_one_announcement(doc_editor):
    """Ungroup of K shapes of many paths: the pieces are announced once
    per layer, in the batch, never with the layer's `updated`."""
    doc = doc_editor.doc
    layer = doc.active_layer
    shapes = [_many_paths(40, f"paths{k}") for k in range(5)]
    for wp in shapes:
        layer.add_child(wp)
    doc_editor.history_manager.clear()
    sent = _Announcements(doc)

    pieces = doc_editor.group.ungroup_items(shapes)

    assert len(pieces) == 5 * 40
    mine = [(name, kw) for who, name, kw in sent if who is layer]
    assert [name for name, _kw in mine] == [
        "descendant_removed",
        "descendant_added",
    ]
    assert mine[1][1]["origins"] == tuple(pieces)
    assert layer.get_content_items() == pieces


@pytest.mark.asyncio
async def test_split_then_undo_puts_the_shapes_back_in_place(doc_editor):
    doc = doc_editor.doc
    layer = doc.active_layer
    for k in range(6):
        layer.add_child(_square(3 * k, 0, f"before{k}"))
    shapes = [_many_paths(30, f"paths{k}") for k in range(3)]
    for k, wp in enumerate(shapes):
        layer.add_child(wp, index=2 + 2 * k)
    doc_editor.history_manager.clear()
    _round_trip(doc_editor, lambda: doc_editor.group.ungroup_items(shapes))


@pytest.mark.asyncio
async def test_ungroup_of_500_pieces_sends_a_bounded_number_of_signals(
    doc_editor,
):
    """The three ways to ungroup hundreds of pieces (monkey seed 44
    hung in one): an ItemGroup of 500, 20 Group containers of 25 and
    20 shapes of 25 paths. Each sends a fixed number of structure
    signals (one removal and one addition per layer, and the same at
    the document), whatever the count; base sent one `updated` of the
    layer per container or shape."""
    doc = doc_editor.doc
    layer = doc.active_layer
    loose = [_square(i % 50, i // 50, f"l{i}") for i in range(500)]
    layer.add_children(loose)
    group = doc_editor.group.group_items(loose)
    boxes = []
    for b in range(20):
        box = Group(name=f"box{b}")
        layer.add_child(box)
        box.add_children([_square(k, 20 + b, f"b{b}.{k}") for k in range(25)])
        boxes.append(box)
    shapes = [_many_paths(25, f"paths{k}") for k in range(20)]
    layer.add_children(shapes)
    doc_editor.history_manager.clear()
    changes = []
    doc.item_groups.changed.connect(
        lambda sender: changes.append(sender), weak=False
    )

    for target in ([loose[0]], boxes, shapes):
        sent = _Announcements(doc)
        changes.clear()
        freed = doc_editor.group.ungroup_items(target)
        sent.stop()
        assert len(freed) == 500
        assert len(sent) <= 4, [(w.name, n) for w, n, _k in sent]
        assert len(changes) <= 1
    assert group not in list(doc.item_groups)


def _grouped_squares(editor, groups, size):
    """`groups` ItemGroups of `size` squares each on the active layer."""
    doc = editor.doc
    layer = doc.active_layer
    pieces = [_square(i % 40, i // 40, f"g{i}") for i in range(groups * size)]
    layer.add_children(pieces)
    doc.item_groups.load(
        [
            ItemGroup([p.uid for p in pieces[k : k + size]]).to_dict()
            for k in range(0, len(pieces), size)
        ]
    )
    editor.history_manager.clear()
    return pieces


class _ContentScans:
    """Counts the walks over every layer's items (ItemGroups._content)."""

    def __init__(self, monkeypatch):
        self.count = 0
        original = ItemGroups._content

        def counting(groups):
            self.count += 1
            return original(groups)

        monkeypatch.setattr(ItemGroups, "_content", counting)


@pytest.mark.asyncio
async def test_drag_release_of_many_groups_walks_the_items_once(
    doc_editor, monkeypatch
):
    """The release of a drag of everything: one commit, and the items'
    groups found with one walk over the layers, not one per group."""
    pieces = _grouped_squares(doc_editor, groups=40, size=5)
    shift = Matrix.translation(7, 3)
    changes = [(p, p.matrix.copy(), shift @ p.matrix) for p in pieces[::5]]
    scans = _ContentScans(monkeypatch)

    doc_editor.transform.create_transform_transaction(changes)

    assert scans.count <= 1
    # Every member followed its group's first item.
    for p in pieces:
        assert p.matrix.get_translation()[0] >= 7


@pytest.mark.asyncio
async def test_flip_of_many_groups_walks_the_items_once(
    doc_editor, monkeypatch
):
    pieces = _grouped_squares(doc_editor, groups=40, size=5)
    scans = _ContentScans(monkeypatch)

    doc_editor.transform.flip_horizontal(pieces[::5])

    assert scans.count <= 1


def _boxes_between_squares(editor, boxes=3, size=4):
    """Squares with Group containers of `size` squares between them."""
    layer = editor.doc.active_layer
    found = []
    for b in range(boxes):
        layer.add_child(_square(10 * b, 0, f"before{b}"))
        box = Group(name=f"box{b}")
        layer.add_child(box)
        for k in range(size):
            box.add_child(_square(10 * b + k, 5, f"box{b}.{k}"))
        found.append(box)
    layer.add_child(_square(0, 20, "last"))
    editor.history_manager.clear()
    return found


@pytest.mark.asyncio
async def test_ungroup_of_several_containers_then_undo(doc_editor):
    boxes = _boxes_between_squares(doc_editor)
    _round_trip(doc_editor, lambda: doc_editor.group.ungroup_items(boxes))


@pytest.mark.asyncio
async def test_ungroup_of_several_containers_is_one_announcement(
    doc_editor,
):
    boxes = _boxes_between_squares(doc_editor)
    layer = doc_editor.doc.active_layer
    sent = _Announcements(doc_editor.doc)

    freed = doc_editor.group.ungroup_items(boxes)

    sent.stop()
    assert len(freed) == 12
    mine = [name for who, name, _kw in sent if who is layer]
    assert sorted(mine) == ["descendant_added", "descendant_removed"]


@pytest.mark.asyncio
async def test_ungroup_of_a_container_and_one_inside_it_then_undo(
    doc_editor,
):
    """Both levels at once: the inner one is ungrouped where the outer
    one left it, as when they are done one after the other."""
    boxes = _boxes_between_squares(doc_editor, boxes=2)
    outer, other = boxes
    inner = Group(name="inner")
    outer.add_child(inner, index=1)
    for k in range(3):
        inner.add_child(_square(50 + k, 50, f"inner.{k}"))
    inner.matrix = Matrix.translation(4, 2)
    outer.matrix = Matrix.rotation(30)
    doc_editor.history_manager.clear()
    layer = doc_editor.doc.active_layer
    world = {wp.uid: wp.get_world_transform() for wp in layer.all_workpieces}

    _round_trip(
        doc_editor,
        lambda: doc_editor.group.ungroup_items([inner, outer, other]),
    )

    doc_editor.history_manager.redo()
    names = [c.name for c in layer.get_content_items()]
    assert names[:7] == [
        "before0", "box0.0", "inner.0", "inner.1", "inner.2", "box0.1",
        "box0.2",
    ]  # fmt: skip
    assert not any(isinstance(c, Group) for c in layer.children)
    assert len(layer.all_workpieces) == len(world)
    for wp in layer.all_workpieces:
        assert wp.get_world_transform().is_close(world[wp.uid])


def test_an_item_placed_twice_is_added_once_where_first_placed():
    from swiftcut.core.undo import AddItemsCommand

    doc = Doc()
    layer = doc.active_layer
    a, b = _square(0, 0, "a"), _square(5, 0, "b")
    other = Layer("other")
    doc.add_layer(other)

    cmd = AddItemsCommand([(layer, a), (layer, b), (other, a)])
    cmd.execute()

    assert layer.get_content_items() == [a, b]
    assert other.get_content_items() == []
    cmd.undo()
    assert layer.get_content_items() == []


@pytest.mark.asyncio
async def test_a_shape_listed_twice_is_split_once(doc_editor):
    layer = doc_editor.doc.active_layer
    shape = _many_paths(4)
    layer.add_child(shape)
    doc_editor.history_manager.clear()

    pieces = doc_editor.group.ungroup_items([shape, shape])

    assert len(pieces) == 4
    assert layer.get_content_items() == pieces


@pytest.mark.asyncio
async def test_each_action_is_one_named_undo_step(doc_editor):
    """One step per action, named as before: the transaction's name
    goes to its single command as it went to the composite."""
    _document(doc_editor)
    history = doc_editor.history_manager
    items = _content(doc_editor.doc)

    def step(action, name):
        depth = len(history.undo_stack)
        action()
        assert len(history.undo_stack) == depth + 1
        assert history.undo_stack[-1].name == name

    step(lambda: doc_editor.edit.remove_items(items[:1]), "Remove item(s)")
    step(lambda: doc_editor.edit.remove_items(items[1:9]), "Remove item(s)")
    step(lambda: doc_editor.edit.cut_items(items[9:12]), "Cut item(s)")
    step(doc_editor.edit.paste_items, "Paste item(s)")
    step(
        lambda: doc_editor.edit.duplicate_items(items[40:43]),
        "Duplicate item(s)",
    )
    params = ArrayParams(
        mode=ArrayMode.GRID,
        grid=GridArrayParams(
            rows=2, cols=2, col_spacing_mm=1.0, row_spacing_mm=1.0
        ),
    )
    step(
        lambda: doc_editor.array.create_array(items[50:52], params),
        "Create Array",
    )
    shape = _many_paths(5)
    doc_editor.doc.active_layer.add_child(shape)
    step(lambda: doc_editor.group.ungroup_items([shape]), "Ungroup")
