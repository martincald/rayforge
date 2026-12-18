"""Time shared.placement.arrange on a pickled argument tuple and write or
compare its placements.

    python scripts/perf/layout_equiv.py ARGS.pkl K save OUT.pkl
    python scripts/perf/layout_equiv.py ARGS.pkl K check REF.pkl

K = number of pieces (largest by the pickle's order). Prints the wall time and,
for check, whether every (angle, dx, dy, fits) is bit-identical to REF.
"""

import pickle
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from swiftcut.shared.placement import layout


class Proxy:
    def set_total(self, n):
        pass

    def set_progress(self, n):
        pass

    def is_cancelled(self):
        return False


with open(sys.argv[1], "rb") as f:
    args = pickle.load(f)
k = int(sys.argv[2])
args = (list(args[0])[:k], *args[1:])
t = time.perf_counter()
c = time.process_time()
res = layout.arrange(Proxy(), *args)
dt = time.perf_counter() - t
cpu = time.process_time() - c
if sys.argv[3] == "save":
    with open(sys.argv[4], "wb") as f:
        pickle.dump(res, f)
    print(f"pieces={k} time={dt:.2f}s cpu={cpu:.2f}s saved")
else:
    with open(sys.argv[4], "rb") as f:
        ref = pickle.load(f)
    print(f"pieces={k} time={dt:.2f}s cpu={cpu:.2f}s identical={res == ref}")
