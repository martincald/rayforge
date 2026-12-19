"""
Randomized equivalence of DocItem's natural size (the snapshot taken at the
last structural change) against the original implementation, which
recalculated over all children on every add_child / remove_child.
"""

import random

import pytest
from raygeo.geo import Matrix

from swiftcut.core.doc import Doc
from swiftcut.core.item import DocItem


class Leaf(DocItem):
    def to_dict(self) -> dict:
        return {}

    @classmethod
    def from_dict(cls, data):
        return cls()

    def get_local_bbox(self):
        return (0.0, 0.0, 1.0, 1.0)


class Box(DocItem):
    def to_dict(self) -> dict:
        return {}

    @classmethod
    def from_dict(cls, data):
        return cls()


class OracleBox(DocItem):
    """The previous implementation: a full recalculation per call."""

    def to_dict(self) -> dict:
        return {}

    @classmethod
    def from_dict(cls, data):
        return cls()

    def _recalculate_natural_size(self):
        if not self.children:
            self._natural_size = (0.0, 0.0)
            return
        min_x, min_y = float("inf"), float("inf")
        max_x, max_y = float("-inf"), float("-inf")
        valid = False
        for child in self.children:
            bbox = child.get_local_bbox()
            if bbox is None:
                continue
            bx, by, bw, bh = bbox
            for c in [
                (bx, by),
                (bx + bw, by),
                (bx + bw, by + bh),
                (bx, by + bh),
            ]:
                x, y = child.matrix.transform_point(c)
                min_x, max_x = min(min_x, x), max(max_x, x)
                min_y, max_y = min(min_y, y), max(max_y, y)
            valid = True
        self._natural_size = (
            (max_x - min_x, max_y - min_y) if valid else (0.0, 0.0)
        )

    # Structure code is inherited (unchanged); only the natural size is
    # the old way: a full recalculation after every change.
    @property
    def natural_size(self):
        return self._natural_size

    def _natural_size_child_added(self, child):
        self._recalculate_natural_size()

    def _natural_size_child_removed(self, child):
        self._recalculate_natural_size()


def _random_matrix(rng):
    m = Matrix.identity()
    for _ in range(rng.randint(1, 3)):
        kind = rng.choice("tsr")
        if kind == "t":
            m = Matrix.translation(rng.uniform(-9, 9), rng.uniform(-9, 9)) @ m
        elif kind == "s":
            m = Matrix.scale(rng.uniform(0.2, 5), rng.uniform(0.2, 5)) @ m
        else:
            m = Matrix.rotation(rng.uniform(0, 360)) @ m
    return m


def _build(box_cls, leaf_cls, n_boxes, n_leaves, rng):
    boxes = [box_cls(f"b{i}") for i in range(n_boxes)]
    leaves = [leaf_cls(f"l{i}") for i in range(n_leaves)]
    return boxes, leaves


def _ancestors_include(node, other):
    p = node
    while p is not None:
        if p is other:
            return True
        p = p.parent
    return False


def _same(real_boxes, oracle_boxes):
    for r, o in zip(real_boxes, oracle_boxes):
        assert r.natural_size == o.natural_size, r.name
        assert [c.name for c in r.children] == [c.name for c in o.children]


@pytest.mark.parametrize("seed", range(40))
@pytest.mark.parametrize("batched", [False, True])
def test_natural_size_matches_the_full_recalculation(seed, batched):
    rng = random.Random(seed)
    n_boxes, n_leaves = 6, 30
    rb, rl = _build(Box, Leaf, n_boxes, n_leaves, rng)
    ob, ol = _build(OracleBox, Leaf, n_boxes, n_leaves, rng)
    # The oracle's leaves are separate objects with mirrored matrices.
    # The oracle sits in a document of its own, so that whatever a Doc does
    # to its items cancels out. Only the real one batches.
    doc = Doc()
    odoc = Doc()
    if batched:
        for b in rb:
            doc.add_child(b)
        for b in ob:
            odoc.add_child(b)

    nodes_r = rb + rl
    nodes_o = ob + ol

    def step():
        op = rng.choice(
            ["add", "add", "remove", "remove", "move", "xform", "xform",
             "add_many", "remove_many", "read", "detach", "insert"]
        )  # fmt: skip
        if op == "read":
            return
        if op == "xform":
            i = rng.randrange(len(nodes_r))
            m = _random_matrix(rng)
            nodes_r[i].matrix = m
            nodes_o[i].matrix = m
            return
        pi = rng.randrange(n_boxes)
        ci = rng.randrange(len(nodes_r))
        if op in ("add", "move"):
            if _ancestors_include(rb[pi], nodes_r[ci]):
                return
            idx = rng.choice([None, 0, 1])
            rb[pi].add_child(nodes_r[ci], idx)
            ob[pi].add_child(nodes_o[ci], idx)
        elif op == "remove":
            rb[pi].remove_child(nodes_r[ci])
            ob[pi].remove_child(nodes_o[ci])
        elif op == "add_many":
            ids = rng.sample(range(len(nodes_r)), rng.randint(1, 5))
            if any(_ancestors_include(rb[pi], nodes_r[i]) for i in ids):
                return
            if any(nodes_r[i].parent is rb[pi] for i in ids):
                return
            rb[pi].add_children([nodes_r[i] for i in ids])
            ob[pi].add_children([nodes_o[i] for i in ids])
        elif op == "remove_many":
            take = rng.sample(range(len(nodes_r)), rng.randint(0, 6))
            rb[pi].remove_children([nodes_r[i] for i in take])
            ob[pi].remove_children([nodes_o[i] for i in take])
        elif op == "detach":
            # In one pass; the oracle removes them one by one.
            mine = [i for i, n in enumerate(nodes_r) if n.parent is rb[pi]]
            take = rng.sample(mine, rng.randint(0, len(mine)))
            at = [rb[pi].children.index(nodes_r[i]) for i in take]
            assert rb[pi].detach_children([nodes_r[i] for i in take]) == at
            for i in take:
                ob[pi].remove_child(nodes_o[i])
        elif op == "insert":
            # In one pass; the oracle adds them one by one, in turn.
            free = [
                i
                for i, n in enumerate(nodes_r)
                if n.parent is None and not _ancestors_include(rb[pi], n)
            ]
            ids = rng.sample(free, rng.randint(0, min(5, len(free))))
            size = len(rb[pi].children) + len(ids)
            spots = sorted(rng.sample(range(size + 2), len(ids)))
            spots = [None if s > size else s for s in spots]
            rb[pi].insert_children(
                [(s, nodes_r[i]) for s, i in zip(spots, ids)]
            )
            for s, i in zip(spots, ids):
                ob[pi].add_child(nodes_o[i], s)

    for n in range(120):
        if batched and rng.random() < 0.5:
            with doc.batch():
                for _ in range(rng.randint(1, 6)):
                    step()
                    if rng.random() < 0.5:
                        _same(rb, ob)  # reads inside the batch
        else:
            step()
        if rng.random() < 0.6:
            _same(rb, ob)
    _same(rb, ob)


def test_set_children_matches():
    # set_children visits its removals in set (address) order, so the
    # sequence is fixed here to children without a previous parent.
    rng = random.Random(7)
    for _ in range(20):
        real, oracle = Box("r"), OracleBox("o")
        leaves_r = [Leaf(f"l{i}") for i in range(8)]
        leaves_o = [Leaf(f"l{i}") for i in range(8)]
        for lr, lo in zip(leaves_r, leaves_o):
            m = _random_matrix(rng)
            lr.matrix = m
            lo.matrix = m
        for _ in range(4):
            ids = rng.sample(range(8), rng.randint(0, 8))
            real.set_children([leaves_r[i] for i in ids])
            oracle.set_children([leaves_o[i] for i in ids])
            assert real.natural_size == oracle.natural_size
