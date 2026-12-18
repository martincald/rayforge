"""Garbage-collector thresholds for a document with many objects."""

import gc

#: Container allocations (minus deallocations) before the young
#: generation is collected. CPython's default is 2000: a document of
#: thousands of workpieces, each with its canvas element, view entry,
#: signals and list rows, is hundreds of thousands of live container
#: objects built within seconds, and the default collects (and walks
#: the old generations) about every 2000 of them: 1.3 to 1.8 s of a
#: 3000-shape import, 8 s of a 10000-shape one (docs/perf/decisions.md).
YOUNG_THRESHOLD = 100_000
OLD_THRESHOLDS = (20, 20)


def tune_gc() -> None:
    """Raises the collector's thresholds for the main process."""
    gc.set_threshold(YOUNG_THRESHOLD, *OLD_THRESHOLDS)
