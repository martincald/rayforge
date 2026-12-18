"""The collector's thresholds for a main process with many objects."""

import gc

import pytest

from swiftcut.shared.util import gc_tuning


@pytest.fixture
def restore_thresholds():
    before = gc.get_threshold()
    yield
    gc.set_threshold(*before)


def test_tune_gc_raises_the_young_threshold(restore_thresholds):
    gc.set_threshold(2000, 10, 10)

    gc_tuning.tune_gc()

    young, *old = gc.get_threshold()
    assert young == gc_tuning.YOUNG_THRESHOLD
    assert young > 2000
    assert tuple(old) == gc_tuning.OLD_THRESHOLDS


def test_the_collector_stays_on(restore_thresholds):
    was_enabled = gc.isenabled()
    gc_tuning.tune_gc()
    assert gc.isenabled() == was_enabled
