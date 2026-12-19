"""ItemGroups inside Doc.batch: one `changed` per action, exact index.

Each group added, removed or updated used to rebuild the whole member
index and send `changed` at once, inside the command: an Array of a
grouped unit on 5 x 5 sent it 24 times, and the groups column rebuilt
all its rows on each (2.6 of 3.2 s of the action at 3000 shapes).
"""

import random

import pytest

from swiftcut.core.doc import Doc
from swiftcut.core.item_group import (
    AddItemGroupCommand,
    ItemGroup,
    RemoveItemGroupCommand,
    UpdateItemGroupCommand,
)
from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.array import ArrayMode, ArrayParams, GridArrayParams
from swiftcut.doceditor.editor import DocEditor


@pytest.fixture
def doc():
    return Doc()


def _changes(doc):
    sent = []
    doc.item_groups.changed.connect(
        lambda sender: sent.append(sender), weak=False
    )
    return sent


def test_many_groups_in_one_transaction_are_one_change(doc):
    sent = _changes(doc)
    groups = [ItemGroup([f"a{i}", f"b{i}"]) for i in range(24)]

    with doc.history_manager.transaction("Add") as t:
        for group in groups:
            t.execute(AddItemGroupCommand(doc.item_groups, group))
        # The index is current inside the batch: a taken member fails.
        with pytest.raises(ValueError):
            doc.item_groups.add(ItemGroup(["a3"]))
        assert doc.item_groups.parent_of("b7") is groups[7]
        assert sent == []

    assert len(sent) == 1
    doc.history_manager.undo()
    assert len(sent) == 2
    assert list(doc.item_groups) == []
    doc.history_manager.redo()
    assert len(sent) == 3
    assert list(doc.item_groups) == groups


def test_outside_a_batch_every_change_is_sent_as_before(doc):
    sent = _changes(doc)
    group = ItemGroup(["a", "b"])
    doc.item_groups.add(group)
    doc.item_groups.update(group, name="G")
    doc.item_groups.remove(group)
    assert len(sent) == 3


def _oracle(groups):
    """The member index as a full rebuild makes it."""
    return {uid: g for g in groups for uid in g.member_uids}


@pytest.mark.parametrize("seed", range(40))
def test_the_member_index_equals_a_full_rebuild(doc, seed):
    """Random adds, removes, updates and loads (some with a uid in two
    groups, as a hand-edited file may have), each in a transaction or
    not: parent_of always answers as a full rebuild of the index."""
    rng = random.Random(seed)
    groups = doc.item_groups
    uids = [f"u{i}" for i in range(12)]
    history = doc.history_manager
    for _step in range(60):
        live = list(groups)
        op = rng.random()
        if op < 0.35:
            free = [u for u in uids if groups.parent_of(u) is None]
            members = rng.sample(free, min(len(free), rng.randint(1, 3)))
            if members:
                group = ItemGroup(members)
                if rng.random() < 0.5:
                    with history.transaction("add") as t:
                        t.execute(AddItemGroupCommand(groups, group))
                else:
                    groups.add(group, rng.randint(0, len(live)))
        elif op < 0.6 and live:
            group = rng.choice(live)
            with history.transaction("remove") as t:
                t.execute(RemoveItemGroupCommand(groups, group))
        elif op < 0.8 and live:
            group = rng.choice(live)
            members = rng.sample(uids, rng.randint(1, 3))
            with history.transaction("update") as t:
                t.execute(
                    UpdateItemGroupCommand(groups, group, member_uids=members)
                )
        elif op < 0.9:
            data = [
                ItemGroup(rng.sample(uids, rng.randint(1, 4))).to_dict()
                for _ in range(rng.randint(0, 4))
            ]
            groups.load(data)
        elif history.can_undo():
            try:
                history.undo()
            except ValueError:
                # A load or an add outside the history took a member
                # back: the undo refuses, as it always did.
                history.clear()
        oracle = _oracle(list(groups))
        for uid in uids:
            assert groups.parent_of(uid) is oracle.get(uid)


@pytest.fixture
def doc_editor(task_mgr, context_initializer):
    editor = DocEditor(task_manager=task_mgr, context=context_initializer)
    yield editor
    editor.cleanup()


def _pieces(editor, n):
    pieces = []
    for i in range(n):
        wp = WorkPiece(name=f"wp{i}")
        wp.natural_width_mm = wp.natural_height_mm = 2.0
        wp.set_size(2.0, 2.0)
        wp.pos = (10.0 + 3 * i, 10.0)
        editor.doc.active_layer.add_child(wp)
        pieces.append(wp)
    return pieces


@pytest.mark.asyncio
async def test_an_array_of_a_group_is_one_change(doc_editor):
    members = _pieces(doc_editor, 4)
    assert doc_editor.group.group_items(members) is not None
    sent = _changes(doc_editor.doc)
    params = ArrayParams(
        mode=ArrayMode.GRID,
        grid=GridArrayParams(
            rows=5, cols=5, col_spacing_mm=1.0, row_spacing_mm=1.0
        ),
    )

    created = doc_editor.array.create_array(members, params)

    assert len(created) == 24 * 4
    assert len(doc_editor.doc.item_groups) == 25
    assert len(sent) == 1
    doc_editor.history_manager.undo()
    assert len(sent) == 2


@pytest.mark.asyncio
async def test_a_paste_of_several_groups_is_one_change(doc_editor):
    pieces = _pieces(doc_editor, 12)
    for k in range(4):
        doc_editor.group.group_items(pieces[3 * k : 3 * k + 3])
    doc_editor.edit.copy_items(pieces)
    sent = _changes(doc_editor.doc)

    doc_editor.edit.paste_items()

    assert len(doc_editor.doc.item_groups) == 8
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_ungrouping_many_groups_is_one_change(doc_editor):
    pieces = _pieces(doc_editor, 12)
    for k in range(4):
        doc_editor.group.group_items(pieces[3 * k : 3 * k + 3])
    outer = doc_editor.group.group_items(pieces)
    assert outer is not None
    sent = _changes(doc_editor.doc)

    doc_editor.group.ungroup_groups(list(doc_editor.doc.item_groups))

    assert list(doc_editor.doc.item_groups) == []
    assert len(sent) == 1
