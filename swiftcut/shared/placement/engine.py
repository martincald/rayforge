"""
Placement: where a new piece goes among the pieces already on the bed.

The search tries grid positions around a target, nearest first, takes
the first one where the piece keeps a clearance from every obstacle
and stays inside the bed, then slides the piece toward the target
until it touches. A caller may rank the positions by its own cost
instead (see find_position). Pure numpy and raygeo on plain point
lists, so it can run in a worker process.

Outlines are outer outlines of three or more points, in world mm
(origin bottom-left, Y up), as open or closed rings. Every outline
counts as filled, so a piece never goes inside another piece's
outline; one without area, such as a line, is not seen. Outlines are
taken as exact: the tolerance they were polygonized with is the
caller's to allow for.

Given straight edges (see Flush), a last phase moves the piece so its
straight edges lie exactly along nearby straight edges of others,
where touching outlines can then share one cut.
"""

import math
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Sequence
from typing import NamedTuple

import numpy as np
from raygeo.geo.shape.polygon import (
    JoinStyle,
    do_polygons_intersect,
    get_polygon_convex_hull,
    is_polygon_clockwise,
    is_polygon_convex,
    offset_polygon,
    translate_polygon,
)

Point = tuple[float, float]
Polygon = Sequence[Point]
Rect = tuple[float, float, float, float]
#: Costs of a position, given the arrays of its x and y (see
#: find_position).
Cost = Callable[[np.ndarray, np.ndarray], tuple[np.ndarray, ...]]
#: A straight edge as its start and end points.
Edge = tuple[Point, Point]

#: The grid step is a quarter of the piece's smaller side, but no
#: less than this, in mm.
MIN_STEP_MM = 2.0
#: At most this many grid positions get an exact test per call. The
#: 40-piece benchmark needs at most 73; a bed-sized comb of 900
#: vertices, where nothing fits, takes about 0.5 ms per test.
MAX_TESTS = 1000
# Round joins sag between their vertices by about 0.2 % of the offset;
# growing by 1 % more keeps the true gap at or above the clearance.
_ROUND_JOIN_GROWTH = 1.01
# The slide toward the target stops this close to contact, in mm.
_SLIDE_TOLERANCE_MM = 0.01
# The pattern search for a lower cost (see find_position) starts at
# half the grid step and ends at this step, in mm.
_REFINE_MM = 0.05
# The directions it steps in: eight, 45 degrees apart.
_DIRECTIONS = [(math.cos(a), math.sin(a)) for a in np.arange(8) * math.pi / 4]
# How many of the piece's vertices are tested for lying inside an
# obstacle, which proves an overlap without the exact test.
_SAMPLES = 8
# find_position first classifies this many of the cells it would try
# first, and this many times more each time none of them is free.
# Giving it more cells than the grid has (as the tests do) classifies
# all of them.
_REGION_CELLS = 2048
_REGION_GROWTH = 2
# The cells are sorted this many at a time (see _Order).
_SORT_CELLS = 4096
# Blocking cells without a visit (see _Search.classify): each hull gives
# _BANDS rectangles stacked and _BANDS side by side, the reach
# _REACH_BANDS of each; a band stops short of the hull's ends by
# _BAND_INSET of its extent, where it would be as wide as a point.
_BANDS = 3
_REACH_BANDS = 3
_BAND_INSET = 0.07
# With fewer obstacles than _CULL_MIN, a region has every obstacle
# visited; else obstacles that can no longer matter are skipped,
# checked again after _CULL_BATCH visits, then after twice as many.
_CULL_MIN = 16
_CULL_BATCH = 16
# At most this many convex obstacles have their Minkowski sums made and
# rastered together (see _nfps).
_VISIT_BATCH = 64
# Float slack in mm, so a piece scaled to the bed's size still fits.
_EPSILON_MM = 1e-6
# At most this many snap moves (see find_position) get an exact test
# per call. They are tried best first and most are free: the 40-piece
# benchmark at gap 0 needs at most 4, where a hundred slivers each
# blocking the next (test_placement) would take 203 with every line
# kept.
_SNAP_TESTS = 64
# Flush edges are paired (see _Pairs) only among the _FLUSH_EDGES
# longest of the piece and of the others near it, and only the
# _FLUSH_PAIRS nearest pairs are kept: a flattened curve has thousands
# of edges, each nearly parallel to tens of others, and uncapped a
# 2000-gon among four others takes 6.7 GB and 89 s (test_placement).
_FLUSH_EDGES = 256
_FLUSH_PAIRS = 2048
# Snap moves are made from the _SNAP_LINES nearest lines to lie flush
# along, a farther line being more often blocked by what lies nearer:
# at most 137 moves with their corners, each measured on the pairs
# above, so a call's arrays stay within some 300,000 cells.
_SNAP_LINES = 16


class Placement(NamedTuple):
    """The move that places the piece, and whether it fits there."""

    dx: float
    dy: float
    fits: bool


class Flush(NamedTuple):
    """Straight edges for the piece to lie flush along (see find_position)."""

    #: The piece's straight edges, where its outlines are.
    piece: Sequence[Edge]
    #: The straight edges it may lie flush along.
    others: Sequence[Edge]
    #: Edges this close are flush, in mm.
    tolerance: float


def find_position(
    piece: Sequence[Polygon],
    obstacles: "Sequence[Polygon] | Obstacles",
    bed: Rect,
    target: Point | None = None,
    clearance: float = 1.0,
    max_tests: int = MAX_TESTS,
    cost: Cost | None = None,
    flush: Flush | None = None,
) -> Placement:
    """
    Where to move a piece so it sits closest to the target without
    overlapping anything.

    Candidates lie on a grid anchored at the target, a quarter of the
    piece's smaller side apart (MIN_STEP_MM at least), plus the
    positions flush with the bed edges. They are tried nearest first;
    ties go to the lower, then the left one. A position is free when
    the piece's outlines keep `clearance` from every obstacle and its
    bounding box stays inside the bed. The first free position then
    slides toward the target until it touches: along the line to it,
    then along x, then along y. Most positions are decided without an
    exact outline test; after `max_tests` exact tests the nearest
    position known to be free that way is taken, if there is one.

    With a cost, the positions are tried lowest cost first instead,
    ties going nearest the target (past `max_tests`, the lowest cost
    one known to be free is taken). A slide is then kept only if it
    does not raise the cost, and a pattern search moves the piece on
    while that lowers the cost or, at the same cost, brings it nearer
    the target.

    With flush edges, a last phase lays the piece's straight edges
    along others. Each pair of a piece edge and another edge that are
    parallel within the tolerance over the piece edge's length, whose
    projections overlap by more than it, and whose offset (from the
    piece edge's middle to the other's line) is at most the grid step
    gives a move along the other's normal that puts the piece edge on
    its line; each two such moves with normals not parallel give the
    move that does both, into a corner. Only the nearest lines make
    moves, and moves past a grid step on either axis are dropped, so
    the phase stays small however many edges there are (see
    _FLUSH_EDGES and _SNAP_LINES). They are tried in order of the costs,
    then of how long the piece's edges lie flush along others (see
    shared_length), longest first, then of nearness to the target;
    the first where the piece is free and inside the bed wins if it
    comes before the position itself (at most _SNAP_TESTS are
    tested). A move into contact takes the piece into the pile, so it
    does not raise a pile's cost, and a position already flush within
    the tolerance moves only where that does better.

    Args:
        piece: Outer outlines of the piece, moved as one.
        obstacles: Outer outlines already on the bed.
        bed: The bed as (x, y, width, height).
        target: Where the centre of the piece's bounding box should
            go; the bed centre if None.
        clearance: Minimum gap between outlines, in mm.
        max_tests: The most grid positions tested exactly (the slides
            and the pattern search are not counted).
        cost: The costs of centring the piece's bounding box on
            (x, y), for arrays x and y that broadcast together,
            compared in order; None tries the positions nearest the
            target first. A cost with one number that is the same
            function of a number for x and one for y, and does not
            fall with either, may say so with a method axes(xs, ys)
            that gives those numbers for the grid's xs and ys and the
            function: the cells that come first are then found from
            them, without a cost for every cell (see layout._PileCost).
        flush: The piece's straight edges, the edges it may lie flush
            along and how close is flush; None skips the last phase.

    Returns:
        The move (dx, dy) and fits=True. If no position is free (or
        none is found within `max_tests`), the move to the target,
        kept inside the bed (centred on an axis where the piece is
        larger than the bed), and fits=False.
    """
    raw = [np.asarray(p, dtype=float) for p in piece]
    x0, y0 = np.min([p.min(axis=0) for p in raw], axis=0)
    x1, y1 = np.max([p.max(axis=0) for p in raw], axis=0)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    bx, by, bw, bh = bed
    tx, ty = target if target is not None else (bx + bw / 2, by + bh / 2)

    # The range of the piece's centre that keeps it inside the bed.
    lo_x, hi_x = bx + (x1 - x0) / 2, bx + bw - (x1 - x0) / 2
    lo_y, hi_y = by + (y1 - y0) / 2, by + bh - (y1 - y0) / 2
    goal = (_clamp(tx, lo_x, hi_x), _clamp(ty, lo_y, hi_y))
    if lo_x > hi_x + _EPSILON_MM or lo_y > hi_y + _EPSILON_MM:
        return Placement(float(goal[0] - cx), float(goal[1] - cy), False)

    step = max(min(x1 - x0, y1 - y0) / 4, MIN_STEP_MM)
    off_x = _offsets(tx, lo_x, hi_x, step)
    off_y = _offsets(ty, lo_y, hi_y, step)
    xs, ys = tx + off_x, ty + off_y
    search = _Search(raw, (cx, cy), obstacles, clearance)
    axes = None if cost is None else getattr(cost, "axes", None)
    if cost is None or axes is not None:
        # The first key is combine(a number for the column, one for the
        # row), so it need not be made for every cell.
        if axes is None:
            gx, gy, combine = off_x**2, off_y**2, _plus
        else:
            gx, gy, combine = axes(xs, ys)

        def order(
            rows: np.ndarray, cols: np.ndarray
        ) -> tuple[np.ndarray, ...]:
            """The sort keys of the cells (last first, as lexsort takes them)."""
            keys = (
                off_x[cols],
                off_y[rows],
                off_y[rows] ** 2 + off_x[cols] ** 2,
            )
            if axes is None:
                return keys
            return (*keys, combine(gx[cols], gy[rows]))

        total = len(gx) * len(gy)
        ranked = _AxisOrder(gx, gy, combine, order)

        def first_of_all() -> np.ndarray:
            return combine(gx[None, :], gy[:, None])

    else:
        dist = off_y[:, None] ** 2 + off_x[None, :] ** 2
        costs = [
            np.broadcast_to(c, dist.shape)
            for c in cost(xs[None, :], ys[:, None])
        ]

        def order(
            rows: np.ndarray, cols: np.ndarray
        ) -> tuple[np.ndarray, ...]:
            """The sort keys of the cells (last first, as lexsort takes them)."""
            keys = (off_x[cols], off_y[rows], dist[rows, cols])
            return keys + tuple(c[rows, cols] for c in reversed(costs))

        total = dist.size
        ranked = _Order(costs[0], order)

        def first_of_all() -> np.ndarray:
            return costs[0]

    # The cells are tried in the order of their keys, and the first one
    # known to be free ends the search, so only the cells up to it need
    # exact classification: the first few, then twice as many
    # while none of them is free.
    k = _REGION_CELLS
    row = col = None
    # A piece that is not convex blocks no cell without a visit, and
    # visiting the obstacles again for each batch of cells costs more
    # than it saves.
    if search.convex:
        seen = 0
        blocked = np.empty(0, dtype=bool)
        unknown = np.empty(0, dtype=bool)
        while k < total:
            # Each cell is classified once, when the prefix reaches it;
            # its blocked and unknown flags are kept by its position in
            # the order.
            rows, cols = ranked.cells(k)
            b, u = search.classify_cells(xs, ys, rows[seen:], cols[seen:])
            blocked = np.concatenate((blocked, b))
            unknown = np.concatenate((unknown, u))
            seen = k
            clear = ~blocked & ~unknown
            if clear.any():
                # The first cell known to be free ends the search; the
                # undecided cells before it get exact tests (up to
                # max_tests, past which only known ones are left).
                j = int(np.argmax(clear))
                row, col = rows[j], cols[j]
                for i in np.flatnonzero(~blocked[:j])[:max_tests]:
                    if search.is_free(xs[cols[i]], ys[rows[i]]):
                        row, col = rows[i], cols[i]
                        break
                break
            k *= _REGION_GROWTH
    if row is None:
        blocked, unknown = search.classify(xs, ys)
        clear = ~blocked & ~unknown
        # Exact tests only for the undecided positions that come no
        # later than the first one known to be free. Past max_tests,
        # only the positions known to be free are left.
        todo = ~blocked
        if clear.any():
            first = first_of_all()
            todo &= first <= first[clear].min()
        rows, cols = np.nonzero(todo)
        tests = 0
        keys = order(rows, cols)
        for k in np.lexsort(keys):
            row, col = rows[k], cols[k]
            if clear[row, col]:
                break
            if tests < max_tests:
                tests += 1
                if search.is_free(xs[col], ys[row]):
                    break
        else:
            return Placement(float(goal[0] - cx), float(goal[1] - cy), False)

    x, y = xs[col], ys[row]
    bounds = (lo_x, lo_y, hi_x, hi_y)
    if cost is None:
        x, y = search.slide((x, y), goal)
        x, y = search.slide((x, y), (goal[0], y))
        x, y = search.slide((x, y), (x, goal[1]))
    else:

        def key(x: float, y: float) -> tuple[float, ...]:
            """The position's costs, then its squared distance to target."""
            return (*map(float, cost(x, y)), (x - tx) ** 2 + (y - ty) ** 2)

        for along in range(3):
            # Along the line to the goal, then along x, then along y.
            end = (goal, (goal[0], y), (x, goal[1]))[along]
            moved = search.slide((x, y), end)
            if key(*moved) <= key(x, y):
                x, y = moved
        x, y = search.refine((x, y), key, step, bounds)
    if flush is not None:

        def keys(x: np.ndarray, y: np.ndarray, shared: np.ndarray) -> tuple:
            """
            The keys of positions whose straight edges lie flush along
            `shared` mm: their costs, the shared length, longest
            first, then their squared distance to the target.
            """
            costs = () if cost is None else cost(x, y)
            return (*costs, -shared, (x - tx) ** 2 + (y - ty) ** 2)

        x, y = _snap(search, (x, y), flush, keys, step, bounds)
    return Placement(float(x - cx), float(y - cy), True)


def shared_length(
    piece: Sequence[Edge], others: Sequence[Edge], tolerance: float
) -> float:
    """
    How long the piece's straight edges lie flush along the others:
    the sum, over every pair of a piece edge whose end points both lie
    within the tolerance of another edge's line and that other edge,
    of their overlap along it, where that is longer than the
    tolerance.
    """
    edges = _edges(piece)
    near = _near(edges, _edges(others), tolerance)
    pairs = _Pairs(edges, near, tolerance, 0.0)
    return float(pairs.shared(np.zeros((1, 2)))[0])


def _snap(
    search: "_Search",
    start: Point,
    flush: Flush,
    keys: Callable[..., tuple],
    step: float,
    bounds: tuple[float, float, float, float],
) -> Point:
    """
    The last phase of find_position: the best free snap move from a
    free start, within bounds (x0, y0, x1, y1) and _EPSILON_MM, if it
    comes before the start by keys(x, y, shared length); else the
    start.
    """
    x, y = start
    piece = _edges(flush.piece) + (x - search.centre[0], y - search.centre[1])
    tolerance = flush.tolerance
    # Every move stays within a step on each axis, so these are all
    # the edges the moved piece's edges can lie flush along.
    near = _near(piece, _edges(flush.others), step + tolerance)
    pairs = _Pairs(piece, near, tolerance, math.hypot(step, step))
    offset = (pairs.sa + pairs.sb) / 2
    pick = (
        (np.abs(pairs.sb - pairs.sa) <= tolerance)
        & (pairs.overlap(np.zeros((1, 2)))[0] > tolerance)
        & (np.abs(offset) <= step)
    )
    if not pick.any():
        return start
    normal, offset = pairs.normal[pick], offset[pick]
    # One move per line, the first pair's; the pairs are nearest
    # first, and so are the lines kept.
    _, first = np.unique(
        np.round(np.column_stack((normal, offset)), 9),
        axis=0,
        return_index=True,
    )
    first = np.sort(first)[:_SNAP_LINES]
    normal, offset = normal[first], offset[first]
    a, b = np.triu_indices(len(normal), 1)
    (ax, ay), (bx, by) = normal[a].T, normal[b].T
    det = ax * by - ay * bx
    with np.errstate(divide="ignore", invalid="ignore"):
        # The move m with m . normal = -offset for both lines.
        corners = np.column_stack(
            (
                (offset[b] * ay - offset[a] * by) / det,
                (offset[a] * bx - offset[b] * ax) / det,
            )
        )
    moves = np.concatenate(
        (np.zeros((1, 2)), -offset[:, None] * normal, corners)
    )
    moves = moves[np.all(np.abs(moves) <= step, axis=1)]
    xs, ys = x + moves[:, 0], y + moves[:, 1]
    shared = pairs.shared(moves)
    key = [np.broadcast_to(k, xs.shape) for k in keys(xs, ys, shared)]
    x0, y0, x1, y1 = bounds
    inside = (
        (xs >= x0 - _EPSILON_MM)
        & (xs <= x1 + _EPSILON_MM)
        & (ys >= y0 - _EPSILON_MM)
        & (ys <= y1 + _EPSILON_MM)
    )
    tests = 0
    # The start is the first move; a move tied with it comes after.
    for k in np.lexsort(key[::-1]):
        if k == 0 or tests == _SNAP_TESTS:
            break
        if inside[k]:
            tests += 1
            if search.is_free(xs[k], ys[k]):
                return xs[k], ys[k]
    return start


class _Pairs:
    """
    The pairs of a piece edge and another edge that can lie flush once
    the piece moves at most `reach` mm: parallel within twice the
    tolerance over the piece edge's length, its ends within reach of
    the tolerance off the other's line, and overlapping along it by
    more than the tolerance less reach. They are measured from the
    other edge's start along it and along its normal, nearest first
    (by the piece edge's middle), and only the _FLUSH_PAIRS nearest
    pairs of the _FLUSH_EDGES longest edges each side are kept.
    """

    def __init__(
        self,
        piece: np.ndarray,
        others: np.ndarray,
        tolerance: float,
        reach: float,
    ):
        piece = _longest(piece, _FLUSH_EDGES)
        others = _longest(others, _FLUSH_EDGES)
        start, end = others[:, 0], others[:, 1]
        length = np.hypot(*(end - start).T)
        along = (end - start) / length[:, None]
        normal = np.column_stack((-along[:, 1], along[:, 0]))
        a = ((piece[:, None, 0] - start) * normal).sum(-1)
        b = ((piece[:, None, 1] - start) * normal).sum(-1)
        ta = ((piece[:, None, 0] - start) * along).sum(-1)
        tb = ((piece[:, None, 1] - start) * along).sum(-1)
        overlap = np.minimum(np.maximum(ta, tb), length) - np.maximum(
            np.minimum(ta, tb), 0
        )
        i, j = np.nonzero(
            (np.abs(b - a) <= 2 * tolerance)
            & (np.abs(a) <= reach + tolerance)
            & (np.abs(b) <= reach + tolerance)
            & (overlap > tolerance - reach)
        )
        nearest = np.argsort(np.abs(a + b)[i, j], kind="stable")
        i, j = i[nearest[:_FLUSH_PAIRS]], j[nearest[:_FLUSH_PAIRS]]
        #: Where the piece edges' ends lie off the other edges' lines.
        self.sa, self.sb = a[i, j], b[i, j]
        #: Where they lie along the other edges.
        self.ta, self.tb = ta[i, j], tb[i, j]
        self.length = length[j]
        self.along, self.normal = along[j], normal[j]
        self.tolerance = tolerance

    def overlap(self, moves: np.ndarray) -> np.ndarray:
        """Each pair's overlap along the other edge, for each move."""
        t = moves @ self.along.T
        ta, tb = self.ta + t, self.tb + t
        return np.minimum(np.maximum(ta, tb), self.length) - np.maximum(
            np.minimum(ta, tb), 0
        )

    def shared(self, moves: np.ndarray) -> np.ndarray:
        """The piece's shared length (see shared_length) per move."""
        s = moves @ self.normal.T
        overlap = self.overlap(moves)
        flush = (
            (np.abs(self.sa + s) <= self.tolerance)
            & (np.abs(self.sb + s) <= self.tolerance)
            & (overlap > self.tolerance)
        )
        return np.where(flush, overlap, 0.0).sum(axis=1)


class Obstacles:
    """
    Outlines to keep clear of, prepared once: each one's float points,
    bounding box, convex hull and convexity, and a rectangle inside
    its hull. A caller that places many pieces one after another adds
    each to the same Obstacles (see layout.arrange), so that nothing
    is redone for every search. Outlines are only ever added.
    """

    def __init__(self, polygons: Sequence[Polygon] = ()):
        #: Each outline as the list of float tuples raygeo takes fastest.
        self.points: list[list[Point]] = []
        self._boxes = np.empty((16, 4))
        self._rects = np.empty((16, 2 * _BANDS, 4))
        self._convex = np.empty(16, dtype=bool)
        self._hulls: list[np.ndarray] = []
        self._merge: list[tuple[np.ndarray, ...]] = []
        self._arrays: list[np.ndarray | None] = []
        self.extend(polygons)

    def __len__(self) -> int:
        return len(self.points)

    @property
    def boxes(self) -> np.ndarray:
        """Each outline's (x0, y0, x1, y1), as an (n, 4) array."""
        return self._boxes[: len(self.points)]

    @property
    def rects(self) -> np.ndarray:
        """Two rectangles (x0, y0, x1, y1) inside each outline's hull."""
        return self._rects[: len(self.points)]

    @property
    def convex(self) -> np.ndarray:
        """Whether each outline is convex."""
        return self._convex[: len(self.points)]

    def add(self, polygon: Polygon) -> None:
        """Add one outline."""
        points = _points(polygon)
        n = len(self.points)
        if n == len(self._boxes):
            self._boxes = np.concatenate((self._boxes, self._boxes))
            self._rects = np.concatenate((self._rects, self._rects))
            self._convex = np.concatenate((self._convex, self._convex))
        self._boxes[n] = (*np.min(points, axis=0), *np.max(points, axis=0))
        hull = _hull(points)
        self._rects[n] = _inner_rects(hull, _BANDS)
        self._convex[n] = is_polygon_convex(points)
        self.points.append(points)
        self._hulls.append(hull)
        self._merge.append(_edges_by_angle(hull))
        self._arrays.append(None)

    def extend(self, polygons: Sequence[Polygon]) -> None:
        """Add outlines, in order."""
        for polygon in polygons:
            self.add(polygon)

    def hull(self, i: int) -> np.ndarray:
        """The convex hull of outline i, counter-clockwise."""
        return self._hulls[i]

    def merge(self, i: int) -> tuple[np.ndarray, ...]:
        """Outline i's hull for _minkowski."""
        return self._merge[i]

    def array(self, i: int) -> np.ndarray:
        """Outline i as an (n, 2) array."""
        array = self._arrays[i]
        if array is None:
            array = self._arrays[i] = np.array(self.points[i])
        return array


class _Search:
    """The piece grown by the clearance, and the outlines it must miss."""

    def __init__(
        self,
        raw: list[np.ndarray],
        centre: Point,
        obstacles: "Sequence[Polygon] | Obstacles",
        clearance: float,
    ):
        self.piece = [_points(p) for p in raw]
        self.centre = centre
        #: Whether the piece is one convex outline (see classify).
        self.convex = len(self.piece) == 1 and is_polygon_convex(self.piece[0])
        grow = clearance * _ROUND_JOIN_GROWTH
        self.grown = [
            g
            for p in self.piece
            for g in offset_polygon(p, grow, JoinStyle.ROUND)
        ]
        grown = np.concatenate(self.grown)
        self.grown_box = (*grown.min(axis=0), *grown.max(axis=0))
        self.grown_boxes = np.array(
            [(*np.min(g, axis=0), *np.max(g, axis=0)) for g in self.grown]
        )
        # The same as plain floats, for is_free.
        self._grown_box = tuple(map(float, self.grown_box))
        self._grown_boxes = self.grown_boxes.tolist()
        if not isinstance(obstacles, Obstacles):
            obstacles = Obstacles(obstacles)
        self.prepared = obstacles
        self.obstacles = obstacles.points
        self.boxes = obstacles.boxes
        self._reach = None
        #: The window of moves the obstacles in _refocus are kept for.
        self._focus = (1.0, 0.0, 1.0, 0.0, None, None)

    def classify(
        self,
        xs: np.ndarray,
        ys: np.ndarray,
        region: np.ndarray | None = None,
    ) -> tuple[np.ndarray, np.ndarray]:
        """
        Sort the grid of piece centres (xs, ys) into blocked and
        unknown masks without exact tests; the rest is free.

        Outside the Minkowski sum of an obstacle's hull and the grown
        piece's hull, the two cannot meet. Inside it they surely do
        when both are convex, or when a piece vertex lies inside the
        obstacle.

        With a region (a mask of the grid), only its cells are exact:
        an obstacle is skipped while every cell it can touch in the
        region is blocked already.
        """
        blocked = np.zeros((len(ys), len(xs)), dtype=bool)
        unknown = np.zeros_like(blocked)
        if region is None:
            crop = (0, len(ys), 0, len(xs))
            live = None
        else:
            # Only the part of the grid around the region counts.
            rows_in = np.flatnonzero(region.any(axis=1))
            cols_in = np.flatnonzero(region.any(axis=0))
            if not rows_in.size:
                return blocked, unknown
            crop = (rows_in[0], rows_in[-1] + 1, cols_in[0], cols_in[-1] + 1)
            live = region[crop[0] : crop[1], crop[2] : crop[3]]
        b, u = self._classify_crop(xs, ys, crop, live)
        ra, rb, ca, cb = crop
        blocked[ra:rb, ca:cb] = b
        unknown[ra:rb, ca:cb] = u
        return blocked, unknown & ~blocked

    def classify_cells(
        self,
        xs: np.ndarray,
        ys: np.ndarray,
        rows: np.ndarray,
        cols: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray]:
        """
        What classify with a region of just these cells gives for each
        of them: whether it is blocked, and whether it is unknown (not
        yet cleared of the blocked ones: see classify).
        """
        if not rows.size:
            return np.empty(0, dtype=bool), np.empty(0, dtype=bool)
        ra, ca = rows.min(), cols.min()
        crop = (ra, rows.max() + 1, ca, cols.max() + 1)
        live = np.zeros((crop[1] - ra, crop[3] - ca), dtype=bool)
        live[rows - ra, cols - ca] = True
        b, u = self._classify_crop(xs, ys, crop, live)
        return b[rows - ra, cols - ca], u[rows - ra, cols - ca]

    def _prepare(self) -> None:
        """What classify needs from the piece alone, computed once."""
        centre = np.array(self.centre)
        reach = centre - _hull([v for g in self.grown for v in g])
        hull = _hull([v for p in self.piece for v in p]) - centre
        pick = np.linspace(0, len(hull), _SAMPLES, endpoint=False)
        self._reach = reach
        self._reach_edges = _edges_by_angle(reach)
        self._samples = hull[np.unique(pick.astype(int))]
        self._reach_rects = _inner_rects(reach, _REACH_BANDS)

    def _classify_crop(
        self,
        xs: np.ndarray,
        ys: np.ndarray,
        crop: tuple[int, int, int, int],
        live: np.ndarray | None,
    ) -> tuple[np.ndarray, np.ndarray]:
        """
        The blocked and unknown masks (see classify) of the crop
        (rows ra:rb, columns ca:cb) of the grid, exact for the cells of
        the mask `live` (all of them if None); the other cells never
        claim what is not true.
        """
        ra, rb, ca, cb = crop
        blocked = np.zeros((rb - ra, cb - ca), dtype=bool)
        unknown = np.zeros_like(blocked)
        if self._reach is None:
            self._prepare()
        reach, reach_edges = self._reach, self._reach_edges
        samples = self._samples
        convex = self.convex
        prepared = self.prepared

        xs_list, ys_list = xs.tolist(), ys.tolist()

        def visit(i: int) -> None:
            nfp = _minkowski(prepared.merge(i), reach_edges)
            rows = _span(ys_list, nfp[:, 1])
            cols = _span(xs_list, nfp[:, 0])
            r0, r1 = max(rows.start, ra), min(rows.stop, rb)
            c0, c1 = max(cols.start, ca), min(cols.stop, cb)
            if r0 >= r1 or c0 >= c1:
                return
            hit = _inside(nfp, xs[c0:c1], ys[r0:r1])
            at = (slice(r0 - ra, r1 - ra), slice(c0 - ca, c1 - ca))
            if convex and prepared.convex[i]:
                blocked[at] |= hit
                return
            outline = prepared.array(i)
            sure = _inside_any(
                outline - samples[:, None], xs[c0:c1], ys[r0:r1]
            )
            blocked[at] |= sure
            unknown[at] |= hit & ~sure

        def visit_all(ids: np.ndarray) -> None:
            """Visit the obstacles, the convex pairs together."""
            if convex:
                together = prepared.convex[ids]
                for i in ids[~together]:
                    visit(i)
                ids = ids[together]
                for k in range(0, len(ids), _VISIT_BATCH):
                    batch = ids[k : k + _VISIT_BATCH]
                    cells = _inside_nfps(
                        _nfps([prepared.merge(i) for i in batch], reach_edges),
                        xs,
                        ys,
                        crop,
                    )
                    blocked[cells[0] - ra, cells[1] - ca] = True
            else:
                for i in ids:
                    visit(i)

        if live is None or len(prepared) < _CULL_MIN:
            visit_all(np.arange(len(prepared)))
            return blocked, unknown
        live = live.copy()
        # Each obstacle's cells, as a superset of the slices visit takes
        # (the box of the Minkowski sum is the sum of the boxes), and
        # which obstacles can reach the cells at all.
        lo = prepared.boxes[:, :2] + reach.min(axis=0) - _EPSILON_MM
        hi = prepared.boxes[:, 2:] + reach.max(axis=0) + _EPSILON_MM
        n = len(prepared)
        r0, r1, c0, c1 = (np.zeros(n, dtype=np.intp) for _ in range(4))
        some = np.flatnonzero(
            (hi[:, 0] >= xs[ca])
            & (lo[:, 0] <= xs[cb - 1])
            & (hi[:, 1] >= ys[ra])
            & (lo[:, 1] <= ys[rb - 1])
        )
        sub = np.searchsorted(ys, lo[some, 1])
        r0[some] = np.clip(sub, ra, rb) - ra
        sub = np.searchsorted(ys, hi[some, 1], side="right")
        r1[some] = np.clip(sub, ra, rb) - ra
        sub = np.searchsorted(xs, lo[some, 0])
        c0[some] = np.clip(sub, ca, cb) - ca
        sub = np.searchsorted(xs, hi[some, 0], side="right")
        c1[some] = np.clip(sub, ca, cb) - ca
        big = some[_count(live, r0[some], r1[some], c0[some], c1[some]) > 0]
        if convex:
            # Where a rectangle in an obstacle's hull plus one in the
            # reach lies in the Minkowski sum, the cells are blocked.
            inner = (
                prepared.rects[big[prepared.convex[big]]][:, :, None]
                + self._reach_rects
            ).reshape(-1, 4)
            inner[:, :2] += _EPSILON_MM
            inner[:, 2:] -= _EPSILON_MM
            blocked |= _covered(inner, xs[ca:cb], ys[ra:rb])
            live &= ~blocked
        # The biggest first: they block the most.
        pending = big[np.argsort(-((r1 - r0) * (c1 - c0))[big], kind="stable")]
        count = _CULL_BATCH
        while pending.size:
            seen = _count(
                live, r0[pending], r1[pending], c0[pending], c1[pending]
            )
            pending = pending[seen > 0]
            visit_all(pending[:count])
            pending = pending[count:]
            live &= ~blocked
            count *= 2
        return blocked, unknown

    def is_free(self, x: float, y: float) -> bool:
        """Whether the piece centred at (x, y) misses every obstacle."""
        dx, dy = float(x - self.centre[0]), float(y - self.centre[1])
        focus = self._focus
        if not (focus[0] <= dx <= focus[1] and focus[2] <= dy <= focus[3]):
            focus = self._refocus(dx, dy)
        gx0, gy0, gx1, gy1 = self._grown_box
        boxes, outlines = focus[4], focus[5]
        # Exact tests only for the outline pairs whose boxes overlap.
        for (bx0, by0, bx1, by1), outline in zip(boxes, outlines):
            if not (
                bx0 < gx1 + dx
                and bx1 > gx0 + dx
                and by0 < gy1 + dy
                and by1 > gy0 + dy
            ):
                continue
            for grown, (g0, h0, g1, h1) in zip(self.grown, self._grown_boxes):
                if (
                    bx0 < g1 + dx
                    and bx1 > g0 + dx
                    and by0 < h1 + dy
                    and by1 > h0 + dy
                    and do_polygons_intersect(
                        translate_polygon(grown, dx, dy), outline
                    )
                ):
                    return False
        return True

    def _refocus(self, dx: float, dy: float) -> tuple:
        """
        The obstacles whose boxes can meet the piece moved by (dx, dy)
        or by anything within a piece's size of it, kept for the calls
        that follow, which mostly stay close: their boxes and outlines.
        """
        gx0, gy0, gx1, gy1 = self._grown_box
        m = max(gx1 - gx0, gy1 - gy0)
        b = self.boxes
        ids = np.flatnonzero(
            (b[:, 0] < gx1 + dx + m)
            & (b[:, 2] > gx0 + dx - m)
            & (b[:, 1] < gy1 + dy + m)
            & (b[:, 3] > gy0 + dy - m)
        )
        self._focus = (
            dx - m,
            dx + m,
            dy - m,
            dy + m,
            b[ids].tolist(),
            [self.obstacles[i] for i in ids],
        )
        return self._focus

    def slide(self, start: Point, goal: Point) -> Point:
        """
        Move the piece from a free start toward the goal until it
        touches, by bisection on the segment between them.
        """
        if self.is_free(*goal):
            return goal
        (x0, y0), (x1, y1) = start, goal
        length = math.hypot(x1 - x0, y1 - y0)
        lo, hi = 0.0, 1.0
        while (hi - lo) * length > _SLIDE_TOLERANCE_MM:
            mid = (lo + hi) / 2
            if self.is_free(x0 + mid * (x1 - x0), y0 + mid * (y1 - y0)):
                lo = mid
            else:
                hi = mid
        return x0 + lo * (x1 - x0), y0 + lo * (y1 - y0)

    def refine(
        self,
        start: Point,
        key: Callable[[float, float], tuple[float, ...]],
        step: float,
        bounds: tuple[float, float, float, float],
    ) -> Point:
        """
        Pattern search from a free start: step in eight directions to
        a free position of lower key within bounds (x0, y0, x1, y1),
        halving the step whenever there is none, down to _REFINE_MM.
        """
        x0, y0, x1, y1 = bounds
        x, y = start
        best = key(x, y)
        step /= 2
        while step >= _REFINE_MM:
            for ux, uy in _DIRECTIONS:
                nx, ny = x + ux * step, y + uy * step
                if not (x0 <= nx <= x1 and y0 <= ny <= y1):
                    continue
                k = key(nx, ny)
                if k < best and self.is_free(nx, ny):
                    x, y, best = nx, ny, k
                    break
            else:
                step /= 2
        return x, y


def _edges(edges: Sequence[Edge]) -> np.ndarray:
    """Edges as an (n, 2, 2) array of their start and end points."""
    return np.asarray(edges, dtype=float).reshape(-1, 2, 2)


def _longest(edges: np.ndarray, count: int) -> np.ndarray:
    """The count longest edges, or all if there are no more."""
    if len(edges) <= count:
        return edges
    length = np.hypot(*(edges[:, 1] - edges[:, 0]).T)
    return edges[np.argsort(-length, kind="stable")[:count]]


def _near(piece: np.ndarray, others: np.ndarray, reach: float) -> np.ndarray:
    """The others whose boxes come within reach of the piece edges' box."""
    if not len(piece):
        return others[:0]
    lo = piece.min(axis=(0, 1)) - reach
    hi = piece.max(axis=(0, 1)) + reach
    return others[
        np.all(others.max(axis=1) >= lo, axis=1)
        & np.all(others.min(axis=1) <= hi, axis=1)
    ]


def _points(polygon: Polygon) -> list[Point]:
    """A polygon as the list of float tuples raygeo takes fastest."""
    return [(float(x), float(y)) for x, y in polygon]


def _clamp(value: float, lo: float, hi: float) -> float:
    """The value limited to [lo, hi]; the middle if the range is empty."""
    if lo > hi:
        return (lo + hi) / 2
    return min(max(value, lo), hi)


def _offsets(target: float, lo: float, hi: float, step: float) -> np.ndarray:
    """
    Sorted grid offsets from the target on one axis: the multiples of
    step that land in [lo, hi], and the bounds themselves.
    """
    k = np.arange(math.ceil((lo - target) / step), (hi - target) // step + 1)
    offsets = np.clip(k * step, lo - target, hi - target)
    return np.unique(np.concatenate((offsets, (lo - target, hi - target))))


class _Order:
    """
    The cells of a grid in the order of their sort keys (see lexsort),
    the primary one being `first`, as far as asked for: sorted at
    least as far as a call to cells needs, from the cells with the
    lowest `first`.
    """

    def __init__(
        self,
        first: np.ndarray,
        keys: Callable[[np.ndarray, np.ndarray], tuple[np.ndarray, ...]],
    ):
        self.first = first
        self.keys = keys
        self.rows = self.cols = np.empty(0, dtype=np.intp)

    def cells(self, count: int) -> tuple[np.ndarray, np.ndarray]:
        """The rows and columns of the first `count` cells, in order."""
        if count > len(self.rows):
            # Ties at the limit come along, so this is a prefix of the
            # whole order.
            size = min(max(count, _SORT_CELLS), self.first.size)
            limit = np.partition(self.first.ravel(), size - 1)[size - 1]
            rows, cols = np.nonzero(self.first <= limit)
            order = np.lexsort(self.keys(rows, cols))
            self.rows, self.cols = rows[order], cols[order]
        return self.rows[:count], self.cols[:count]


class _AxisOrder:
    """
    _Order for cells whose first key is combine(gx[col], gy[row]), for
    a combine that does not decrease with either number: the cells
    that come first are found from the two arrays, without a number
    for every cell of the grid.
    """

    def __init__(
        self,
        gx: np.ndarray,
        gy: np.ndarray,
        combine: Callable[[np.ndarray, np.ndarray], np.ndarray],
        keys: Callable[[np.ndarray, np.ndarray], tuple[np.ndarray, ...]],
    ):
        self.gx, self.gy = gx, gy
        self.combine = combine
        self.keys = keys
        self.rows = self.cols = np.empty(0, dtype=np.intp)

    def cells(self, count: int) -> tuple[np.ndarray, np.ndarray]:
        """The rows and columns of the first `count` cells, in order."""
        if count > len(self.rows):
            self._sort(
                min(max(count, _SORT_CELLS), len(self.gx) * len(self.gy))
            )
        return self.rows[:count], self.cols[:count]

    def _sort(self, size: int) -> None:
        """
        Sort the cells whose first key is at most that of the cell
        (a, b) of the columns and rows by their numbers, where a * b
        is at least `size`: at least `size` cells, and all those
        that tie with the last, so the first `size` are the first of
        the whole order.
        """
        gx, gy, combine = self.gx, self.gy, self.combine
        by_x, by_y = (
            np.argsort(gx, kind="stable"),
            np.argsort(gy, kind="stable"),
        )
        sx, sy = gx[by_x], gy[by_y]
        a = min(len(sx), math.isqrt(size - 1) + 1)
        b = min(len(sy), -(-size // a))
        a = min(len(sx), -(-size // b))
        # Arrays of one, so that the numbers are made as the others are.
        limit = combine(sx[a - 1 : a], sy[b - 1 : b])[0]
        # In each row (by its number), the columns up to the last
        # whose first key is at most the limit: a search in each.
        lo = np.zeros(len(sy), dtype=np.intp)
        hi = np.full(len(sy), len(sx), dtype=np.intp)
        while (lo < hi).any():
            live = lo < hi
            mid = (lo + hi) // 2
            fits = combine(sx[np.minimum(mid, len(sx) - 1)], sy) <= limit
            lo = np.where(live & fits, mid + 1, lo)
            hi = np.where(live & ~fits, mid, hi)
        rows = np.repeat(by_y, lo)
        at = np.arange(len(rows)) - np.repeat(np.cumsum(lo) - lo, lo)
        cols = by_x[at]
        order = np.lexsort(self.keys(rows, cols))
        self.rows, self.cols = rows[order], cols[order]


def _plus(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """The squared distance to the target, from its two parts."""
    return b + a


def _inner_rects(hull: np.ndarray, bands: int) -> np.ndarray:
    """
    Rectangles (x0, y0, x1, y1) inside a convex polygon, _BANDS stacked
    one above the other and _BANDS side by side: each spans an equal
    part of the polygon's height (or width), and is as wide (or high)
    as the polygon is at both of its ends. The shape is a staircase
    inside the polygon.
    """
    flipped = _bands(hull[:, ::-1], bands)[:, [1, 0, 3, 2]]
    return np.concatenate((_bands(hull, bands), flipped))


def _bands(hull: np.ndarray, bands: int) -> np.ndarray:
    """The _BANDS rectangles of _inner_rects stacked above each other."""
    a, b = hull, np.roll(hull, -1, axis=0)
    slanted = a[:, 1] != b[:, 1]
    a, b = a[slanted], b[slanted]
    if len(hull) < 3 or not len(a):
        return np.tile((0.0, 0.0, -1.0, -1.0), (bands, 1))
    # The bands stop short of the ends, where a polygon is as wide as
    # a point.
    low, high = hull[:, 1].min(), hull[:, 1].max()
    inset = _BAND_INSET * (high - low)
    ys = np.linspace(low + inset, high - inset, bands + 1)
    # Where each edge crosses each of the lines y, if it does.
    y0, y1 = a[:, 1], b[:, 1]
    crossing = (np.minimum(y0, y1) <= ys[:, None]) & (
        ys[:, None] <= np.maximum(y0, y1)
    )
    t = (ys[:, None] - y0) / (y1 - y0)
    x = a[:, 0] + t * (b[:, 0] - a[:, 0])
    left = np.where(crossing, x, np.inf).min(axis=1)
    right = np.where(crossing, x, -np.inf).max(axis=1)
    x0 = np.maximum(left[:-1], left[1:])
    x1 = np.minimum(right[:-1], right[1:])
    rects = np.column_stack((x0, ys[:-1], x1, ys[1:]))
    # A band that is empty covers no cell.
    return np.where((x0 < x1)[:, None], rects, (0.0, 0.0, -1.0, -1.0))


def _count(
    mask: np.ndarray,
    r0: np.ndarray,
    r1: np.ndarray,
    c0: np.ndarray,
    c1: np.ndarray,
) -> np.ndarray:
    """How many cells of the mask lie in each slice [r0:r1, c0:c1]."""
    total = np.zeros((mask.shape[0] + 1, mask.shape[1] + 1), dtype=np.int32)
    np.cumsum(np.cumsum(mask, axis=0), axis=1, out=total[1:, 1:])
    return total[r1, c1] - total[r0, c1] - total[r1, c0] + total[r0, c0]


def _covered(rects: np.ndarray, xs: np.ndarray, ys: np.ndarray) -> np.ndarray:
    """Which cells of the grid xs by ys lie in one of the rectangles."""
    c0 = np.searchsorted(xs, rects[:, 0])
    c1 = np.searchsorted(xs, rects[:, 2], side="right")
    r0 = np.searchsorted(ys, rects[:, 1])
    r1 = np.searchsorted(ys, rects[:, 3], side="right")
    some = (c0 < c1) & (r0 < r1)
    width = len(xs) + 1
    size = (len(ys) + 1) * width
    # Each rectangle's corners in a difference array, summed over rows
    # and columns.
    count = np.zeros(size, dtype=np.int32)
    for rows, cols, sign in (
        (r0, c0, 1),
        (r0, c1, -1),
        (r1, c0, -1),
        (r1, c1, 1),
    ):
        count += sign * np.bincount(
            (rows * width + cols)[some], minlength=size
        ).astype(np.int32)
    count = count.reshape(len(ys) + 1, width)
    return (np.cumsum(np.cumsum(count, axis=0), axis=1) > 0)[:-1, :-1]


def _span(axis: list[float], values: np.ndarray) -> slice:
    """The slice of a sorted axis that lies within the values' range."""
    return slice(
        bisect_left(axis, values.min()),
        bisect_right(axis, values.max()),
    )


def _hull(points: list[Point]) -> np.ndarray:
    """The convex hull of the points, counter-clockwise."""
    hull = get_polygon_convex_hull(points)
    if is_polygon_clockwise(hull):
        hull = hull[::-1]
    return np.array(hull)


def _edges_by_angle(polygon: np.ndarray) -> tuple[np.ndarray, ...]:
    """
    What _minkowski takes from a counter-clockwise convex polygon: its
    lowest vertex, its edges from there on, and their angles.
    """
    lowest = np.lexsort((polygon[:, 0], polygon[:, 1]))[0]
    polygon = np.concatenate((polygon[lowest:], polygon[:lowest]))
    edge = np.concatenate((polygon[1:], polygon[:1])) - polygon
    return polygon[0], edge, np.arctan2(edge[:, 1], edge[:, 0]) % (2 * np.pi)


def _minkowski(
    a: tuple[np.ndarray, ...], b: tuple[np.ndarray, ...]
) -> np.ndarray:
    """
    The Minkowski sum of two counter-clockwise convex polygons, each as
    from _edges_by_angle: their edges merged by angle, from the sum of
    their lowest vertices.
    """
    edge = np.concatenate((a[1], b[1]))
    angle = np.concatenate((a[2], b[2]))
    edge = edge[np.argsort(angle, kind="stable")]
    walk = np.cumsum(edge[:-1], axis=0)
    return a[0] + b[0] + np.vstack(((0.0, 0.0), walk))


def _nfps(
    merges: list[tuple[np.ndarray, ...]], b: tuple[np.ndarray, ...]
) -> np.ndarray:
    """
    _minkowski of each of the hulls (each as from _edges_by_angle) with
    b, as one (n, m, 2) array: m is the largest number of vertices, and
    a polygon with fewer ends in copies of its first vertex.
    """
    most = max(len(a[1]) for a in merges)
    width = most + len(b[1])
    edge = np.zeros((len(merges), width, 2))
    angle = np.full((len(merges), width), np.inf)
    edge[:, most:], angle[:, most:] = b[1], b[2]
    start = np.empty((len(merges), 2))
    for k, a in enumerate(merges):
        edge[k, : len(a[1])] = a[1]
        angle[k, : len(a[1])] = a[2]
        start[k] = a[0]
    # The same stable merge as _minkowski's, the padding going last.
    order = np.argsort(angle, axis=1, kind="stable")
    edge = np.take_along_axis(edge, order[..., None], axis=1)
    walk = np.cumsum(edge[:, :-1], axis=1)
    walk = np.concatenate((np.zeros((len(merges), 1, 2)), walk), axis=1)
    nfp = (start + b[0])[:, None, :] + walk
    count = np.array([len(a[1]) for a in merges]) + len(b[1])
    padding = np.arange(width) >= count[:, None]
    return np.where(padding[..., None], nfp[:, :1], nfp)


def _inside_nfps(
    polygons: np.ndarray,
    xs: np.ndarray,
    ys: np.ndarray,
    crop: tuple[int, int, int, int],
) -> tuple[np.ndarray, np.ndarray]:
    """
    The cells of the crop (rows ra:rb, columns ca:cb) of the grid xs by
    ys that lie inside any of the polygons (see _nfps), by _inside's
    arithmetic, as their rows and columns. Each polygon is done on the
    cells of its own box only.
    """
    ra, rb, ca, cb = crop
    n, m = polygons.shape[:2]
    px, py = polygons[..., 0], polygons[..., 1]
    r0 = np.clip(np.searchsorted(ys, py.min(axis=1)), ra, rb)
    r1 = np.clip(np.searchsorted(ys, py.max(axis=1), side="right"), ra, rb)
    c0 = np.clip(np.searchsorted(xs, px.min(axis=1)), ca, cb)
    c1 = np.clip(np.searchsorted(xs, px.max(axis=1), side="right"), ca, cb)
    h, w = r1 - r0, c1 - c0
    h[w <= 0] = 0
    # Every polygon edge against every row of its box.
    count = h * m
    owner = np.repeat(np.arange(n), count)
    at = np.arange(count.sum()) - np.repeat(np.cumsum(count) - count, count)
    row = r0[owner] + at // m
    edge = at % m
    after = (edge + 1) % m
    ya, yb = py[owner, edge], py[owner, after]
    y = ys[row]
    cross = np.flatnonzero((ya <= y) != (yb <= y))
    owner, row, edge, after = (
        owner[cross],
        row[cross],
        edge[cross],
        after[cross],
    )
    ya, yb = ya[cross], yb[cross]
    xa, xb = px[owner, edge], px[owner, after]
    x = xa + (ys[row] - ya) / (yb - ya) * (xb - xa)
    # A crossing toggles every cell of its row to its right, in the
    # polygon's box.
    column = np.clip(
        np.searchsorted(xs, x, side="right") - c0[owner], 0, w[owner]
    )
    size = h * (w + 1)
    first = np.cumsum(size) - size
    toggles = np.bincount(
        first[owner] + (row - r0[owner]) * (w[owner] + 1) + column,
        minlength=size.sum(),
    )
    total = np.concatenate(((0,), np.cumsum(toggles)))
    # Each cell of each box, with the toggles from its row's start.
    cell = np.arange(size.sum())
    box = np.repeat(np.arange(n), size)
    local = cell - first[box]
    line = local // (w[box] + 1)
    col = local % (w[box] + 1)
    inside = (
        (total[cell + 1] - total[first[box] + line * (w[box] + 1)]) & 1
    ) > 0
    inside &= col < w[box]
    return r0[box][inside] + line[inside], c0[box][inside] + col[inside]


def _inside_any(
    polygons: np.ndarray, xs: np.ndarray, ys: np.ndarray
) -> np.ndarray:
    """
    Which points of the grid lie inside any of the polygons, an
    (n, m, 2) array of n polygons of m points: _inside for all at
    once, with the same arithmetic for every crossing.
    """
    n, m = polygons.shape[:2]
    a = polygons.reshape(-1, 2)
    b = np.concatenate((polygons[:, 1:], polygons[:, :1]), axis=1).reshape(
        -1, 2
    )
    rows, edges = np.nonzero(
        (a[:, 1] <= ys[:, None]) != (b[:, 1] <= ys[:, None])
    )
    ya, yb = a[edges, 1], b[edges, 1]
    xa, xb = a[edges, 0], b[edges, 0]
    x = xa + (ys[rows] - ya) / (yb - ya) * (xb - xa)
    width = len(xs) + 1
    cols = np.searchsorted(xs, x, side="right")
    owner = edges // m
    toggles = np.bincount(
        (owner * len(ys) + rows) * width + cols, minlength=n * len(ys) * width
    )
    toggles = toggles.reshape(n, len(ys), width)[:, :, :-1]
    return ((np.cumsum(toggles, axis=2) & 1) > 0).any(axis=0)


def _inside(polygon: np.ndarray, xs: np.ndarray, ys: np.ndarray) -> np.ndarray:
    """
    Which points of the grid xs by ys lie inside the polygon (even-odd
    rule), as a (len(ys), len(xs)) mask: one scanline per grid row.
    """
    a = polygon
    b = np.concatenate((polygon[1:], polygon[:1]))
    rows, edges = np.nonzero(
        (a[:, 1] <= ys[:, None]) != (b[:, 1] <= ys[:, None])
    )
    ya, yb = a[edges, 1], b[edges, 1]
    xa, xb = a[edges, 0], b[edges, 0]
    x = xa + (ys[rows] - ya) / (yb - ya) * (xb - xa)
    # A crossing toggles every grid point to its right.
    width = len(xs) + 1
    cols = np.searchsorted(xs, x, side="right")
    toggles = np.bincount(rows * width + cols, minlength=len(ys) * width)
    toggles = toggles.reshape(len(ys), width)[:, :-1]
    return (np.cumsum(toggles, axis=1) & 1).astype(bool)
