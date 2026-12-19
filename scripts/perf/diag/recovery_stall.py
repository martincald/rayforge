"""uiscript (P6): the main-thread cost of a crash-recovery snapshot in
the running app, with its canvas, at N shapes.

Scripted runs take no snapshots of their own, so this one attaches a
recovery Autosaver to the live editor (snapshots into a private
folder) and forces a snapshot RUNS times, 2 s apart with canvas work
between (select all, unselect), so the collector's count is somewhere
else each time. For each: the main-thread step (``capture``, inside
snapshot_now; wall and main-thread CPU time, which tells a slow step
from a preempted one), the longest gap of a 5 ms main-loop tick from the
snapshot until the write is done plus 250 ms, the collector passes in
that window (thread, ms), then the same window with no snapshot, as the
baseline. ``worst`` is the largest stall of all runs.

Env: PERF_SCENE (DXF), PERF_N, PERF_OUT (JSON), PERF_RUNS (default 5).

    PERF_SCENE=n3000.dxf PERF_N=3000 PERF_OUT=/abs/out.json \\
    scripts/with_xvfb.sh pixi run python scripts/perf/launch.py \\
        --config <fresh config> --uiscript scripts/perf/diag/recovery_stall.py
"""

import gc
import itertools
import mimetypes
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import uiperf  # noqa: E402
from gi.repository import GLib  # noqa: E402
from uiperf import on_main, settle, win  # noqa: E402

from swiftcut.core.vectorization_spec import PassthroughSpec  # noqa: E402
from swiftcut.doceditor import recovery  # noqa: E402

SCENE = Path(os.environ["PERF_SCENE"])
N = int(os.environ["PERF_N"])
RUNS = int(os.environ.get("PERF_RUNS", "5"))
uiperf.PRIORITY = GLib.PRIORITY_DEFAULT
editor = win.doc_editor
ticks: list[float] = []
passes: list[tuple[float, float, str]] = []
_pass_start: dict[int, float] = {}


def on_gc(phase, _info):
    now = time.perf_counter()
    ident = threading.get_ident()
    if phase == "start":
        _pass_start[ident] = now
    elif ident in _pass_start:
        start = _pass_start.pop(ident)
        passes.append((start, now, threading.current_thread().name))


def passes_in(start, end):
    return [
        [name, round((b - a) * 1000, 1)]
        for a, b, name in passes
        if start <= a <= end
    ]


def tick():
    ticks.append(time.perf_counter())
    return GLib.SOURCE_CONTINUE


def longest_gap(start, end):
    inside = [t for t in ticks if start <= t <= end]
    before = [t for t in ticks if t < start]
    if before:
        inside.insert(0, before[-1])
    if len(inside) < 2:
        return 0.0
    return max(b - a for a, b in itertools.pairwise(inside)) * 1000


def main():
    on_main(
        lambda: editor.file.load_file_from_path(
            SCENE,
            mimetypes.guess_type(SCENE)[0],
            PassthroughSpec(),
            None,
            True,
        )
    )
    settle(extra_s=2.0, timeout_s=900)
    pieces = on_main(lambda: len(editor.doc.all_workpieces))
    folder = Path(tempfile.mkdtemp(prefix="recovery-stall-"))
    store = recovery.RecoveryStore(folder)
    saver = on_main(lambda: recovery.Autosaver(editor, store))
    assert saver is not None
    on_main(lambda: GLib.timeout_add(5, tick))
    gc.callbacks.append(on_gc)
    time.sleep(1.0)
    runs = []
    for _ in range(RUNS):
        on_main(win.surface.select_all)
        time.sleep(0.5)
        on_main(win.surface.unselect_all)
        time.sleep(1.5)
        start = time.perf_counter()

        def snapshot():
            t0, c0 = time.perf_counter(), time.thread_time()
            saver.snapshot_now()
            wall = time.perf_counter() - t0
            return wall * 1000, (time.thread_time() - c0) * 1000

        capture_ms, capture_cpu_ms = on_main(snapshot) or (0.0, 0.0)
        saver.wait(60)
        written = time.perf_counter()
        time.sleep(0.25)
        end = time.perf_counter()
        time.sleep(0.5)
        quiet_start = time.perf_counter()
        time.sleep(end - start)
        quiet_end = time.perf_counter()
        runs.append(
            {
                "capture_ms": round(capture_ms, 1),
                "capture_cpu_ms": round(capture_cpu_ms, 1),
                "write_ms": round((written - start) * 1000, 1),
                "stall_ms": round(longest_gap(start, end), 1),
                "gc_passes": passes_in(start, end),
                "baseline_stall_ms": round(
                    longest_gap(quiet_start, quiet_end), 1
                ),
            }
        )
    gc.callbacks.remove(on_gc)
    size_kb = store.snapshot_path.stat().st_size / 1024
    on_main(saver.stop)
    on_main(store.finish)
    uiperf.write_result(
        {
            "n": N,
            "pieces": pieces,
            "snapshot_kb": round(size_kb),
            "worst_stall_ms": max(r["stall_ms"] for r in runs),
            "worst_capture_ms": max(r["capture_ms"] for r in runs),
            "runs": runs,
        }
    )


uiperf.run(main)
