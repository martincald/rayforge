"""Offline profile of shared.placement.arrange on the argument tuple
diag_t4.py pickled from a real Auto Layout run (layout_args_<pieces>.pkl).

    python scripts/perf/diag/layout_t4.py ARGS.pkl [max_pieces] [--prof]

Counts, per find_position / _Search call: obstacles seen by classify,
is_free calls, exact do_polygons_intersect calls; reports where the time
goes (wall of __init__, classify, is_free, slide, refine, _turns).
With max_pieces only the first max_pieces (by size) are placed, which
lets the quadratic growth be read from one run.
"""

import cProfile
import pickle
import pstats
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from swiftcut.shared.placement import engine, layout  # noqa: E402

args = pickle.load(open(sys.argv[1], "rb"))
limit = int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else None
prof = "--prof" in sys.argv
pieces = list(args[0])
if limit:
    pieces = pieces[:limit]
args = (pieces, *args[1:])

T = defaultdict(float)
C = defaultdict(int)
EXTRA = defaultdict(int)


def timed(label, fn):
    def w(*a, **k):
        t = time.perf_counter()
        try:
            return fn(*a, **k)
        finally:
            T[label] += time.perf_counter() - t
            C[label] += 1

    return w


_init = engine._Search.__init__


def init(self, raw, centre, obstacles, clearance):
    EXTRA["search_obstacles_total"] += len(obstacles)
    EXTRA["search_obstacle_vertices_total"] += sum(len(o) for o in obstacles)
    return _init(self, raw, centre, obstacles, clearance)


engine._Search.__init__ = timed("_Search.__init__", init)
_cls = engine._Search.classify


def classify(self, xs, ys):
    EXTRA["classify_obstacle_visits"] += len(self.obstacles)
    EXTRA["classify_grid_cells"] += len(xs) * len(ys)
    return _cls(self, xs, ys)


engine._Search.classify = timed("_Search.classify", classify)
engine._Search.is_free = timed("_Search.is_free", engine._Search.is_free)
engine._Search.slide = timed("_Search.slide", engine._Search.slide)
engine._Search.refine = timed("_Search.refine", engine._Search.refine)
engine.find_position = timed("find_position", engine.find_position)
layout.find_position = engine.find_position
layout._turns = timed("_turns", layout._turns)
layout._place = timed("_place", layout._place)
layout._best_turn = timed("_best_turn", layout._best_turn)
for name in ("_inside", "_hull", "_minkowski"):
    setattr(engine, name, timed(name, getattr(engine, name)))
_dpi = engine.do_polygons_intersect
engine.do_polygons_intersect = timed("do_polygons_intersect", _dpi)


class Proxy:
    def set_total(self, n):
        pass

    def set_progress(self, n):
        pass

    def is_cancelled(self):
        return False


t = time.perf_counter()
if prof:
    pr = cProfile.Profile()
    pr.enable()
res = layout.arrange(Proxy(), *args)
if prof:
    pr.disable()
wall = time.perf_counter() - t
fits = sum(1 for v in res.values() if v[3])
print(f"pieces={len(pieces)} obstacles0={len(args[1])} wall_s={wall:.2f} placed={fits}")
print("--- timers (wall s, calls) ---")
for k in sorted(T, key=lambda k: -T[k]):
    print(f"{k:28s} {T[k]:9.3f}s {C[k]:9d} calls  {100*T[k]/wall:5.1f}%")
print("--- counts ---")
for k, v in EXTRA.items():
    print(f"{k:34s} {v}")
if prof:
    ps = pstats.Stats(pr)
    ps.sort_stats("tottime").print_stats(18)
