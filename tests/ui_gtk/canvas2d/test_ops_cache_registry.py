"""The ops cache registry must always finish evicting.

Monkey seed 41 (step 163): the main thread spent for ever in
_evict_if_needed, logging "evicting cc86b676, freeing ~0MB" 3 million
times. An element whose caches held bytes the registry had counted but
that clearing them did not report back was picked again and again.
"""

import threading
from types import SimpleNamespace

import pytest

from swiftcut.ui_gtk.canvas2d.ops_cache_registry import OpsCacheRegistry

pytestmark = pytest.mark.ui


class _Element:
    """An element whose clear does not report the bytes it frees."""

    def __init__(self, uid):
        self.data = SimpleNamespace(uid=uid)
        self.cleared = 0

    def clear_all_ops_caches(self):
        self.cleared += 1


def _run_with_deadline(fn, seconds=5):
    thread = threading.Thread(target=fn, daemon=True)
    thread.start()
    thread.join(seconds)
    return not thread.is_alive()


def test_eviction_ends_when_an_element_does_not_report_what_it_freed():
    registry = OpsCacheRegistry(max_bytes=100)
    old, new = _Element("old"), _Element("new")
    registry.register(old)
    registry.register(new)
    registry.touch("old")
    registry.add("old", "step", 80)
    registry.touch("new")

    finished = _run_with_deadline(lambda: registry.add("new", "step", 80))

    assert finished, "eviction never ended"
    assert old.cleared == 1
    assert registry.total_bytes <= 100
