"""The canvas renders off the main thread in a shared pool. A render is
mostly Python, so each extra thread only queues for the GIL with the main
thread, which gives it up in every cairo call of a frame: with one thread
per core (22 on a 24-thread machine) a frame or an undo over 1000 shapes
waited hundreds of milliseconds to get it back."""

import threading
import time
from concurrent.futures import wait

from swiftcut.ui_gtk.canvas.element import CanvasElement


def test_renders_run_on_two_threads_at_most():
    names: set[str] = set()
    lock = threading.Lock()

    def render():
        with lock:
            names.add(threading.current_thread().name)
        time.sleep(0.005)

    futures = [CanvasElement._executor.submit(render) for _ in range(64)]
    wait(futures)

    assert all(f.exception() is None for f in futures)
    assert 1 <= len(names) <= 2
