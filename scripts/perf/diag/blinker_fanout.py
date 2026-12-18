"""Micro: blinker Signal.send cost with N receivers, ANY-sender (as the
ViewManager signals are connected today) vs receivers connected with
sender=<workpiece> and sent with that sender (per-sender dispatch).

    pixi run python scripts/perf/diag/blinker_fanout.py
"""

import time

from blinker import Signal


class El:
    def __init__(self, uid):
        self.uid = uid

    def handler(self, sender, *, workpiece_uid=None, **kw):
        if workpiece_uid != self.uid:
            return


class Wp:
    def __init__(self, uid):
        self.uid = uid


def best(fn, reps=7, inner=20):
    ts = []
    for _ in range(reps):
        t = time.perf_counter()
        for _ in range(inner):
            fn()
        ts.append((time.perf_counter() - t) / inner)
    return min(ts) * 1000


for n in (300, 1000, 3000, 10000):
    els = [El(str(i)) for i in range(n)]
    wps = [Wp(str(i)) for i in range(n)]
    vm = object()
    any_sig = Signal()
    for e in els:
        any_sig.connect(e.handler)
    per_sig = Signal()
    for e, w in zip(els, wps):
        per_sig.connect(e.handler, sender=w)
    t_any = best(lambda: any_sig.send(vm, workpiece_uid="none"))
    t_per = best(lambda: per_sig.send(wps[n // 2], workpiece_uid=wps[n // 2].uid))
    print(
        f"N={n:6d}  ANY-sender fan-out {t_any:9.3f} ms   "
        f"per-sender send {t_per:7.4f} ms   ratio {t_any / t_per:8.0f}x"
    )
