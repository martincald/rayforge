"""uiscript: the many-shapes scaling scenario, one app launch per N.

Imports $PERF_SCENE (a DXF from scripts/perf/scaling_fixture.py, N
separate shapes on three layers) with the import dialog's default spec,
groups every fifth shape in fives as the fixture says, then drives the
user actions below, in order, on the one document, and writes one
record per action to $PERF_OUT after each of them (so a killed run
keeps what it measured).

Each record holds:
    call_ms      the synchronous handler, on the main thread
    settled_ms   from the start of the action until the editor and the
                 task manager were quiet and the process's CPU use
                 under 15 % of a core, for good (the quiet window
                 itself is in neither end)
    stall_ms     the longest gap between two ticks of a 5 ms main-loop
                 watchdog from the start until the quiet moment and 0.25 s
                 beyond it: the longest time the main thread did not
                 serve its loop (synchronous handler, redraws, signal
                 fan-out, pipeline callbacks)
    rss_peak_mb  the process's peak resident set during the action
                 (VmHWM, reset before it), rss_mb at its end,
                 rss_tree_mb that of the app and its workers
and, for the frame-driven gestures, frame_ms_p50/p95/max (before-paint
to after-paint on the frame clock) and interval_ms_p95.

Every action goes through the code path a user gesture takes: Gio
actions for menu items (select_all, group, ungroup, remove, undo, redo,
layout), the canvas's key handler for arrow keys and the signals its
Ctrl+C / Ctrl+V send, the button-press / drag / release handlers for
dragging and rubber-band selection (the gesture object is a stand-in:
no pointer is available headless), the editor's commands for what a
dialog applies (layer visibility, step speed, array), the toolbar's
preview toggle, and the project open/save paths.

$PERF_ACTIONS (comma list) restricts the actions; an action's
prerequisites are not run, so a subset is for debugging.
$PERF_ACTION_TIMEOUT_S (default 120) caps the wait for each.
$PERF_STACKS=<file>: `kill -USR1 <app pid>` appends every thread's stack
to it (faulthandler), to see where a frozen run stands.
"""

import collections
import faulthandler
import hashlib
import itertools
import json
import logging
import mimetypes
import os
import signal
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import procstat
import scaling_fixture as fixture
import uiperf
from gi.repository import Gdk, GLib
from uiperf import on_main, win

from swiftcut.core.item_group import ItemGroup
from swiftcut.core.undo.property_cmd import ChangePropertyCommand
from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.doceditor.array import ArrayMode, ArrayParams, GridArrayParams
from swiftcut.doceditor.file_cmd import project_json
from swiftcut.doceditor.layout_cmd import AUTO_LAYOUT_KEY
from swiftcut.machine.driver.ruida.ruida_encoder import build_rd_bytes
from swiftcut.shared.tasker import task_mgr
from swiftcut.ui_gtk.canvas2d.elements.workpiece import WorkPieceElement

SCENE = Path(os.environ["PERF_SCENE"])
N = int(os.environ["PERF_N"])
FRAMES = int(os.environ.get("PERF_FRAMES", "60"))
IDLE_S = float(os.environ.get("PERF_SCALING_IDLE_S", "10"))
ONLY = {a for a in os.environ.get("PERF_ACTIONS", "").split(",") if a.strip()}
TIMEOUT_S = float(os.environ.get("PERF_ACTION_TIMEOUT_S", "120"))
#: The memory actions (zoom_sweep, file_new) run only with
#: PERF_MEMORY=1 or when PERF_ACTIONS names them: in the default
#: sequence they would raise every later action's resident set.
MEMORY = os.environ.get("PERF_MEMORY") == "1"
#: PERF_MEMATTR=1: file_new's record gets diag/memattr.py's account of
#: the resident memory against the fresh start's ("attr").
MEMATTR = os.environ.get("PERF_MEMATTR") == "1"
#: PERF_WARM=1: a one-shape import and File > New before the fresh
#: start is measured: fresh is then the warmed baseline (what a first
#: import loads once is in it).
WARM = os.environ.get("PERF_WARM") == "1"
OUT = Path(os.environ["PERF_OUT"])
_sd = os.environ.get("PERF_STALLDUMP")
STALLDUMP_FILE = open(_sd, "a", encoding="utf-8") if _sd else None  # noqa: SIM115
ZOOM_STEP = 1.012
COPY_COUNT = 100
ARRAY_UNIT = 20

# The harness's calls to the main thread must get through however busy
# the redraw is (at 10000 shapes a frame outlasts its interval).
uiperf.PRIORITY = GLib.PRIORITY_DEFAULT

surface = win.surface
editor = win.doc_editor

# Call counters (primary evidence for the delivery work: counts do not
# move with the load of the machine, times do). Each is the number of
# calls of the named function during the action.
_counts = {}
_counts_lock = threading.Lock()


def _count_calls(owner, name, label):
    orig = getattr(owner, name)

    def wrapper(*args, **kwargs):
        with _counts_lock:
            _counts[label] = _counts.get(label, 0) + 1
        return orig(*args, **kwargs)

    setattr(owner, name, wrapper)


_slow_calls = []  # (label, start, end, thread) of calls over 20 ms


def _time_calls(owner, name, label, min_s=0.02):
    """Calls of owner.name that take over min_s: where the GIL may be held."""
    orig = getattr(owner, name, None)
    if orig is None:  # the build under test does not have it
        return

    def wrapper(*args, **kwargs):
        t0 = time.perf_counter()
        try:
            return orig(*args, **kwargs)
        finally:
            t1 = time.perf_counter()
            if t1 - t0 > min_s:
                _slow_calls.append(
                    (label, t0, t1, threading.current_thread().name)
                )

    setattr(owner, name, wrapper)


def _install_counters():
    from raygeo.cnc.execution.intent import Intent

    import swiftcut.pipeline.intent_controller as ic
    from swiftcut.pipeline.intent_builder import IntentBuilder
    from swiftcut.pipeline.intent_controller import IntentController
    from swiftcut.pipeline.pipeline import Pipeline
    from swiftcut.pipeline.view.view_manager import ViewManager
    from swiftcut.shared.tasker.manager import TaskManager

    _time_calls(ic, "create_intent_from_nodes", "create_intent")
    _time_calls(ic, "run_intent", "run_intent")
    _time_calls(Intent, "update", "intent_update")
    _time_calls(IntentBuilder, "build", "builder_build")
    _time_calls(IntentController, "_on_completed", "on_completed_slow")
    _time_calls(IntentController, "_drain_progress", "drain_progress")
    _time_calls(IntentController, "_reattach", "reattach_slow")
    _count_calls(IntentController, "_on_completed", "on_completed")
    _count_calls(IntentController, "_reattach", "reattach")
    _count_calls(Pipeline, "_on_wp_output", "wp_output")
    _count_calls(ViewManager, "request_view_render", "view_render_req")
    _count_calls(
        ViewManager, "_request_view_render_internal", "view_render_run"
    )
    from swiftcut.ui_gtk.mainwindow import MainWindow
    from swiftcut.ui_gtk.shared.progress_bar import ProgressBar

    _count_calls(
        TaskManager, "_emit_tasks_updated_unsafe", "tasks_updated_emit"
    )
    _count_calls(MainWindow, "_update_actions_and_ui", "update_actions_ui")
    _count_calls(ProgressBar, "_on_tasks_updated", "progress_bar_update")
    _count_calls(TaskManager, "schedule_on_main_thread", "main_cb")
    _count_main_cb_sources(TaskManager)
    from swiftcut.shared.gcodeedit.editor import GcodeEditor
    from swiftcut.shared.gcodeedit.highlighter import GcodeHighlighter
    from swiftcut.shared.gcodeedit.viewer import GcodeViewer

    _count_calls(GcodeHighlighter, "highlight", "gcode_highlight")
    _count_calls(GcodeEditor, "set_text", "gcode_set_text")
    _count_calls(GcodeViewer, "set_gcode", "gcode_set_gcode")

    from swiftcut.ui_gtk.canvas2d.elements.workpiece import WorkPieceElement

    _count_calls(WorkPieceElement, "render_to_surface", "elem_render")
    _count_calls(WorkPieceElement, "trigger_view_update", "elem_view_update")
    _count_calls(
        WorkPieceElement, "invalidate_and_rerender", "elem_invalidate"
    )
    _count_calls(WorkPieceElement, "_on_transform_changed", "elem_xform_chg")
    _count_calls(WorkPieceElement, "_rebuild_composited_surface", "elem_comp")


def _count_main_cb_sources(owner):
    """main_cb:<callback qualname> counters (which callbacks are posted)."""
    orig = owner.schedule_on_main_thread

    def wrapper(self, callback, *args, **kwargs):
        name = getattr(callback, "__qualname__", None) or repr(callback)[:40]
        with _counts_lock:
            key = f"mcb:{name}"
            _counts[key] = _counts.get(key, 0) + 1
        return orig(self, callback, *args, **kwargs)

    owner.schedule_on_main_thread = wrapper


def _experiments():
    # $PERF_EXPERIMENT=<comma list>: switch a part of the app off to see
    # what a stall is made of. A diagnosis aid, never a measurement.
    ex = set(os.environ.get("PERF_EXPERIMENT", "").split(","))
    if "no_gcode_text" in ex:
        from swiftcut.shared.gcodeedit.viewer import GcodeViewer

        GcodeViewer.set_gcode = lambda self, gcode: None
    if "ppm_probe" in ex:
        from swiftcut.ui_gtk.canvas2d.elements.workpiece import (
            WorkPieceElement,
        )
        from swiftcut.ui_gtk.canvas2d.surface import WorkSurface

        orig = WorkSurface._restore_ops

        def probe(self):
            ppm = self.get_view_scale()[0]
            els = list(self.find_by_type(WorkPieceElement))[:3]
            for e in els:
                print(
                    "PPMPROBE view_ppm",
                    ppm,
                    "rendered_ppm",
                    e._rendered_ppm,
                    "render_scale",
                    e._rendered_view_scale,
                    "vt",
                    self.view_transform.get_abs_scale(),
                    "surf_px",
                    e.surface.get_width() if e.surface else None,
                    "size_mm",
                    e.data.size,
                    flush=True,
                )
            return orig(self)

        WorkSurface._restore_ops = probe
    for name in ex:
        if name.startswith("switch"):
            import sys

            # e.g. switch0.0005: the interpreter's thread switch interval.
            sys.setswitchinterval(float(name[len("switch") :]))
        if name.startswith("pool"):
            # e.g. pool4: the canvas elements' render threads.
            from concurrent.futures import ThreadPoolExecutor

            from swiftcut.ui_gtk.canvas.element import CanvasElement

            CanvasElement._executor = ThreadPoolExecutor(
                max_workers=int(name[len("pool") :]),
                thread_name_prefix="CanvasElementWorker",
            )
    if "no_ops" in ex:
        from swiftcut.ui_gtk.canvas2d.elements.workpiece import (
            WorkPieceElement,
        )

        WorkPieceElement._draw_ops = lambda self, ctx, rebuild=True: None
    if "no_base" in ex:
        from swiftcut.ui_gtk.canvas.element import CanvasElement

        CanvasElement.draw = lambda self, ctx: None
    if "no_sel_overlay" in ex:
        from swiftcut.ui_gtk.canvas.canvas import Canvas

        Canvas._render_selection_overlay = lambda self, ctx, elem: None
    if "no_highlight" in ex:
        from swiftcut.shared.gcodeedit.highlighter import GcodeHighlighter

        GcodeHighlighter.highlight = lambda self, a, b: None
    if "no_debug_file" in ex:
        # The session log file without its DEBUG records.
        for handler in logging.getLogger().handlers:
            if isinstance(handler, logging.FileHandler):
                handler.setLevel(logging.INFO)


class LogCensus(logging.Handler):
    """
    $PERF_LOG_CENSUS=1: the log records of each action, by call site and
    thread ("log_records" and "log_sites" in its record). The session
    log writes and flushes every DEBUG record under one lock that the
    render workers and the main thread share. A diagnosis aid.
    """

    def __init__(self):
        super().__init__(logging.DEBUG)
        self.sites = collections.Counter()

    def emit(self, record):
        thread = record.threadName.rstrip("0123456789_")
        self.sites[
            f"{Path(record.pathname).name}:{record.lineno} {thread}"
        ] += 1


log_census = None
if os.environ.get("PERF_LOG_CENSUS") == "1":
    log_census = LogCensus()
    logging.getLogger().addHandler(log_census)

_install_counters()
_experiments()
results = {"n": N, "actions": {}}
dirty = False
dump_armed = False


# ------------------------------------------------------------ plumbing


def flush():
    tmp = OUT.with_name(OUT.name + ".tmp")
    tmp.write_text(json.dumps(results), encoding="utf-8")
    os.replace(tmp, OUT)


class Watchdog:
    """A 5 ms timeout on the main loop; gaps between its ticks."""

    def __init__(self):
        self.ticks = []
        self.last_gap = (0.0, 0.0)
        on_main(lambda: GLib.timeout_add(5, self._tick))

    def _tick(self):
        self.ticks.append(time.perf_counter())
        if STALLDUMP_FILE is not None and dump_armed:
            # faulthandler's own thread dumps every thread's stack when
            # the main loop has not ticked for 80 ms (needs no GIL, so it
            # shows who is inside a C call that holds it).
            faulthandler.cancel_dump_traceback_later()
            faulthandler.dump_traceback_later(
                0.08, repeat=True, file=STALLDUMP_FILE
            )
        return GLib.SOURCE_CONTINUE

    def longest(self, start, end):
        """Longest gap between ticks inside [start, end], in ms."""
        inside = [t for t in self.ticks if start <= t <= end]
        # The gap that spans the start counts too: the tick before it.
        before = [t for t in self.ticks if t < start]
        if before:
            inside.insert(0, before[-1])
        if len(inside) < 2:
            return 0.0
        a, b = max(itertools.pairwise(inside), key=lambda p: p[1] - p[0])
        # perf_counter bounds of that gap (the sampler's "t" clock).
        self.last_gap = (a, b)
        return (b - a) * 1000


class Sampler:
    """
    $PERF_SAMPLER=<file>: a thread samples the main thread's Python stack
    every 10 ms (sys._current_frames) and appends JSON lines
    {t, action, stack: [outermost ... innermost "file:line func"]} to the
    file. The outermost frames are the GLib callback that was running.
    The other threads' stacks ("others", innermost first) keep
    $PERF_SAMPLER_DEPTH frames (default 4).
    """

    def __init__(self, path):
        self.f = open(path, "a", encoding="utf-8")  # noqa: SIM115
        self.current = None
        self.main_id = threading.main_thread().ident
        self.depth = int(os.environ.get("PERF_SAMPLER_DEPTH", "4"))
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            time.sleep(0.01)
            frames = sys._current_frames()
            fr = frames.get(self.main_id)
            others = {}
            me = threading.get_ident()
            names = {t.ident: t.name for t in threading.enumerate()}
            for tid, f in frames.items():
                if tid in (self.main_id, me):
                    continue
                st = []
                while f is not None and len(st) < self.depth:
                    st.append(
                        f"{Path(f.f_code.co_filename).name}:{f.f_lineno} "
                        f"{f.f_code.co_name}"
                    )
                    f = f.f_back
                others[names.get(tid, str(tid))] = st
            stack = []
            while fr is not None:
                co = fr.f_code
                stack.append(
                    f"{Path(co.co_filename).name}:{fr.f_lineno} {co.co_name}"
                )
                fr = fr.f_back
            stack.reverse()
            self.f.write(
                json.dumps(
                    {
                        "t": time.perf_counter(),
                        "n": N,
                        "action": self.current,
                        "stack": stack[-14:],
                        "others": others,
                    }
                )
                + "\n"
            )
            self.f.flush()


sampler = None


def sample_stalls():
    """
    $PERF_STALL_STACKS=<file>: while the main loop has not ticked for
    $PERF_STALL_MS (default 80) ms, a thread samples the main thread's stack every 20 ms; written
    as JSON (per action: samples by stack, innermost frames last, with the
    seconds since the action started) at the end of the launch. Tells
    where a stall is, not only how long. A diagnosis aid.
    """
    path = os.environ.get("PERF_STALL_STACKS")
    if not path:
        return
    import atexit
    import collections
    import sys
    import traceback

    main_id = threading.main_thread().ident
    STALL_S = float(os.environ.get("PERF_STALL_MS", "80")) / 1000
    phases = []

    def connect_phases():
        # Frame clock phases longer than 40 ms (the native work the
        # stack samples cannot see into): "update", "layout", "paint".
        clock = surface.get_frame_clock()
        order = [
            "flush-events",
            "before-paint",
            "update",
            "layout",
            "paint",
            "after-paint",
            "resume-events",
        ]
        last = {"name": None, "t": 0.0}

        def make(name):
            def handler(_c):
                now = time.perf_counter()
                if last["name"] is not None and now - last["t"] > 0.04:
                    current = results.get("in_progress") or {}
                    phases.append(
                        f"{current.get('action', '-')} "
                        f"{time.time() - current.get('since', time.time()):6.2f}"
                        f" phase {last['name']}->{name}"
                        f" {(now - last['t']) * 1000:.0f} ms"
                    )
                last["name"], last["t"] = name, now

            return handler

        for name in order:
            clock.connect(name, make(name))

    GLib.idle_add(lambda: connect_phases() and False)
    found = collections.defaultdict(collections.Counter)
    firsts = {}
    timeline = []

    def loop():
        while True:
            time.sleep(0.02)
            ticks = watchdog.ticks if watchdog else None
            if not ticks or time.perf_counter() - ticks[-1] < STALL_S:
                continue
            frame = sys._current_frames().get(main_id)
            if frame is None:
                continue
            stack = traceback.extract_stack(frame)
            tid = threading.main_thread().native_id
            try:
                with open(f"/proc/self/task/{tid}/stat") as fh:
                    st = fh.read().rsplit(")", 1)[1].split()
                os_state = f"[{st[0]} cpu={int(st[11]) + int(st[12])}]"
            except OSError:
                os_state = "[?]"
            key = (
                os_state
                + " "
                + (len(stack) < 6 and "NATIVE " or "")
                + " > ".join(
                    f"{Path(f.filename).name}:{f.lineno} {f.name}"
                    for f in stack[-14:]
                )
            )
            if not stack[-1].filename.endswith("ui_scaling.py"):
                pass
            others = []
            for th in threading.enumerate():
                if th.ident in (main_id, threading.get_ident()):
                    continue
                fr = sys._current_frames().get(th.ident)
                if fr is None:
                    continue
                try:
                    with open(f"/proc/self/task/{th.native_id}/stat") as fh:
                        thst = fh.read().rsplit(")", 1)[1].split()[0]
                except OSError:
                    thst = "?"
                if thst == "R":
                    others.append(
                        f"{th.name}: "
                        + " > ".join(
                            f"{Path(f.filename).name}:{f.lineno} {f.name}"
                            for f in traceback.extract_stack(fr)[-5:]
                        )
                    )
            if others:
                key += "  ||RUNNING: " + " ## ".join(others)
            current = results.get("in_progress") or {}
            name = current.get("action", "-")
            since = time.time() - current.get("since", time.time())
            found[name][key] += 1
            timeline.append((name, round(since, 2), key[:40] + key[-330:]))
            firsts.setdefault((name, key), round(since, 2))

    threading.Thread(target=loop, daemon=True).start()
    atexit.register(
        lambda: Path(path).write_text(
            json.dumps(
                {
                    a: [
                        {"n": n, "first_at_s": firsts[(a, k)], "stack": k}
                        for k, n in c.most_common(25)
                    ]
                    for a, c in found.items()
                },
                indent=1,
            )
        )
    )
    atexit.register(
        lambda: Path(path + ".timeline").write_text(
            "\n".join(f"{a} {t:6.2f} {k}" for a, t, k in timeline)
            + "\n"
            + "\n".join(phases)
        )
    )


class PaintMeter:
    """Every frame the canvas paints: (end time, before-paint to after-paint ms)."""

    def __init__(self):
        self.frames = []
        self.slow = []  # (end, ms, update_ms, layout_ms, paint_ms)
        self._phase = {}
        self._t0 = None

        def connect():
            clock = surface.get_frame_clock()
            clock.connect("before-paint", self._before)
            clock.connect("after-paint", self._after)
            for phase in ("update", "layout", "paint"):
                clock.connect(
                    phase,
                    lambda _c, ph=phase: self._phase.__setitem__(
                        ph, time.perf_counter()
                    ),
                )

        on_main(connect)

    def _before(self, _clock):
        self._t0 = time.perf_counter()

    def _after(self, _clock):
        if self._t0 is not None:
            now = time.perf_counter()
            self.frames.append((now, (now - self._t0) * 1000))
            ph = self._phase
            if (now - self._t0) > 0.03 and {
                "update",
                "layout",
                "paint",
            } <= set(ph):
                self.slow.append(
                    (
                        now,
                        (now - self._t0) * 1000,
                        (ph["layout"] - ph["update"]) * 1000,
                        (ph["paint"] - ph["layout"]) * 1000,
                        (now - ph["paint"]) * 1000,
                    )
                )
            self._phase = {}
            self._t0 = None

    def between(self, start, end):
        inside = [ms for t, ms in self.frames if start <= t <= end]
        return len(inside), sum(inside)


def count_draw_callers():
    """
    $PERF_DRAW_CALLERS=<file>: how often each place asked the canvas for
    a redraw (queue_draw, queue_view_draw), per action, written as JSON
    at the end of the launch. A diagnosis aid.
    """
    path = os.environ.get("PERF_DRAW_CALLERS")
    if not path:
        return
    import atexit
    import collections
    import traceback

    counts = collections.defaultdict(collections.Counter)

    def wrap(name):
        original = getattr(surface, name)

        def counted(*args, **kwargs):
            # [-1] is this wrapper, [-2] the caller, [-3] its caller.
            stack = traceback.extract_stack(limit=3)
            current = (results.get("in_progress") or {}).get("action", "-")
            where = " < ".join(
                f"{Path(f.filename).name}:{f.lineno} {f.name}"
                for f in reversed(stack[:-1])
            )
            counts[current][f"{name} {where}"] += 1
            return original(*args, **kwargs)

        setattr(surface, name, counted)

    wrap("queue_draw")
    wrap("queue_view_draw")
    atexit.register(
        lambda: Path(path).write_text(
            json.dumps(
                {a: dict(c.most_common(12)) for a, c in counts.items()},
                indent=1,
            )
        )
    )


def save_canvas_png(path):
    """
    The canvas as drawn now, as a PNG (the widget's own snapshot), in
    logical pixels, and as <name>_2x.png in device pixels at scale 2
    (where a half-pixel shift shows).
    """

    def run():
        from gi.repository import Graphene, Gtk

        w, h = surface.get_width(), surface.get_height()
        renderer = surface.get_native().get_renderer()
        paintable = Gtk.WidgetPaintable.new(surface)
        for scale, out in (
            (1, path),
            (2, path.with_name(f"{path.stem}_2x.png")),
        ):
            snap = Gtk.Snapshot.new()
            if scale != 1:
                snap.scale(scale, scale)
            paintable.snapshot(snap, w, h)
            node = snap.to_node()
            viewport = Graphene.Rect().init(0, 0, w * scale, h * scale)
            renderer.render_texture(node, viewport).save_to_png(str(out))

    on_main(run)


#: $PERF_SHOT_DRAG_STEPS=<k> (opt-in, default 1): the mid-drag shots
#: move the selection its 30 x 12 px in k steps, a frame after each, so
#: that the last frames are drawn as a drag's are (a canvas may draw a
#: drag's later frames otherwise than its first). Same end state.
SHOT_DRAG_STEPS = max(1, int(os.environ.get("PERF_SHOT_DRAG_STEPS", "1")))


def drag_in_steps(gesture):
    """The mid-drag move in SHOT_DRAG_STEPS steps, a frame after each."""
    if SHOT_DRAG_STEPS == 1:
        return
    k = SHOT_DRAG_STEPS

    def step(i):
        f = (i + 1) / k
        surface.on_mouse_drag(gesture, 30.0 * f, 12.0 * f)

    uiperf.drive(surface, step, k, tail_s=0.2)


def take_shots(directory):
    """
    $PERF_SHOT_DIR: after the import, PNGs of the canvas in three fixed
    states (fit; a 40-shape selection; that selection panned and zoomed),
    for a before/after pixel comparison; then the run ends.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    fit()
    save_canvas_png(directory / "1_fit.png")
    items = on_main(lambda: list(editor.doc.all_workpieces)[10:50])
    on_main(lambda: surface.select_items(items))
    settle_quietly()
    save_canvas_png(directory / "2_selected.png")

    def pan_zoom():
        surface.set_zoom(2.0)
        surface._pan_by_scroll_delta(120.0, 70.0)

    on_main(pan_zoom)
    settle_quietly()
    time.sleep(0.5)
    save_canvas_png(directory / "3_panned_zoomed.png")

    # Mid-drag: the selection pressed and moved 30 px, not released.
    fit()
    items = on_main(lambda: list(editor.doc.all_workpieces)[10:50])
    on_main(lambda: surface.select_items(items))
    settle_quietly()
    gesture = mock_gesture(0, 0)

    def press_and_move():
        elems = [
            e for e in surface.find_by_type(WorkPieceElement) if e.selected
        ]
        x, y = screen_center(elems[0])
        gesture.get_start_point.return_value = (True, x, y)
        surface._drag_gesture = gesture
        surface.on_button_press(gesture, 1, x, y)
        if SHOT_DRAG_STEPS == 1:
            surface.on_mouse_drag(gesture, 30.0, 12.0)

    on_main(press_and_move)
    drag_in_steps(gesture)
    time.sleep(0.5)
    save_canvas_png(directory / "4_mid_drag.png")
    on_main(lambda: surface.on_drag_end(gesture, 30.0, 12.0))
    settle_quietly()
    on_main(editor.history_manager.undo)
    settle_quietly()

    # At rest, zoomed 8x onto the shape nearest the middle of the view.
    fit()
    on_main(surface.unselect_all)

    def zoom_on_middle():
        cx, cy = surface.get_width() / 2.0, surface.get_height() / 2.0
        surface._zoom_about_point_live(cx, cy, 8.0)

    on_main(zoom_on_middle)
    settle_quietly()
    time.sleep(0.5)
    save_canvas_png(directory / "5_zoom8.png")

    # Mid-drag with everything selected, at fit.
    fit()
    on_main(surface.select_all)
    settle_quietly()
    gesture = mock_gesture(0, 0)

    def press_all_and_move():
        cx, cy = surface.get_width() / 2.0, surface.get_height() / 2.0
        elems = [
            e for e in surface.find_by_type(WorkPieceElement) if e.selected
        ]
        elem = min(
            elems,
            key=lambda e: (
                (screen_center(e)[0] - cx) ** 2
                + (screen_center(e)[1] - cy) ** 2
            ),
        )
        x, y = screen_center(elem)
        gesture.get_start_point.return_value = (True, x, y)
        surface._drag_gesture = gesture
        surface.on_button_press(gesture, 1, x, y)
        if SHOT_DRAG_STEPS == 1:
            surface.on_mouse_drag(gesture, 30.0, 12.0)

    on_main(press_all_and_move)
    drag_in_steps(gesture)
    time.sleep(0.5)
    save_canvas_png(directory / "6_mid_drag_all.png")
    if SHOT_DRAG_STEPS > 1:
        (directory / "6_mid_drag_all.move.json").write_text(
            json.dumps(on_main(move_layer_shift))
        )


def move_layer_shift():
    """
    The moving layers' shift since they were drawn, in device pixels
    before rounding to the device grid, and whether the frame was
    composited from move layers.
    """
    scale = surface.get_scale_factor()
    m = surface.view_transform.for_cairo()
    ox, oy = surface._move_offset
    bx, by = surface._move_base
    return {
        "layered": surface._view_tiles.layer_count >= 2,
        "shift_device_px": [
            m[0] * (ox - bx) * scale,
            m[3] * (oy - by) * scale,
        ],
    }


def take_tab_shots(directory):
    """
    $PERF_TAB_SHOT_DIR: after the import, Add Cardinal Tabs on every
    shape, then PNGs of the canvas with the 4N tab handles in view: at
    fit; zoomed 3x about the middle; there, with the 20 shapes nearest
    the middle moved and turned; back at fit; then the run ends. For a
    before/after comparison of the handles as drawn after a zoom and
    after their shapes move.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    fit()
    select_everything()
    on_main(act("add-tabs-cardinal"))
    settle_quietly()
    deselect()
    time.sleep(0.5)
    save_canvas_png(directory / "t1_fit.png")

    def zoom_on_middle():
        cx, cy = surface.get_width() / 2.0, surface.get_height() / 2.0
        surface._zoom_about_point_live(cx, cy, 3.0)

    on_main(zoom_on_middle)
    settle_quietly()
    time.sleep(0.5)
    save_canvas_png(directory / "t2_zoom3.png")

    def move_and_turn():
        cx, cy = surface.get_width() / 2.0, surface.get_height() / 2.0

        def far(elem):
            x, y = screen_center(elem)
            return (x - cx) ** 2 + (y - cy) ** 2

        elems = sorted(surface.find_by_type(WorkPieceElement), key=far)
        for elem in elems[:20]:
            x, y = elem.data.pos
            elem.data.pos = (x + 3.0, y + 2.0)
            elem.data.angle = elem.data.angle + 30.0

    on_main(move_and_turn)
    settle_quietly()
    time.sleep(0.5)
    save_canvas_png(directory / "t3_moved_turned.png")
    fit()
    time.sleep(0.5)
    save_canvas_png(directory / "t4_fit_again.png")


def profile_draws():
    """
    $PERF_PROFILE_DRAW=<file>: cProfile of the canvas's draw_frame over
    the whole run, stats dumped to that file (pstats) when the
    launch ends. A diagnosis aid; it slows the frames it measures.
    """
    path = os.environ.get("PERF_PROFILE_DRAW")
    if not path:
        return
    import atexit
    import cProfile

    profiler = cProfile.Profile()
    original = surface.draw_frame

    def timed(ctx, width, height):
        profiler.enable()
        try:
            return original(ctx, width, height)
        finally:
            profiler.disable()

    surface.draw_frame = timed
    atexit.register(lambda: profiler.dump_stats(path))


watchdog = None
paint = None


def read_status(field):
    with open("/proc/self/status", encoding="ascii") as fh:
        for line in fh:
            if line.startswith(field):
                return int(line.split()[1]) / 1024.0
    return float("nan")


def reset_peak():
    try:
        with open("/proc/self/clear_refs", "w", encoding="ascii") as fh:
            fh.write("5")
    except OSError:
        pass


def rss_tree_mb():
    total = 0
    for sample in procstat.sample_tree(os.getpid()).values():
        total += sample.get("rss") or 0
    return total / 1024.0 / 1024.0


class TreePeak:
    """
    The highest resident set of the app and its worker processes while
    an action runs, sampled every 50 ms (VmHWM covers only this
    process; the workers' peaks between samples can be missed).
    """

    def __init__(self):
        self.peak_mb = 0.0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            self.peak_mb = max(self.peak_mb, rss_tree_mb())
            self._stop.wait(0.05)

    def stop(self):
        self._stop.set()
        self._thread.join()
        self.peak_mb = max(self.peak_mb, rss_tree_mb())
        return self.peak_mb


def timed_main(fn):
    """Runs fn on the main thread; (result, its duration in ms)."""

    def run():
        t = time.perf_counter()
        value = fn()
        return value, (time.perf_counter() - t) * 1000

    return on_main(run)


#: The process is busy when it used more than this share of one core
#: over the last CPU_WINDOW_S: canvas surfaces rendering in the
#: background and the main thread drawing them are not tasks the task
#: manager knows, and at 10000 shapes they go on for minutes after the
#: editor says it is quiet.
CPU_BUSY = 0.15
CPU_WINDOW_S = 0.3


def wait_settled(timeout_s=TIMEOUT_S):
    """
    The perf_counter moment the editor and the task manager went quiet
    and the process's CPU use fell under CPU_BUSY, for the debounce
    plus 0.2 s; False on a timeout.
    """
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
        if now - last_t >= CPU_WINDOW_S:
            cpu = time.process_time()
            cpu_busy = (cpu - last_cpu) / (now - last_t) > CPU_BUSY
            last_cpu, last_t = cpu, now
        if busy or cpu_busy:
            idle_since = None
        elif idle_since is None:
            idle_since = now
        elif now - idle_since > quiet:
            return idle_since
        time.sleep(0.02)


def pct(values, q):
    if not values:
        return None
    s = sorted(values)
    return s[int(q * (len(s) - 1))]


def frame_stats(d):
    frames = d["frame_ms"]
    return {
        "frames": len(frames),
        "frame_ms_p50": statistics.median(frames) if frames else None,
        "frame_ms_p95": pct(frames, 0.95),
        "frame_ms_max": max(frames) if frames else None,
        "interval_ms_p95": pct(d["interval_ms"], 0.95),
        "tail_frame_ms_max": max(d["tail_frame_ms"], default=None),
    }


def action(name, fn, always=False, opt_in=False):
    """
    One measured action: fn() runs on this thread and does its own
    on_main calls; it returns extra fields, or None. Skipped when
    $PERF_ACTIONS excludes it, unless `always` (the import); an
    `opt_in` one runs only when named or with $PERF_MEMORY=1.
    """
    global dirty
    if ONLY and name not in ONLY and not always:
        return
    if opt_in and name not in ONLY and not MEMORY:
        return
    reset_peak()
    tree_peak = TreePeak()
    global dump_armed
    dump_armed = name != "import"
    if STALLDUMP_FILE is not None:
        STALLDUMP_FILE.write(f"### action {name}\n")
        STALLDUMP_FILE.flush()
    if sampler:
        sampler.current = name
    # What a killed launch was doing (scaling.py reads it).
    results["in_progress"] = {"action": name, "since": time.time()}
    flush()
    depth0 = history_depth()
    counts0 = dict(_counts)
    sites0 = dict(log_census.sites) if log_census else {}
    t0 = time.perf_counter()
    record = {}
    prof = None
    prof_dir = os.environ.get("PERF_PROFILE_ACTIONS")
    if prof_dir:
        # $PERF_PROFILE_ACTIONS=<dir>: cProfile of everything the
        # interpreter runs during the action (all threads), as
        # <dir>/<action>.pstats. A diagnosis aid; slows what it measures.
        import cProfile

        prof = cProfile.Profile()
        prof.enable()
    if dirty:
        # The one before did not settle in time: this one started with
        # the pipeline still busy, and its numbers say so.
        record["started_unsettled"] = True
    try:
        extra = fn()
        call_end = time.perf_counter()
        quiet = wait_settled()
        if quiet is False:
            record["timeout_s"] = TIMEOUT_S
            quiet = time.perf_counter()
        end = max(quiet, call_end)
        record["settled_ms"] = (quiet - t0) * 1000
        record["stall_ms"] = watchdog.longest(t0, end + 0.25)
        if sampler:
            record["stall_window"] = list(watchdog.last_gap)
        record["paint_frames"], record["paint_ms"] = paint.between(t0, end)
        record["slow_calls"] = [
            [
                c[0],
                round(c[1], 3),
                round(c[2], 3),
                round((c[2] - c[1]) * 1000),
                c[3],
            ]
            for c in _slow_calls
            if t0 <= c[1] <= end + 0.25
        ][:40]
        record["slow_frames"] = [
            [round(x, 1) for x in f[1:]] + [round(f[0], 3)]
            for f in paint.slow
            if t0 <= f[0] <= end + 0.25
        ][:12]
        record.update(extra or {})
        if "release_t" in record:
            # The longest main-thread gap from the release on: the
            # stall a user feels when the drag ends.
            record["release_stall_ms"] = watchdog.longest(
                record.pop("release_t"), end + 0.25
            )
    except TimeoutError as e:
        # A wait inside the action ran out: recorded as a timeout.
        record["timeout_s"] = TIMEOUT_S
        record["timeout_what"] = str(e)[:200]
    except Exception as e:  # noqa: BLE001 - recorded, the run goes on
        record["error"] = f"{type(e).__name__}: {e}"[:300]
    if prof is not None:
        prof.disable()
        Path(prof_dir).mkdir(parents=True, exist_ok=True)
        prof.dump_stats(str(Path(prof_dir) / f"{name}.pstats"))
    record["counts"] = {
        k: v - counts0.get(k, 0)
        for k, v in sorted(_counts.items())
        if v - counts0.get(k, 0)
    }
    if log_census:
        sites = collections.Counter(
            {k: v - sites0.get(k, 0) for k, v in log_census.sites.items()}
        )
        record["log_records"] = sum(sites.values())
        record["log_sites"] = sites.most_common(40)
    record["undo_delta"] = history_depth() - depth0
    record["undo_top"] = history_top()
    record["rss_peak_mb"] = read_status("VmHWM:")
    record["rss_mb"] = read_status("VmRSS:")
    record["rss_tree_mb"] = rss_tree_mb()
    record["rss_tree_peak_mb"] = tree_peak.stop()
    record["workpieces"] = on_main(lambda: len(editor.doc.all_workpieces))
    results["actions"][name] = record
    results.pop("in_progress", None)
    flush()
    print(f"[scaling n={N}] {name}: {json.dumps(record)[:300]}", flush=True)
    # What the next action starts from: nothing pending.
    dirty = wait_settled() is False


def history_depth():
    return on_main(lambda: len(editor.history_manager.undo_stack))


def history_top():
    def top():
        stack = editor.history_manager.undo_stack
        return stack[-1].name if stack else None

    return on_main(top)


def restore(mark):
    """Undoes back to a recorded history depth, never past it."""
    while history_depth() > mark:
        on_main(editor.history_manager.undo)
    settle_quietly()


def settle_quietly():
    wait_settled()
    time.sleep(0.3)


def act(name):
    """Activates a Gio action as a menu item or shortcut does."""
    manager = win.action_manager

    def run():
        try:
            gio = manager.get_action(name)
        except KeyError:
            gio = win.lookup_action(name)
        assert gio is not None, name
        gio.activate(None)

    return run


# ----------------------------------------------------------- the scene


def setup_machine():
    """
    The bench machine encodes as a Ruida would: the driver's name and
    no dialect (what the production path test does), so the pipeline's
    encode node runs the Ruida encoder. The driver itself stays the
    config's NoDeviceDriver: nothing connects to anything.
    """

    def run():
        machine = editor.context.machine
        machine.driver_name = "RuidaDriver"
        machine.set_dialect_uid(None)
        machine.hydrate()

    on_main(run)


def build_structure():
    """
    Groups the fixture's shapes (fixture.structure) in one step, as a
    document load installs them (ItemGroups.load: one change signal),
    not with the group command once per group, whose cost is
    quadratic and would make the setup of the 10000-shape document the
    longest thing in the run (the command's own cost is measured by
    group_all). The shapes are put in the fixture's order (row by row,
    by their centres), so the groups are of neighbours as made. The
    history is dropped: the measured document starts clean.
    """

    def run():
        t = time.perf_counter()
        doc = editor.doc
        _cols, rows, _px, py = fixture.grid(N)

        def cell(wp):
            x, y = wp.pos
            w, h = wp.size
            row = int((y + h / 2 - fixture.MARGIN_MM) / py)
            return (min(max(row, 0), rows - 1), x + w / 2)

        ordered = sorted(doc.all_workpieces, key=cell)
        _layers, groups = fixture.structure(N)
        made = [
            ItemGroup(
                [ordered[i].uid for i in members if i < len(ordered)],
                name=f"Group {k + 1}",
            )
            for k, members in enumerate(groups)
        ]
        doc.item_groups.load([g.to_dict() for g in made])
        editor.history_manager.clear()
        return {
            "layers": [len(layer.get_content_items()) for layer in doc.layers],
            "groups": len(made),
            "shapes": len(ordered),
            "setup_s": time.perf_counter() - t,
        }

    return on_main(run)


def import_scene():
    stamps = {}

    def on_imported(sender, **kwargs):
        stamps["imported"] = time.perf_counter()
        stamps["pieces"] = len(kwargs.get("items") or ())

    def start():
        editor.file.items_imported.connect(on_imported)
        stamps["start"] = time.perf_counter()
        editor.file.load_file_from_path(
            SCENE,
            mimetypes.guess_type(SCENE)[0],
            PassthroughSpec(),
            None,
            True,
        )

    def go():
        on_main(start)
        settled = wait_settled(timeout_s=TIMEOUT_S)
        on_main(editor.file.items_imported.disconnect, on_imported)
        if settled is False:
            raise TimeoutError("import never settled")
        return {
            "pieces": stamps.get("pieces"),
            "imported_ms": (stamps["imported"] - stamps["start"]) * 1000,
            "settled_to_quiet_ms": (settled - stamps["start"]) * 1000,
        }

    return go


# -------------------------------------------------------------- actions


def select_everything():
    on_main(surface.select_all)
    settle_quietly()


def deselect():
    on_main(surface.unselect_all)
    settle_quietly()


def fit():
    on_main(lambda: (surface.set_zoom(1.0), surface.set_pan(0.0, 0.0)))
    settle_quietly()


def screen_center(elem):
    to_screen = surface.view_transform @ elem.get_world_transform()
    return to_screen.transform_point((elem.width / 2, elem.height / 2))


def mock_gesture(x, y):
    gesture = MagicMock()
    gesture.get_current_event.return_value = None
    gesture.get_button.return_value = Gdk.BUTTON_PRIMARY
    gesture.get_start_point.return_value = (True, x, y)
    return gesture


def drag_all(own_hit=False):
    """
    A press on one selected shape, FRAMES drag steps (one per frame, one
    way), the release: the selection moves as one. With own_hit, the
    shape pressed is the nearest selected one a press at its centre hits
    (not a shape over it, whose press would select it alone).
    """
    gesture = mock_gesture(0, 0)
    state = {}

    def press():
        elems = list(surface.find_by_type(WorkPieceElement))
        cx, cy = surface.get_width() / 2.0, surface.get_height() / 2.0
        ranked = sorted(
            (e for e in elems if e.selected),
            key=lambda e: (
                (screen_center(e)[0] - cx) ** 2
                + (screen_center(e)[1] - cy) ** 2
            ),
        )
        elem = ranked[0]
        if own_hit:
            elem = next(
                e
                for e in ranked
                if surface._get_body_hit(
                    *surface._get_world_coords(*screen_center(e))
                )
                is e
            )
        x, y = screen_center(elem)
        state["elem"] = elem
        state["x0"] = elem.get_world_bounding_box()[0]
        gesture.get_start_point.return_value = (True, x, y)
        state["saved"] = surface._drag_gesture
        surface._drag_gesture = gesture
        surface.on_button_press(gesture, 1, x, y)
        return len(surface.get_selected_items())

    def step(i):
        half = FRAMES // 2
        # One way, so that it ends off its start: a drag that ends
        # where it began commits nothing.
        offset = 1.0 * (i + 1)
        state["last"] = offset
        # Whether the frame before came from move layers (where the
        # canvas has them: view tiles in two layers or more).
        tiles = getattr(surface, "_view_tiles", None)
        if getattr(tiles, "layer_count", 0) >= 2:
            state["layered"] = state.get("layered", 0) + 1
        surface.on_mouse_drag(gesture, offset, offset * 0.5)
        if i == half - 1:
            # Proof that the drag moved the shape, in world mm.
            state["moved_mm"] = (
                state["elem"].get_world_bounding_box()[0] - state["x0"]
            )

    def release():
        surface.on_drag_end(gesture, state["last"], state["last"] * 0.5)
        surface._drag_gesture = state["saved"]

    def run():
        selected, press_ms = timed_main(press)
        frames = uiperf.drive(surface, step, FRAMES, tail_s=0.5)
        release_t = time.perf_counter()
        _none, release_ms = timed_main(release)
        return {
            "selected": selected,
            "press_ms": press_ms,
            "release_ms": release_ms,
            "release_t": release_t,
            "moved_mm": state.get("moved_mm"),
            # Drag frames from move layers (none: drawn directly).
            "move_layer_frames": state.get("layered", 0),
            **frame_stats(frames),
        }

    return run


def drag_interleaved():
    """
    Opt-in ($PERF_ACTIONS=drag_interleaved): every other shape in
    drawing order selected, then drag_all's drag. The selection lies on
    as many runs of the z-order as it has shapes, past any bound on
    layers: the drag draws directly (the fallback), and this times it.
    """
    drag = drag_all(own_hit=True)

    def run():
        def select_every_other():
            elems = [
                e
                for e in surface.root.get_all_children_recursive()
                if isinstance(e, WorkPieceElement)
            ]
            surface.select_items([e.data for e in elems[::2]])
            return len(elems[::2])

        on_main(select_every_other)
        settle_quietly()
        return drag()

    return run


def nudge():
    """Right arrow, as the key handler gets it (selection: all)."""

    def press(key):
        def run():
            return surface.on_key_pressed(None, key, 0, Gdk.ModifierType(0))

        return run

    def run():
        probe = on_main(lambda: surface.get_selected_items()[0])
        x0 = on_main(lambda: probe.pos[0])
        _ok, ms = timed_main(press(Gdk.KEY_Right))
        return {
            "selected": len(on_main(surface.get_selected_items)),
            "key_ms": ms,
            "moved_mm": on_main(lambda: probe.pos[0]) - x0,
        }

    return run


def nudge_repeat():
    """
    An arrow key held down: one Right key press per frame, FRAMES
    frames, as key repeat sends them (selection: all).
    """

    def step(_i):
        surface.on_key_pressed(None, Gdk.KEY_Right, 0, Gdk.ModifierType(0))

    def run():
        probe = on_main(lambda: surface.get_selected_items()[0])
        x0 = on_main(lambda: probe.pos[0])
        frames = uiperf.drive(surface, step, FRAMES, tail_s=0.5)
        return {
            "selected": len(on_main(surface.get_selected_items)),
            "moved_mm": on_main(lambda: probe.pos[0]) - x0,
            **frame_stats(frames),
        }

    return run


def shape_targets():
    """Two shapes to centre on: the one nearest the bed's centre and
    the first one (a corner of the grid)."""
    wps = list(editor.doc.all_workpieces)
    xs = [wp.pos[0] + wp.size[0] / 2 for wp in wps]
    ys = [wp.pos[1] + wp.size[1] / 2 for wp in wps]
    mx = (min(xs) + max(xs)) / 2
    my = (min(ys) + max(ys)) / 2
    near = min(
        range(len(wps)),
        key=lambda i: (xs[i] - mx) ** 2 + (ys[i] - my) ** 2,
    )
    return [(xs[near], ys[near]), (xs[0], ys[0])]


def center_on(pt):
    """Pans world point pt to the canvas centre (main thread)."""
    cx, cy = surface.get_width() / 2.0, surface.get_height() / 2.0
    for _ in range(6):
        sx, sy = surface.view_transform.transform_point(pt)
        dx, dy = sx - cx, sy - cy
        if abs(dx) < 2 and abs(dy) < 2:
            return
        surface._pan_by_scroll_delta(dx, dy)
        sx2, sy2 = surface.view_transform.transform_point(pt)
        if (sx2 - cx) ** 2 + (sy2 - cy) ** 2 > dx * dx + dy * dy:
            surface._pan_by_scroll_delta(-2 * dx, -2 * dy)


def zoom_sweep():
    """
    From the whole bed to the highest zoom the canvas allows, doubling
    the zoom each level; at each level the view visits a 3 x 3 grid of
    pan positions across the bed and waits until all is quiet (every
    visible shape rendered). At the highest zoom everything is selected
    and dragged. The record's rss_peak_mb and rss_tree_peak_mb are the
    memory high-water marks of all of it.
    """

    def level_positions():
        cam = surface._camera
        xs = (cam._min_pan_x, cam._max_pan_x)
        ys = (cam._min_pan_y, cam._max_pan_y)
        if not all(abs(v) < 1e9 for v in xs + ys):
            return [(0.0, 0.0)]
        out = []
        for fy in (0.0, 0.5, 1.0):
            for fx in (0.0, 0.5, 1.0):
                out.append(
                    (
                        xs[0] + (xs[1] - xs[0]) * fx,
                        ys[0] + (ys[1] - ys[0]) * fy,
                    )
                )
        return out

    def visible_count():
        w, h = surface.get_width(), surface.get_height()
        count = 0
        for elem in surface.find_by_type(WorkPieceElement):
            m = surface.view_transform @ elem.get_world_transform()
            x, y, ew, eh = m.transform_rectangle(
                (0, 0, elem.width, elem.height)
            )
            if x < w and y < h and x + ew > 0 and y + eh > 0:
                count += 1
        return count

    def visit(move):
        on_main(move)
        if wait_settled(timeout_s=60) is False:
            raise TimeoutError("a zoom level never settled")
        return on_main(visible_count)

    def run():
        on_main(surface.unselect_all)
        fit()
        levels = []
        zoom = 1.0
        shapes = on_main(shape_targets)
        while True:
            on_main(lambda z=zoom: surface.set_zoom(z))
            reached = on_main(lambda: surface.zoom_level)
            seen = [
                visit(lambda x=px, y=py: surface.set_pan(x, y))
                for px, py in on_main(level_positions)
            ]
            on_shape = [visit(lambda p=pt: center_on(p)) for pt in shapes]
            if min(on_shape) < 1:
                raise RuntimeError(f"zoom {reached:.2f}: no shape in view")
            levels.append(
                {
                    "zoom": reached,
                    "visible_grid": seen,
                    "visible_on_shape": on_shape,
                    "rss_mb": read_status("VmRSS:"),
                    "rss_tree_mb": rss_tree_mb(),
                }
            )
            if reached < zoom * 0.999:
                break
            zoom = reached * 2.0
        on_main(lambda: center_on(shapes[0]))
        settle_quietly()
        select_everything()
        mark = history_depth()
        dragged = drag_all()()
        restore(mark)
        on_main(surface.unselect_all)
        fit()
        return {
            "levels": levels,
            "max_zoom": levels[-1]["zoom"],
            "dragged": dragged.get("selected"),
        }

    return run


def _memory_module():
    try:
        from swiftcut.shared.util import memory
    except ImportError:  # a tree without it
        return None
    return memory


def file_new():
    """
    File > New (the unsaved work dropped, as "Don't Save" does), then
    quiet for 3 s: rss_mb_after_new against the resident set the app
    had at the start, before the scene was imported.
    """

    def run():
        on_main(win.project_cmd._do_create_new_project)
        settle_quietly()
        time.sleep(3.0)
        after = read_status("VmRSS:")
        fresh = results.get("fresh", {}).get("rss_mb")
        if MEMATTR:
            import memattr

            snap = on_main(memattr.snapshot)
            results["attr"] = {
                "fresh": memattr.brief(_attr_fresh[0]),
                "after_new": memattr.brief(snap),
                "diff": memattr.diff(_attr_fresh[0], snap),
                "held": on_main(memattr.app_holders, editor),
            }
        return {
            "rss_mb_after_new": after,
            "rss_tree_mb_after_new": rss_tree_mb(),
            "fresh_rss_mb": fresh,
            "after_over_fresh": after / fresh if fresh else None,
            # What the app's release after the swap found and took.
            "release": dict(getattr(_memory_module(), "last_release", {})),
        }

    return run


_attr_fresh = []

#: new_cycles: how many times File > New (the first after the scene
#: already in, each later one after the scene imported again).
NEW_CYCLES = int(os.environ.get("PERF_NEW_CYCLES", "4"))


def _glibc_in_use_mb():
    try:
        import ctypes

        class Mallinfo2(ctypes.Structure):
            _fields_ = [(n, ctypes.c_size_t) for n in "abcdefghij"]

        libc = ctypes.CDLL("libc.so.6")
        libc.mallinfo2.restype = Mallinfo2
        return libc.mallinfo2().h / 2**20  # uordblks
    except (OSError, AttributeError):
        return None


def new_cycles():
    """
    Import and File > New, again and again (opt-in, PERF_NEW_CYCLES):
    the resident set and glibc's heap in use 3 s after each New. What
    one document leaves behind (a cache, a registry) grows them cycle
    after cycle.
    """
    run_import = import_scene()

    def run():
        after, in_use = [], []
        for i in range(NEW_CYCLES):
            if i:
                run_import()
            on_main(win.project_cmd._do_create_new_project)
            settle_quietly()
            time.sleep(3.0)
            after.append(read_status("VmRSS:"))
            in_use.append(on_main(_glibc_in_use_mb))
        known = [v for v in in_use if v is not None]
        return {
            "rss_mb_after_new": after,
            "glibc_in_use_mb_after_new": in_use,
            "growth_mb": after[-1] - after[0],
            "in_use_growth_mb": known[-1] - known[0] if known else None,
            "fresh_rss_mb": results.get("fresh", {}).get("rss_mb"),
        }

    return run


def _live_counts():
    """
    Live WorkPiece, WorkPieceArtifact and WorkPieceElement objects (gc
    after a collection), the document's own workpieces and assets, and
    Python's allocated blocks (pymalloc included, unlike glibc's heap).
    """
    import gc
    import sys

    from swiftcut.core.workpiece import WorkPiece
    from swiftcut.pipeline.artifact.workpiece import WorkPieceArtifact
    from swiftcut.ui_gtk.canvas2d.elements.workpiece import WorkPieceElement

    gc.collect()
    kinds = (WorkPiece, WorkPieceArtifact, WorkPieceElement)
    counts = dict.fromkeys((k.__name__ for k in kinds), 0)
    for o in gc.get_objects():
        for k in kinds:
            if isinstance(o, k):
                counts[k.__name__] += 1
    counts["doc_workpieces"] = len(editor.doc.all_workpieces)
    counts["doc_assets"] = len(editor.doc.get_all_assets())
    counts["allocated_blocks"] = sys.getallocatedblocks()
    return counts


def _holders(obj, depth=4, width=4):
    """
    What keeps obj alive: its referrers, theirs, and so on (frames and
    the probe's own lists skipped), as indented lines; a dict is named
    by the object that owns it and the key that holds the child.
    """
    import gc
    import types

    lines, seen = [], {id(obj)}

    def name(o, child):
        if isinstance(o, dict):
            owners = [
                x for x in gc.get_referrers(o)
                if getattr(x, "__dict__", None) is o
            ]
            keys = [k for k, v in o.items() if v is child][:1]
            if owners:
                t = type(owners[0])
                return f"__dict__ of {t.__module__}.{t.__qualname__} {keys}"
            return f"dict {keys} ({len(o)} entries)"
        t = type(o)
        size = f" ({len(o)})" if isinstance(o, (list, tuple, set)) else ""
        return f"{t.__module__}.{t.__qualname__}{size}"

    def walk(o, level):
        if level >= depth:
            return
        refs = [
            r for r in gc.get_referrers(o)
            if id(r) not in seen
            and not isinstance(r, types.FrameType)
            and r is not lines
        ]
        for r in refs[:width]:
            seen.add(id(r))
            lines.append("  " * level + name(r, o))
            if not isinstance(r, types.ModuleType):
                walk(r, level + 1)

    gc.collect()
    walk(obj, 0)
    return lines


def _survivor_holders():
    """The holders of one WorkPiece alive but not in the document."""
    import gc

    from swiftcut.core.workpiece import WorkPiece

    in_doc = {id(w) for w in editor.doc.all_workpieces}
    for o in gc.get_objects():
        if isinstance(o, WorkPiece) and id(o) not in in_doc:
            return _holders(o)
    return []


def delete_cycles():
    """
    Import, select all, delete, in one document, again and again
    (opt-in, PERF_NEW_CYCLES): the resident set and glibc's heap in use
    after each cycle, then after the undo history is cleared, after a
    malloc_trim, and after the thread pools are renewed: how much of the
    growth the history holds and how much the allocators keep.
    """
    run_import = import_scene()

    def run():
        import gc

        after, in_use = [], []
        for i in range(NEW_CYCLES):
            if i:
                run_import()
            select_everything()
            timed_main(act("remove"))
            settle_quietly()
            time.sleep(3.0)
            after.append(read_status("VmRSS:"))
            in_use.append(on_main(_glibc_in_use_mb))
        depth = on_main(lambda: len(editor.history_manager.undo_stack))
        live_before = on_main(_live_counts)

        def clear():
            editor.history_manager.clear()
            gc.collect()

        on_main(clear)
        settle_quietly()
        time.sleep(3.0)
        cleared_rss = read_status("VmRSS:")
        cleared_in_use = on_main(_glibc_in_use_mb)
        live_cleared = on_main(_live_counts)
        holders = on_main(_survivor_holders)

        from swiftcut.shared.util import memory

        on_main(lambda: memory.trim_allocator(waits=[]))
        time.sleep(3.0)
        trimmed_rss = read_status("VmRSS:")
        on_main(
            lambda: memory.release_memory(waits=memory.recycle_thread_pools())
        )
        settle_quietly()
        time.sleep(5.0)
        recycled_rss = read_status("VmRSS:")
        return {
            "rss_mb_after_trim": trimmed_rss,
            "rss_mb_after_pools_recycled": recycled_rss,
            "rss_mb_after_delete": after,
            "glibc_in_use_mb_after_delete": in_use,
            "undo_depth": depth,
            "rss_mb_after_history_cleared": cleared_rss,
            "glibc_in_use_mb_after_history_cleared": cleared_in_use,
            "live_after_delete": live_before,
            "live_after_history_cleared": live_cleared,
            "survivor_holders": holders,
        }

    return run


def warm_up():
    """A one-shape scene imported, then File > New (PERF_WARM)."""
    scene = Path(tempfile.mkdtemp(prefix="warm-")) / "n1.dxf"
    fixture.make_dxf(scene, 1)
    on_main(
        lambda: editor.file.load_file_from_path(
            scene,
            mimetypes.guess_type(scene)[0],
            PassthroughSpec(),
            None,
            True,
        )
    )
    settle_quietly()
    on_main(win.project_cmd._do_create_new_project)
    settle_quietly()
    time.sleep(3.0)


def pan_zoomed():
    """
    Zoomed in 32 times on the shape nearest the bed's centre (as
    zoom_sweep centres), and settled; then the view panned frame by
    frame as gesture_pan does: the pan's frame stats, and in the
    record's settled_ms the time until all in view is rendered again.
    """

    def run():
        on_main(surface.unselect_all)
        on_main(lambda: surface.set_zoom(32.0))
        on_main(lambda: center_on(shape_targets()[0]))
        settle_quietly()
        frames = uiperf.drive(surface, gesture_pan, FRAMES, tail_s=0.5)
        return {
            "zoom": on_main(lambda: surface.zoom_level),
            **frame_stats(frames),
        }

    return run


def gesture_pan(i):
    sign = 1.0 if i < FRAMES // 2 else -1.0
    surface._suppress_ops()
    surface._pan_by_scroll_delta(10.0 * sign, 6.0 * sign)
    surface._defer_restore_ops()


def gesture_zoom(i):
    factor = ZOOM_STEP if i < FRAMES // 2 else 1.0 / ZOOM_STEP
    surface._suppress_ops()
    surface._zoom_about_point_live(
        surface.get_width() / 2.0,
        surface.get_height() / 2.0,
        surface.zoom_level * factor,
    )
    surface._defer_restore_ops()


def frames_of(step):
    def run():
        return frame_stats(uiperf.drive(surface, step, FRAMES, tail_s=0.5))

    return run


def rubber_band():
    """
    Press on the empty margin, drag a frame out over the bed, release:
    on_button_press, on_mouse_drag per frame, on_drag_end.
    """
    state = {}

    def find_empty():
        w, h = surface.get_width(), surface.get_height()
        for x, y in ((4, 4), (w - 4, 4), (4, h - 4), (w / 2, 4), (4, h / 2)):
            surface.on_motion(None, x, y)
            if surface._hovered_elem is None:
                return x, y
        raise RuntimeError("no empty spot on the canvas")

    def press():
        x, y = find_empty()
        gesture = mock_gesture(x, y)
        state.update(gesture=gesture, x=x, y=y, saved=surface._drag_gesture)
        surface._drag_gesture = gesture
        surface.on_button_press(gesture, 1, x, y)
        return surface._framing_selection

    def step(i):
        w, h = surface.get_width(), surface.get_height()
        # Toward the opposite corner, to its midpoint at the last frame.
        f = (i + 1) / FRAMES * 0.6
        sx = 1.0 if state["x"] < w / 2 else -1.0
        sy = 1.0 if state["y"] < h / 2 else -1.0
        surface.on_mouse_drag(state["gesture"], sx * w * f, sy * h * f)

    def release():
        surface.on_drag_end(state["gesture"], 0.0, 0.0)
        surface._drag_gesture = state["saved"]
        return len(surface.get_selected_items())

    def run():
        framing, press_ms = timed_main(press)
        frames = uiperf.drive(surface, step, FRAMES, tail_s=0.5)
        selected, release_ms = timed_main(release)
        return {
            "framing": framing,
            "selected": selected,
            "press_ms": press_ms,
            "release_ms": release_ms,
            **frame_stats(frames),
        }

    return run


def draw_bench():
    """
    draw_frame into an image surface, repeated, with everything selected
    and with nothing selected: the per-frame cost of the drawing alone
    (no GTK, no handler). A diagnosis aid ($PERF_ACTIONS=draw_bench).
    """

    def run():
        import cairo

        w, h = surface.get_width() * 2, surface.get_height() * 2

        def once():
            img = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
            ctx = cairo.Context(img)
            ctx.scale(2, 2)
            t = time.perf_counter()
            surface.draw_frame(ctx, surface.get_width(), surface.get_height())
            img.flush()
            return (time.perf_counter() - t) * 1000

        out = {}
        for label, select in (("selected", True), ("unselected", False)):
            on_main(surface.select_all if select else surface.unselect_all)
            settle_quietly()
            times = [on_main(once) for _ in range(15)]
            out[f"draw_{label}_ms_median"] = statistics.median(times)
            out[f"draw_{label}_ms_min"] = min(times)
        return out

    return run


def change_layer_step():
    """One layer's cut speed, as its step settings spin row sets it."""

    def run():
        step = editor.doc.layers[-1].workflow.steps[0]
        cmd = ChangePropertyCommand(
            target=step,
            property_name="cut_speed",
            new_value=step.cut_speed + 100,
            setter_method_name="set_cut_speed",
            name="Set speed",
        )
        _r, ms = timed_main(lambda: editor.history_manager.execute(cmd))
        return {"call_ms": ms}

    return run


def select_all_action():
    def run():
        on_main(surface.unselect_all)
        _r, ms = timed_main(act("select_all"))
        return {
            "call_ms": ms,
            "selected": len(on_main(surface.get_selected_items)),
        }

    return run


def set_visibility(visible):
    def run():
        layer = editor.doc.layers[-1]
        _r, ms = timed_main(
            lambda: editor.layer.set_layer_visibility(layer, visible)
        )
        return {"call_ms": ms}

    return run


def job_ready(recalculate=False):
    """
    The job after an edit, as Start / Export / the preview ask for it:
    one layer's cut speed changes (or Recalculate is pressed), then
    generate_job_artifact, timed until its callback: the rebuild of
    what the edit invalidated, the assembly of the pieces' ops and the
    encode node. (Asked with the job current, it returns at once.)
    """
    box = {}

    def run():
        done = threading.Event()
        pipeline = editor.pipeline

        def when_done(handle, error):
            box["handle"] = handle
            box["error"] = error
            done.set()

        def start():
            if recalculate:
                pipeline.recalculate()
            else:
                step = editor.doc.layers[-1].workflow.steps[0]
                editor.history_manager.execute(
                    ChangePropertyCommand(
                        target=step,
                        property_name="cut_speed",
                        new_value=step.cut_speed + 100,
                        setter_method_name="set_cut_speed",
                        name="Set speed",
                    )
                )
            pipeline.generate_job_artifact(when_done)

        t = time.perf_counter()
        on_main(start)
        if not done.wait(TIMEOUT_S):
            raise TimeoutError("the job never became ready")
        ms = (time.perf_counter() - t) * 1000
        if box["error"]:
            raise RuntimeError(f"job: {box['error']}")
        return {"job_ready_ms": ms}

    return run, box


def ruida_encode(box):
    """build_rd_bytes on the job's ops: the send path's encode."""

    def run():
        handle = box.get("handle") or editor.pipeline.get_existing_job_handle()
        assert handle is not None, "no job to encode"

        def encode():
            store = editor.pipeline.artifact_store
            machine = editor.context.machine
            with store.checkout_handle(handle) as artifact:
                ops = artifact.ops
                t = time.perf_counter()
                blob = build_rd_bytes(ops, machine, editor.doc)
                return {
                    "encode_ms": (time.perf_counter() - t) * 1000,
                    "rd_bytes": len(blob),
                    "rd_sha256": hashlib.sha256(blob).hexdigest(),
                    "op_count": len(ops),
                }

        return on_main(encode)

    return run


def job_sha256():
    """The send path's bytes of a job of the document as it is now."""
    done = threading.Event()
    box = {}

    def when_done(handle, error):
        box["handle"] = handle
        box["error"] = error
        done.set()

    on_main(lambda: editor.pipeline.generate_job_artifact(when_done))
    if not done.wait(TIMEOUT_S):
        raise TimeoutError("the job never became ready")
    if box["error"]:
        raise RuntimeError(f"job: {box['error']}")
    return ruida_encode(box)()["rd_sha256"]


def undo_job_bytes():
    """
    The job after delete-all then undo, and after group, ungroup and two
    undos, is byte for byte the job before: an undo puts every item back
    where it was. Raises when it is not.
    """

    def run():
        before = job_sha256()
        mark = history_depth()
        select_everything()
        timed_main(act("remove"))
        settle_quietly()
        timed_main(act("undo"))
        settle_quietly()
        after_delete = job_sha256()
        select_everything()
        timed_main(act("group"))
        settle_quietly()
        timed_main(act("ungroup"))
        settle_quietly()
        restore(mark)
        deselect()
        after_group = job_sha256()
        result = {
            "rd_sha256_before": before,
            "rd_sha256_after_undo_delete": after_delete,
            "rd_sha256_after_undo_group": after_group,
        }
        if not before == after_delete == after_group:
            raise AssertionError(f"job bytes changed by undo: {result}")
        return result

    return run


def add_tabs_cardinal():
    """
    Add Cardinal Tabs on every shape, selected, as the Tabs menu runs it
    (opt-in: monkey seed 61 hung 19 s there on 1000 shapes).
    """

    def run():
        _r, ms = timed_main(act("add-tabs-cardinal"))
        tabbed = on_main(
            lambda: sum(1 for wp in editor.doc.all_workpieces if wp.tabs)
        )
        return {"call_ms": ms, "tabbed": tabbed}

    return run


def preview():
    """The Preview toggle on, until the model exists and plays."""
    bar = win._time_estimate_overlay.preview_bar
    element = surface._job_preview_element

    def run():
        on_main(lambda: bar.speed_buttons[16].set_active(True))
        asked = time.perf_counter()
        on_main(lambda: bar.toggle.set_active(True))
        deadline = asked + TIMEOUT_S
        while not on_main(lambda: element.model is not None and bar.playing):
            if time.perf_counter() > deadline:
                raise TimeoutError("the preview never loaded")
            time.sleep(0.01)
        ready = time.perf_counter() - asked
        segments = on_main(lambda: len(element.model.segments))
        on_main(lambda: bar.set_playing(False))
        return {"preview_ready_ms": ready * 1000, "segments": segments}

    def off():
        on_main(lambda: bar.toggle.set_active(False))
        settle_quietly()

    return run, off


def first_items(count):
    """The first `count` shapes in document order."""

    def get():
        items = []
        for layer in editor.doc.layers:
            items.extend(layer.get_content_items())
        return items[:count]

    return on_main(get)


def sync_cards_calls():
    """
    How often the asset browser rebuilds its card grid (opt-in): the
    number of AssetBrowser._sync_cards calls, and their time, during a
    paste of 100, group all, ungroup, a delete of 100 and its undo, and
    delete all and its undo. Run on the old code and the new to compare.
    """

    def run():
        import gc

        from swiftcut.ui_gtk.doceditor.asset_browser import AssetBrowser

        calls = {"n": 0, "ms": 0.0}
        original = AssetBrowser._sync_cards

        def counting(self, doc):
            t = time.perf_counter()
            try:
                return original(self, doc)
            finally:
                calls["n"] += 1
                calls["ms"] += (time.perf_counter() - t) * 1000.0

        def browsers():
            return sum(isinstance(o, AssetBrowser) for o in gc.get_objects())

        mark = history_depth()
        out = {
            "assets": on_main(lambda: len(editor.doc.get_all_assets())),
            "browsers": on_main(browsers),
        }

        def step(name, fn):
            calls["n"], calls["ms"] = 0, 0.0
            fn()
            settle_quietly()
            out[f"{name}_calls"] = calls["n"]
            out[f"{name}_ms"] = round(calls["ms"], 1)

        on_main(lambda: setattr(AssetBrowser, "_sync_cards", counting))
        try:
            items = first_items(COPY_COUNT)
            on_main(surface.select_items, items)
            settle_quietly()
            on_main(lambda: surface.copy_requested.send(surface, items=items))
            step(
                "paste_100",
                lambda: on_main(lambda: surface.paste_requested.send(surface)),
            )
            select_everything()
            step("group_all", lambda: on_main(act("group")))
            step("ungroup", lambda: on_main(act("ungroup")))
            doomed = first_items(COPY_COUNT)
            on_main(surface.select_items, doomed)
            settle_quietly()
            step("delete_100", lambda: on_main(act("remove")))
            step("undo_delete_100", lambda: on_main(act("undo")))
            select_everything()
            step("delete_all", lambda: on_main(act("remove")))
            step("undo_delete_all", lambda: on_main(act("undo")))
        finally:
            on_main(lambda: setattr(AssetBrowser, "_sync_cards", original))
        restore(mark)
        deselect()
        return out

    return run


def forward_job_bytes():
    """
    The job after each bulk action, forward (opt-in): paste of 100,
    array 5 x 5, group all, ungroup, delete of 100, undo, redo. Run on
    the old code and the new, the hashes must match one by one: the
    rewritten bulk commands keep the cut order.
    """

    def run():
        mark = history_depth()
        out = {"import": job_sha256()}

        items = first_items(COPY_COUNT)
        on_main(surface.select_items, items)
        settle_quietly()
        on_main(lambda: surface.copy_requested.send(surface, items=items))
        on_main(lambda: surface.paste_requested.send(surface))
        settle_quietly()
        out["paste_100"] = job_sha256()

        members = first_items(ARRAY_UNIT)
        on_main(editor.group.group_items, members)
        settle_quietly()
        params = ArrayParams(
            mode=ArrayMode.GRID,
            grid=GridArrayParams(
                rows=5, cols=5, col_spacing_mm=2.0, row_spacing_mm=2.0
            ),
        )
        on_main(lambda: editor.array.create_array(members, params))
        settle_quietly()
        out["array_5x5"] = job_sha256()

        select_everything()
        timed_main(act("group"))
        settle_quietly()
        out["group_all"] = job_sha256()
        timed_main(act("ungroup"))
        settle_quietly()
        out["ungroup"] = job_sha256()

        doomed = first_items(COPY_COUNT)
        on_main(surface.select_items, doomed)
        settle_quietly()
        timed_main(act("remove"))
        settle_quietly()
        out["delete_100"] = job_sha256()
        timed_main(act("undo"))
        settle_quietly()
        out["undo"] = job_sha256()
        timed_main(act("redo"))
        settle_quietly()
        out["redo"] = job_sha256()

        restore(mark)
        deselect()
        return {f"rd_sha256_{k}": v for k, v in out.items()}

    return run


def copy_100():
    def run():
        items = first_items(COPY_COUNT)
        on_main(surface.select_items, items)
        settle_quietly()
        _r, ms = timed_main(
            lambda: surface.copy_requested.send(surface, items=items)
        )
        return {"copied": len(items), "call_ms": ms}

    return run


def paste_100():
    def run():
        _r, ms = timed_main(lambda: surface.paste_requested.send(surface))
        return {"call_ms": ms}

    return run


def array_5x5():
    """
    The array dialog's apply: create_array of the 20 shapes (grouped
    first, as a user would have them) on a 5 x 5 grid, then the
    selection of the originals and the copies.
    """
    state = {}

    def prepare():
        members = first_items(ARRAY_UNIT)
        group = on_main(editor.group.group_items, members)
        assert group is not None
        on_main(surface.select_items, members)
        settle_quietly()
        state["members"] = members

    def run():
        members = state["members"]
        params = ArrayParams(
            mode=ArrayMode.GRID,
            grid=GridArrayParams(
                rows=5, cols=5, col_spacing_mm=2.0, row_spacing_mm=2.0
            ),
        )

        def apply():
            created = editor.array.create_array(members, params)
            surface.select_items(list(members) + created)
            return len(created)

        created, ms = timed_main(apply)
        return {"created": created, "call_ms": ms}

    return prepare, run


def action_call(name):
    """A Gio action, timed on the main thread."""

    def run():
        _r, ms = timed_main(act(name))
        return {"call_ms": ms}

    return run


def save_project(path):
    def run():
        ok, ms = timed_main(lambda: editor.file.save_project_to_path(path))
        return {
            "call_ms": ms,
            "ok": bool(ok),
            "file_kb": path.stat().st_size / 1024,
        }

    return run


def load_project(path):
    def run():
        _r, ms = timed_main(lambda: win.load_project(path))
        return {"call_ms": ms}

    return run


def idle_cpu():
    """CPU % of the app and its workers, the document open, undisturbed."""
    pid = os.getpid()

    def total():
        s = procstat.sample_tree(pid)
        return sum(v.get("cpu_s") or 0 for v in s.values())

    def run():
        a, t0 = total(), time.monotonic()
        time.sleep(IDLE_S)
        b = total()
        return {
            "cpu_pct": 100.0 * (b - a) / (time.monotonic() - t0),
            "seconds": IDLE_S,
        }

    return run


def auto_layout():
    """
    Auto Layout on everything, as the Arrange menu runs it. Capped:
    a layout still running at the timeout is cancelled and recorded.
    """

    def run():
        probe = on_main(lambda: surface.get_selected_items()[0])
        p0 = on_main(lambda: tuple(probe.pos))
        _r, ms = timed_main(act("layout-pixel-perfect"))
        out = {"call_ms": ms, "probe_pos_before": p0}
        deadline = time.monotonic() + TIMEOUT_S
        # The worker's task runs for a while; the settle wait below
        # polls it, but cancel it ourselves at the cap.
        while time.monotonic() < deadline:
            if not on_main(lambda: task_mgr.has_tasks()):
                break
            time.sleep(0.1)
        else:
            on_main(task_mgr.cancel_task, AUTO_LAYOUT_KEY)
            out["cancelled_at_s"] = TIMEOUT_S
        time.sleep(0.5)  # its result is applied on the main loop
        out["probe_pos_after"] = on_main(lambda: tuple(probe.pos))
        dump = os.environ.get("PERF_LAYOUT_DUMP")
        if dump:
            # Every shape's place after the layout, in document order:
            # (name, x, y, angle), to compare two runs placement by
            # placement.
            def places():
                return [
                    (wp.name, *wp.pos, wp.angle)
                    for wp in editor.doc.all_workpieces
                ]

            with open(dump, "w", encoding="utf-8") as fh:
                json.dump(on_main(places), fh)
        return out

    return run


def main():
    global watchdog, paint, sampler
    if os.environ.get("PERF_SWITCH_INTERVAL"):
        sys.setswitchinterval(float(os.environ["PERF_SWITCH_INTERVAL"]))
    if os.environ.get("PERF_SAMPLER"):
        sampler = Sampler(os.environ["PERF_SAMPLER"])
    if os.environ.get("PERF_GC_DEFAULT"):
        # A "before" run of the gc tuning (swiftcut/shared/util/gc_tuning.py).
        import gc

        gc.set_threshold(2000, 10, 10)
    stacks = os.environ.get("PERF_STACKS")
    if stacks:
        # kill -USR1 <pid>: every thread's stack, to that file, for a
        # run that stands still (a main-thread freeze has no other
        # witness).
        faulthandler.register(
            signal.SIGUSR1,
            file=open(stacks, "a", encoding="utf-8"),  # noqa: SIM115 - kept open
            all_threads=True,
        )
    uiperf.settle(extra_s=1.0)
    watchdog = Watchdog()
    paint = PaintMeter()
    profile_draws()
    count_draw_callers()
    sample_stalls()
    setup_machine()
    uiperf.settle(extra_s=0.5)
    results["renderer"] = uiperf.renderer_name()
    results["canvas_px"] = on_main(
        lambda: (surface.get_width(), surface.get_height())
    )
    if WARM:
        warm_up()
    results["fresh"] = {
        "rss_mb": read_status("VmRSS:"),
        "rss_tree_mb": rss_tree_mb(),
        "warmed": WARM,
    }
    if MEMATTR:
        sys.path.insert(0, str(Path(__file__).resolve().parent / "diag"))
        import memattr

        _attr_fresh.append(on_main(memattr.snapshot))

    action("import", import_scene(), always=True)
    imported = results["actions"].get("import", {})
    if "error" in imported or "timeout_s" in imported:
        return
    results["structure"] = build_structure()
    settle_quietly()
    shot_dir = os.environ.get("PERF_SHOT_DIR")
    if shot_dir:
        take_shots(shot_dir)
        return
    tab_shot_dir = os.environ.get("PERF_TAB_SHOT_DIR")
    if tab_shot_dir:
        take_tab_shots(tab_shot_dir)
        return
    on_main(lambda: surface.set_zoom(1.0))
    settle_quietly()
    action("idle_cpu", idle_cpu())

    action("draw_bench", draw_bench())
    action("select_all", select_all_action())
    settle_quietly()
    mark = history_depth()
    action("drag_all", drag_all())
    restore(mark)
    action("nudge", nudge())
    restore(mark)
    action("nudge_repeat", nudge_repeat())
    restore(mark)
    action("drag_interleaved", drag_interleaved(), opt_in=True)
    restore(mark)
    action("pan_selected", frames_of(gesture_pan))
    fit()
    deselect()
    action("pan", frames_of(gesture_pan))
    fit()
    action("zoom", frames_of(gesture_zoom))
    fit()
    action("zoom_sweep", zoom_sweep(), opt_in=True)
    fit()
    action("pan_zoomed", pan_zoomed(), opt_in=True)
    fit()
    action("rubber_band", rubber_band())
    deselect()
    fit()

    action("layer_step_change", change_layer_step())
    restore(mark)
    action("layer_hide", set_visibility(False))
    action("layer_show", set_visibility(True))
    restore(mark)

    run_recalc, _box = job_ready(recalculate=True)
    action("job_ready_recalculate", run_recalc)
    run_job, box = job_ready()
    action("job_ready_after_edit", run_job)
    action("ruida_encode", ruida_encode(box))
    run_preview, preview_off = preview()
    action("preview_ready", run_preview)
    preview_off()
    restore(mark)

    select_everything()
    action("group_all", action_call("group"))
    action("ungroup_all", action_call("ungroup"))
    restore(mark)
    deselect()

    action("copy_100", copy_100())
    action("paste_100", paste_100())
    restore(mark)
    deselect()

    prepare, run_array = array_5x5()
    if not ONLY or "array_5x5" in ONLY:
        prepare()
    action("array_5x5", run_array)
    restore(mark)
    deselect()

    select_everything()
    action("delete_all", action_call("remove"))
    action("undo_delete", action_call("undo"))
    action("redo_delete", action_call("redo"))
    restore(mark)
    deselect()
    action("undo_job_bytes", undo_job_bytes(), opt_in=True)
    action("forward_job_bytes", forward_job_bytes(), opt_in=True)
    action("sync_cards_calls", sync_cards_calls(), opt_in=True)
    action("delete_cycles", delete_cycles(), opt_in=True)
    if "add_tabs_cardinal" in ONLY:
        select_everything()
        action("add_tabs_cardinal", add_tabs_cardinal(), opt_in=True)
        # With the 4N tab handles in view: the frames of a pan, and the
        # frames drawn while nothing happens (opt-in, after the tabs).
        deselect()
        fit()
        action("pan_tabs", frames_of(gesture_pan), opt_in=True)
        fit()
        action("idle_tabs", idle_cpu(), opt_in=True)
        restore(mark)
        deselect()

    path = Path(tempfile.mkdtemp(prefix="scaling-")) / "scaling.ryp"
    action("save_ryp", save_project(path))
    action("load_ryp", load_project(path))
    results["project_json_kb"] = len(project_json(editor.doc)) / 1024

    select_everything()
    action("auto_layout", auto_layout())
    action("file_new", file_new(), opt_in=True)
    if "new_cycles" in ONLY:  # only when named: it takes a while
        action("new_cycles", new_cycles())


uiperf.run(main)
