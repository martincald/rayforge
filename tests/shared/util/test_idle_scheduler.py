"""The idle scheduler: calls in order, jobs in slices of a time budget,
one main-loop iteration per slice, replace/cancel/flush, busy."""

import sys
import threading

import pytest
from gi.repository import GLib

from swiftcut.shared.util.idle_scheduler import IdleScheduler

pytestmark = pytest.mark.ui


class _Clock:
    """Each read advances time by one unit's cost."""

    def __init__(self, step):
        self.t = 0.0
        self.step = step

    def __call__(self):
        self.t += self.step
        return self.t


def _iterate(times=1):
    ctx = GLib.MainContext.default()
    for _ in range(times):
        ctx.iteration(False)


def _drain(sched, limit=10000):
    """Iterations until nothing is pending (calls and jobs)."""
    ctx = GLib.MainContext.default()
    n = 0
    while sched._armed and n < limit:
        ctx.iteration(False)
        n += 1
    return n


def _job(log, name, count):
    for i in range(count):
        log.append((name, i))
        yield


def test_calls_run_in_order_across_slices():
    sched = IdleScheduler(budget_s=0.010, clock=_Clock(0.001))
    log = []
    for i in range(100):
        sched.call_soon(log.append, i)
    iterations = _drain(sched)
    assert log == list(range(100))
    # About ten calls per slice of 10 ms at 1 ms each: never all in one.
    assert iterations >= 9


def test_calls_from_threads_all_arrive():
    sched = IdleScheduler()
    log = []
    threads = [
        threading.Thread(
            target=lambda k=k: [sched.call_soon(log.append, k)] * 1
        )
        for k in range(50)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    _drain(sched)
    assert sorted(log) == list(range(50))


def test_jobs_take_turns_and_end():
    sched = IdleScheduler(budget_s=0.004, clock=_Clock(0.001))
    log = []
    sched.submit("a", _job(log, "a", 6), 6)
    sched.submit("b", _job(log, "b", 6), 6)
    _iterate()
    names = [name for name, _i in log]
    # One slice ran units of both jobs, not all of one first.
    assert "a" in names and "b" in names
    _drain(sched)
    assert [i for n, i in log if n == "a"] == list(range(6))
    assert [i for n, i in log if n == "b"] == list(range(6))
    assert not sched.pending()


def test_submit_replaces_the_pending_job_of_its_key():
    sched = IdleScheduler(budget_s=0.002, clock=_Clock(0.001))
    log = []
    sched.submit("k", _job(log, "old", 100), 100)
    _iterate()
    sched.submit("k", _job(log, "new", 3), 3)
    _drain(sched)
    olds = [i for n, i in log if n == "old"]
    assert len(olds) < 100
    assert [i for n, i in log if n == "new"] == [0, 1, 2]


def test_flush_runs_only_its_tag():
    sched = IdleScheduler()
    log = []
    sched.submit("c", _job(log, "c", 5), 5, tag="canvas")
    sched.submit("p", _job(log, "p", 5), 5, tag="panel")
    sched.flush("canvas")
    assert [n for n, _i in log] == ["c"] * 5
    assert sched.pending("panel") and not sched.pending("canvas")
    sched.flush()
    assert not sched.pending()


def test_cancel_and_busy_signal():
    sched = IdleScheduler()
    seen = []
    sched.busy_changed.connect(
        lambda sender, busy: seen.append(busy), weak=False
    )
    log = []
    sched.submit("a", _job(log, "a", 5), 5)
    sched.submit("b", _job(log, "b", 5), 5)
    sched.cancel("a")
    assert seen == [True]
    sched.flush()
    assert seen == [True, False]
    assert [n for n, _i in log] == ["b"] * 5
    assert sched.progress() == (0, 0)


def test_a_failing_unit_or_call_does_not_stop_the_others(monkeypatch):
    sched = IdleScheduler()
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda *a: errors.append(a[0]))
    log = []

    def bad_job():
        yield
        raise ValueError("job")

    def bad_call():
        raise KeyError("call")

    sched.submit("bad", bad_job(), 2)
    sched.submit("good", _job(log, "good", 3), 3)
    sched.call_soon(bad_call)
    sched.call_soon(log.append, ("call", 0))
    _drain(sched)
    assert errors == [ValueError, KeyError] or sorted(
        e.__name__ for e in errors
    ) == ["KeyError", "ValueError"]
    assert ("call", 0) in log
    assert [i for n, i in log if n == "good"] == [0, 1, 2]
    assert not sched.pending()


def test_slice_units_caps_a_job_per_slice():
    sched = IdleScheduler(budget_s=1.0, clock=_Clock(0.0001))
    log = []
    sched.submit("rows", _job(log, "rows", 10), 10, slice_units=4)
    _iterate()
    assert len(log) == 4
    _drain(sched)
    assert len(log) == 10


def test_calls_go_before_the_next_unit_of_a_job():
    sched = IdleScheduler(budget_s=1.0, clock=_Clock(0.0001))
    log = []
    sched.submit("job", _job(log, "job", 50), 50, slice_units=5)
    _iterate()
    sched.call_soon(log.append, ("call", 0))
    _iterate()
    assert log[5] == ("call", 0)


def test_a_stream_of_calls_leaves_the_jobs_half_the_budget():
    sched = IdleScheduler(budget_s=0.008, clock=_Clock(0.001))
    log = []

    def again(n):
        log.append(("call", n))
        sched.call_soon(again, n + 1)  # a call that never runs out

    sched.submit("job", _job(log, "job", 10), 10)
    sched.call_soon(again, 0)
    _iterate()
    sched.cancel("job")
    sched.reset()

    assert ("job", 0) in log


def test_flush_skips_a_job_cancelled_by_another():
    sched = IdleScheduler(budget_s=1.0, clock=_Clock(0.0001))
    log = []

    class Plain:
        """An iterator without close()."""

        def __iter__(self):
            return self

        def __next__(self):
            log.append("b")
            raise StopIteration

    def first():
        log.append("a")
        sched.cancel("b")
        yield

    sched.submit("a", first(), 1, tag="t")
    sched.submit("b", Plain(), 1, tag="t")
    sched.flush("t")

    assert log == ["a"] and not sched.busy


def test_a_raising_busy_receiver_does_not_stop_the_scheduler(monkeypatch):
    """
    Fable review: the last job ends inside a slice and a busy_changed
    receiver raises; the exception left the idle callback, GLib dropped
    the source while the scheduler still counted itself armed, and no
    call or job ran again (pipeline results, a background load's end).
    """
    sched = IdleScheduler()
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda *a: errors.append(a[0]))

    def raising(sender, busy):
        if not busy:
            raise RuntimeError("receiver")

    sched.busy_changed.connect(raising, weak=False)
    log = []
    sched.submit("a", _job(log, "a", 2), 2)
    _drain(sched)
    assert [i for n, i in log if n == "a"] == [0, 1]
    assert errors == [RuntimeError]

    sched.call_soon(log.append, ("later", 0))
    _iterate(5)
    assert ("later", 0) in log, "the scheduler still runs calls"
