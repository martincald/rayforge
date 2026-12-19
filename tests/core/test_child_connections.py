"""A parent listens to each child's six signals with plain references.

A weak connection costs a WeakMethod, its callbacks and their cleanup
for each of the six (about 6.6 KB per item and most of the time of an
undo of a delete of everything). The child already holds its parent
(`parent`), and every way a child leaves disconnects it, so a plain
reference keeps nothing alive that was not alive already.
"""

import gc
import weakref

import pytest
from blinker import _utilities

from swiftcut.core.doc import Doc
from swiftcut.core.group import Group
from swiftcut.core.workpiece import WorkPiece

SIGNALS = (
    "updated",
    "transform_changed",
    "descendant_added",
    "descendant_removed",
    "descendant_updated",
    "descendant_transform_changed",
)


def _receivers(child):
    return sum(len(getattr(child, name).receivers) for name in SIGNALS)


def test_adding_children_makes_no_weak_references(monkeypatch):
    made = []
    original = _utilities.make_ref

    def counting(obj, callback=None):
        made.append(obj)
        return original(obj, callback)

    monkeypatch.setattr(_utilities, "make_ref", counting)
    import blinker.base

    monkeypatch.setattr(blinker.base, "make_ref", counting)
    box = Group(name="box")
    box.add_child(WorkPiece(name="one"))
    box.add_children([WorkPiece(name=f"w{i}") for i in range(10)])
    box.insert_children([(0, WorkPiece(name="first"))])
    box.set_children([*box.children, WorkPiece(name="last")])

    assert made == []
    assert all(_receivers(child) == 6 for child in box.children)


@pytest.mark.parametrize(
    "leave",
    [
        lambda box, wp: box.remove_child(wp),
        lambda box, wp: box.remove_children([wp]),
        lambda box, wp: box.detach_children([wp]),
        lambda box, wp: box.set_children([]),
        lambda box, wp: Group(name="other").add_children([wp]),
        lambda box, wp: Group(name="other").add_child(wp),
    ],
    ids=[
        "remove_child",
        "remove_children",
        "detach_children",
        "set_children",
        "add_children_elsewhere",
        "add_child_elsewhere",
    ],
)
def test_a_child_that_leaves_keeps_nothing_of_its_parent(leave):
    doc = Doc()
    box = Group(name="box")
    doc.active_layer.add_child(box)
    wp = WorkPiece(name="kept")
    box.add_child(wp)

    leave(box, wp)

    assert wp.parent is not box
    assert not any(
        getattr(receiver, "__self__", None) is box
        for name in SIGNALS
        for receiver in getattr(wp, name).receivers.values()
    )
    gone = weakref.ref(box)
    doc.active_layer.remove_child(box)
    del box
    gc.collect()
    assert gone() is None


def test_a_dropped_document_is_collected_while_an_item_lives_on():
    doc = Doc()
    box = Group(name="box")
    doc.active_layer.add_child(box)
    wp = WorkPiece(name="clipboard")
    box.add_child(wp)
    box.remove_child(wp)  # e.g. a deleted item kept by the undo stack
    gone = weakref.ref(doc)
    del doc, box
    gc.collect()
    assert gone() is None
    wp.updated.send(wp)  # reaches nobody, raises nothing
