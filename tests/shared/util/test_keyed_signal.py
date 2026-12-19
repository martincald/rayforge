"""KeyedSignal: per-sender receivers leave in O(their senders).

The ViewManager's four signals are connected once per canvas element,
each with its workpiece uid as sender. blinker's own Signal visits the
receiver set of every uid ever seen when a receiver leaves (and when a
weakly held one dies), so deleting N elements cost N x N set visits
inside the delete's synchronous call (41.8 M at 3000 shapes).
"""

import gc
import random
from collections import defaultdict
from unittest.mock import MagicMock, patch

import pytest
from blinker import ANY, Signal

from swiftcut.pipeline.view.view_manager import ViewManager
from swiftcut.shared.util.keyed_signal import KeyedSignal


class _CountingBuckets(defaultdict):
    """A sender -> receivers map that counts the buckets visited."""

    visits = 0

    def values(self):
        for bucket in super().values():
            self.visits += 1
            yield bucket


class _Element:
    def __init__(self):
        self.calls = 0

    def on_ready(self, sender, **kwargs):
        self.calls += 1


@pytest.fixture
def view_manager():
    with patch.object(
        ViewManager, "_connect_pipeline_signals", lambda x: None
    ):
        return ViewManager(MagicMock(), MagicMock(), MagicMock())


SIGNALS = (
    "view_artifact_created",
    "view_artifact_updated",
    "generation_finished",
    "source_artifact_ready",
)


@pytest.mark.parametrize("name", SIGNALS)
def test_elements_leaving_visit_only_their_own_sender(view_manager, name):
    signal = getattr(view_manager, name)
    buckets = _CountingBuckets(set)
    buckets.update(signal._by_sender)
    signal._by_sender = buckets
    n = 300
    elements = [_Element() for _ in range(n)]
    for i, element in enumerate(elements):
        signal.connect(element.on_ready, sender=f"uid{i}")

    # As WorkPieceElement.remove() does, then the element is dropped.
    for i, element in enumerate(elements):
        signal.disconnect(element.on_ready, sender=f"uid{i}")
    del elements, element
    gc.collect()

    assert buckets.visits <= 4 * n
    assert set(signal._by_sender) <= {0}
    assert not signal.receivers


def test_a_dying_receiver_is_disconnected_in_its_own_senders():
    signal = KeyedSignal()
    buckets = _CountingBuckets(set)
    signal._by_sender = buckets
    keep = _Element()
    signal.connect(keep.on_ready, sender="kept")
    dying = [_Element() for _ in range(200)]
    for i, element in enumerate(dying):
        signal.connect(element.on_ready, sender=f"uid{i}")
    del dying, element
    gc.collect()

    assert buckets.visits == 0
    assert set(signal._by_sender) == {"kept"}
    signal.send("kept")
    assert keep.calls == 1


def _delivered(signal, senders, elements):
    """Which element hears which sender, as (sender, element index)."""
    heard = []
    for sender in senders:
        before = [e.calls if e else 0 for e in elements]
        signal.send(sender)
        heard.extend(
            (sender, k)
            for k, e in enumerate(elements)
            if e is not None and e.calls != before[k]
        )
    return heard


@pytest.mark.parametrize("seed", range(30))
def test_it_delivers_exactly_as_a_signal_does(seed):
    """Random connects, disconnects (from one sender or from all) and
    receiver deaths on both: every sender reaches the same receivers."""
    rng = random.Random(seed)
    senders = [f"uid{i}" for i in range(6)]
    plain, keyed = Signal(), KeyedSignal()
    lists = ([_Element() for _ in range(8)], [_Element() for _ in range(8)])
    alive = set(range(8))
    for _step in range(80):
        if not alive:
            break
        k = rng.choice(sorted(alive))
        op = rng.random()
        sender = rng.choice([*senders, ANY])
        if op < 0.85:
            for sig, elements in zip((plain, keyed), lists):
                receiver = elements[k].on_ready
                if op < 0.5:
                    sig.connect(receiver, sender=sender)
                else:
                    sig.disconnect(receiver, sender=sender)
                del receiver
        else:
            lists[0][k] = lists[1][k] = None
            alive.discard(k)
        gc.collect()
        heard = [
            _delivered(sig, [*senders, "other"], elements)
            for sig, elements in zip((plain, keyed), lists)
        ]
        assert heard[0] == heard[1]
