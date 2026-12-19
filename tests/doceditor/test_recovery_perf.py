"""
The recovery snapshot does not stall the main thread: at 3000 shapes
(the bench's fixture, imported as separate shapes) the main-thread step
takes well under the 50 ms gate, and while the worker writes the main
thread is never kept waiting for the interpreter lock that long.

The gate is 50 ms: no run may reach it, and the median must stay
under two thirds of it, so a loaded machine (wall times +-30 %) does
not make the tests flaky. Run with -s to see the numbers.
"""

import asyncio
import base64
import importlib.util
import json
import os
import statistics
import threading
import time
import zipfile
from pathlib import Path

import pytest
import pytest_asyncio

from swiftcut.core.source_asset import SourceAsset
from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.doceditor import recovery
from swiftcut.doceditor.file_cmd import project_json
from swiftcut.image.svg.renderer import SvgRenderer
from swiftcut.shared.util.gc_tuning import tune_gc


def _load_fixture_module():
    path = (
        Path(__file__).parents[2] / "scripts" / "perf" / "scaling_fixture.py"
    )
    spec = importlib.util.spec_from_file_location("scaling_fixture", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scaling_fixture = _load_fixture_module()
N = 3000
GATE_MS = 50.0
LIMIT_MS = GATE_MS * 2 / 3


def _longest_main_thread_gap(work) -> float:
    """
    Runs work on a thread while this (main) thread wakes every 1 ms:
    the longest time between two wakes, in ms.
    """
    done = threading.Event()

    def run():
        try:
            work()
        finally:
            done.set()

    thread = threading.Thread(target=run)
    last = time.perf_counter()
    worst = 0.0
    thread.start()
    while True:
        finished = done.is_set()
        time.sleep(0.001)
        now = time.perf_counter()
        worst = max(worst, now - last)
        last = now
        if finished:
            break
    thread.join()
    return worst * 1000


@pytest_asyncio.fixture(params=[N, 10000], ids=lambda n: f"n{n}")
async def big_editor(
    request, doc_editor, task_mgr, tmp_path, test_machine_and_config
):
    n = request.param
    machine, _config = test_machine_and_config
    machine.set_axis_extents(*scaling_fixture.BED_MM)
    dxf = tmp_path / "shapes.dxf"
    scaling_fixture.make_dxf(dxf, n)
    doc_editor.file.load_file_from_path(
        dxf, None, PassthroughSpec(), split_paths=True
    )
    deadline = time.monotonic() + 300
    while task_mgr.has_tasks():
        assert time.monotonic() < deadline, "import did not finish"
        await asyncio.sleep(0.05)
    await doc_editor.wait_until_settled(timeout=300)
    assert len(doc_editor.doc.all_workpieces) == n
    tune_gc()  # as the app runs
    return doc_editor


@pytest.mark.asyncio
async def test_snapshot_capture_slices(big_editor):
    """
    The capture runs in slices of SLICE_S (each ends after the unit in
    hand), however big the document; the whole of it, at once, is only
    printed for comparison.
    """
    n = len(big_editor.doc.all_workpieces)
    start = time.perf_counter()
    recovery.capture(big_editor)
    whole = (time.perf_counter() - start) * 1000
    longest, counts = [], []
    for _ in range(5):
        sliced = recovery.SlicedCapture(big_editor)
        while not sliced.step():
            pass
        assert sliced.restarts == 0
        longest.append(sliced.longest_slice_s * 1000)
        counts.append(sliced.slices)
    # A change just before the last slice: the next one lets go of
    # nearly all of it and starts over.
    sliced = recovery.SlicedCapture(big_editor)
    while sliced.slices < min(counts) - 1:
        assert not sliced.step()
    big_editor.doc.all_workpieces[0].name = "renamed"
    while not sliced.step():
        pass
    assert sliced.restarts == 1 and sliced.complete
    restarted = sliced.longest_slice_s * 1000
    print(
        f"\ncapture at N={n}: longest slice {[round(t, 1) for t in longest]}"
        f" ms, slices {counts}; all at once {whole:.1f} ms; starting over"
        f" before the last slice: longest {restarted:.1f} ms"
    )
    assert statistics.median(longest) < 2 * recovery.SLICE_S * 1000
    assert max(longest) < LIMIT_MS
    assert restarted < LIMIT_MS


@pytest.mark.asyncio
async def test_snapshot_write_does_not_hold_the_main_thread(
    big_editor, tmp_path
):
    n = len(big_editor.doc.all_workpieces)
    store = recovery.RecoveryStore(tmp_path / "recovery")
    gaps = []
    for _ in range(3):
        frozen, meta = recovery.capture(big_editor)
        gaps.append(
            _longest_main_thread_gap(
                lambda f=frozen, m=meta: store.write(f, m, store.epoch)
            )
        )
    data = big_editor.doc.to_dict()
    one_shot = _longest_main_thread_gap(lambda: json.dumps(data, indent=2))
    print(
        f"\nlongest main-thread gap while writing at N={n}: "
        f"{[round(g, 1) for g in gaps]} ms; "
        f"{store.snapshot_path.stat().st_size / 1024:.0f} KB "
        f"(one json.dumps on a thread instead: {one_shot:.1f} ms)"
    )
    assert statistics.median(gaps) < LIMIT_MS
    assert max(gaps) < GATE_MS
    with zipfile.ZipFile(store.snapshot_path) as zf:
        written = json.loads(zf.read("project.json"))
    assert written == json.loads(project_json(big_editor.doc))
    store.finish()


@pytest.mark.asyncio
@pytest.mark.parametrize("mib", [8, 32, 96])
async def test_snapshot_with_a_large_embedded_image(doc_editor, tmp_path, mib):
    """
    An imported image's bytes are kept as they are on the main thread
    (to_dict would make base64 text of them there, as a save does: its
    time is printed); the writer makes the text, a piece at a time.
    Neither may hold the main thread for 50 ms.
    """
    data = os.urandom(mib << 20)
    doc_editor.doc.add_asset(
        SourceAsset(
            source_file=Path("photo.png"),
            original_data=data,
            renderer=SvgRenderer(),
        )
    )
    start = time.perf_counter()
    base64.b64encode(data)
    base64_ms = (time.perf_counter() - start) * 1000
    times = []
    for _ in range(3):
        start = time.perf_counter()
        frozen, meta = recovery.capture(doc_editor)
        times.append((time.perf_counter() - start) * 1000)
    store = recovery.RecoveryStore(tmp_path / "recovery")
    gaps = [
        _longest_main_thread_gap(
            lambda: store.write(frozen, meta, store.epoch)
        )
        for _ in range(3)
    ]
    print(
        f"\n{mib} MiB image: capture {[round(t, 1) for t in times]} ms "
        f"(its base64 alone {base64_ms:.1f} ms); longest main-thread gap "
        f"while writing {[round(g, 1) for g in gaps]} ms"
    )
    assert max(times) < GATE_MS
    assert max(gaps) < GATE_MS
    with zipfile.ZipFile(store.snapshot_path) as zf:
        written = json.loads(zf.read("project.json"))
    assert written == json.loads(project_json(doc_editor.doc))
    store.finish()
