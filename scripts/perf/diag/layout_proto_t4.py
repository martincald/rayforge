"""Prototype (in this script only) of "prepared obstacles" for
shared.placement.engine: each obstacle's float point list, bounding box
and convex hull are computed once and reused by every later
find_position call, instead of per call. Runs arrange on the same
pickled arguments with and without, and compares the placements.

    python scripts/perf/diag/layout_proto_t4.py ARGS.pkl [max_pieces]
"""

import pickle
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from swiftcut.shared.placement import engine, layout  # noqa: E402


class Proxy:
    def set_total(self, n): pass
    def set_progress(self, n): pass
    def is_cancelled(self): return False


args = pickle.load(open(sys.argv[1], "rb"))
if len(sys.argv) > 2:
    args = (list(args[0])[: int(sys.argv[2])], *args[1:])

t = time.perf_counter()
base = layout.arrange(Proxy(), *args)
t_base = time.perf_counter() - t

orig_init = engine._Search.__init__
orig_hull = engine._hull
PREP = {}  # id(source polygon) -> (source, points, box row)
HULLS = {}  # id(points list) -> hull


def init(self, raw, centre, obstacles, clearance):
    # same as the original, except for the obstacle part
    self.piece = [engine._points(p) for p in raw]
    self.centre = centre
    grow = clearance * engine._ROUND_JOIN_GROWTH
    self.grown = [
        g for p in self.piece
        for g in engine.offset_polygon(p, grow, engine.JoinStyle.ROUND)
    ]
    grown = np.concatenate(self.grown)
    self.grown_box = (*grown.min(axis=0), *grown.max(axis=0))
    self.grown_boxes = np.array(
        [(*np.min(g, axis=0), *np.max(g, axis=0)) for g in self.grown]
    )
    pts, rows = [], []
    for o in obstacles:
        rec = PREP.get(id(o))
        if rec is None or rec[0] is not o:
            p = engine._points(o)
            rec = (o, p, (*np.min(p, axis=0), *np.max(p, axis=0)))
            PREP[id(o)] = rec
        pts.append(rec[1])
        rows.append(rec[2])
    self.obstacles = pts
    self.boxes = np.array(rows).reshape(-1, 4)


def hull(points):
    if id(points) in PREP_POINTS:
        h = HULLS.get(id(points))
        if h is None:
            h = orig_hull(points)
            HULLS[id(points)] = h
        return h
    return orig_hull(points)


engine._Search.__init__ = init
PREP_POINTS = set()
# register prepared point lists lazily: wrap init to fill PREP_POINTS
_init2 = engine._Search.__init__


def init_reg(self, *a, **k):
    _init2(self, *a, **k)
    for p in self.obstacles:
        PREP_POINTS.add(id(p))


engine._Search.__init__ = init_reg
engine._hull = hull
t = time.perf_counter()
fast = layout.arrange(Proxy(), *args)
t_fast = time.perf_counter() - t
same = base.keys() == fast.keys() and all(
    np.allclose(base[k][:3], fast[k][:3]) and base[k][3] == fast[k][3]
    for k in base
)
print(f"pieces={len(args[0])} baseline={t_base:.2f}s prepared={t_fast:.2f}s "
      f"speedup={t_base/t_fast:.2f}x identical_placements={same}")
