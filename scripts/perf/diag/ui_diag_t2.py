"""uiscript (diagnosis T2): layer / structure actions with counters.

Reuses ui_scaling.py's plumbing (its source up to ``def main``), imports
the fixture, then runs the layer and structure actions of the baseline
in the same order. $DIAG_MODE:
    plain  wall timers around the self-called methods the diagnosis
           suspects (no profiler), call counts, row counts.
    prof   cProfile on the main thread for the whole action (handler
           plus everything that runs until the app is quiet again);
           one .prof per action in $DIAG_DIR.
$DIAG_ACTIONS: comma list, default all of them.
Nothing in swiftcut/ is changed: everything is a monkeypatch made here.
"""

import cProfile
import os
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

_src = (HERE.parent / "ui_scaling.py").read_text(encoding="utf-8")
_src = _src.split("\ndef main():")[0]
exec(compile(_src, str(HERE.parent / "ui_scaling.py"), "exec"), globals())

MODE = os.environ.get("DIAG_MODE", "plain")
DIAG_DIR = Path(os.environ["DIAG_DIR"])
WANT = {a for a in os.environ.get("DIAG_ACTIONS", "").split(",") if a}

STATS = defaultdict(lambda: [0, 0.0])  # name -> [calls, seconds]


def timed(cls, attr, label=None, reentrant=False):
    orig = getattr(cls, attr)
    label = label or f"{cls.__name__}.{attr}"
    depth = [0]

    def wrapper(*a, **k):
        STATS[label][0] += 1
        if depth[0] and not reentrant:
            return orig(*a, **k)
        depth[0] += 1
        t = time.perf_counter()
        try:
            return orig(*a, **k)
        finally:
            STATS[label][1] += time.perf_counter() - t
            depth[0] -= 1

    wrapper.__wrapped__ = orig
    setattr(cls, attr, wrapper)


def counted(cls, attr, label=None):
    orig = getattr(cls, attr)
    label = label or f"{cls.__name__}.{attr}"

    def wrapper(*a, **k):
        STATS[label][0] += 1
        return orig(*a, **k)

    setattr(cls, attr, wrapper)


def install_plain():
    from swiftcut.core import item as item_mod
    from swiftcut.core.doc import Doc
    from swiftcut.core.item_group import ItemGroups
    from swiftcut.core.undo.history import HistoryManager
    from swiftcut.pipeline.intent_controller import IntentController
    from swiftcut.ui_gtk.canvas.canvas import Canvas
    from swiftcut.ui_gtk.canvas2d.elements.layer import LayerElement
    from swiftcut.ui_gtk.canvas2d.surface import WorkSurface
    from swiftcut.ui_gtk.doceditor.group_row import GroupRow
    from swiftcut.ui_gtk.doceditor.groups_column import GroupsColumn
    from swiftcut.ui_gtk.doceditor.layer_column import LayerColumn
    from swiftcut.ui_gtk.doceditor.workpiece_row import WorkpieceRow

    timed(LayerColumn, "_rebuild_workpiece_list")
    timed(LayerColumn, "update_row_selection")
    timed(item_mod.DocItem, "_recalculate_natural_size")
    timed(GroupsColumn, "_rebuild")
    timed(ItemGroups, "_content")
    timed(WorkSurface, "update_from_doc")
    timed(win.__class__, "on_doc_changed")
    timed(win.__class__, "on_history_changed")
    counted(WorkpieceRow, "__init__", "WorkpieceRow.__init__ (rows)")
    counted(GroupRow, "__init__", "GroupRow.__init__ (rows)")
    counted(Canvas, "queue_draw")
    counted(IntentController, "_schedule_rebuild")
    counted(IntentController, "_rebuild")
    counted(HistoryManager, "execute")
    counted(HistoryManager, "add")
    counted(item_mod.DocItem, "_send_bubbled")
    counted(Doc, "send_bubbled")
    counted(item_mod._RevisionSignal, "send", "_RevisionSignal.send")
    # LayerElement.sync_with_model is connected as a bound method at
    # construction; it is counted by wrapping the signal fan-out below.
    counted(LayerElement, "_drop_from_selection")
    # Counts per kind of emission on a layer or a work piece.
    orig_send = item_mod._RevisionSignal.send

    def send(self, sender=None, **kw):
        owner = self._owner_ref()
        kind = (
            "updated"
            if owner is not None and self is owner.updated
            else "transform_changed"
        )
        STATS[f"emit {type(owner).__name__}.{kind}"][0] += 1
        return orig_send(self, sender, **kw)

    item_mod._RevisionSignal.send = send
    from blinker import Signal

    orig_ssend = Signal.send

    def ssend(self, *a, **k):
        STATS["blinker.Signal.send (all)"][0] += 1
        n = len(self.receivers)
        if n < 100:
            return orig_ssend(self, *a, **k)
        # A signal with a receiver per work piece: the fan-out's time.
        first = next(iter(self.receivers.values()), None)
        try:
            import weakref as _wr
            ref = first() if isinstance(first, _wr.ref) else first
            name = getattr(ref, "__qualname__", None) or getattr(
                getattr(ref, "__func__", None), "__qualname__", "?"
            )
        except Exception:  # noqa: BLE001
            name = "?"
        label = f"fanout {name} (~{n // 100 * 100}+ receivers)"
        t = time.perf_counter()
        try:
            return orig_ssend(self, *a, **k)
        finally:
            STATS[label][0] += 1
            STATS[label][1] += time.perf_counter() - t

    Signal.send = ssend
    # The layer's bubbled signals by name.
    orig_sb = item_mod.DocItem._send_bubbled

    def send_bubbled(self, signal, **kw):
        for nm in ("descendant_added", "descendant_removed",
                   "descendant_updated", "descendant_transform_changed"):
            if signal is getattr(self, nm):
                STATS[f"bubbled {type(self).__name__}.{nm}"][0] += 1
        return orig_sb(self, signal, **kw)

    item_mod.DocItem._send_bubbled = send_bubbled
    # sync_with_model per signal: count the fan-out's receivers by
    # wrapping the instances' bound handlers is not possible; use the
    # element's own work instead.
    orig_sync = LayerElement.sync_with_model
    LayerElement.sync_with_model = orig_sync  # profiler pass counts it


def install_extra():
    """Counters for the view path and the frames (plain mode)."""
    from swiftcut.core.doc import Doc
    from swiftcut.core.layer import Layer
    from swiftcut.pipeline.intent_controller import IntentController
    from swiftcut.pipeline.view import view_manager as vm
    from swiftcut.ui_gtk.canvas.canvas import Canvas

    # Doc.all_workpieces is a property: wrap its getter.
    prop = Doc.all_workpieces
    getter = prop.fget

    def g(self):
        STATS["Doc.all_workpieces (getter)"][0] += 1
        t = time.perf_counter()
        try:
            return getter(self)
        finally:
            STATS["Doc.all_workpieces (getter)"][1] += time.perf_counter() - t

    Doc.all_workpieces = property(g)

    orig_same = vm.ViewManager._handles_represent_same_artifact

    def same(self, a, b):
        r = orig_same(self, a, b)
        STATS[f"view: same_artifact={r}"][0] += 1
        return r

    vm.ViewManager._handles_represent_same_artifact = same

    orig_render = vm.render_workpiece_view_in_process

    def render(*a, **k):
        t = time.perf_counter()
        try:
            return orig_render(*a, **k)
        finally:
            STATS["view: render_workpiece_view_in_process (thread)"][0] += 1
            STATS["view: render_workpiece_view_in_process (thread)"][1] += (
                time.perf_counter() - t
            )

    vm.render_workpiece_view_in_process = render

    orig_re = IntentController._reattach

    seen = {}

    def reattach(self, key, item, output):
        STATS[f"intent: _reattach {key.split(':')[0]}"][0] += 1
        if key.startswith("workpiece:"):
            prev = seen.get(key)
            same = prev is not None and prev is output
            same_ops = (
                prev is not None
                and getattr(prev, "ops", 1) is getattr(output, "ops", 2)
            )
            STATS[f"intent: wp output same object={same}"][0] += 1
            STATS[f"intent: wp output.ops same object={same_ops}"][0] += 1
            seen[key] = output
        t = time.perf_counter()
        try:
            return orig_re(self, key, item, output)
        finally:
            STATS[f"intent: _reattach {key.split(':')[0]}"][1] += (
                time.perf_counter() - t
            )

    IntentController._reattach = reattach

    import logging

    orig_handle = logging.Logger.handle
    main_ident = threading.main_thread().ident

    def handle(self, record):
        if threading.get_ident() != main_ident:
            return orig_handle(self, record)
        t = time.perf_counter()
        try:
            return orig_handle(self, record)
        finally:
            STATS["logging.Logger.handle (main thread records)"][0] += 1
            STATS["logging.Logger.handle (main thread records)"][1] += (
                time.perf_counter() - t
            )

    logging.Logger.handle = handle

    # What changed between passes: the node's version token (a SHA-1 of
    # geometry revision, step params and transformer params).
    tokens = {}
    orig_refresh = IntentController._refresh_key_to_item_map

    def refresh(self, nodes):
        changed = same = new = 0
        for n in nodes:
            if not n.key.startswith("workpiece:"):
                continue
            prev = tokens.get(n.key)
            tok = getattr(n, "version_token", None)
            if prev is None:
                new += 1
            elif prev == tok:
                same += 1
            else:
                changed += 1
            tokens[n.key] = tok
        STATS["nodes: wp version_token changed vs last pass"][0] += changed
        STATS["nodes: wp version_token same as last pass"][0] += same
        STATS["nodes: wp not seen in an earlier pass"][0] += new
        return orig_refresh(self, nodes)

    IntentController._refresh_key_to_item_map = refresh

    mw = win.__class__
    timed(mw, "_update_actions_and_ui", "MainWindow._update_actions_and_ui")
    timed(mw, "_update_gcode_preview", "MainWindow._update_gcode_preview")
    timed(IntentController, "_update_rebuild_progress")
    timed(mw, "_update_status_message", "MainWindow._update_status_message")

    # tasks_updated: time of the whole send (progress bar, status).
    from swiftcut.shared.tasker import task_mgr as _tm

    orig_tu = _tm.tasks_updated.send

    def tu(*a, **k):
        t = time.perf_counter()
        try:
            return orig_tu(*a, **k)
        finally:
            STATS["task_mgr.tasks_updated.send"][0] += 1
            STATS["task_mgr.tasks_updated.send"][1] += time.perf_counter() - t

    _tm.tasks_updated.send = tu

    # sync_with_model: count what reaches a layer (the element's handler
    # is one receiver of each of these three signals).
    for layer in editor.doc.layers:
        for nm in ("updated", "descendant_added", "descendant_removed"):
            sig = getattr(layer, nm)
            sig.connect(
                lambda *a, _nm=nm, **k: STATS[f"layer.{_nm} reached receivers"].__setitem__(0, STATS[f"layer.{_nm} reached receivers"][0] + 1),
                weak=False,
            )

    orig_qd = Canvas.queue_draw

    def qd(self):
        f = sys._getframe(1)
        STATS[f"queue_draw from {Path(f.f_code.co_filename).name}:{f.f_code.co_name}"][0] += 1
        return orig_qd(self)

    Canvas.queue_draw = qd


FRAMES_ST = {"n": 0, "sum": 0.0, "t0": None, "max": 0.0}


def frame_hook(clock):
    def before(_c):
        FRAMES_ST["t0"] = time.perf_counter()

    def after(_c):
        if FRAMES_ST["t0"] is not None:
            d = time.perf_counter() - FRAMES_ST["t0"]
            FRAMES_ST["n"] += 1
            FRAMES_ST["sum"] += d
            FRAMES_ST["max"] = max(FRAMES_ST["max"], d)
            FRAMES_ST["t0"] = None

    clock.connect("before-paint", before)
    clock.connect("after-paint", after)


CUR = {"name": None}
_timed_main_orig = timed_main


def timed_main(fn):  # noqa: F811 - the call mode profiles each handler
    if MODE != "call":
        return _timed_main_orig(fn)

    def run():
        prof = cProfile.Profile()
        t = time.perf_counter()
        prof.enable()
        try:
            value = fn()
        finally:
            prof.disable()
        ms = (time.perf_counter() - t) * 1000
        prof.dump_stats(str(DIAG_DIR / f"{CUR['name']}.call.prof"))
        return value, ms

    return on_main(run)


def install_skip_reattach():
    """
    Experiment (an upper bound, not a fix): a work piece's output is
    reattached once; later passes for the same key are dropped, as if
    the pipeline knew they were unchanged.
    """
    from swiftcut.pipeline.intent_controller import IntentController

    orig = IntentController._reattach
    seen = set()

    def reattach(self, key, item, output):
        if key.startswith("workpiece:"):
            if key in seen:
                STATS["EXPERIMENT skipped workpiece reattach"][0] += 1
                return
            seen.add(key)
        return orig(self, key, item, output)

    IntentController._reattach = reattach


def install_throttle(interval_ms):
    """Experiment: at most one Canvas.queue_draw per interval."""
    from gi.repository import GLib
    from swiftcut.ui_gtk.canvas.canvas import Canvas

    orig = Canvas.queue_draw
    st = {"last": 0.0, "pending": False}

    def qd(self):
        now = time.monotonic()
        if (now - st["last"]) * 1000 >= interval_ms:
            st["last"] = now
            orig(self)
        elif not st["pending"]:
            st["pending"] = True

            def fire():
                st["pending"] = False
                st["last"] = time.monotonic()
                orig(self)
                return False

            GLib.timeout_add(
                int(interval_ms - (now - st["last"]) * 1000) + 1, fire
            )

    Canvas.queue_draw = qd


def reset_stats():
    FRAMES_ST.update(n=0, sum=0.0, max=0.0)
    STATS.clear()


def dump_stats(rec):
    rec["diag"] = {k: {"calls": v[0], "ms": round(v[1] * 1000, 1)}
                   for k, v in sorted(STATS.items())}


_orig_action = action
DIAG = {}
TICK = os.sysconf("SC_CLK_TCK")


def thread_cpu():
    out = {}
    base = Path("/proc/self/task")
    for t in base.iterdir():
        try:
            st = (t / "stat").read_text()
            comm = st[st.index("(") + 1 : st.rindex(")")]
            f = st[st.rindex(")") + 2 :].split()
            out[int(t.name)] = (comm, (int(f[11]) + int(f[12])) / TICK)
        except (OSError, ValueError):
            pass
    return out


class Sampler(threading.Thread):
    """Every 100 ms: per-thread CPU, worker-process CPU, tasks, state."""

    def __init__(self):
        super().__init__(daemon=True)
        self.rows = []
        self.stop = threading.Event()

    def run(self):
        t0 = time.perf_counter()
        pid = os.getpid()
        while not self.stop.is_set():
            tree = procstat.sample_tree(pid)
            workers = sum(
                (v.get("cpu_s") or 0) for k, v in tree.items() if k != pid
            )
            tasks = on_main_nowait(
                lambda: (
                    [str(getattr(t, "key", t))[:40] for t in task_mgr],
                    bool(editor.is_processing),
                )
            )
            self.rows.append(
                (time.perf_counter() - t0, thread_cpu(), workers, tasks)
            )
            self.stop.wait(0.1)


def on_main_nowait(fn):
    # Tasks are read under the task manager's own lock from here, not
    # the main thread, so a busy main loop does not block the sampler.
    try:
        return (
            [str(getattr(t, "key", t))[:40] for t in task_mgr],
            None,
        )
    except Exception as e:  # noqa: BLE001
        return ([f"err {e}"], None)


class StackSampler(threading.Thread):
    """Main-thread stack sampler (sys._current_frames, every ~3 ms).

    cProfile on Python 3.14 uses sys.monitoring, which sees every
    thread; this sees only the main thread and costs almost nothing.
    Collapsed stacks (outermost first) are counted.
    """

    def __init__(self, main_tid):
        super().__init__(daemon=True)
        self.tid = main_tid
        self.tid_native = os.getpid()  # the main thread's tid is the pid
        self.stacks = defaultdict(int)
        self.episodes = []
        self.stalled = defaultdict(int)  # stacks seen while the loop was blocked
        self.stop = threading.Event()
        self.n = 0

    def run(self):
        while not self.stop.is_set():
            fr = sys._current_frames().get(self.tid)
            if fr is not None:
                st = []
                while fr is not None:
                    c = fr.f_code
                    st.append(f"{os.path.relpath(c.co_filename, '/home/dev/projects/.worktrees/swiftcut/perf-shapes') if 'swiftcut' in c.co_filename else Path(c.co_filename).name}:{c.co_firstlineno}:{c.co_name}")
                    fr = fr.f_back
                key = ";".join(reversed(st))
                self.stacks[key] += 1
                self.n += 1
                ticks = watchdog.ticks
                if ticks and time.perf_counter() - ticks[-1] > 0.15:
                    try:
                        base = f"/proc/self/task/{self.tid_native}"
                        stt = Path(base, "stat").read_text()
                        state = stt[stt.rindex(")") + 2]
                        wchan = Path(base, "wchan").read_text()
                    except OSError:
                        state, wchan = "?", "?"
                    key2 = f"[state={state} wchan={wchan}] " + key
                    self.stalled[key2] += 1
                    self.episodes.append((time.perf_counter(), key2))
            time.sleep(0.003)


def summarize(rows):
    """Per-thread CPU seconds over the window and a 1 s-bin timeline."""
    if len(rows) < 2:
        return {}
    first, last = rows[0][1], rows[-1][1]
    threads = {}
    for tid, (comm, cpu) in last.items():
        d = cpu - first.get(tid, (comm, 0.0))[1]
        if d > 0.05:
            threads[f"{comm}:{tid}{'(main)' if tid == os.getpid() else ''}"] = round(d, 2)
    bins = []
    step = 10
    for i in range(0, len(rows) - 1, step):
        a, b = rows[i], rows[min(i + step, len(rows) - 1)]
        dt = b[0] - a[0] or 1e-9
        main = (b[1].get(os.getpid(), ("", 0))[1]
                - a[1].get(os.getpid(), ("", 0))[1]) / dt
        allthr = (sum(v[1] for v in b[1].values())
                  - sum(v[1] for v in a[1].values())) / dt
        bins.append({
            "t": round(a[0], 1),
            "main": round(main, 2),
            "app_threads": round(allthr, 2),
            "workers": round((b[2] - a[2]) / dt, 2),
            "tasks": sorted({k for r in rows[i : i + step] for k in r[3][0]})[:4],
        })
    return {
        "thread_cpu_s": threads,
        "workers_cpu_s": round(rows[-1][2] - rows[0][2], 2),
        "timeline_1s": bins,
    }


def diag_action(name, fn, **kw):
    if WANT and name not in WANT:
        # Still run state-changing actions? No: caller orders them.
        pass
    reset_stats()
    CUR["name"] = name
    prof = None
    stk = None
    if MODE == "prof":
        stk = StackSampler(on_main(threading.get_ident))
        stk.start()
    elif MODE != "call":
        sampler = Sampler()
        sampler.start()
    _orig_action(name, fn, **kw)
    if stk is not None:
        stk.stop.set()
        stk.join()
        (DIAG_DIR / f"{name}.stacks.json").write_text(
            json.dumps(
                {
                    "samples": stk.n,
                    "stacks": stk.stacks,
                    "stalled": stk.stalled,
                    "episodes": stk.episodes,
                }
            )
        )
    elif MODE != "call":
        sampler.stop.set()
        sampler.join()
        results["actions"][name]["threads"] = summarize(sampler.rows)
    rec = results["actions"][name]
    dump_stats(rec)
    rec["frames"] = {"n": FRAMES_ST["n"], "paint_s": round(FRAMES_ST["sum"], 2),
                     "max_ms": round(FRAMES_ST["max"] * 1000, 1)}
    flush()
    print(f"[diag n={N} {MODE}] {name}: settled={rec.get('settled_ms')}"
          f" stall={rec.get('stall_ms')} call={rec.get('call_ms')}"
          f" diag={json.dumps(rec['diag'])[:1500]}", flush=True)


def main():
    global watchdog
    uiperf.settle(extra_s=1.0)
    watchdog = Watchdog()
    setup_machine()
    uiperf.settle(extra_s=0.5)
    action("import", import_scene(), always=True)
    results["structure"] = build_structure()
    settle_quietly()
    on_main(lambda: surface.set_zoom(1.0))
    settle_quietly()
    on_main(install_plain)
    if os.environ.get("DIAG_SKIP_REATTACH"):
        on_main(install_skip_reattach)
    if os.environ.get("DIAG_THROTTLE_MS"):
        on_main(install_throttle, float(os.environ["DIAG_THROTTLE_MS"]))
    if MODE == "plain":
        on_main(install_extra)
        on_main(lambda: frame_hook(surface.get_frame_clock()))
    mark = history_depth()
    select_everything()
    deselect()
    fit()

    if os.environ.get("DIAG_PRIME"):
        # Two passes before the first measured one, so that the version
        # tokens of the pass before it are known.
        layer = on_main(lambda: editor.doc.layers[-1])
        for vis in (False, True):
            on_main(lambda v=vis: editor.layer.set_layer_visibility(layer, v))
            settle_quietly()
        restore(mark)
    diag_action("layer_step_change", change_layer_step())
    restore(mark)
    diag_action("layer_hide", set_visibility(False))
    diag_action("layer_show", set_visibility(True))
    restore(mark)

    select_everything()
    diag_action("group_all", action_call("group"))
    diag_action("ungroup_all", action_call("ungroup"))
    restore(mark)
    deselect()

    select_everything()
    diag_action("delete_all", action_call("remove"))
    diag_action("undo_delete", action_call("undo"))
    diag_action("redo_delete", action_call("redo"))
    restore(mark)


uiperf.run(main)
