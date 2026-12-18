"""uiscript (diagnosis T3): import / paste_100 / array_5x5 / save+load of
an N-shape document, with call counters and an optional cProfile.

Env: PERF_SCENE, PERF_N, PERF_OUT (JSON), PERF_PROFILE=1 (cProfile of
the whole process from the start of each action until it settled; the
.prof files go to $PERF_PROF_DIR), PERF_ACTION_TIMEOUT_S.

Instrumentation is monkeypatching inside this file only: no app code
is changed. Counters: calls and cumulative seconds of the outermost
call (so recursion is not double counted).
"""

import cProfile
import json
import mimetypes
import os
import sys
import tempfile
import threading
import time
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import scaling_fixture as fixture  # noqa: E402
import uiperf  # noqa: E402
from gi.repository import GLib  # noqa: E402
from uiperf import on_main, win  # noqa: E402

from swiftcut.core.item_group import ItemGroup  # noqa: E402
from swiftcut.core.vectorization_spec import PassthroughSpec  # noqa: E402
from swiftcut.doceditor.array import (  # noqa: E402
    ArrayMode,
    ArrayParams,
    GridArrayParams,
)
from swiftcut.shared.tasker import task_mgr  # noqa: E402

SCENE = Path(os.environ["PERF_SCENE"])
N = int(os.environ["PERF_N"])
OUT = Path(os.environ["PERF_OUT"])
PROFILE = os.environ.get("PERF_PROFILE") == "1"
YAPPI = os.environ.get("PERF_YAPPI") == "1"
if YAPPI:
    import yappi
PROF_DIR = Path(os.environ.get("PERF_PROF_DIR", str(OUT.parent)))
TIMEOUT_S = float(os.environ.get("PERF_ACTION_TIMEOUT_S", "300"))
ONLY = {a for a in os.environ.get("PERF_ACTIONS", "").split(",") if a}
uiperf.PRIORITY = GLib.PRIORITY_DEFAULT

editor = win.doc_editor
surface = win.surface
results = {"n": N, "actions": {}}

# ------------------------------------------------------------ counters
REATTACH_T = []
AFTER_PAINT_T = []
STATS = defaultdict(lambda: [0, 0.0, 0.0])  # label -> [calls, wall s, cpu s]
_depth = defaultdict(int)  # (thread, label) -> depth
_main_ident = threading.main_thread().ident


def wrap(owner, name, label=None, prop=False):
    label = label or f"{getattr(owner, '__name__', owner)}.{name}"
    raw = owner.__dict__[name]
    is_cm = isinstance(raw, classmethod)
    fn = raw.fget if prop else (raw.__func__ if is_cm else raw)

    def wrapper(*a, **kw):
        key = label
        top = _depth[key] == 0
        _depth[key] += 1
        t = time.perf_counter()
        c = time.thread_time()
        try:
            return fn(*a, **kw)
        finally:
            _depth[key] -= 1
            STATS[key][0] += 1
            if top:
                STATS[key][1] += time.perf_counter() - t
                STATS[key][2] += time.thread_time() - c

    wrapper.__name__ = fn.__name__
    setattr(
        owner, name,
        property(wrapper) if prop else (classmethod(wrapper) if is_cm else wrapper),
    )


def count(owner, name, label=None, prop=False):
    """Call counter only (no clock): for the hottest, tiniest calls."""
    label = label or f"{getattr(owner, '__name__', owner)}.{name}"
    raw = owner.__dict__[name]
    fn = raw.fget if prop else raw

    def wrapper(*a, **kw):
        STATS[label][0] += 1
        return fn(*a, **kw)

    wrapper.__name__ = fn.__name__
    setattr(owner, name, property(wrapper) if prop else wrapper)


def install():
    from swiftcut.core.doc import Doc
    from swiftcut.core.item import DocItem
    from swiftcut.core.layer import Layer
    from swiftcut.pipeline import intent_controller as ic
    from swiftcut.pipeline.view.view_manager import ViewManager
    from swiftcut.ui_gtk.canvas2d.elements.workpiece import WorkPieceElement
    from swiftcut.ui_gtk.doceditor import layer_column as lc

    for n in ("add_child", "remove_child", "add_children",
              "_recalculate_natural_size"):
        wrap(DocItem, n)
    count(DocItem, "get_descendants")
    wrap(Doc, "all_workpieces", prop=True)
    count(Layer, "all_workpieces", prop=True)
    wrap(Doc, "from_dict")
    wrap(WorkPieceElement, "__init__", "WorkPieceElement.__init__")
    for n in ("_on_view_artifact_created", "_on_view_artifact_updated",
              "_on_view_generation_finished", "_on_source_artifact_ready"):
        count(WorkPieceElement, n)
    for n in ("invalidate_and_rerender", "_on_transform_changed",
              "_on_model_content_changed"):
        wrap(WorkPieceElement, n)
    from swiftcut.pipeline.pipeline import Pipeline
    from swiftcut.ui_gtk import mainwindow as mw
    from swiftcut.ui_gtk.shared import progress_bar as pbm
    from swiftcut.pipeline import status_messages as sm
    from swiftcut.ui_gtk.doceditor import groups_column as gc

    from swiftcut.ui_gtk.canvas import canvas as cv
    from swiftcut.ui_gtk.canvas2d import surface as sf

    wrap(cv.Canvas, "draw_content", "Canvas.draw_content (canvas frame)")
    wrap(sf.WorkSurface, "_render_overlays")
    wrap(Pipeline, "_on_wp_output")
    wrap(Pipeline, "_on_job_encoded")
    wrap(ViewManager, "_on_render_complete")
    wrap(ViewManager, "_drain_pending_render_queue")
    wrap(ViewManager, "request_view_render")
    wrap(mw.MainWindow, "_on_tasks_changed_idle")
    wrap(mw.MainWindow, "_update_actions_and_ui")
    wrap(mw.MainWindow, "refresh_previews")
    wrap(mw.MainWindow, "_update_gcode_preview")
    wrap(pbm.ProgressBar if hasattr(pbm, "ProgressBar") else
         [v for v in vars(pbm).values()
          if isinstance(v, type) and "_on_tasks_updated" in v.__dict__][0],
         "_on_tasks_updated")
    wrap(ic.IntentController, "_update_rebuild_progress")
    wrap(gc.GroupsColumn if hasattr(gc, "GroupsColumn") else
         [v for v in vars(gc).values()
          if isinstance(v, type) and "_rebuild" in v.__dict__][0],
         "_rebuild")
    wrap(ViewManager, "on_workpiece_artifact_ready")
    wrap(ic.IntentController, "_on_completed")
    seen = {}
    orig_reattach = ic.IntentController._reattach

    def tracked(self, key, item, output):
        prev = seen.get(key)
        STATS["reattach: output is previous generation's"][0] += (
            prev is output
        )
        STATS["reattach: output is a new object"][0] += prev is not output
        if prev is not None and prev is not output:
            po, no = getattr(prev, "ops", None), getattr(output, "ops", None)
            STATS["reattach: new output but ops identical"][0] += (
                po is not None and po is no
            )
        seen[key] = output
        return orig_reattach(self, key, item, output)

    def timed_reattach(self, key, item, output):
        REATTACH_T.append(time.perf_counter())
        return tracked(self, key, item, output)

    ic.IntentController._reattach = timed_reattach
    wrap(ic.IntentController, "_reattach")
    wrap(ic.IntentController, "_rebuild")
    wrap(ic.IntentController, "_refresh_key_to_item_map")
    wrap(lc.LayerColumn, "_rebuild_workpiece_list")
    wrap(lc.LayerColumn, "_on_layer_structure_changed")
    wrap(lc.LayerColumn, "_on_layer_updated")
    wrap(lc.LayerColumn, "update_row_selection")
    wrap(lc.WorkpieceRow, "__init__", "WorkpieceRow.__init__")
    wrap(lc.GroupRow, "__init__", "GroupRow.__init__")


on_main(install)


def snap():
    return {k: list(v) for k, v in STATS.items()}


def diff(a, b):
    out = {}
    for k, (c, s, u) in b.items():
        c0, s0, u0 = a.get(k, (0, 0.0, 0.0))
        if c - c0:
            out[k] = {
                "calls": c - c0,
                "cum_s": round(s - s0, 4),
                "cpu_s": round(u - u0, 4),
            }
    return out


# -------------------------------------------------------------- plumbing
def flush():
    tmp = OUT.with_name(OUT.name + ".tmp")
    tmp.write_text(json.dumps(results), encoding="utf-8")
    os.replace(tmp, OUT)


class Busy:
    """Main-loop watchdog: gaps >= 50 ms between 5 ms ticks."""

    def __init__(self):
        self.ticks = []
        on_main(lambda: GLib.timeout_add(5, self._tick))

    def _tick(self):
        self.ticks.append(time.perf_counter())
        return GLib.SOURCE_CONTINUE

    def blocked_ms(self, start, end, min_gap=0.05):
        pts = [t for t in self.ticks if start <= t <= end]
        before = [t for t in self.ticks if t < start]
        if before:
            pts.insert(0, before[-1])
        tot = 0.0
        longest = 0.0
        for a, b in zip(pts, pts[1:]):
            if b - a >= min_gap:
                tot += b - a
            longest = max(longest, b - a)
        return tot * 1000, longest * 1000


def wait_settled(timeout_s=TIMEOUT_S):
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


def timed_main(fn):
    def run():
        t = time.perf_counter()
        v = fn()
        return v, (time.perf_counter() - t) * 1000

    return on_main(run)



# ------------------------------------------------------ main-thread sampler
SAMPLE = os.environ.get("PERF_SAMPLE") == "1"
SAMPLE_S = 0.002


def thread_ticks():
    """tid -> (name, utime+stime ticks) of every thread of the process."""
    out = {}
    for d in os.listdir("/proc/self/task"):
        try:
            with open(f"/proc/self/task/{d}/stat", encoding="ascii") as fh:
                raw = fh.read()
        except OSError:
            continue
        name = raw[raw.index("(") + 1 : raw.rindex(")")]
        rest = raw[raw.rindex(")") + 2 :].split()
        out[d] = (name, int(rest[11]) + int(rest[12]))
    return out


class Sampler:
    """
    Samples the main thread's Python stack every 2 ms. A sample is
    busy when the main thread's CPU clock advanced over the interval,
    else idle (blocked in the loop's poll). The folded stacks of busy
    samples go to a file; incl/self counts are summed per function.
    """

    def __init__(self):
        self.stop_ev = threading.Event()
        self.folded = defaultdict(int)
        self.idle = 0
        self.busy = 0
        self.th = threading.Thread(target=self._run, daemon=True)
        self.clk = time.pthread_getcpuclockid(_main_ident)

    def start(self):
        self.t0 = time.perf_counter()
        self.ticks0 = thread_ticks()
        self.cpu0 = time.process_time()
        self.main0 = time.clock_gettime(self.clk)
        self.th.start()

    def _run(self):
        last_cpu = time.clock_gettime(self.clk)
        last_t = time.perf_counter()
        me = threading.get_ident()
        while not self.stop_ev.is_set():
            time.sleep(SAMPLE_S)
            now = time.perf_counter()
            cpu = time.clock_gettime(self.clk)
            was_busy = (cpu - last_cpu) > 0.4 * (now - last_t)
            last_cpu, last_t = cpu, now
            frame = sys._current_frames().get(_main_ident)
            if not was_busy:
                self.idle += 1
                continue
            self.busy += 1
            stack = []
            f = frame
            while f is not None and len(stack) < 60:
                co = f.f_code
                stack.append(
                    f"{Path(co.co_filename).name}:{co.co_name}:{f.f_lineno}"
                )
                f = f.f_back
            stack.reverse()
            self.folded[";".join(stack)] += 1

    def stop(self, path):
        self.stop_ev.set()
        self.th.join()
        wall = time.perf_counter() - self.t0
        ticks1 = thread_ticks()
        hz = os.sysconf("SC_CLK_TCK")
        per = []
        for tid, (name, t) in ticks1.items():
            d = (t - self.ticks0.get(tid, (name, 0))[1]) / hz
            if d > 0.05:
                per.append((name, tid, round(d, 3)))
        per.sort(key=lambda x: -x[2])
        with open(path, "w", encoding="utf-8") as fh:
            for k, v in self.folded.items():
                fh.write(f"{k} {v}\n")
        return {
            "wall_s": round(wall, 3),
            "samples_busy": self.busy,
            "samples_idle": self.idle,
            "cpu_process_s": round(time.process_time() - self.cpu0, 3),
            "cpu_main_s": round(
                time.clock_gettime(self.clk) - self.main0, 3
            ),
            "threads_cpu_s": per[:10],
        }



class StallTracer:
    """
    Every 0.2 s, if the 5 ms watchdog has been silent for over 0.4 s,
    records the main thread's innermost 7 Python frames (that is what
    the long stalls are in). Counts per stack, per action.
    """

    def __init__(self, watchdog):
        self.wd = watchdog
        self.hits = defaultdict(int)
        self.stop_ev = threading.Event()
        self.tag = "setup"
        self.th = threading.Thread(target=self._run, daemon=True)
        self.th.start()

    def _run(self):
        while not self.stop_ev.wait(0.2):
            ticks = self.wd.ticks
            if not ticks:
                continue
            if time.perf_counter() - ticks[-1] > 0.4:
                f = sys._current_frames().get(_main_ident)
                st = []
                while f is not None and len(st) < 7:
                    co = f.f_code
                    st.append(f"{Path(co.co_filename).name}:{co.co_name}:{f.f_lineno}")
                    f = f.f_back
                self.hits[(self.tag, " < ".join(st))] += 1

    def dump(self):
        out = defaultdict(list)
        for (tag, st), n in sorted(self.hits.items(), key=lambda kv: -kv[1]):
            out[tag].append([n, st])
        return {k: v[:12] for k, v in out.items()}


class Frames:
    """Frame-clock phase times: update, layout, paint (ms, totals)."""

    def __init__(self):
        self.t = {}
        self.tot = defaultdict(float)
        self.maxes = []
        self.n = 0
        clock = on_main(win.get_frame_clock)
        self.clock = clock
        names = ("before-paint", "update", "layout", "paint", "after-paint")
        self.ids = on_main(
            lambda: [
                clock.connect(nm, self._mk(nm)) for nm in names
            ]
        )

    def _mk(self, nm):
        def cb(_c):
            now = time.perf_counter()
            if nm == "update":
                self.t["update"] = now
            elif nm == "layout":
                if "update" in self.t:
                    self.tot["update_s"] += now - self.t["update"]
                self.t["layout"] = now
            elif nm == "paint":
                if "layout" in self.t:
                    self.tot["layout_s"] += now - self.t["layout"]
                self.t["paint"] = now
            elif nm == "before-paint":
                self.t["before"] = now
            elif nm == "after-paint":
                if "paint" in self.t:
                    self.tot["paint_s"] += now - self.t["paint"]
                if "before" in self.t:
                    dt = now - self.t["before"]
                    self.tot["frame_total_s"] += dt
                    self.maxes.append(dt)
                    self.maxes.sort(reverse=True)
                    del self.maxes[5:]
                self.n += 1
                AFTER_PAINT_T.append(now)

        return cb

    def snap(self):
        return dict(self.tot, frames=self.n)

    def take_max(self):
        m, self.maxes = self.maxes, []
        return [round(x * 1000) for x in m]


frames_probe = None
tracer = None
prof = None
sampler = None


def action(name, fn):
    global prof, sampler
    if ONLY and name not in ONLY:
        return
    results["in_progress"] = {"action": name, "since": time.time()}
    tracer.tag = name
    results["stalls"] = tracer.dump()
    flush()
    s0 = snap()
    rec = {}
    if PROFILE:
        prof = cProfile.Profile()
        on_main(prof.enable)
    frames_probe.take_max()
    f0 = frames_probe.snap()
    if YAPPI:
        yappi.clear_stats()
        yappi.set_clock_type("cpu")
        yappi.start(builtins=True, profile_threads=True)
    if SAMPLE:
        sampler = Sampler()
        sampler.start()
    t0 = time.perf_counter()
    try:
        extra = fn()
        call_end = time.perf_counter()
        quiet = wait_settled()
        if quiet is False:
            rec["timeout_s"] = TIMEOUT_S
            quiet = time.perf_counter()
        rec["settled_ms"] = (quiet - t0) * 1000
        rec["call_ms_total"] = (call_end - t0) * 1000
        rec["main_blocked_ms"], rec["stall_ms"] = busy.blocked_ms(
            t0, max(quiet, call_end) + 0.25
        )
        rec.update(extra or {})
    except Exception as e:  # noqa: BLE001
        rec["error"] = f"{type(e).__name__}: {e}"[:300]
    if PROFILE and prof is not None:
        on_main(prof.disable)
        prof.dump_stats(str(PROF_DIR / f"{OUT.stem}-{name}.prof"))
    if YAPPI:
        yappi.stop()
        main_ctx = [t for t in yappi.get_thread_stats()
                    if t.tid == _main_ident]
        ctx = main_ctx[0].id if main_ctx else 0
        fs = yappi.get_func_stats(filter={"ctx_id": ctx})
        fs.save(str(PROF_DIR / f"{OUT.stem}-{name}.pstat"), type="pstat")
        rec["yappi_threads"] = [
            [t.name, t.tid, round(t.ttot, 3)] for t in yappi.get_thread_stats()
        ][:12]
    if SAMPLE and sampler is not None:
        rec["sampler"] = sampler.stop(str(PROF_DIR / f"{OUT.stem}-{name}.folded"))
    f1 = frames_probe.snap()
    rec["frames"] = {k: round(f1.get(k, 0) - f0.get(k, 0), 3) for k in f1}
    rec["frames"]["longest_frames_ms"] = frames_probe.take_max()
    ap = [t for t in AFTER_PAINT_T if t0 <= t]
    gaps = sorted(
        ((b - a, a, b) for a, b in zip(ap, ap[1:])), reverse=True
    )[:3]
    rec["longest_gaps_between_frames"] = [
        {
            "gap_s": round(g, 2),
            "reattach_calls_inside": sum(1 for t in REATTACH_T if a < t < b),
        }
        for g, a, b in gaps
    ]
    rec["counters"] = diff(s0, snap())
    rec["workpieces"] = on_main(lambda: len(editor.doc.all_workpieces))

    def receivers():
        import gc

        vm = editor.view_manager
        n0 = len(vm.generation_finished.receivers)
        gc.collect()
        return [n0, len(vm.generation_finished.receivers)]

    rec["vm_receivers_before_after_gc"] = on_main(receivers)
    results["actions"][name] = rec
    results["stalls"] = tracer.dump()
    results.pop("in_progress", None)
    flush()
    print(f"[t3 n={N}] {name}: settled={rec.get('settled_ms')}", flush=True)
    wait_settled()


# ----------------------------------------------------------- the scene
def setup_machine():
    def run():
        machine = editor.context.machine
        machine.driver_name = "RuidaDriver"
        machine.set_dialect_uid(None)
        machine.hydrate()

    on_main(run)


def build_structure():
    def run():
        doc = editor.doc
        _c, rows, _px, py = fixture.grid(N)

        def cell(wp):
            x, y = wp.pos
            w, h = wp.size
            row = int((y + h / 2 - fixture.MARGIN_MM) / py)
            return (min(max(row, 0), rows - 1), x + w / 2)

        ordered = sorted(doc.all_workpieces, key=cell)
        _l, groups = fixture.structure(N)
        made = [
            ItemGroup([ordered[i].uid for i in m if i < len(ordered)],
                      name=f"Group {k + 1}")
            for k, m in enumerate(groups)
        ]
        doc.item_groups.load([g.to_dict() for g in made])
        editor.history_manager.clear()

    on_main(run)


def import_scene():
    def go():
        def start():
            editor.file.load_file_from_path(
                SCENE, mimetypes.guess_type(SCENE)[0], PassthroughSpec(),
                None, True,
            )

        _r, ms = timed_main(start)
        return {"call_ms": ms}

    return go


def first_items(count):
    def get():
        items = []
        for layer in editor.doc.layers:
            items.extend(layer.get_content_items())
        return items[:count]

    return on_main(get)


def history_depth():
    return on_main(lambda: len(editor.history_manager.undo_stack))


def restore(mark):
    while history_depth() > mark:
        on_main(editor.history_manager.undo)
    wait_settled()


def copy_then_paste():
    items = first_items(100)
    on_main(surface.select_items, items)
    wait_settled()
    on_main(lambda: surface.copy_requested.send(surface, items=items))
    wait_settled()

    def paste():
        _r, ms = timed_main(lambda: surface.paste_requested.send(surface))
        return {"call_ms": ms}

    return paste


def array_run():
    members = first_items(20)
    group = on_main(editor.group.group_items, members)
    assert group is not None
    on_main(surface.select_items, members)
    wait_settled()
    params = ArrayParams(
        mode=ArrayMode.GRID,
        grid=GridArrayParams(rows=5, cols=5, col_spacing_mm=2.0,
                             row_spacing_mm=2.0),
    )

    def apply():
        created = editor.array.create_array(members, params)
        surface.select_items(list(members) + created)
        return len(created)

    def run():
        created, ms = timed_main(apply)
        return {"created": created, "call_ms": ms}

    return run



def micro():
    """
    Uninstrumented micro-costs at this N, on the settled document:
    one walk of all workpieces, the ViewManager's existence scan, the
    fan-out of one ViewManager signal to every element (none matches),
    and the model's add_child loop against add_children on a scratch
    layer.
    """
    from swiftcut.core.layer import Layer

    out = {}

    def best(fn, reps=5):
        ts = []
        for _ in range(reps):
            t = time.perf_counter()
            fn()
            ts.append(time.perf_counter() - t)
        return min(ts) * 1000

    def run():
        doc = editor.doc
        vm = editor.view_manager
        wps = doc.all_workpieces
        out["n_workpieces"] = len(wps)
        out["all_workpieces_ms"] = best(lambda: doc.all_workpieces)
        late = wps[-1].uid
        out["exists_scan_last_ms"] = best(
            lambda: any(w.uid == late for w in doc.all_workpieces)
        )
        step = doc.layers[0].workflow.steps[0] if doc.layers[0].workflow.steps else None
        n_recv = {
            nm: len(getattr(vm, nm).receivers)
            for nm in ("generation_finished", "source_artifact_ready",
                       "view_artifact_updated", "view_artifact_created")
        }
        out["receivers"] = n_recv
        out["fanout_generation_finished_ms"] = best(
            lambda: vm.generation_finished.send(
                vm, key="k", workpiece_uid="none", step_uid="none")
        )
        out["fanout_view_artifact_updated_ms"] = best(
            lambda: vm.view_artifact_updated.send(
                vm, step_uid="none", workpiece_uid="none", handle=None)
        )
        out["fanout_view_artifact_created_ms"] = best(
            lambda: vm.view_artifact_created.send(
                vm, step_uid="none", workpiece_uid="none", handle=None)
        )
        if step is not None:
            out["fanout_source_artifact_ready_ms"] = best(
                lambda: vm.source_artifact_ready.send(
                    vm, step=step, workpiece=None, handle=None)
            )
        # model-only: N copies in a scratch layer
        src = wps[: min(len(wps), 1000)]
        copies = [w.duplicate() for w in src]
        for reps_n in (len(copies),):
            lay = Layer("scratch")
            t = time.perf_counter()
            for c in copies:
                lay.add_child(c)
            out[f"model_add_child_loop_{reps_n}_ms"] = (time.perf_counter() - t) * 1000
            copies2 = [w.duplicate() for w in src]
            lay2 = Layer("scratch2")
            t = time.perf_counter()
            lay2.add_children(copies2)
            out[f"model_add_children_bulk_{reps_n}_ms"] = (time.perf_counter() - t) * 1000
        return out

    return on_main(run)


def frame_probe():
    """
    Cost of one frame at this N on the idle, settled document, by
    variant: everything; the layer lists hidden; the canvas hidden.
    Frame time is before-paint to after-paint on the frame clock
    (uiperf.drive), plus the Python canvas draw (draw_content) inside.
    """
    from gi.repository import Gtk

    out = {}

    def lists():
        found = []

        def walk(w):
            c = w.get_first_child()
            while c:
                if isinstance(c, Gtk.ListBox):
                    found.append(c)
                walk(c)
                c = c.get_next_sibling()

        walk(win)
        return found

    def measure(tag, frames=40):
        s0 = snap()
        d = uiperf.drive(surface, lambda i: surface.queue_draw(), frames,
                         tail_s=0.2)
        s1 = snap()
        f = sorted(d["frame_ms"])
        dc = s1.get("Canvas.draw_content (canvas frame)", [0, 0, 0])
        dc0 = s0.get("Canvas.draw_content (canvas frame)", [0, 0, 0])
        out[tag] = {
            "frame_ms_p50": f[len(f) // 2] if f else None,
            "frame_ms_mean": sum(f) / len(f) if f else None,
            "python_draw_ms_per_frame": (
                (dc[1] - dc0[1]) / max(1, dc[0] - dc0[0]) * 1000
            ),
            "frames": len(f),
        }

    measure("all_visible")
    boxes = on_main(lists)
    out["listboxes"] = [on_main(lambda b=b: len(list(iter_children(b))))
                        for b in boxes]
    on_main(lambda: [b.set_visible(False) for b in boxes])
    wait_settled()
    measure("lists_hidden")
    on_main(lambda: [b.set_visible(True) for b in boxes])
    on_main(lambda: surface.set_visible(False))
    wait_settled()
    measure("canvas_hidden")
    on_main(lambda: surface.set_visible(True))
    wait_settled()
    return out


def iter_children(w):
    c = w.get_first_child()
    while c:
        yield c
        c = c.get_next_sibling()


def main():
    global busy, frames_probe, tracer
    uiperf.settle(extra_s=1.0)
    busy = Busy()
    frames_probe = Frames()
    tracer = StallTracer(busy)
    setup_machine()
    uiperf.settle(extra_s=0.5)
    action("import", import_scene())
    build_structure()
    wait_settled()
    on_main(lambda: surface.set_zoom(1.0))
    wait_settled()
    mark = history_depth()
    results["micro"] = micro()
    flush()
    results["frame_probe"] = frame_probe()
    flush()

    paste = copy_then_paste()
    action("paste_100", paste)
    restore(mark)
    on_main(surface.unselect_all)
    wait_settled()

    run_array = array_run()
    action("array_5x5", run_array)
    restore(mark)
    on_main(surface.unselect_all)
    wait_settled()

    from swiftcut.doceditor.file_cmd import project_json  # noqa: F401

    path = Path(tempfile.mkdtemp(prefix="t3-")) / "t3.ryp"
    ok, ms = timed_main(lambda: editor.file.save_project_to_path(path))
    results["save_call_ms"] = ms
    wait_settled()
    action("load_ryp",
           lambda: {"call_ms": timed_main(lambda: win.load_project(path))[1]})


uiperf.run(main)
