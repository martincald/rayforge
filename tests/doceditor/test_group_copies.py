"""
Copy/paste, duplicate and Array bring a group's copies as a new group
each (see core/item_group), on the layers of their sources.
"""

import json

import pytest

from swiftcut.core.doc import Doc
from swiftcut.core.group import Group
from swiftcut.core.item_group import (
    AddItemGroupCommand,
    ItemGroup,
    copy_groups,
)
from swiftcut.core.layer import Layer
from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.array import (
    ArrayMode,
    ArrayParams,
    CircularArrayParams,
    GridArrayParams,
    PointRotationParams,
)


def _wp(layer, name, x):
    wp = WorkPiece(name=name)
    wp.set_size(10, 10)
    wp.pos = (x, 20)
    layer.add_child(wp)
    return wp


def _group(doc, items, name="G"):
    group = ItemGroup([i.uid for i in items], name=name)
    with doc.history_manager.transaction("Group") as t:
        t.execute(AddItemGroupCommand(doc.item_groups, group))
    return group


@pytest.fixture
def scene(doc_editor):
    """Layers A (active) and B; a group of a, b (on A) and c (on B)."""
    doc = doc_editor.doc
    layer_a = doc.active_layer
    layer_b = Layer(name="B")
    doc.add_child(layer_b)
    a = _wp(layer_a, "a", 0)
    b = _wp(layer_a, "b", 20)
    c = _wp(layer_b, "c", 40)
    group = _group(doc, [a, b, c], "Logo")
    return {
        "editor": doc_editor,
        "doc": doc,
        "a": layer_a,
        "b": layer_b,
        "items": [a, b, c],
        "group": group,
    }


def _new_groups(doc, old):
    return [g for g in doc.item_groups if g not in old]


def _no_dangling(doc):
    uids = {i.uid for layer in doc.layers for i in layer.get_content_items()}
    gids = {g.uid for g in doc.item_groups}
    for g in doc.item_groups:
        assert all(u in uids or u in gids for u in g.member_uids)


def _layer_of(doc, uid):
    for layer in doc.layers:
        if any(i.uid == uid for i in layer.get_content_items()):
            return layer
    return None


def test_paste_makes_one_group_on_source_layers(scene):
    ed, doc = scene["editor"], scene["doc"]
    old = list(doc.item_groups)
    ed.edit.copy_items(scene["items"])
    pasted = ed.edit.paste_items()
    assert len(pasted) == 3
    (new,) = _new_groups(doc, old)
    assert new.member_uids == [p.uid for p in pasted]
    assert new.name == "Logo"
    assert new.uid != scene["group"].uid
    assert scene["group"].member_uids == [i.uid for i in scene["items"]]
    assert [_layer_of(doc, p.uid) for p in pasted] == [
        scene["a"],
        scene["a"],
        scene["b"],
    ]


def test_paste_twice_makes_two_groups(scene):
    ed, doc = scene["editor"], scene["doc"]
    ed.edit.copy_items(scene["items"])
    one = ed.edit.paste_items()
    two = ed.edit.paste_items()
    groups = [g for g in doc.item_groups if g is not scene["group"]]
    assert [g.member_uids for g in groups] == [
        [i.uid for i in one],
        [i.uid for i in two],
    ]


def test_paste_survives_deleted_source_group_and_cut(scene):
    ed, doc = scene["editor"], scene["doc"]
    ed.edit.cut_items(scene["items"])
    pasted = ed.edit.paste_items()
    assert [g.member_uids for g in doc.item_groups][-1] == [
        p.uid for p in pasted
    ]
    ed.edit.copy_items(pasted)
    for g in list(doc.item_groups):
        doc.item_groups.remove(g)
    again = ed.edit.paste_items()
    assert doc.item_groups.parent_of(again[0].uid) is not None
    assert len(list(doc.item_groups)) == 1


def test_paste_layer_fallback(scene):
    ed, doc = scene["editor"], scene["doc"]
    ed.edit.copy_items(scene["items"])
    scene["b"].visible = False
    pasted = ed.edit.paste_items()
    assert [_layer_of(doc, p.uid) for p in pasted] == [scene["a"]] * 3
    assert doc.item_groups.parent_of(pasted[2].uid) is not None
    scene["b"].visible = True
    doc.remove_layer(scene["b"])
    pasted = ed.edit.paste_items()
    assert [_layer_of(doc, p.uid) for p in pasted] == [scene["a"]] * 3
    assert len({doc.item_groups.parent_of(p.uid) for p in pasted}) == 1


def test_loose_items_use_active_layer(scene):
    ed, doc = scene["editor"], scene["doc"]
    loose = _wp(scene["b"], "loose", 60)
    ed.edit.copy_items([loose])
    (pasted,) = ed.edit.paste_items()
    assert _layer_of(doc, pasted.uid) is scene["a"]
    assert doc.item_groups.parent_of(pasted.uid) is None


def test_partial_selection_is_loose(scene):
    ed, doc = scene["editor"], scene["doc"]
    n = len(list(doc.item_groups))
    ed.edit.copy_items(scene["items"][:2])
    pasted = ed.edit.paste_items()
    dup = ed.edit.duplicate_items(scene["items"][:2])
    assert len(pasted) == len(dup) == 2
    assert len(list(doc.item_groups)) == n
    ed.array.create_array(
        scene["items"][:2], ArrayParams(grid=GridArrayParams(rows=1, cols=2))
    )
    assert len(list(doc.item_groups)) == n


def test_nested_structure(scene):
    ed, doc = scene["editor"], scene["doc"]
    d = _wp(scene["a"], "d", 60)
    inner = scene["group"]
    outer = _group(doc, [d, inner], "Outer")
    items = scene["items"] + [d]
    ed.edit.copy_items(items)
    pasted = ed.edit.paste_items()
    new_outer = doc.item_groups.top_of(pasted[0].uid)
    assert new_outer.name == "Outer" and new_outer is not outer
    (new_inner,) = [
        g for g in doc.item_groups if g.name == "Logo" and g is not inner
    ]
    assert new_outer.member_uids == [pasted[3].uid, new_inner.uid]
    assert new_inner.member_uids == [p.uid for p in pasted[:3]]
    # The inner group alone, when only it is copied.
    dup = ed.edit.duplicate_items(scene["items"])
    assert doc.item_groups.parent_of(dup[0].uid).name == "Logo"
    assert doc.item_groups.top_of(dup[0].uid) is doc.item_groups.parent_of(
        dup[0].uid
    )


def test_duplicate_layers_and_groups(scene):
    ed, doc = scene["editor"], scene["doc"]
    old = list(doc.item_groups)
    dup1 = ed.edit.duplicate_items(scene["items"])
    dup2 = ed.edit.duplicate_items(scene["items"])
    g1, g2 = _new_groups(doc, old)
    assert g1.member_uids == [d.uid for d in dup1]
    assert g2.member_uids == [d.uid for d in dup2]
    assert [_layer_of(doc, d.uid) for d in dup1] == [
        scene["a"],
        scene["a"],
        scene["b"],
    ]
    scene["b"].visible = False
    dup3 = ed.edit.duplicate_items(scene["items"])
    assert [_layer_of(doc, d.uid) for d in dup3] == [scene["a"]] * 3
    assert doc.item_groups.parent_of(dup3[2].uid) is not None


@pytest.mark.parametrize(
    "params, instances",
    [
        (ArrayParams(grid=GridArrayParams(rows=2, cols=2)), 4),
        (
            ArrayParams(
                mode=ArrayMode.CIRCULAR,
                circular=CircularArrayParams(count=4, radius_mm=30.0),
            ),
            4,
        ),
        (
            ArrayParams(
                mode=ArrayMode.POINT_ROTATION,
                point_rotation=PointRotationParams(count=4),
            ),
            4,
        ),
    ],
)
def test_array_groups(scene, params, instances):
    ed, doc = scene["editor"], scene["doc"]
    created = ed.array.create_array(scene["items"], params)
    assert len(created) == 3 * (instances - 1)
    groups = list(doc.item_groups)
    assert len(groups) == instances
    assert groups[0] is scene["group"]
    assert groups[0].member_uids == [i.uid for i in scene["items"]]
    for k, g in enumerate(groups[1:]):
        assert g.member_uids == [c.uid for c in created[3 * k : 3 * k + 3]]
        assert g.name == "Logo"


def test_undo_redo_one_step(scene):
    ed, doc = scene["editor"], scene["doc"]
    hm = ed.history_manager
    ed.edit.copy_items(scene["items"])
    actions = [
        lambda: ed.edit.paste_items(),
        lambda: ed.edit.duplicate_items(scene["items"]),
        lambda: ed.array.create_array(
            scene["items"], ArrayParams(grid=GridArrayParams(rows=2, cols=2))
        ),
    ]
    for act in actions:
        before_groups = [g.member_uids[:] for g in doc.item_groups]
        before_items = [len(l.get_content_items()) for l in doc.layers]
        act()
        after_groups = [g.member_uids[:] for g in doc.item_groups]
        assert len(after_groups) > len(before_groups)
        hm.undo()
        assert [g.member_uids for g in doc.item_groups] == before_groups
        assert [len(l.get_content_items()) for l in doc.layers] == before_items
        _no_dangling(doc)
        hm.redo()
        assert [g.member_uids for g in doc.item_groups] == after_groups
        _no_dangling(doc)


def test_save_and_reload_keeps_copied_groups(scene):
    ed, doc = scene["editor"], scene["doc"]
    ed.edit.copy_items(scene["items"])
    ed.edit.paste_items()
    ed.edit.duplicate_items(scene["items"])
    loaded = Doc.from_dict(json.loads(json.dumps(doc.to_dict())))
    assert [g.to_dict() for g in loaded.item_groups] == [
        g.to_dict() for g in doc.item_groups
    ]
    assert len(list(loaded.item_groups)) == 3


def test_tree_group_survives_copy(scene):
    ed = scene["editor"]
    tg = Group(name="tree")
    scene["a"].add_child(tg)
    inner = WorkPiece(name="inner")
    inner.set_size(5, 5)
    tg.add_child(inner)
    for copy in (
        tg.duplicate(),
        ed.edit.copy_items([tg]) or ed.edit.paste_items()[0],
    ):
        assert isinstance(copy, Group)
        assert copy.name == "tree"
        assert [c.name for c in copy.children] == ["inner"]
        assert copy.children[0].uid != inner.uid


def test_copy_groups_is_linear_and_pure():
    src = [
        ItemGroup([f"u{i}", f"u{i + 1}"], name=f"g{i}")
        for i in range(0, 4000, 2)
    ]
    uid_map = {f"u{i}": f"n{i}" for i in range(4001)}
    out = copy_groups(src, uid_map)
    assert [g.member_uids for g in out[:2]] == [["n0", "n1"], ["n2", "n3"]]
    assert src[0].member_uids == ["u0", "u1"]
