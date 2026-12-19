import gc
import weakref

import pytest

from swiftcut.core.doc import Doc
from swiftcut.core.group import Group
from swiftcut.core.layer import Layer
from swiftcut.core.workpiece import WorkPiece
from swiftcut.shared.util import memory


def _document():
    doc = Doc()
    layer = Layer("Shapes")
    doc.add_child(layer)
    group = Group("Group")
    layer.add_child(group)
    for i in range(20):
        (group if i % 2 else layer).add_child(WorkPiece(name=f"wp{i}.svg"))
    return doc


@pytest.fixture
def no_collector():
    gc.collect()
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


def test_taken_apart_a_document_is_freed_by_refcounting(no_collector):
    doc = _document()
    doc_ref = weakref.ref(doc)
    refs = [weakref.ref(i) for i in doc.get_descendants()]
    assert len(refs) > 20
    steps = memory.take_apart(doc)
    del doc
    for _ in steps:
        pass
    del steps
    alive = [r() for r in refs if r() is not None]
    assert not alive, f"{len(alive)} items left for the collector"
    # The root, whole but empty, and its history: the collection after.
    assert doc_ref() is not None and not doc_ref().children
    gc.collect()
    assert doc_ref() is None


def test_left_whole_it_waits_for_the_collector(no_collector):
    # The control: the same document dropped as it is lives on in its
    # cycles until a collection (what took 0.5 s at 3000 shapes).
    doc = _document()
    ref = weakref.ref(doc)
    del doc
    assert ref() is not None
    gc.collect()
    assert ref() is None


def test_the_queue_runs_in_order_and_drains(monkeypatch):
    # As if the idle source were already there (no GLib in these tests).
    monkeypatch.setattr(memory, "_queue_source", 1)
    seen = []

    def steps(name, n):
        for i in range(n):
            seen.append((name, i))
            yield

    memory.defer(steps("a", 3))
    memory.defer(steps("b", 2))
    memory.drain()
    assert seen == [("a", 0), ("a", 1), ("a", 2), ("b", 0), ("b", 1)]
