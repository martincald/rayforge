"""
One byte budget for every render cache of the app.

Canvas buffers, pipeline view bitmaps, ops composites and renderer
caches all hold pixels whose size follows the zoom and the number of
shapes. Each of them puts its entries here, with their size in bytes
and a function that drops the entry. When the total passes the limit,
the least recently used entries are dropped until it fits again;
drawing an entry touches it. The limit is DEFAULT_LIMIT_BYTES and is
lowered under memory pressure (set_limit).

The entry just put is never dropped by its own put, so one entry may
exceed the limit: a cache must keep each of its entries far smaller
(no buffer larger than the visible view).

Thread safety: every method may be called from any thread. Drop
functions run in the thread that caused the eviction (put or
set_limit), outside the lock; they must only let go of references.
"""

import logging
import threading
from collections import OrderedDict
from collections.abc import Callable, Hashable, Iterable

logger = logging.getLogger(__name__)

#: The default limit for all render caches together.
DEFAULT_LIMIT_BYTES = 256 * 1024 * 1024

#: What a cached vips image holds besides its pixels: the operations it
#: was made by (measured: some 73 KB for an outline render of a few
#: pixels). Counted with each cached vips image.
VIPS_IMAGE_OVERHEAD = 64 * 1024

Drop = Callable[[], None]


class RenderBudget:
    """A byte-budgeted LRU of cache entries owned elsewhere."""

    def __init__(self, limit_bytes: int = DEFAULT_LIMIT_BYTES):
        self._lock = threading.Lock()
        self._entries: OrderedDict[Hashable, tuple[int, Drop]] = OrderedDict()
        self._total = 0
        self._limit = limit_bytes
        self._default_limit = limit_bytes

    @property
    def total_bytes(self) -> int:
        return self._total

    @property
    def limit_bytes(self) -> int:
        return self._limit

    def __len__(self) -> int:
        return len(self._entries)

    def __contains__(self, key: Hashable) -> bool:
        return key in self._entries

    def size_of(self, key: Hashable) -> int:
        """The bytes counted for key, 0 if it has no entry."""
        entry = self._entries.get(key)
        return entry[0] if entry else 0

    def put(self, key: Hashable, nbytes: int, drop: Drop) -> None:
        """
        Counts key's entry (replacing an earlier one, whose drop is
        not called) as the most recently used, then drops the least
        recently used others until the total fits the limit.
        """
        with self._lock:
            old = self._entries.pop(key, None)
            if old is not None:
                self._total -= old[0]
            self._entries[key] = (max(0, int(nbytes)), drop)
            self._total += max(0, int(nbytes))
            victims = self._take_victims(protect=key)
        self._run(victims)

    def touch(self, key: Hashable) -> None:
        """Marks key's entry as just used (drawn)."""
        with self._lock:
            if key in self._entries:
                self._entries.move_to_end(key)

    def touch_many(self, keys: Iterable[Hashable]) -> None:
        """Marks the entries of keys as just used, in that order."""
        with self._lock:
            entries = self._entries
            for key in keys:
                if key in entries:
                    entries.move_to_end(key)

    def discard(self, key: Hashable) -> None:
        """The owner let go of key's entry itself: stop counting it."""
        with self._lock:
            old = self._entries.pop(key, None)
            if old is not None:
                self._total -= old[0]

    def discard_where(self, predicate: Callable[[Hashable], bool]) -> None:
        """Stops counting every entry whose key matches (owner freed)."""
        with self._lock:
            for key in [k for k in self._entries if predicate(k)]:
                self._total -= self._entries.pop(key)[0]

    def drop_where(self, predicate: Callable[[Hashable], bool]) -> None:
        """Drops every entry whose key matches (its drop is called)."""
        with self._lock:
            victims = [
                (key, self._entries.pop(key))
                for key in [k for k in self._entries if predicate(k)]
            ]
            for _key, (nbytes, _drop) in victims:
                self._total -= nbytes
        self._run(victims)

    def set_limit(self, limit_bytes: int) -> None:
        """A new limit; entries are dropped at once to fit it."""
        with self._lock:
            self._limit = max(0, int(limit_bytes))
            victims = self._take_victims(protect=None)
        self._run(victims)

    def reset_limit(self) -> None:
        """Back to the limit the budget was made with."""
        self.set_limit(self._default_limit)

    def clear(self) -> None:
        """Drops every entry (their drop functions are called)."""
        with self._lock:
            victims = list(self._entries.items())
            self._entries.clear()
            self._total = 0
        self._run(victims)

    def stats(self) -> dict[str, tuple[int, int]]:
        """(entries, bytes) per kind: a key's first item if a tuple."""
        out: dict[str, tuple[int, int]] = {}
        with self._lock:
            for key, (nbytes, _drop) in self._entries.items():
                kind = str(key[0]) if isinstance(key, tuple) else "other"
                count, total = out.get(kind, (0, 0))
                out[kind] = (count + 1, total + nbytes)
        return out

    def _take_victims(self, protect: Hashable | None):
        victims = []
        while self._total > self._limit:
            key = next(
                (k for k in self._entries if k != protect),
                None,
            )
            if key is None:
                break
            nbytes, drop = self._entries.pop(key)
            self._total -= nbytes
            victims.append((key, (nbytes, drop)))
        return victims

    @staticmethod
    def _run(victims):
        for key, (_nbytes, drop) in victims:
            try:
                drop()
            except Exception:
                logger.exception(f"Render cache drop failed for {key!r}")


#: The app's one budget.
budget = RenderBudget()
