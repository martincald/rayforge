"""uiscript (P6): the main-thread cost of a crash-recovery snapshot in
the running app, with its canvas, at N shapes.

Scripted runs take no snapshots of their own, so this one attaches a
recovery Autosaver to the live editor (snapshots into a private
folder, the capture's slices at idle priority, as the app runs it)
and starts a snapshot RUNS times, 2 s apart with canvas work between
(select all, unselect), so the collector's count is somewhere else
each time. For each: the capture's slices (count, longest and its
main-thread CPU time, which tells a slow slice from a kept-waiting
one, restarts, wall time from start to the last), the longest gap of
a 5 ms main-loop tick from the start until the write is done plus
250 ms, the collector
passes in that window (thread, ms), then the same window with no
snapshot, as the baseline. ``worst`` is the largest of all runs;
``gate_passed``: every run written, its stall under GATE_MS.

Env: PERF_SCENE (DXF), PERF_N, PERF_OUT (JSON), PERF_RUNS (default 5),
PERF_IMAGE_MIB (an imported image of that many MiB, default none).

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

from swiftcut.core.source_asset import SourceAsset  # noqa: E402
from swiftcut.core.vectorization_spec import PassthroughSpec  # noqa: E402
from swiftcut.doceditor import recovery  # noqa: E402
from swiftcut.image.svg.renderer import SvgRenderer  # noqa: E402

SCENE = Path(os.environ["PERF_SCENE"])
N = int(os.environ["PERF_N"])
RUNS = int(os.environ.get("PERF_RUNS", "5"))
IMAGE_MIB = int(os.environ.get("PERF_IMAGE_MIB", "0"))
GATE_MS = 50.0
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


def written_at(store) -> int:
    try:
        return store.snapshot_path.stat().st_mtime_ns
    except FileNotFoundError:
        return 0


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
    if IMAGE_MIB:
        image = SourceAsset(
            source_file=Path("photo.png"),
            original_data=os.urandom(IMAGE_MIB << 20),
            renderer=SvgRenderer(),
        )
        on_main(lambda: editor.doc.add_asset(image))
    folder = Path(tempfile.mkdtemp(prefix="recovery-stall-"))
    store = recovery.RecoveryStore(folder)
    saver = on_main(
        lambda: recovery.Autosaver(editor, store, schedule=GLib.idle_add)
    )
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
        before = written_at(store)
        start = time.perf_counter()
        capture = on_main(saver.begin_snapshot)
        assert capture is not None
        while not capture.done:
            time.sleep(0.002)
        captured = time.perf_counter()
        # done is set a moment before the write is queued: wait for the
        # file, not for the (still idle) writer.
        while capture.complete and written_at(store) == before:
            time.sleep(0.002)
        written = time.perf_counter()
        time.sleep(0.25)
        end = time.perf_counter()
        time.sleep(0.5)
        quiet_start = time.perf_counter()
        time.sleep(end - start)
        quiet_end = time.perf_counter()
        runs.append(
            {
                "slices": capture.slices,
                "longest_slice_ms": round(capture.longest_slice_s * 1000, 1),
                "longest_slice_cpu_ms": round(
                    capture.longest_slice_cpu_s * 1000, 1
                ),
                "restarts": capture.restarts,
                "written": capture.complete,
                "capture_wall_ms": round((captured - start) * 1000, 1),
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
    worst = max(r["stall_ms"] for r in runs)
    uiperf.write_result(
        {
            "gate_passed": worst < GATE_MS and all(r["written"] for r in runs),
            "n": N,
            "pieces": pieces,
            "snapshot_kb": round(size_kb),
            "worst_stall_ms": worst,
            "worst_slice_ms": max(r["longest_slice_ms"] for r in runs),
            "image_mib": IMAGE_MIB,
            "runs": runs,
        }
    )


uiperf.run(main)
