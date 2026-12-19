import gc
import os
import platform
import subprocess
import sys
import weakref

import pytest

from swiftcut.core.doc import Doc
from swiftcut.core.group import Group
from swiftcut.core.layer import Layer
from swiftcut.core.workpiece import WorkPiece
from swiftcut.shared.util import memory


def _document():
    doc = Doc()
    layer = Layer("Shapes")
    doc.add_child(layer)
    group = Group("Group")
    layer.add_child(group)
    for i in range(20):
        (group if i % 2 else layer).add_child(WorkPiece(name=f"wp{i}.svg"))
    return doc


@pytest.fixture
def no_collector():
    gc.collect()
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


def test_taken_apart_a_document_is_freed_by_refcounting(no_collector):
    doc = _document()
    doc_ref = weakref.ref(doc)
    refs = [weakref.ref(i) for i in doc.get_descendants()]
    assert len(refs) > 20
    steps = memory.take_apart(doc)
    del doc
    for _ in steps:
        pass
    del steps
    alive = [r() for r in refs if r() is not None]
    assert not alive, f"{len(alive)} items left for the collector"
    # The root, whole but empty, and its history: the collection after.
    assert doc_ref() is not None and not doc_ref().children
    gc.collect()
    assert doc_ref() is None


def test_left_whole_it_waits_for_the_collector(no_collector):
    # The control: the same document dropped as it is lives on in its
    # cycles until a collection (what took 0.5 s at 3000 shapes).
    doc = _document()
    ref = weakref.ref(doc)
    del doc
    assert ref() is not None
    gc.collect()
    assert ref() is None


def test_the_queue_runs_in_order_and_drains(monkeypatch):
    # As if the idle source were already there (no GLib in these tests).
    monkeypatch.setattr(memory, "_queue_source", 1)
    seen = []

    def steps(name, n):
        for i in range(n):
            seen.append((name, i))
            yield

    memory.defer(steps("a", 3))
    memory.defer(steps("b", 2))
    memory.drain()
    assert seen == [("a", 0), ("a", 1), ("a", 2), ("b", 0), ("b", 1)]


#: In a fresh interpreter: configure_allocators, then, in a thread as
#: the app's workers do, a large block freed (which raises glibc's
#: dynamic mmap threshold to its size) and a smaller one written and
#: freed. Prints how much of the smaller one stayed resident (kB).
_LARGE_BLOCKS = r"""
import ctypes, threading
from swiftcut.shared.util import memory

memory.configure_allocators()
libc = ctypes.CDLL("libc.so.6")
libc.malloc.restype = ctypes.c_void_p
libc.malloc.argtypes = [ctypes.c_size_t]
libc.free.argtypes = [ctypes.c_void_p]

def rss_anon():
    with open("/proc/self/status") as fh:
        for line in fh:
            if line.startswith("RssAnon:"):
                return int(line.split()[1])

out = {}

def work():
    big = libc.malloc(24 << 20)
    ctypes.memset(big, 1, 24 << 20)
    libc.free(big)
    before = rss_anon()
    block = libc.malloc(16 << 20)
    ctypes.memset(block, 1, 16 << 20)
    libc.free(block)
    out["kept_kb"] = rss_anon() - before

t = threading.Thread(target=work)
t.start()
t.join()
print(out["kept_kb"])
"""


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or platform.libc_ver()[0] != "glibc",
    reason="glibc's malloc",
)
def test_a_freed_large_block_goes_back_to_the_system():
    # glibc raises its mmap threshold to the size of each mmapped
    # block freed, up to 32 MB: the image, render and import buffers
    # of a document then come from the thread arenas and stay
    # resident once freed (1 GB after 20 imports in the monkey's
    # loop). With a fixed threshold they are mapped and unmapped.
    env = dict(os.environ)
    for key in ("GLIBC_TUNABLES", "MALLOC_MMAP_THRESHOLD_"):
        env.pop(key, None)
    proc = subprocess.run(
        [sys.executable, "-c", _LARGE_BLOCKS],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=True,
    )
    kept_kb = int(proc.stdout.split()[-1])
    assert kept_kb < 4 * 1024, f"{kept_kb} kB of a freed 16 MB stayed"


def test_after_a_document_the_worker_threads_are_renewed():
    """
    The threads that did a document's work exit after it is released
    (with the allocator memory they keep), and the pools go on working
    with new ones.
    """
    import asyncio
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from swiftcut.shared.tasker.manager import TaskManager

    class Owner:
        pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="owned")

        def recycle(self):
            old, self.pool = self.pool, ThreadPoolExecutor(max_workers=2)
            old.shutdown(wait=False)
            return lambda: old.shutdown(wait=True)

    def run_in_threads(tm, owner):
        async def work():
            return await asyncio.to_thread(threading.current_thread)

        on_loop = asyncio.run_coroutine_threadsafe(work(), tm.loop)
        owned = owner.pool.submit(threading.current_thread)
        return {on_loop.result(10), owned.result(10)}

    tm = TaskManager(main_thread_scheduler=lambda f, *a, **kw: f(*a, **kw))
    owner = Owner()
    memory.register_thread_pool(owner.recycle)
    try:
        used = run_in_threads(tm, owner)
        for wait in memory.recycle_thread_pools():
            wait()
        assert not any(t.is_alive() for t in used)
        assert run_in_threads(tm, owner).isdisjoint(used)
    finally:
        tm.shutdown()
