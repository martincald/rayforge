"""Diagnosis T4: instruments the pipeline (intent builder / controller)
and the auto-layout path with monkeypatches (no app code changed), runs
the ui_scaling scenario for a subset of actions, and writes per action:
call counts and cumulative times of the instrumented functions, and a
sampling profile per thread (sys._current_frames every SAMPLE_S).

Used through scripts/perf/diag/run_t4.py (env DIAG_DIR, PERF_*).
Optional env: DIAG_CPROFILE=1 (cProfile of the main-thread _reattach
callbacks, interpreter-wide in 3.12+), DIAG_FASTFANOUT=1 (experiment:
route the ViewManager signals to the one element of the workpiece).

Caveat: the uiscript runs after the window exists, so class patches
reach only methods looked up through the class at call time. Bound
methods that were connected to a signal before the script ran
(IntentController._on_doc_changed, Pipeline._on_wp_output,
ViewManager.on_workpiece_artifact_ready) are NOT timed (their rows read
0 or are absent); the blinker send hook covers the sends that matter.
"""

import collections
import json
import os
import pickle
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

DIAG = Path(os.environ["DIAG_DIR"])
SAMPLE_S = 0.01

# --------------------------------------------------------- counters

COUNTS = collections.defaultdict(lambda: [0, 0.0, 0.0])  # n, wall s, cpu s
EXTRA = collections.defaultdict(int)
lock = threading.Lock()


def timed(label, fn):
    def wrapper(*a, **kw):
        t = time.perf_counter()
        c = time.thread_time()
        try:
            return fn(*a, **kw)
        finally:
            dt = time.perf_counter() - t
            dc = time.thread_time() - c
            with lock:
                rec = COUNTS[label]
                rec[0] += 1
                rec[1] += dt
                rec[2] += dc

    wrapper.__wrapped__ = fn
    wrapper.__name__ = getattr(fn, "__name__", label)
    return wrapper


def patch(cls, name, label=None):
    fn = cls.__dict__.get(name)
    if fn is None:
        return False
    setattr(cls, name, timed(label or f"{cls.__name__}.{name}", fn))
    return True


from swiftcut.core.step import Step  # noqa: E402
from swiftcut.pipeline import intent_builder, intent_controller  # noqa: E402
from swiftcut.pipeline.intent_builder import IntentBuilder  # noqa: E402
from swiftcut.pipeline.intent_controller import IntentController  # noqa: E402
from swiftcut.shared.tasker.manager import TaskManager  # noqa: E402

for name in (
    "build",
    "_build_workpiece_nodes",
    "_wp_stage",
    "_compute_token",
    "_stock_revision",
    "_aggregate_token",
    "_job_token",
    "_machine_transform_token",
    "_encode_token",
    "_step_stage",
    "_job_stage",
    "_build_machine_transform_stage",
    "_encode_stage",
    "_assembler_params",
    "_build_transformer_specs",
    "_make_request",
):
    patch(IntentBuilder, name)


def all_subclasses(c):
    for s in c.__subclasses__():
        yield s
        yield from all_subclasses(s)


for cls in (Step, *all_subclasses(Step)):
    for name in ("build_compute_payload", "populate_payload", "get_cache_params"):
        patch(cls, name)
for name in intent_builder.__dict__:
    if name in ("_canonical", "_hash_int", "_workpiece_placement_matrix"):
        setattr(
            intent_builder,
            name,
            timed(f"intent_builder.{name}", intent_builder.__dict__[name]),
        )

for name in (
    "_on_doc_changed",
    "_reattach",
    "_refresh_key_to_item_map",
    "_update_rebuild_progress",
    "_emit_rebuild_finished",
):
    patch(IntentController, name)

# schedule / rebuild / cancel bookkeeping
_orig_sched = IntentController._schedule_rebuild


def _schedule(self):
    with lock:
        EXTRA["schedule_rebuild_calls"] += 1
        if self._rebuilding:
            EXTRA["schedule_rebuild_while_rebuilding(cancels in-flight)"] += 1
        elif self._rebuild_timer is not None:
            EXTRA["schedule_rebuild_debounce_restarts"] += 1
    return _orig_sched(self)


IntentController._schedule_rebuild = _schedule
_orig_rebuild = IntentController._rebuild


def _rebuild(self):
    if not self._rebuilding:
        with lock:
            EXTRA["rebuilds_started"] += 1
    return _orig_rebuild(self)


IntentController._rebuild = _rebuild
_orig_force = IntentController.force_rebuild


def _force(self):
    with lock:
        EXTRA["force_rebuild_calls"] += 1
        if self._rebuilding:
            EXTRA["force_rebuild_cancels_inflight"] += 1
    return _orig_force(self)


IntentController.force_rebuild = _force

# _on_completed by key kind, and progress starts by kind (a "start"
# progress message is only sent for a node that is computed, not
# served from the cache: an inference, see the doc)
_orig_completed = IntentController._on_completed


def _completed(self, node):
    k = node.key
    kind = k.split(":", 1)[0] if k.startswith(("workpiece", "step")) else k
    with lock:
        EXTRA[f"completed[{kind}]"] += 1
        if node.error is not None:
            EXTRA[f"completed_error[{kind}]"] += 1
    return _orig_completed(self, node)


IntentController._on_completed = timed("IntentController._on_completed", _completed)
_orig_bp = IntentController._on_batch_progress


def _bp(self, fraction, message):
    if message and not message.startswith("\t"):
        k = message.partition("\t")[0]
        kind = k.split(":", 1)[0] if k.startswith(("workpiece", "step")) else k
        with lock:
            EXTRA[f"progress_start[{kind}]"] += 1
    return _orig_bp(self, fraction, message)


IntentController._on_batch_progress = timed(
    "IntentController._on_batch_progress", _bp
)

# main-thread callbacks scheduled by the pipeline
_orig_som = TaskManager.schedule_on_main_thread


def _som(self, callback, *a, **kw):
    with lock:
        EXTRA["schedule_on_main_thread_calls"] += 1
    return _orig_som(self, callback, *a, **kw)


TaskManager.schedule_on_main_thread = _som

# the rebuild worker (builder + run_intent) as a whole
_orig_run_thread = TaskManager.run_thread


def _run_thread(self, fn, *a, **kw):
    if kw.get("key") == "intent-rebuild":
        fn = timed("rebuild_worker_total", fn)
    return _orig_run_thread(self, fn, *a, **kw)


TaskManager.run_thread = _run_thread

for modname in ("create_intent_from_nodes", "run_intent"):
    setattr(
        intent_controller,
        modname,
        timed(modname, getattr(intent_controller, modname)),
    )

# main-thread consumers of the artifact signals, and blinker fan-out
import blinker  # noqa: E402
from swiftcut.core.doc import Doc  # noqa: E402
from swiftcut.pipeline.pipeline import Pipeline  # noqa: E402
from swiftcut.pipeline.view.view_manager import ViewManager  # noqa: E402

patch(Pipeline, "_on_wp_output")
patch(ViewManager, "on_workpiece_artifact_ready")
patch(ViewManager, "request_view_render")
ALLWP_CALLERS = collections.defaultdict(lambda: [0, 0.0])
_allwp = Doc.all_workpieces.fget


def _allwp_timed(self):
    f = sys._getframe(1)
    site = f"{'/'.join(f.f_code.co_filename.split('/')[-2:])}:{f.f_lineno}:{f.f_code.co_name}"
    t = time.perf_counter()
    try:
        return _allwp(self)
    finally:
        with lock:
            rec = ALLWP_CALLERS[site]
            rec[0] += 1
            rec[1] += time.perf_counter() - t
            rec2 = COUNTS["Doc.all_workpieces(getter)"]
            rec2[0] += 1
            rec2[1] += time.perf_counter() - t


Doc.all_workpieces = property(_allwp_timed)
SENDS = collections.defaultdict(lambda: [0, 0, 0.0])  # calls, receivers, s
_orig_send = blinker.Signal.send


def _send(self, *a, **kw):
    f = sys._getframe(1)
    site = f"{'/'.join(f.f_code.co_filename.split('/')[-2:])}:{f.f_lineno}"
    t = time.perf_counter()
    try:
        return _orig_send(self, *a, **kw)
    finally:
        dt = time.perf_counter() - t
        if threading.current_thread() is threading.main_thread():
            with lock:
                rec = SENDS[site]
                rec[0] += 1
                # receivers actually called for this sender (the old
                # len(self.receivers) counted every connection)
                rec[1] += len(list(self.receivers_for(a[0] if a else None)))
                rec[2] += dt


blinker.Signal.send = _send

# EXPERIMENT (DIAG_FASTFANOUT=1): the four ViewManager signals deliver
# to the one receiver whose element shows the workpiece, instead of to
# every WorkPieceElement (each of which filters by uid itself). Not a
# product change: it tells how much of the action is that fan-out.
if os.environ.get("DIAG_FASTFANOUT") == "1":
    _vm_init = ViewManager.__init__

    class _Routed:
        def __init__(self, sig, uid_of):
            self.sig, self.uid_of = sig, uid_of
            self.n = -1
            self.by_uid, self.rest = {}, []
            self._orig = sig.send

        def _index(self, sender):
            by, rest = collections.defaultdict(list), []
            for r in list(self.sig.receivers_for(sender)):
                data = getattr(getattr(r, "__self__", None), "data", None)
                uid = getattr(data, "uid", None)
                (by[uid] if uid else rest).append(r)
            self.by_uid, self.rest, self.n = by, rest, len(self.sig.receivers)

        def send(self, sender=None, /, **kw):
            if self.n != len(self.sig.receivers):
                self._index(sender)
            try:
                uid = self.uid_of(kw)
            except KeyError:
                return self._orig(sender, **kw)
            out = []
            for r in (*self.by_uid.get(uid, ()), *self.rest):
                out.append((r, r(sender, **kw)))
            return out

    def _route(vm):
        for name, uid_of in (
            ("source_artifact_ready", lambda kw: kw["workpiece"].uid),
            ("view_artifact_created", lambda kw: kw["workpiece_uid"]),
            ("view_artifact_updated", lambda kw: kw["workpiece_uid"]),
            ("generation_finished", lambda kw: kw["workpiece_uid"]),
        ):
            sig = getattr(vm, name)
            sig.send = _Routed(sig, uid_of).send


# layout: main-thread strategy construction and the argument pickle
from swiftcut.doceditor.layout import nest  # noqa: E402

patch(nest.NestLayoutStrategy, "__init__", "NestLayoutStrategy.__init__")
patch(nest.NestLayoutStrategy, "_outlines", "NestLayoutStrategy._outlines")
patch(nest.NestLayoutStrategy, "_positions", "NestLayoutStrategy._positions")
patch(nest.NestLayoutStrategy, "changed", "NestLayoutStrategy.changed")
patch(nest.NestLayoutStrategy, "deltas", "NestLayoutStrategy.deltas")
_orig_args = nest.NestLayoutStrategy.arrange_args


def _arrange_args(self):
    args = _orig_args(self)
    if args is not None:
        pieces, obstacles = args[0], args[1]
        EXTRA["layout_pieces"] = len(pieces)
        EXTRA["layout_obstacles_initial"] = len(obstacles)
        n = len(pieces)
        with open(DIAG / f"layout_args_{n}.pkl", "wb") as f:
            pickle.dump(args, f)
    return args


nest.NestLayoutStrategy.arrange_args = _arrange_args
from swiftcut.doceditor import layout_cmd  # noqa: E402

patch(layout_cmd.LayoutCmd, "_apply_deltas", "LayoutCmd._apply_deltas")
patch(layout_cmd.LayoutCmd, "_units", "LayoutCmd._units")
patch(layout_cmd.LayoutCmd, "layout_pixel_perfect", "LayoutCmd.layout_pixel_perfect")

# ---- optional cProfile of the main-thread _reattach callbacks, and of
# ---- the rebuild worker (DIAG_CPROFILE=1; 3.12+ cProfile is
# ---- interpreter-wide, so the worker's profile also sees other threads
import cProfile  # noqa: E402
import io  # noqa: E402
import pstats  # noqa: E402

PROFILES = {}
if os.environ.get("DIAG_CPROFILE") == "1":
    _re = IntentController.__dict__["_reattach"]

    def _reattach_prof(self, key, item, output):
        pr = PROFILES.setdefault("reattach", cProfile.Profile())
        pr.enable()
        try:
            return _re.__wrapped__(self, key, item, output)
        finally:
            pr.disable()

    _reattach_prof.__wrapped__ = _re.__wrapped__
    IntentController._reattach = _reattach_prof


def profile_text(name, top=40, tag=''):
    pr = PROFILES.pop(name, None)
    if pr is None:
        return None
    pr.dump_stats(str(DIAG / f"prof_{name}{tag}.pstats"))
    out = io.StringIO()
    ps = pstats.Stats(pr, stream=out)
    ps.sort_stats("cumulative").print_stats(top)
    out.write("\n--- by tottime ---\n")
    ps.sort_stats("tottime").print_stats(25)
    return out.getvalue()


# --------------------------------------------------------- sampler


#: Leaf frames of a thread that is waiting, not working.
IDLE_LEAVES = {
    "thread.py:_worker",
    "threading.py:wait",
    "threading.py:_wait_for_tstate_lock",
    "queue.py:get",
    "selectors.py:select",
    "selector_events.py:_read_from_self",
    "base_events.py:_run_once",
    "connection.py:_poll",
    "connection.py:recv",
    "pool.py:_handle_results",
    "pool.py:_handle_tasks",
    "pool.py:_worker",
    "time:sleep",
    "ui_scaling.py:wait_settled",
    "uiperf.py:on_main",
    "diag_t4.py:run",
}


class Sampler(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.stop_flag = threading.Event()
        self.leaf = collections.defaultdict(collections.Counter)
        self.incl = collections.defaultdict(collections.Counter)
        self.samples = collections.Counter()
        self.main_id = threading.main_thread().ident

    def run(self):
        me = threading.get_ident()
        names = {}
        while not self.stop_flag.is_set():
            names = {t.ident: t.name for t in threading.enumerate()}
            for tid, frame in sys._current_frames().items():
                if tid == me:
                    continue
                co0 = frame.f_code
                leaf0 = f"{co0.co_filename.split('/')[-1]}:{co0.co_name}"
                if tid != self.main_id and leaf0 in IDLE_LEAVES:
                    continue
                tname = "MAIN" if tid == self.main_id else names.get(tid, "?")
                if tname.startswith(("ThreadPool", "asyncio")):
                    tname = tname.rsplit("_", 1)[0]
                self.samples[tname] += 1
                seen = set()
                f = frame
                first = True
                while f is not None:
                    co = f.f_code
                    short = "/".join(co.co_filename.split("/")[-2:])
                    label = f"{short}:{co.co_name}:{co.co_firstlineno}"
                    if first:
                        self.leaf[tname][f"{short}:{co.co_name}:{f.f_lineno}"] += 1
                        first = False
                    if label not in seen:
                        seen.add(label)
                        self.incl[tname][label] += 1
                    f = f.f_back
            time.sleep(SAMPLE_S)

    def snapshot(self, top=25):
        out = {}
        for tname, total in self.samples.items():
            if total < 20:
                continue
            out[tname] = {
                "samples": total,
                "inclusive": self.incl[tname].most_common(top),
                "leaf": self.leaf[tname].most_common(10),
            }
        return out


# --------------------------------------------------------- run
# ui_scaling.py is executed here with its `action` wrapped.

src = (HERE.parent / "ui_scaling.py").read_text(encoding="utf-8")
assert src.rstrip().endswith("uiperf.run(main)")
src = src.rstrip()[: -len("uiperf.run(main)")]
ns = {"__name__": "ui_scaling_diag", "__file__": str(HERE.parent / "ui_scaling.py")}
exec(compile(src, str(HERE.parent / "ui_scaling.py"), "exec"), ns)  # noqa: S102
import uiperf  # noqa: E402

orig_action = ns["action"]
DIAGOUT = {}


def action(name, fn, always=False):
    ONLY = ns["ONLY"]
    if ONLY and name not in ONLY and not always:
        return
    with lock:
        COUNTS.clear()
        EXTRA.clear()
        SENDS.clear()
        ALLWP_CALLERS.clear()
    sampler = Sampler()
    sampler.start()
    t0 = time.perf_counter()
    orig_action(name, fn, always)
    sampler.stop_flag.set()
    sampler.join()
    with lock:
        DIAGOUT[name] = {
            "wall_s": time.perf_counter() - t0,
            "counts": {
                k: {"n": v[0], "wall_s": round(v[1], 4), "cpu_s": round(v[2], 4)}
                for k, v in sorted(COUNTS.items())
            },
            "extra": dict(EXTRA),
            "all_workpieces_callers": {
                k: {"calls": v[0], "wall_s": round(v[1], 4)}
                for k, v in sorted(ALLWP_CALLERS.items(), key=lambda kv: -kv[1][1])
            },
            "main_thread_sends": {
                k: {"calls": v[0], "receivers_total": v[1], "wall_s": round(v[2], 4)}
                for k, v in sorted(SENDS.items(), key=lambda kv: -kv[1][2])[:15]
            },
            "samples": sampler.snapshot(),
            "record": ns["results"]["actions"].get(name),
        }
    (DIAG / "diag.json").write_text(json.dumps(DIAGOUT, indent=1))
    for pname in list(PROFILES):
        txt = profile_text(pname, tag='_' + name)
        if txt:
            (DIAG / f"prof_{pname}_{name}.txt").write_text(txt)


ns["action"] = action
if os.environ.get("DIAG_FASTFANOUT") == "1":
    # the uiscript runs after the app is up: route the live instance
    uiperf.on_main(lambda: _route(uiperf.win.doc_editor.view_manager))
uiperf.run(ns["main"])
