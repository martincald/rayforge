"""
Main-thread work in short slices, so the window keeps drawing and
answering while thousands of shapes come or go.

Two kinds of work share one GLib idle source and one time budget per
main-loop iteration (BUDGET_S):

* calls (call_soon, from any thread): one-shot callables, run in the
  order they came, before any job's next unit. The task manager hands
  its main-thread callbacks here. A burst of thousands of them (one
  per pipeline result) used to be thousands of idle sources, which
  GLib dispatches all in one iteration: one long freeze.
* jobs (submit, main thread only): an iterator per consumer (a canvas
  layer, a layers-panel card), one unit of work per step. Jobs take
  turns with each other. A job submitted under a key that has one
  pending replaces it: a consumer reconciles against the live model,
  so the newest reconcile covers the older one.

Whatever needs the whole result now (a click, select all) flushes the
jobs of its tag first (flush). busy_changed says when the first job
starts and the last one ends, on the main thread; progress counts the
units of the jobs of that busy period.
"""

import logging
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Hashable, Iterator
from typing import Any

from blinker import Signal
from gi.repository import GLib

logger = logging.getLogger(__name__)

#: Main-thread time per main-loop iteration, in seconds.
BUDGET_S = 0.008
#: A change of at most this many units is applied at once, in the
#: handler that heard of it: one shape added or removed stays
#: synchronous, as before.
INLINE_UNITS = 48


class _Job:
    __slots__ = ("done", "key", "slice_units", "tag", "units", "work")

    def __init__(self, key, work, units, tag, slice_units):
        self.key = key
        self.work = work
        self.units = units
        self.done = 0
        self.tag = tag
        self.slice_units = slice_units


class IdleScheduler:
    """See the module docstring."""

    def __init__(
        self,
        budget_s: float = BUDGET_S,
        clock: Callable[[], float] = time.perf_counter,
    ):
        self.budget_s = budget_s
        self._clock = clock
        self._lock = threading.Lock()
        self._calls: deque = deque()
        self._jobs: dict[Hashable, _Job] = {}
        self._armed = False
        self._running: set[Hashable] = set()
        self._next = 0
        self._busy = False
        self._units_total = 0
        self._units_done = 0
        self.busy_changed = Signal()

    # ---------------------------------------------------------- calls

    def call_soon(self, fn: Callable[..., Any], *args, **kwargs) -> None:
        """
        Runs fn(*args, **kwargs) on the main thread, after the calls
        before it. Any thread.
        """
        with self._lock:
            self._calls.append((fn, args, kwargs))
            if self._armed:
                return
            self._armed = True
        GLib.idle_add(self._dispatch)

    # ----------------------------------------------------------- jobs

    def submit(
        self,
        key: Hashable,
        work: Iterator[Any],
        units: int,
        tag: str = "",
        slice_units: int = 0,
    ) -> None:
        """
        Runs work (each next() one unit, about units of them) in idle
        slices, replacing the job pending under key. slice_units, when
        set, caps the units of one job in one slice. Main thread.
        """
        old = self._jobs.pop(key, None)
        if old is not None:
            self._drop(old)
        self._jobs[key] = _Job(key, work, max(units, 1), tag, slice_units)
        self._units_total += max(units, 1)
        self._set_busy(True)
        self._arm()

    def cancel(self, key: Hashable) -> None:
        """Drops the job pending under key, if any. Main thread."""
        job = self._jobs.pop(key, None)
        if job is None:
            return
        self._drop(job)
        if not self._jobs:
            self._set_busy(False)

    def pending(
        self,
        tag: str | None = None,
        key: Hashable = None,
        ignore: Hashable = None,
    ) -> bool:
        """
        Whether a job is pending: under key, or of tag (any tag when
        None) other than the one under ignore.
        """
        if key is not None:
            return key in self._jobs
        return any(
            (tag is None or job.tag == tag) and job.key is not ignore
            for job in self._jobs.values()
        )

    def flush(self, tag: str | None = None) -> None:
        """
        Runs the pending jobs (of tag) to their end, now. A job that is
        running (flush called from one of its units) is left to finish
        in its slices.
        """
        while True:
            jobs = [
                job
                for job in self._jobs.values()
                if (tag is None or job.tag == tag)
                and job.key not in self._running
            ]
            if not jobs:
                break
            for job in jobs:
                # Not a job a unit of another cancelled or replaced.
                while self._jobs.get(job.key) is job and self._step(job):
                    pass
        if not self._jobs:
            self._set_busy(False)

    def reset(self) -> None:
        """Drops every pending job and call (between tests)."""
        for key in list(self._jobs):
            self.cancel(key)
        with self._lock:
            self._calls.clear()

    @property
    def busy(self) -> bool:
        """Whether jobs are pending."""
        return self._busy

    def progress(self) -> tuple[int, int]:
        """(units done, units in all) of the jobs of this busy period."""
        return self._units_done, max(self._units_total, self._units_done)

    # ------------------------------------------------------- dispatch

    def _arm(self):
        with self._lock:
            if self._armed:
                return
            self._armed = True
        GLib.idle_add(self._dispatch)

    def _drop(self, job: _Job):
        self._units_total -= max(job.units - job.done, 0)
        close = getattr(job.work, "close", None)
        if close is not None and job.key not in self._running:
            close()

    def _set_busy(self, busy: bool):
        if busy == self._busy:
            return
        self._busy = busy
        if not busy:
            self._units_total = self._units_done = 0
        # Each receiver on its own: one that raises (reported) must not
        # keep the others from hearing it, nor leave this slice midway.
        for receiver in list(self.busy_changed.receivers_for(self)):
            try:
                receiver(self, busy=busy)
            except Exception:  # noqa: BLE001 - reported, the others go on
                sys.excepthook(*sys.exc_info())

    def _step(self, job: _Job) -> bool:
        """Runs one unit of job; False when the job has ended."""
        self._running.add(job.key)
        try:
            next(job.work)
        except StopIteration:
            self._end(job)
            return False
        except Exception:  # noqa: BLE001 - reported, the others go on
            self._end(job)
            sys.excepthook(*sys.exc_info())
            return False
        finally:
            self._running.discard(job.key)
        job.done += 1
        self._units_done += 1
        # False when the unit replaced or cancelled its own job.
        return self._jobs.get(job.key) is job

    def _end(self, job: _Job):
        if self._jobs.get(job.key) is job:
            del self._jobs[job.key]
            self._units_total -= max(job.units - job.done, 0)
        if not self._jobs:
            self._set_busy(False)

    def _run_call(self) -> bool:
        with self._lock:
            if not self._calls:
                return False
            fn, args, kwargs = self._calls.popleft()
        try:
            fn(*args, **kwargs)
        except Exception:  # noqa: BLE001 - as PyGObject does for idle_add
            sys.excepthook(*sys.exc_info())
        return True

    def _dispatch(self) -> bool:
        # An exception leaving this idle callback would make GLib drop
        # the source while _armed stays set: nothing would run again.
        try:
            return self._dispatch_slice()
        except Exception:  # noqa: BLE001 - reported, the scheduler goes on
            sys.excepthook(*sys.exc_info())
            return self._rearm()

    def _dispatch_slice(self) -> bool:
        start = self._clock()
        deadline = start + self.budget_s
        # Calls go first, for half the budget at most while jobs wait: a
        # steady stream of them (pipeline results) leaves the jobs the
        # other half.
        calls_until = start + self.budget_s / 2
        counts: dict[Hashable, int] = {}
        while True:
            until = calls_until if self._jobs else deadline
            while self._clock() < until and self._run_call():
                pass
            keys = list(self._jobs)
            ran = False
            for _ in range(len(keys)):
                key = keys[self._next % len(keys)]
                self._next += 1
                job = self._jobs.get(key)
                if job is None or (
                    job.slice_units and counts.get(key, 0) >= job.slice_units
                ):
                    continue
                counts[key] = counts.get(key, 0) + 1
                self._step(job)
                ran = True
                if self._clock() >= deadline:
                    return self._rearm()
                if self._calls and self._clock() < calls_until:
                    break
            if not ran:
                # No job could go on (none left, or all at their slice
                # limit): the calls may have the rest of the budget.
                while self._clock() < deadline and self._run_call():
                    pass
                return self._rearm()

    def _rearm(self) -> bool:
        with self._lock:
            if self._calls or self._jobs:
                return GLib.SOURCE_CONTINUE
            self._armed = False
            return GLib.SOURCE_REMOVE


#: The app's scheduler.
idle_scheduler = IdleScheduler()
