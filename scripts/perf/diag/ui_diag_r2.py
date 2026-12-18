"""uiscript (diagnosis R2): the import of an N-shape DXF, sampled.

Env: PERF_SCENE, PERF_N, PERF_OUT (JSON), PERF_ACTION_TIMEOUT_S,
PERF_GC = "" | off | freeze | high   (gc experiments),
PERF_PROFILE=1 (cProfile of the main thread until settled -> .prof).

A sampler thread reads the main thread's frame every 5 ms; per
1-second bin it keeps the inclusive hits per function and the leaf
hits, with the cumulative counters and RSS at the bin's end. Nothing in
the app is changed: counters are monkeypatches in this file.
"""

import cProfile
import faulthandler
import gc
import json
import mimetypes
import os
import signal
import sys
import threading
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import uiperf
from gi.repository import GLib
from uiperf import on_main, win

from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.shared.tasker import task_mgr

SCENE = Path(os.environ["PERF_SCENE"])
N = int(os.environ["PERF_N"])
OUT = Path(os.environ["PERF_OUT"])
TIMEOUT_S = float(os.environ.get("PERF_ACTION_TIMEOUT_S", "900"))
GC_MODE = os.environ.get("PERF_GC", "")
PROFILE = os.environ.get("PERF_PROFILE") == "1"
uiperf.PRIORITY = GLib.PRIORITY_DEFAULT
editor = win.doc_editor
MAIN = threading.main_thread().ident
counts = Counter()
CALLERS = Counter()
LOGSITES = Counter()
DRAWERS = Counter()
DF = []
from collections import defaultdict

GSTAT = defaultdict(lambda: [0, 0.0, 0.0])
LOGCOUNT = Counter()
COUNTS_EXTRA = {}
LAT = []  # (run time, queue latency s, run duration s, callback)
FRAMES = []  # (end time, frame ms)
PHASES = []  # (end time, update ms, layout ms, paint ms)


def count(owner, name, label):
    orig = getattr(owner, name)

    def wrapper(*a, **kw):
        counts[label] += 1
        return orig(*a, **kw)

    setattr(owner, name, wrapper)


def install():
    from swiftcut.pipeline.intent_controller import IntentController
    from swiftcut.pipeline.view.view_manager import ViewManager
    from swiftcut.shared.tasker.manager import TaskManager
    from swiftcut.ui_gtk.canvas2d.elements.workpiece import WorkPieceElement

    count(IntentController, "_on_completed", "on_completed")
    count(IntentController, "_reattach", "reattach")
    count(ViewManager, "request_view_render", "view_render_req")
    count(ViewManager, "_request_view_render_internal", "view_render_run")
    orig = TaskManager.schedule_on_main_thread

    def sched(self, callback, *a, **kw):
        counts["main_cb"] += 1
        f = sys._getframe(1)
        n = getattr(callback, "__qualname__", repr(callback))
        key = f"{os.path.basename(f.f_code.co_filename)}:{f.f_lineno} {f.f_code.co_name} -> {n}"
        CALLERS[key] += 1
        t_sched = time.perf_counter()

        def timed(*x, **y):
            t_run = time.perf_counter()
            try:
                return callback(*x, **y)
            finally:
                LAT.append(
                    (t_run, t_run - t_sched, time.perf_counter() - t_run, n)
                )

        return orig(self, timed, *a, **kw)

    TaskManager.schedule_on_main_thread = sched
    orig_emit = TaskManager._emit_tasks_updated_unsafe
    EMIT = {"calls": 0, "s": 0.0, "max_map": 0, "max_tasks": 0}
    COUNTS_EXTRA["emit"] = EMIT

    def emit(self):
        t = time.perf_counter()
        try:
            return orig_emit(self)
        finally:
            EMIT["calls"] += 1
            EMIT["s"] += time.perf_counter() - t
            EMIT["max_map"] = max(EMIT["max_map"], len(self._progress_map))
            EMIT["max_tasks"] = max(EMIT["max_tasks"], len(self._tasks))

    TaskManager._emit_tasks_updated_unsafe = emit
    count(WorkPieceElement, "__init__", "wp_element_init")


install()
_stk = open(OUT.with_suffix(".stacks"), "a")
faulthandler.register(signal.SIGUSR1, file=_stk, all_threads=True)

# gc time
gc_t = {"n": [0, 0, 0], "s": 0.0, "t0": 0.0}


def gc_cb(phase, info):
    if phase == "start":
        gc_t["t0"] = time.perf_counter()
    else:
        gc_t["s"] += time.perf_counter() - gc_t["t0"]
        gc_t["n"][info["generation"]] += 1


gc.callbacks.append(gc_cb)


def rss_mb():
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) / 1024


_prev_cpu = {}
HZ = os.sysconf("SC_CLK_TCK")


def thread_cpu():
    """CPU seconds since the last call, per thread (main, others summed)."""
    out = {}
    main_tid = os.getpid()
    for tid in os.listdir("/proc/self/task"):
        try:
            raw = Path(f"/proc/self/task/{tid}/stat").read_text()
        except OSError:
            continue
        rest = raw.rsplit(")", 1)[1].split()
        cpu = (int(rest[11]) + int(rest[12])) / HZ
        d = cpu - _prev_cpu.get(tid, 0.0)
        _prev_cpu[tid] = cpu
        key = "main" if int(tid) == main_tid else "other"
        out[key] = round(out.get(key, 0.0) + d, 2)
    return out


class Sampler(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.bins = []
        self.stop_flag = False
        self.t0 = time.perf_counter()
        self.cur = None
        self.folded = {}
        self.others = {}

    _names = {}

    @classmethod
    def name(cls, f):
        c = f.f_code
        n = cls._names.get(c)
        if n is None:
            n = f"{os.path.basename(c.co_filename)}:{c.co_name}:{c.co_firstlineno}"
            cls._names[c] = n
        return n

    def run(self):
        while not self.stop_flag:
            now = time.perf_counter() - self.t0
            b = int(now)
            while len(self.bins) <= b:
                self.bins.append(
                    {
                        "incl": Counter(),
                        "leaf": Counter(),
                        "leafline": Counter(),
                        "samples": 0,
                        "counts": None,
                        "rss": None,
                        "gc_s": None,
                    }
                )
                if len(self.bins) > 1:
                    p = self.bins[-2]
                    p["counts"] = dict(counts)
                    p["rss"] = rss_mb()
                    p["gc_s"] = round(gc_t["s"], 3)
                    p["threads"] = thread_cpu()
            frames = sys._current_frames()
            me = threading.get_ident()
            for tid, of in frames.items():
                if tid in (MAIN, me):
                    continue
                path = []
                g = of
                while g is not None and len(path) < 6:
                    path.append(self.name(g))
                    g = g.f_back
                if (
                    path[0].startswith(
                        (
                            "selectors.py:select",
                            "thread.py:_worker",
                            "threading.py:wait",
                            "socket.py",
                        )
                    )
                    or "_worker" in path[0]
                ):
                    continue
                self.others.setdefault(b // 10, Counter())[
                    " < ".join(path)
                ] += 1
            f = frames.get(MAIN)
            if f is not None:
                bin_ = self.bins[b]
                bin_["samples"] += 1
                bin_["leaf"][self.name(f)] += 1
                bin_["leafline"][(self.name(f), f.f_lineno)] += 1
                seen = set()
                path = []
                f0 = f
                while f0 is not None:
                    path.append(self.name(f0) + "@" + str(f0.f_lineno))
                    f0 = f0.f_back
                self.folded.setdefault(b // 10, Counter())[
                    ";".join(reversed(path[:-3]))
                ] += 1
                while f is not None:
                    n = self.name(f)
                    if (
                        f.f_code.co_name in ("debug", "info", "warning")
                        and f.f_code.co_filename.endswith(
                            "logging/__init__.py"
                        )
                        and f.f_back is not None
                    ):
                        g = f.f_back
                        LOGSITES[
                            f"{os.path.basename(g.f_code.co_filename)}:{g.f_lineno}:{g.f_code.co_name}"
                        ] += 1
                    if n not in seen:
                        seen.add(n)
                        bin_["incl"][n] += 1
                    f = f.f_back
            time.sleep(0.01)

    def dump(self):
        out = []
        for i, b in enumerate(self.bins):
            out.append(
                {
                    "sec": i,
                    "samples": b["samples"],
                    "counts": b["counts"],
                    "rss": b["rss"],
                    "gc_s": b["gc_s"],
                    "threads": b.get("threads"),
                    "incl": b["incl"].most_common(25),
                    "leaf": b["leaf"].most_common(8),
                    "leafline": [
                        [f"{a}@{b_}", c]
                        for (a, b_), c in b["leafline"].most_common(8)
                    ],
                }
            )
        return out


def wait_settled(timeout_s):
    quiet = uiperf.intent_controller.REBUILD_DEBOUNCE_MS / 1000 + 0.2
    deadline = time.monotonic() + timeout_s
    idle_since = None
    last_cpu, last_t = time.process_time(), time.perf_counter()
    cpu_busy = False
    while True:
        if time.monotonic() > deadline:
            return False
        busy = on_main(lambda: task_mgr.has_tasks() or editor.is_processing)
        now = time.perf_counter()
        if now - last_t >= 0.3:
            cpu = time.process_time()
            cpu_busy = (cpu - last_cpu) / (now - last_t) > 0.15
            last_cpu, last_t = cpu, now
        if busy or cpu_busy:
            idle_since = None
        elif idle_since is None:
            idle_since = now
        elif now - idle_since > quiet:
            return idle_since
        time.sleep(0.02)


def main():
    uiperf.settle(extra_s=1.0)

    def setup():
        m = editor.context.machine
        m.driver_name = "RuidaDriver"
        m.set_dialect_uid(None)
        m.hydrate()

    on_main(setup)
    uiperf.settle(extra_s=0.5)
    if GC_MODE == "off":
        gc.disable()
    elif GC_MODE == "high":
        gc.set_threshold(200000, 50, 100)
    elif GC_MODE.startswith("t:"):
        gc.set_threshold(*[int(x) for x in GC_MODE[2:].split(",")])
    elif GC_MODE == "freeze":
        gc.collect()
        gc.freeze()

    def connect():
        clock = win.surface.get_frame_clock()
        st = {}
        clock.connect(
            "before-paint", lambda c: st.__setitem__("t", time.perf_counter())
        )
        clock.connect(
            "after-paint",
            lambda c: FRAMES.append(
                (
                    time.perf_counter(),
                    (time.perf_counter() - st.get("t", time.perf_counter()))
                    * 1000,
                )
            ),
        )

    on_main(connect)

    def connect_phases():
        clock = win.surface.get_frame_clock()
        ph = {}
        for name in ("update", "layout", "paint"):
            clock.connect(
                name, lambda c, n=name: ph.__setitem__(n, time.perf_counter())
            )
        clock.connect(
            "before-paint", lambda c: ph.__setitem__("b", time.perf_counter())
        )

        def after(c):
            now = time.perf_counter()
            if {"update", "layout", "paint", "b"} <= set(ph):
                PHASES.append(
                    (
                        now,
                        (ph["layout"] - ph["update"]) * 1000,
                        (ph["paint"] - ph["layout"]) * 1000,
                        (now - ph["paint"]) * 1000,
                    )
                )
            ph.clear()

        clock.connect("after-paint", after)

    on_main(connect_phases)

    def wrap_draw():
        import traceback

        for name in ("queue_draw", "queue_view_draw"):
            original = getattr(win.surface, name)

            def counted(*args, _o=original, _n=name, **kwargs):
                st = traceback.extract_stack(limit=3)
                where = " < ".join(
                    f"{os.path.basename(f.filename)}:{f.lineno} {f.name}"
                    for f in reversed(st[:-1])
                )
                DRAWERS[f"{_n} {where}"] += 1
                return _o(*args, **kwargs)

            setattr(win.surface, name, counted)

    on_main(wrap_draw)

    def wrap_glib():
        for gname in ("idle_add", "timeout_add"):
            go = getattr(GLib, gname)

            def patched(*args, _go=go, _g=gname, **kw):
                # idle_add(fn, *a) | timeout_add(ms, fn, *a)
                if _g == "timeout_add":
                    ms, fn, rest = args[0], args[1], args[2:]
                else:
                    ms, fn, rest = None, args[0], args[1:]
                n = getattr(fn, "__qualname__", repr(fn))
                code = getattr(fn, "__code__", None) or getattr(
                    getattr(fn, "__func__", None), "__code__", None
                )
                where = (
                    f"{os.path.basename(code.co_filename)}:{code.co_firstlineno}"
                    if code
                    else "?"
                )

                def timed(*x):
                    t = time.perf_counter()
                    try:
                        return fn(*x)
                    finally:
                        d = time.perf_counter() - t
                        GSTAT[f"{_g} {n} {where}"][0] += 1
                        GSTAT[f"{_g} {n} {where}"][1] += d
                        GSTAT[f"{_g} {n} {where}"][2] = max(
                            GSTAT[f"{_g} {n} {where}"][2], d
                        )

                call = (
                    (ms, timed, *rest)
                    if _g == "timeout_add"
                    else (timed, *rest)
                )
                if _g == "idle_add" and "priority" in kw:
                    return _go(*call, **kw)
                return _go(*call, **kw)

            setattr(GLib, gname, patched)

    on_main(wrap_glib)
    import swiftcut.shared.util.glib as _g

    _fals = _g.falsify

    def fals(func, *a, **kw):
        t = time.perf_counter()
        try:
            return _fals(func, *a, **kw)
        finally:
            d = time.perf_counter() - t
            n = getattr(func, "__qualname__", repr(func))
            e = GSTAT["falsify " + n]
            e[0] += 1
            e[1] += d
            e[2] = max(e[2], d)

    _g.falsify = fals
    import logging

    class CountHandler(logging.Handler):
        def emit(self, record):
            LOGCOUNT[
                f"{record.levelname} {os.path.basename(record.pathname)}:{record.lineno} {record.funcName}"
            ] += 1

    h = CountHandler(logging.DEBUG)
    logging.getLogger().addHandler(h)

    def wrap_df():
        orig_df = type(win.surface).draw_frame

        def df(self, ctx, w, h):
            t = time.perf_counter()
            try:
                return orig_df(self, ctx, w, h)
            finally:
                DF.append((t, time.perf_counter() - t))

        type(win.surface).draw_frame = df

    on_main(wrap_df)
    for spec in filter(
        None, os.environ.get("PERF_COUNT_FUNCS", "").split(",")
    ):
        # module:Class.method -> counts["fn:Class.method"]
        import importlib

        mod, _, qual = spec.partition(":")
        cls_name, _, meth = qual.partition(".")
        cls = getattr(importlib.import_module(mod), cls_name)
        count(cls, meth, f"fn:{qual}")
    for expr in filter(None, os.environ.get("PERF_HIDE_EXPR", "").split(";")):
        # e.g. win.bottom_panel.layers_tab.groups_column
        on_main(lambda e=expr: eval(e, {"win": win}).set_visible(False))
    if os.environ.get("PERF_HIDE_LISTBOX"):
        from swiftcut.ui_gtk.doceditor import layer_column as _lc

        _orig_init = _lc.LayerColumn.__init__

        def _init(self, *a, **kw):
            _orig_init(self, *a, **kw)
            self.listbox.set_visible(False)

        _lc.LayerColumn.__init__ = _init
    exp = os.environ.get("PERF_EXP", "")
    if exp:
        from gi.repository import Gtk as _Gtk

        from swiftcut.ui_gtk.doceditor import layer_column as _lc2
        from swiftcut.ui_gtk.doceditor import workpiece_row as _wr

        if "nonat" in exp:
            _o2 = _lc2.LayerColumn.__init__

            def _i2(self, *a, **kw):
                _o2(self, *a, **kw)
                self.listbox.get_ancestor(
                    _Gtk.ScrolledWindow
                ).set_propagate_natural_height(False)

            _lc2.LayerColumn.__init__ = _i2
        if "noupd" in exp:
            _wr.WorkpieceRow._on_workpiece_updated = (
                lambda self, sender, **kw: None
            )
        if "samelabel" in exp:

            def _uu(self):
                source = self.workpiece.source
                name = self.workpiece.name
                if source and source.name:
                    name = source.name
                if self.name_label.get_text() != name:
                    self.name_label.set_text(name)

            _wr.WorkpieceRow._update_ui = _uu
        if "noellipsize" in exp:
            _o3 = _wr.WorkpieceRow.__init__

            def _i3(self, *a, **kw):
                _o3(self, *a, **kw)
                self.name_label.set_ellipsize(0)

            _wr.WorkpieceRow.__init__ = _i3
        if "nodrag" in exp:
            _lc2.LayerColumn._setup_row_drag_source = staticmethod(
                lambda row, item_row: None
            )
    if os.environ.get("PERF_ROWLOG"):
        from swiftcut.ui_gtk.doceditor import layer_column as _lc3

        _orig_rb = _lc3.LayerColumn._rebuild_workpiece_list
        COUNTS_EXTRA["rows"] = []

        def _rb(self):
            t = time.perf_counter()
            _orig_rb(self)
            COUNTS_EXTRA["rows"].append(
                [
                    round(t, 2),
                    len(self._ordered_items),
                    round((time.perf_counter() - t) * 1000),
                ]
            )

        _lc3.LayerColumn._rebuild_workpiece_list = _rb
    if os.environ.get("PERF_HIDE_LAYERS"):
        on_main(lambda: win.bottom_panel.layers_tab.set_visible(False))
    if os.environ.get("PERF_COALESCE_MS"):
        type(win.surface).COALESCE_MS = int(os.environ["PERF_COALESCE_MS"])
    if os.environ.get("PERF_NOFLUSH"):
        for hh in logging.getLogger().handlers:
            if isinstance(hh, logging.FileHandler):
                hh.flush = lambda: None
    if os.environ.get("PERF_LOGOFF"):
        import logging

        logging.disable(logging.DEBUG)
    if os.environ.get("PERF_YAPPI"):
        import yappi

        yappi.set_clock_type("cpu")
        yappi.start(builtins=False, profile_threads=True)
    prof = cProfile.Profile() if PROFILE else None
    sampler = Sampler()
    sampler.start()
    t0 = time.perf_counter()
    cpu0 = time.process_time()
    stamps = {}

    def start():
        if prof:
            prof.enable()
        stamps["call_start"] = time.perf_counter()
        editor.file.load_file_from_path(
            SCENE,
            mimetypes.guess_type(SCENE)[0],
            PassthroughSpec(),
            None,
            True,
        )
        stamps["call_end"] = time.perf_counter()

    on_main(start)
    quiet = wait_settled(TIMEOUT_S)
    t1 = time.perf_counter()
    if prof:
        on_main(prof.disable)
        prof.dump_stats(str(OUT.with_suffix(".prof")))
    sampler.stop_flag = True
    if os.environ.get("PERF_YAPPI"):
        import yappi

        yappi.stop()
        with open(OUT.with_suffix(".yappi"), "w") as fh:
            for t in sorted(yappi.get_thread_stats(), key=lambda x: -x.ttot):
                if t.ttot < 0.2:
                    continue
                fh.write(
                    f"=== thread {t.name} id={t.id} tid={t.tid} cpu_s={t.ttot:.2f}\n"
                )
                fs = yappi.get_func_stats(filter={"ctx_id": t.id})
                fh.writelines(
                    f"  tsub {fn.tsub:7.2f}  ttot {fn.ttot:7.2f}  n={fn.ncall:8d}  {os.path.basename(fn.module or '')}:{fn.name}:{fn.lineno}\n"
                    for fn in sorted(fs, key=lambda x: -x.tsub)[:22]
                )
    with open(OUT.with_suffix(".others"), "w") as fh:
        for tb, c in sorted(sampler.others.items()):
            fh.writelines(
                f"{tb * 10}\t{cnt}\t{stack}\n"
                for stack, cnt in c.most_common(25)
            )
    with open(OUT.with_suffix(".folded"), "w") as fh:
        for tb, c in sorted(sampler.folded.items()):
            fh.writelines(
                f"{tb * 10}\t{cnt}\t{stack}\n"
                for stack, cnt in c.most_common(300)
            )
    t_ref = sampler.t0
    lat_bins = {}
    for t, lat, dur, n_ in LAT:
        b = int((t - t_ref) // 5) * 5
        e = lat_bins.setdefault(
            b,
            {
                "n": 0,
                "lat_sum": 0.0,
                "lat_max": 0.0,
                "run_sum": 0.0,
                "slow": Counter(),
            },
        )
        e["n"] += 1
        e["lat_sum"] += lat
        e["lat_max"] = max(e["lat_max"], lat)
        e["run_sum"] += dur
        e["slow"][n_] += dur
    fr_bins = {}
    for t, ms in FRAMES:
        b = int((t - t_ref) // 5) * 5
        e = fr_bins.setdefault(b, {"frames": 0, "ms_sum": 0.0, "ms_max": 0.0})
        e["frames"] += 1
        e["ms_sum"] += ms
        e["ms_max"] = max(e["ms_max"], ms)
    for e in lat_bins.values():
        e["lat_mean_ms"] = round(1000 * e["lat_sum"] / e["n"], 2)
        e["lat_max_ms"] = round(1000 * e.pop("lat_max"), 1)
        e["run_sum_s"] = round(e.pop("run_sum"), 2)
        e["run_top"] = [
            [k, round(v, 2)] for k, v in e.pop("slow").most_common(5)
        ]
        e.pop("lat_sum")
    probe = {}
    if os.environ.get("PERF_PROBE"):
        import random

        def run_probe(name, fn, reps=20):
            f0, d0 = len(FRAMES), len(DF)
            for _ in range(reps):
                on_main(fn)
                time.sleep(0.12)
            fr = [ms for _t, ms in FRAMES[f0:]]
            dfs = [d * 1000 for _t, d in DF[d0:]]
            probe[name] = {
                "frames": len(fr),
                "frame_ms_median": sorted(fr)[len(fr) // 2] if fr else None,
                "draw_frame_calls": len(dfs),
                "draw_frame_ms_median": sorted(dfs)[len(dfs) // 2]
                if dfs
                else None,
            }

        run_probe("canvas_queue_draw", lambda: win.surface.queue_draw())
        run_probe(
            "progress_bar",
            lambda: win.progress_bar.set_fraction(random.random()),
        )
        run_probe(
            "status_label_text",
            lambda: win._status_message_label.set_text(
                f"{random.random()} tasks"
            ),
        )
        run_probe(
            "update_actions_and_ui", lambda: win._update_actions_and_ui()
        )
        run_probe("status_msg_visible", lambda: win._update_status_message([]))
        lt = win.bottom_panel.layers_tab
        run_probe("layers_tab_queue_draw", lambda: lt.queue_draw())
        run_probe("layers_tab_queue_resize", lambda: lt.queue_resize())
        run_probe("window_queue_resize", lambda: win.queue_resize())
        run_probe("window_queue_draw", lambda: win.queue_draw())
        run_probe("nothing", lambda: None)
    dfb = {}
    for t, d in DF:
        b = int((t - sampler.t0) // 5) * 5
        e = dfb.setdefault(b, [0, 0.0])
        e[0] += 1
        e[1] += d * 1000
    phb = {}
    for t, u, lay, pa in PHASES:
        b = int((t - sampler.t0) // 5) * 5
        e = phb.setdefault(b, [0, 0.0, 0.0, 0.0])
        e[0] += 1
        e[1] += u
        e[2] += lay
        e[3] += pa
    rec = {
        "phases_5s": {
            k: [v[0]] + [round(x) for x in v[1:]]
            for k, v in sorted(phb.items())
        },
        "probe": probe,
        "draw_frame_5s": {
            k: [v[0], round(v[1])] for k, v in sorted(dfb.items())
        },
        "cb_5s": dict(sorted(lat_bins.items())),
        "frames_5s": dict(sorted(fr_bins.items())),
        "n": N,
        "gc_mode": GC_MODE,
        "settled": quiet is not False,
        "wall_s": t1 - t0,
        "cpu_s": time.process_time() - cpu0,
        "main_cpu_s": sum(
            b.get("threads", {}).get("main", 0)
            for b in sampler.bins
            if b.get("threads")
        ),
        "call_ms": (stamps["call_end"] - stamps["call_start"]) * 1000,
        "counts": dict(counts),
        "gc": {"s": gc_t["s"], "collections": gc_t["n"]},
        "rss_mb": rss_mb(),
        "workpieces": on_main(lambda: len(editor.doc.all_workpieces)),
        "extra": COUNTS_EXTRA,
        "glib_sources": sorted(
            (
                [k, v[0], round(v[1], 3), round(v[2], 3)]
                for k, v in GSTAT.items()
            ),
            key=lambda x: -x[2],
        )[:25],
        "log_records": LOGCOUNT.most_common(30),
        "draw_callers": DRAWERS.most_common(15),
        "main_cb_callers": CALLERS.most_common(30),
        "log_sites": LOGSITES.most_common(20),
        "bins": sampler.dump(),
    }
    if os.environ.get("PERF_SHOT"):
        import subprocess

        if os.environ.get("PERF_SHOT_LAYERS"):
            from swiftcut.ui_gtk.shared.dock_area import DockArea

            def show_layers():
                def walk(w):
                    if isinstance(w, DockArea) and w.has_item("layers"):
                        w.set_active_item("layers")
                    c = w.get_first_child()
                    while c:
                        walk(c)
                        c = c.get_next_sibling()

                walk(win.bottom_panel)

            on_main(show_layers)
        time.sleep(2.5)
        subprocess.run(
            ["import", "-window", "root", os.environ["PERF_SHOT"]], check=False
        )
    OUT.write_text(json.dumps(rec), encoding="utf-8")
    print("R2 done", N, rec["wall_s"], rec["counts"], flush=True)


uiperf.run(main)
