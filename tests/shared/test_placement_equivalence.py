"""
The placement engine's shortcuts give the same results as the plain
way: every obstacle visited for every grid cell.

The oracle is the engine's own exhaustive path (classify without a
region, which visits every obstacle) plus, for the masks, a copy of the
classify loop as it was before the shortcuts (np.roll Minkowski sum,
hull and convexity computed per call).
"""

import math

import numpy as np
import pytest
from raygeo.geo.shape.polygon import (
    do_polygons_intersect,
    get_circle_polygon,
    is_polygon_convex,
    translate_polygon,
)

from swiftcut.shared.placement import (
    Piece,
    arrange,
    engine,
    find_position,
    layout,
)

BED = (0.0, 0.0, 300.0, 200.0)


class Proxy:
    def set_total(self, total):
        pass

    def set_progress(self, progress):
        pass

    def is_cancelled(self):
        return False


def _minkowski_roll(a, b):
    """The Minkowski sum as it was written before it was prepared."""
    starts, edges = [], []
    for polygon in (a, b):
        lowest = np.lexsort((polygon[:, 0], polygon[:, 1]))[0]
        polygon = np.roll(polygon, -lowest, axis=0)
        starts.append(polygon[0])
        edges.append(np.roll(polygon, -1, axis=0) - polygon)
    edge = np.concatenate(edges)
    angle = np.arctan2(edge[:, 1], edge[:, 0]) % (2 * np.pi)
    edge = edge[np.argsort(angle, kind="stable")]
    walk = np.cumsum(edge[:-1], axis=0)
    return starts[0] + starts[1] + np.vstack(((0.0, 0.0), walk))


def classify_reference(search, xs, ys):
    """_Search.classify as it was: every obstacle, nothing cached."""
    blocked = np.zeros((len(ys), len(xs)), dtype=bool)
    unknown = np.zeros_like(blocked)
    centre = np.array(search.centre)
    reach = centre - engine._hull([v for g in search.grown for v in g])
    hull = engine._hull([v for p in search.piece for v in p]) - centre
    pick = np.linspace(0, len(hull), engine._SAMPLES, endpoint=False)
    samples = hull[np.unique(pick.astype(int))]
    convex = len(search.piece) == 1 and is_polygon_convex(search.piece[0])
    for obstacle in search.obstacles:
        outline = np.array(obstacle)
        nfp = _minkowski_roll(engine._hull(obstacle), reach)
        rows = engine._span(ys, nfp[:, 1])
        cols = engine._span(xs, nfp[:, 0])
        if rows.start == rows.stop or cols.start == cols.stop:
            continue
        hit = engine._inside(nfp, xs[cols], ys[rows])
        if convex and is_polygon_convex(obstacle):
            blocked[rows, cols] |= hit
            continue
        sure = np.zeros_like(hit)
        for vertex in samples:
            sure |= engine._inside(outline - vertex, xs[cols], ys[rows])
        blocked[rows, cols] |= sure
        unknown[rows, cols] |= hit & ~sure
    return blocked, unknown & ~blocked


def convex_shape(rng, scale):
    """A random convex polygon (the hull of random points)."""
    points = rng.uniform(-scale, scale, (rng.integers(4, 12), 2))
    return engine._hull([tuple(p) for p in points]).tolist()


def star(rng, scale):
    """A star: not convex."""
    n = int(rng.integers(4, 8))
    radii = np.where(np.arange(2 * n) % 2, 0.45, 1.0) * scale
    angles = np.arange(2 * n) * math.pi / n
    return [
        (float(r * math.cos(a)), float(r * math.sin(a)))
        for r, a in zip(radii, angles)
    ]


def comb(rng, scale):
    """A bar with teeth: not convex, with pockets."""
    w = scale
    return [
        (-w, -w / 3),
        (w, -w / 3),
        (w, w / 3),
        (w / 2, w / 3),
        (w / 2, 0),
        (0, 0),
        (0, w / 3),
        (-w, w / 3),
    ]


def make_piece(rng, i, kinds):
    scale = float(rng.uniform(3, 14))
    kind = kinds[int(rng.integers(len(kinds)))]
    if kind == "convex":
        outlines = [convex_shape(rng, scale)]
    elif kind == "circle":
        outlines = [get_circle_polygon((0, 0), scale, 40)]
    elif kind == "star":
        outlines = [star(rng, scale)]
    elif kind == "comb":
        outlines = [comb(rng, scale)]
    else:
        # Two separate outlines moved as one.
        outlines = [
            [(0, 0), (scale, 0), (scale, scale), (0, scale)],
            [(2 * scale, 0), (3 * scale, 0), (3 * scale, scale)],
        ]
    points = np.concatenate(outlines)
    (x0, y0), (x1, y1) = points.min(axis=0), points.max(axis=0)
    edges = [
        (tuple(p), tuple(q))
        for o in outlines
        for p, q in zip(o, o[1:] + o[:1])
    ]
    return Piece(i, outlines, (x0, y0, x1 - x0, y1 - y0), edges)


def make_pieces(seed, count, kinds):
    rng = np.random.default_rng(seed)
    return [make_piece(rng, i, kinds) for i in range(count)]


ALL = ("convex", "circle", "star", "comb", "pair")


@pytest.mark.parametrize("kinds", [("convex", "circle"), ALL])
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_classify_masks_match_the_original_loop(seed, kinds):
    rng = np.random.default_rng(seed)
    pieces = make_pieces(seed, 40, kinds)
    obstacles = engine.Obstacles()
    for k, piece in enumerate(pieces[:30]):
        shift = rng.uniform(0, 250, 2)
        obstacles.add(np.asarray(piece.outlines[0]) + shift)
    probe = pieces[30]
    raw = [np.asarray(o, dtype=float) for o in probe.outlines]
    centre = (
        probe.frame[0] + probe.frame[2] / 2,
        probe.frame[1] + probe.frame[3] / 2,
    )
    search = engine._Search(raw, centre, obstacles, 1.0)
    xs = np.linspace(5, 295, 97)
    ys = np.linspace(5, 195, 61)
    blocked, unknown = search.classify(xs, ys)
    ref_blocked, ref_unknown = classify_reference(search, xs, ys)
    assert np.array_equal(blocked, ref_blocked)
    assert np.array_equal(unknown, ref_unknown)
    # With a region, its cells are as exact; other cells never claim
    # what is not true.
    region = np.zeros_like(blocked)
    region[10:40:2, 5:60] = True
    b, u = search.classify(xs, ys, region)
    assert np.array_equal(b[region], ref_blocked[region])
    assert np.array_equal((u & ~b)[region], ref_unknown[region])
    assert not (b & ~ref_blocked).any()


@pytest.mark.parametrize("kinds", [("convex", "circle"), ALL])
@pytest.mark.parametrize("seed", [1, 2])
def test_find_position_matches_the_exhaustive_path(seed, kinds, monkeypatch):
    pieces = make_pieces(seed, 50, kinds)
    rng = np.random.default_rng(seed + 100)
    obstacles = [
        (np.asarray(p.outlines[0]) + rng.uniform(0, 250, 2)).tolist()
        for p in pieces[:40]
    ]
    for piece in pieces[40:]:
        for cost in (None, lambda x, y: ((x - 150) ** 2 + (y - 100) ** 2,)):
            args = (piece.outlines, obstacles, BED, (150.0, 100.0), 1.0)
            fast = find_position(*args, cost=cost)
            with monkeypatch.context() as m:
                m.setattr(engine, "_REGION_CELLS", 10**9)
                plain = find_position(*args, cost=cost)
            assert fast == plain


@pytest.mark.parametrize(
    "kinds,count,flush",
    [
        (("convex", "circle"), 120, None),
        (("convex", "circle"), 120, 0.01),
        (ALL, 80, None),
        (ALL, 80, 0.01),
    ],
)
def test_arrange_matches_the_exhaustive_path(kinds, count, flush, monkeypatch):
    pieces = make_pieces(7, count, kinds)
    args = (
        pieces,
        [],
        (0.0, 0.0, 400.0, 300.0),
        (200.0, 150.0),
        1.0,
        [],
        flush,
    )
    fast = arrange(Proxy(), *args)
    with monkeypatch.context() as m:
        m.setattr(engine, "_REGION_CELLS", 10**9)
        plain = arrange(Proxy(), *args)
    assert fast == plain
    assert sum(v[3] for v in fast.values()) > count // 2


def test_obstacles_given_as_lists_or_prepared_are_the_same():
    pieces = make_pieces(5, 30, ALL)
    rng = np.random.default_rng(5)
    shifted = [
        (np.asarray(p.outlines[0]) + rng.uniform(0, 250, 2)).tolist()
        for p in pieces[:25]
    ]
    probe = pieces[28]
    a = find_position(probe.outlines, shifted, BED, (150.0, 100.0))
    b = find_position(
        probe.outlines, engine.Obstacles(shifted), BED, (150.0, 100.0)
    )
    assert a == b


@pytest.mark.parametrize("kinds", [("convex", "circle"), ALL])
@pytest.mark.parametrize("max_tests", [0, 1, 6, 1000])
def test_small_batches_and_test_caps_match_the_exhaustive_path(
    kinds, max_tests, monkeypatch
):
    """Many batches of cells (a few cells each) and few exact tests."""
    pieces = make_pieces(11, 50, kinds)
    rng = np.random.default_rng(111)
    obstacles = [
        (np.asarray(p.outlines[0]) + rng.uniform(0, 250, 2)).tolist()
        for p in pieces[:40]
    ]
    for piece in pieces[40:]:
        args = (piece.outlines, obstacles, BED, (150.0, 100.0), 1.0, max_tests)
        with monkeypatch.context() as m:
            m.setattr(engine, "_REGION_CELLS", 10**9)
            plain = find_position(*args)
            plain_cost = find_position(
                *args,
                cost=lambda x, y: ((x - 140) ** 2 + (y - 90) ** 2,),
            )
        for cells, sort in ((7, 5), (64, 64), (500, 128)):
            with monkeypatch.context() as m:
                m.setattr(engine, "_REGION_CELLS", cells)
                m.setattr(engine, "_SORT_CELLS", sort)
                assert find_position(*args) == plain
                cost = find_position(
                    *args,
                    cost=lambda x, y: ((x - 140) ** 2 + (y - 90) ** 2,),
                )
                assert cost == plain_cost


@pytest.mark.parametrize("kinds", [("convex", "circle"), ALL])
@pytest.mark.parametrize("count", [5, 30])
def test_classify_cells_match_classify_with_a_region(kinds, count):
    rng = np.random.default_rng(count)
    pieces = make_pieces(21, 40, kinds)
    obstacles = engine.Obstacles()
    for piece in pieces[:count]:
        obstacles.add(np.asarray(piece.outlines[0]) + rng.uniform(0, 250, 2))
    probe = pieces[35]
    raw = [np.asarray(o, dtype=float) for o in probe.outlines]
    centre = (
        probe.frame[0] + probe.frame[2] / 2,
        probe.frame[1] + probe.frame[3] / 2,
    )
    search = engine._Search(raw, centre, obstacles, 1.0)
    xs = np.linspace(5, 295, 97)
    ys = np.linspace(5, 195, 61)
    ref_blocked, ref_unknown = classify_reference(search, xs, ys)
    for size in (1, 40, 900):
        rows = rng.integers(0, len(ys), size)
        cols = rng.integers(0, len(xs), size)
        b, u = search.classify_cells(xs, ys, rows, cols)
        assert np.array_equal(b, ref_blocked[rows, cols])
        assert np.array_equal(u & ~b, ref_unknown[rows, cols])
    b, u = search.classify_cells(xs, ys, rows[:0], cols[:0])
    assert not b.size and not u.size


@pytest.mark.parametrize("kinds", [("convex", "circle"), ALL])
def test_is_free_with_the_nearby_obstacles_matches_all_of_them(kinds):
    rng = np.random.default_rng(31)
    pieces = make_pieces(31, 60, kinds)
    obstacles = engine.Obstacles()
    for piece in pieces[:50]:
        obstacles.add(np.asarray(piece.outlines[0]) + rng.uniform(0, 250, 2))
    for probe in pieces[50:56]:
        raw = [np.asarray(o, dtype=float) for o in probe.outlines]
        centre = (
            probe.frame[0] + probe.frame[2] / 2,
            probe.frame[1] + probe.frame[3] / 2,
        )
        search = engine._Search(raw, centre, obstacles, 1.0)
        # Positions in runs that stay close, with jumps between the runs.
        spots = []
        for _ in range(12):
            x, y = rng.uniform(0, 300), rng.uniform(0, 200)
            spots += [
                (x + dx, y + dy) for dx, dy in rng.uniform(-30, 30, (15, 2))
            ]
        for x, y in spots:
            dx, dy = x - centre[0], y - centre[1]
            exact = not any(
                do_polygons_intersect(
                    translate_polygon(grown, dx, dy), outline
                )
                for grown in search.grown
                for outline in obstacles.points
            )
            assert search.is_free(x, y) == exact


def _plain(cost):
    """The cost as a function alone, without its parts per axis."""
    return lambda x, y: cost(x, y)


@pytest.mark.parametrize("kinds", [("convex", "circle"), ALL])
@pytest.mark.parametrize("cells", [7, 100, 2048])
def test_a_cost_by_axis_gives_the_same_positions(kinds, cells, monkeypatch):
    pieces = make_pieces(41, 50, kinds)
    rng = np.random.default_rng(141)
    obstacles = [
        (np.asarray(p.outlines[0]) + rng.uniform(40, 220, 2)).tolist()
        for p in pieces[:40]
    ]
    pile = (60.0, 50.0, 240.0, 170.0)
    for piece in pieces[40:]:
        outlines = [np.asarray(o, dtype=float) for o in piece.outlines]
        points = np.concatenate(outlines)
        (x0, y0), (x1, y1) = points.min(axis=0), points.max(axis=0)
        hw, hh = (x1 - x0) / 2, (y1 - y0) / 2
        by_axis = layout._PileCost(pile, hw, hh, 1.5, 0.5, 2.5, 1.0)
        args = (outlines, obstacles, BED, (150.0, 100.0), 1.0)
        with monkeypatch.context() as m:
            m.setattr(engine, "_REGION_CELLS", cells)
            m.setattr(engine, "_SORT_CELLS", cells)
            a = find_position(*args, cost=by_axis)
            b = find_position(*args, cost=_plain(by_axis))
        assert a == b


def _quadratic(a, b):
    return a * b + 2.0 * np.maximum(a, b) ** 2


def _keys(gx, gy, off_x, off_y):
    def keys(rows, cols):
        return (off_x[cols], off_y[rows], _quadratic(gx[cols], gy[rows]))

    return keys


def test_cells_by_axis_come_in_the_order_of_all_cells():
    rng = np.random.default_rng(5)
    for width, height in ((1, 1), (1, 9), (9, 1), (30, 17), (64, 64)):
        # Few distinct numbers, so that many cells tie.
        gx = rng.integers(0, 6, width).astype(float)
        gy = rng.integers(0, 6, height).astype(float)
        off_x = np.arange(width, dtype=float)
        off_y = np.arange(height, dtype=float)

        first = _quadratic(gx[None, :], gy[:, None])
        rows, cols = np.nonzero(np.ones_like(first))
        keys = _keys(gx, gy, off_x, off_y)
        every = np.lexsort(keys(rows, cols))
        for size in (1, 2, 5, 40, width * height):
            ranked = engine._AxisOrder(gx, gy, _quadratic, keys)
            r, c = ranked.cells(size)
            assert len(r) == min(size, width * height)
            assert np.array_equal(r, rows[every][: len(r)])
            assert np.array_equal(c, cols[every][: len(c)])
