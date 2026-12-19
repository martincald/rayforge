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
from collections.abc import Callable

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


def configure_allocators() -> None:
    """
    Sets the allocator options read when the libraries load, so it
    must run before raygeo is imported. A value already in the
    environment wins.
    """
    for key, value in MIMALLOC_DEFAULTS.items():
        os.environ.setdefault(key, value)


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


def trim_allocator(wait: bool = False) -> None:
    """
    Returns the C allocator's free pages to the system. It runs in a
    thread unless wait: it can take 100 ms on a heap a large document
    left, and ctypes lets go of the GIL while it runs.
    """
    if _trim is None:
        return
    if wait:
        _trim()
        return
    threading.Thread(target=_trim, name="trim-allocator", daemon=True).start()


def release_memory() -> None:
    """
    After a document is dropped (File > New, Open): its objects hold
    one another in cycles, which only a full collection frees; then the
    allocator gives the pages back.
    """
    t = time.perf_counter()
    found = gc.collect()
    logger.debug(
        f"Released {found} objects in "
        f"{(time.perf_counter() - t) * 1000:.0f} ms"
    )
    trim_allocator()
