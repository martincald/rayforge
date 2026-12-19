"""
Giving the memory of a dropped document back to the system.
"""

import ctypes
import gc
import logging
import os
import sys
import threading
import time
import weakref
from collections import deque
from collections.abc import Callable, Iterator
from typing import Any

logger = logging.getLogger(__name__)

#: raygeo's allocator (mimalloc) commits its arenas and segments
#: eagerly by default; committed as used, the pages of a dropped
#: document go back to the system. Measured at 3000 shapes (Linux):
#: 40 MB less after File > New and 66 MB less at the import's peak,
#: the import no slower.
MIMALLOC_DEFAULTS = {
    "MIMALLOC_ARENA_EAGER_COMMIT": "0",
    "MIMALLOC_EAGER_COMMIT": "0",
}


#: glibc's mallopt parameters (malloc.h).
_M_TRIM_THRESHOLD = -1
_M_MMAP_THRESHOLD = -3
#: Blocks from this size up are mapped on their own and unmapped when
#: freed; free memory at the top of an arena above it is handed back.
#: glibc starts there too, but raises both, up to 32 and 64 MB, to the
#: size of each mapped block freed: a document's image, render and
#: import buffers then come from the thread arenas and stay resident
#: once freed. Measured (Linux): 20 rounds of the monkey's imports
#: 1601 -> 567 MB, after File > New at 3000 shapes 577 -> 536 MB, the
#: fresh start 322 -> 299 MB. Setting a value fixes it.
GLIBC_THRESHOLD_BYTES = 128 * 1024


def configure_allocators() -> None:
    """
    Sets the allocator options read when the libraries load, so it
    must run before raygeo is imported (and before the worker threads
    start). A value already in the environment wins.
    """
    for key, value in MIMALLOC_DEFAULTS.items():
        os.environ.setdefault(key, value)
    _fix_glibc_thresholds()


def _fix_glibc_thresholds() -> None:
    """Fixes glibc's mmap and trim thresholds (see above)."""
    if not sys.platform.startswith("linux"):
        return
    tunables = os.environ.get("GLIBC_TUNABLES", "")
    if "glibc.malloc." in tunables or any(
        key in os.environ
        for key in ("MALLOC_MMAP_THRESHOLD_", "MALLOC_TRIM_THRESHOLD_")
    ):
        return
    try:
        mallopt = ctypes.CDLL("libc.so.6").mallopt
    except (OSError, AttributeError):  # not glibc
        return
    mallopt.argtypes = [ctypes.c_int, ctypes.c_int]
    mallopt.restype = ctypes.c_int
    for param in (_M_MMAP_THRESHOLD, _M_TRIM_THRESHOLD):
        if not mallopt(param, GLIBC_THRESHOLD_BYTES):
            logger.warning(f"mallopt({param}) refused")


def _find_trim() -> Callable[[], object] | None:
    """
    The allocator call that hands free pages back: malloc_trim on
    glibc, malloc_zone_pressure_relief on macOS, none elsewhere (and
    none on a Linux C library without malloc_trim, such as musl).
    """
    try:
        if sys.platform.startswith("linux"):
            libc = ctypes.CDLL("libc.so.6")
            trim = libc.malloc_trim
            trim.argtypes = [ctypes.c_size_t]
            trim.restype = ctypes.c_int
            return lambda: trim(0)
        if sys.platform == "darwin":
            libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
            relief = libc.malloc_zone_pressure_relief
            relief.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
            relief.restype = ctypes.c_size_t
            # Every zone, as much as it can.
            return lambda: relief(None, 0)
    except (OSError, AttributeError):
        pass
    return None


_trim = _find_trim()


def trim_allocator(
    wait: bool = False, waits: list[Callable[[], None]] = ()
) -> None:
    """
    Returns the C allocator's free pages to the system, after calling
    each of waits. It runs in a thread unless wait: it can take 100 ms
    on a heap a large document left, and ctypes lets go of the GIL
    while it runs.
    """

    def run():
        for w in waits:
            try:
                w()
            except Exception:
                logger.exception("Waiting before the trim failed")
        if _trim is not None:
            _trim()

    if wait:
        run()
        return
    threading.Thread(target=run, name="trim-allocator", daemon=True).start()


#: Items taken apart between two looks at the clock.
TAKE_APART_STEP = 25
#: Main-loop time a slice of the take-apart may use, in seconds.
SLICE_S = 0.008


def take_apart(root: Any) -> Iterator[None]:
    """
    Takes a dropped document apart, leaves first, yielding every
    TAKE_APART_STEP items. Each item leaves its parent (children and
    extents), its signals lose their receivers and it loses its parent:
    nothing else holds it, and refcounting frees it there and then.
    Left whole, the document is one web of cycles (parent links,
    blinker's weak receivers) that a single full collection frees all
    at once: 0.5 s at 3000 shapes. The root keeps its attributes (a
    late reader finds an empty document, not a broken one); its own
    few cycles (history, item groups) go with the collection after.
    """
    from blinker import Signal

    items = [root, *root.get_descendants()]
    for n, i in enumerate(range(len(items) - 1, -1, -1), 1):
        item = items[i]
        items[i] = None
        for value in list(vars(item).values()):
            if isinstance(value, Signal):
                # blinker's own reset; the document is gone.
                value._clear_state()
        parent = item._parent
        if parent is not None:
            kids = parent.children
            if kids and kids[-1] is item:
                kids.pop()
            elif item in kids:
                kids.remove(item)
            extents = getattr(parent, "_ns_extents", None)
            if extents:
                extents.pop(item, None)
        item._parent = None
        del item, parent
        if n % TAKE_APART_STEP == 0:
            yield


_queue: deque[Iterator[None]] = deque()
_queue_source = 0


def defer(steps: Iterator[None]) -> None:
    """
    Runs steps (a generator that yields between pieces of work) in
    low-priority idle slices of SLICE_S, after the ones queued before:
    the tearing down of what a document swap or a removal dropped,
    without holding the main loop.
    """
    global _queue_source
    _queue.append(steps)
    if not _queue_source:
        from gi.repository import GLib

        _queue_source = GLib.idle_add(_run_queue, priority=GLib.PRIORITY_LOW)


def drain() -> None:
    """Runs whatever is queued to the end, at once (shutdown, tests)."""
    while _queue:
        for _ in _queue.popleft():
            pass


def _run_queue() -> bool:
    global _queue_source
    end = time.perf_counter() + SLICE_S
    while _queue:
        for _ in _queue[0]:
            if time.perf_counter() >= end:
                return True
        _queue.popleft()
    _queue_source = 0
    return False


def release_document(doc: Any) -> None:
    """
    After File > New or Open, once the new document is on screen: the
    old one is taken apart in idle slices, after the teardown of its
    views queued before it; then what is left is collected and the
    allocator trimmed (release_memory).
    """
    if doc is not None:
        defer(take_apart(doc))
    del doc
    defer(_release_memory_step())


def _release_memory_step() -> Iterator[None]:
    release_memory(waits=recycle_thread_pools())
    yield


#: Each, called, replaces a thread pool with a new, empty one and
#: returns a function that waits until the old pool's threads exit.
#: Weak: a pool's owner may go (a task manager in the tests).
_pool_recyclers: list[weakref.WeakMethod] = []


def register_thread_pool(recycle: Callable[[], Callable[[], None]]) -> None:
    """Lets recycle_thread_pools renew a pool: recycle is a method."""
    _pool_recyclers.append(weakref.WeakMethod(recycle))  # type: ignore[arg-type]


def recycle_thread_pools() -> list[Callable[[], None]]:
    """
    Renews the worker thread pools: the old threads exit once their
    work is done. A thread that did a document's work keeps allocator
    memory of it until it exits, as the blocks the main thread frees
    later go back to the thread that allocated them (raygeo's mimalloc
    heaps, glibc's thread arenas). Measured after the zoom sweep and
    File > New at 3000 shapes: 52 MB of raygeo's memory and 50
    threads. Returns what waits for the old threads.
    """
    waits = []
    for ref in list(_pool_recyclers):
        recycle = ref()
        if recycle is None:
            _pool_recyclers.remove(ref)
            continue
        try:
            waits.append(recycle())
        except Exception:
            logger.exception("Recycling a thread pool failed")
    return waits


#: What the last release_memory found and took: for the benches.
last_release: dict[str, float] = {}


def release_memory(waits: list[Callable[[], None]] = ()) -> None:
    """
    After a document is dropped (File > New, Open): its objects hold
    one another in cycles, which only a full collection frees; then the
    allocator gives the pages back, once whatever waits returned (the
    exit of recycled threads).
    """
    t = time.perf_counter()
    found = gc.collect()
    last_release.update(found=found, gc_ms=(time.perf_counter() - t) * 1000.0)
    logger.debug(f"Released {found} objects in {last_release['gc_ms']:.0f} ms")
    trim_allocator(waits=list(waits))
