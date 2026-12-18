"""Estimate, on a real Auto Layout argument pickle, how many obstacles
classify() actually needs to look at if it classified only the grid
cells that the later search can reach (cost <= the cheapest clear cell).

The engine source is re-executed with one hook inserted after `todo` is
decided; the hook counts the obstacles whose no-fit-polygon bounding
box (obstacle box grown by the piece's reach) meets the box of the
`todo` cells. The placements are the real ones (the engine is not
altered otherwise), so the counts are for the layout as it is today.

    python scripts/perf/diag/layout_cull_t4.py ARGS.pkl [max_pieces]
"""

import pickle
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from swiftcut.shared.placement import engine, layout  # noqa: E402

src = Path(engine.__file__).read_text()
marker = "    # Past max_tests, only the positions known to be free are left.\n"
assert marker in src
src = src.replace(marker, "    _HOOK(search, xs, ys, todo, clear)\n" + marker)
STATS = {"calls": 0, "obstacles": 0, "needed": 0, "todo_cells": 0,
         "grid_cells": 0, "no_clear": 0}


def hook(search, xs, ys, todo, clear):
    STATS["calls"] += 1
    n = len(search.obstacles)
    STATS["obstacles"] += n
    STATS["grid_cells"] += todo.size
    STATS["todo_cells"] += int(todo.sum())
    if not clear.any():
        STATS["no_clear"] += 1
    if n == 0 or not todo.any():
        return
    rows, cols = np.nonzero(todo)
    x0, x1 = xs[cols.min()], xs[cols.max()]
    y0, y1 = ys[rows.min()], ys[rows.max()]
    centre = np.array(search.centre)
    reach = centre - engine._hull([v for g in search.grown for v in g])
    rx0, ry0 = reach.min(axis=0)
    rx1, ry1 = reach.max(axis=0)
    b = search.boxes  # x0,y0,x1,y1 of obstacles
    # NFP box: obstacle box + reach (centre positions that touch it)
    nx0, nx1 = b[:, 0] + rx0, b[:, 2] + rx1
    ny0, ny1 = b[:, 1] + ry0, b[:, 3] + ry1
    hit = (nx1 >= x0) & (nx0 <= x1) & (ny1 >= y0) & (ny0 <= y1)
    STATS["needed"] += int(hit.sum())


engine.__dict__["_HOOK"] = hook
exec(compile(src, engine.__file__, "exec"), engine.__dict__)  # noqa: S102
engine.__dict__["_HOOK"] = hook
layout.find_position = engine.find_position


class Proxy:
    def set_total(self, n): pass
    def set_progress(self, n): pass
    def is_cancelled(self): return False


args = pickle.load(open(sys.argv[1], "rb"))
if len(sys.argv) > 2:
    args = (list(args[0])[: int(sys.argv[2])], *args[1:])
t = time.perf_counter()
res = layout.arrange(Proxy(), *args)
print(f"pieces={len(args[0])} wall={time.perf_counter()-t:.1f}s")
print(STATS)
if STATS["obstacles"]:
    print("share of obstacle visits needed: %.3f" % (STATS["needed"] / STATS["obstacles"]))
    print("mean todo cells %.0f of %.0f grid cells" % (STATS["todo_cells"]/STATS["calls"], STATS["grid_cells"]/STATS["calls"]))
