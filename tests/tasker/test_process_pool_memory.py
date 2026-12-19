"""
Auto Layout is the only task that runs in the worker processes, one at
a time, yet the pool started one worker per core and kept them all:
at 3000 shapes 23 idle workers held 660 MB of the 1564 MB that the
app's process tree peaked at, and the worker that did the layout kept
its 144 MB, with the two manager processes, after it was done.
"""

import multiprocessing
import os
import signal
import threading
import time
from pathlib import Path

import pytest

from swiftcut.shared.tasker.manager import TaskManager
from swiftcut.shared.tasker.proxy import ExecutionContextProxy
from swiftcut.shared.tasker.task import Task


def wait_for_file(context: ExecutionContextProxy, path: str) -> str:
    """Runs until the file exists (or 30 s pass)."""
    deadline = time.monotonic() + 30
    while not Path(path).exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    return "went"


def until_cancelled(context: ExecutionContextProxy) -> str:
    """Runs until cancelled (or 30 s pass), like a layout piece by piece."""
    deadline = time.monotonic() + 30
    while not context.is_cancelled() and time.monotonic() < deadline:
        time.sleep(0.01)
    return "stopped"


def quick(context: ExecutionContextProxy, value: str) -> str:
    return value


def _children() -> set[int]:
    return {p.pid for p in multiprocessing.active_children() if p.pid}


def _eventually(predicate, timeout: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


@pytest.fixture
def manager(monkeypatch):
    """A TaskManager on a machine of 8 cores, no worker count set."""
    monkeypatch.delenv("RAYFORGE_MAX_WORKERS", raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    tm = TaskManager(main_thread_scheduler=lambda f, *a, **kw: f(*a, **kw))
    yield tm
    tm.shutdown()


def test_the_pool_starts_one_worker_whatever_the_cores(
    manager: TaskManager, tmp_path
):
    go = tmp_path / "go"
    done = threading.Event()
    manager.run_process(
        wait_for_file, str(go), key="layout", when_done=lambda t: done.set()
    )
    assert _eventually(lambda: manager._pool is not None)
    pool = manager._pool
    try:
        assert len(pool._workers) == 1
    finally:
        go.touch()
    assert done.wait(30)


def test_the_workers_exit_once_the_last_task_is_done(manager: TaskManager):
    before = _children()
    results: list[Task] = []
    done = threading.Event()

    def on_done(task: Task):
        results.append(task)
        done.set()

    manager.run_process(quick, "laid out", key="layout", when_done=on_done)
    assert done.wait(30)
    assert results[0].result() == "laid out"
    # The worker and both manager processes go: nothing is left of the
    # pool until the next task starts one.
    assert _eventually(lambda: not (_children() - before), timeout=15), (
        f"still running: {sorted(_children() - before)}"
    )
    assert manager._pool is None


def test_a_task_after_the_pool_went_starts_a_new_one(manager: TaskManager):
    before = _children()
    for value in ("first", "second"):
        results: list[Task] = []
        done = threading.Event()

        def on_done(task: Task, results=results, done=done):
            results.append(task)
            done.set()

        manager.run_process(quick, value, key="layout", when_done=on_done)
        assert done.wait(30)
        assert results[0].result() == value
        assert _eventually(lambda: not (_children() - before), timeout=15)


def test_a_task_started_when_the_last_one_ends_runs(manager: TaskManager):
    """A when_done that starts the next task: the pool is not let go
    under it."""
    results: list[Task] = []
    done = threading.Event()

    def second_done(task: Task):
        results.append(task)
        done.set()

    def first_done(task: Task):
        manager.run_process(
            quick, "next", key="layout-2", when_done=second_done
        )

    manager.run_process(quick, "first", key="layout", when_done=first_done)
    assert done.wait(30)
    assert results[0].get_status() == "completed"
    assert results[0].result() == "next"


def test_a_layout_replaced_while_it_runs_lets_the_next_one_run(
    manager: TaskManager,
):
    """With one worker, the cancelled layout holds it until it sees it
    is cancelled; then the one that replaced it runs."""
    results: list[Task] = []
    done = threading.Event()

    def on_done(task: Task):
        results.append(task)
        done.set()

    manager.run_process(until_cancelled, key="layout")
    assert _eventually(
        lambda: (
            manager._pool is not None and bool(manager._pool._worker_task_map)
        )
    )
    started = time.monotonic()
    manager.run_process(quick, "again", key="layout", when_done=on_done)
    assert done.wait(30)
    assert results[0].get_status() == "completed"
    assert results[0].result() == "again"
    assert time.monotonic() - started < 10


def test_a_when_done_that_raises_still_lets_the_pool_go(monkeypatch):
    """As the app's scheduler does, an error in a callback is logged;
    the pool goes all the same."""
    monkeypatch.delenv("RAYFORGE_MAX_WORKERS", raising=False)
    errors: list[Exception] = []

    def scheduler(f, *args, **kwargs):
        try:
            f(*args, **kwargs)
        except Exception as e:  # noqa: BLE001 - recorded for the test
            errors.append(e)

    tm = TaskManager(main_thread_scheduler=scheduler)
    try:
        before = _children()

        def on_done(task: Task):
            raise RuntimeError("the layout could not be applied")

        tm.run_process(quick, "laid out", key="layout", when_done=on_done)
        assert _eventually(lambda: bool(errors))
        assert _eventually(lambda: not (_children() - before), timeout=15)
        assert tm._pool is None
    finally:
        tm.shutdown()


def test_a_worker_that_dies_leaves_no_process_behind(
    manager: TaskManager, tmp_path
):
    """The dead worker's task fails; the replacement the pool starts
    for it goes with the idle pool, not left behind."""
    before = _children()
    results: list[Task] = []
    done = threading.Event()

    def on_done(task: Task):
        results.append(task)
        done.set()

    manager.run_process(
        wait_for_file, str(tmp_path / "never"), key="layout", when_done=on_done
    )
    assert _eventually(
        lambda: (
            manager._pool is not None and bool(manager._pool._worker_task_map)
        )
    )
    pid = next(iter(manager._pool._worker_task_map))
    os.kill(pid, signal.SIGKILL)
    assert done.wait(30)
    assert results[0].get_status() == "failed"
    assert _eventually(lambda: not (_children() - before), timeout=20), (
        f"still running: {sorted(_children() - before)}"
    )
