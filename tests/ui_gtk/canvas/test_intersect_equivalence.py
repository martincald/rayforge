"""The rubber band's overlap test on axis-aligned boxes gives the answer
of the separating-axis test it replaced, touching and empty boxes included.
"""

import random

from gi.repository import Graphene

from swiftcut.ui_gtk.canvas.intersect import (
    aabb_overlaps_rect,
    obb_intersects_aabb,
)


def _corners(x, y, w, h):
    return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]


def test_same_answer_as_the_separating_axis_test():
    rng = random.Random(7)
    # A coarse grid makes touching edges and zero sizes frequent.
    grid = [0.0, 1.0, 2.0, 2.5, 3.0, 5.0, 7.5, 10.0]
    sizes = [0.0, 0.5, 1.0, 2.5, 5.0]
    checked = 0
    for _ in range(20000):
        box = (
            rng.choice(grid),
            rng.choice(grid),
            rng.choice(sizes),
            rng.choice(sizes),
        )
        rect = Graphene.Rect().init(
            rng.choice(grid),
            rng.choice(grid),
            rng.choice(sizes),
            rng.choice(sizes),
        )
        expected = obb_intersects_aabb(_corners(*box), rect)
        assert aabb_overlaps_rect(box, rect) == expected, (box, rect)
        checked += 1
    assert checked == 20000


def test_random_floats():
    rng = random.Random(11)
    for _ in range(20000):
        box = tuple(rng.uniform(-50, 50) for _ in range(2)) + tuple(
            rng.uniform(0, 30) for _ in range(2)
        )
        rect = Graphene.Rect().init(
            rng.uniform(-50, 50),
            rng.uniform(-50, 50),
            rng.uniform(0, 60),
            rng.uniform(0, 60),
        )
        assert aabb_overlaps_rect(box, rect) == obb_intersects_aabb(
            _corners(*box), rect
        )
