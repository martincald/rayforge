import gc
import random

import pytest
from blinker import Signal

from swiftcut.shared.util.signals import SenderSignal


class Receiver:
    def __init__(self):
        self.calls = []

    def on(self, sender, **kwargs):
        self.calls.append(sender)


def _per_sender(signal_cls, n):
    """n receivers, each connected for a sender of its own."""
    signal = signal_cls()
    receivers = [Receiver() for _ in range(n)]
    for i, r in enumerate(receivers):
        signal.connect(r.on, sender=f"uid-{i}")
    return signal, receivers


@pytest.mark.parametrize("how", ["disconnect", "die"])
def test_a_receiver_that_goes_leaves_no_trace(how):
    # What made File > New quadratic: blinker kept an emptied set for
    # every sender ever connected, and visited them all for each
    # receiver that went.
    signal, receivers = _per_sender(SenderSignal, 50)
    for i, receiver in enumerate(receivers):
        signal.disconnect(receiver.on, sender=f"uid-{i}")
    del receiver
    if how == "die":
        receivers.clear()
        gc.collect()
    assert not signal._by_sender
    assert not signal._by_receiver
    if how == "die":
        assert not signal.receivers


def test_a_receiver_that_dies_visits_only_its_own_senders():
    signal, receivers = _per_sender(SenderSignal, 200)
    visited = []

    class Counting(dict):
        def values(self):
            visited.append(len(self))
            return super().values()

        def get(self, key, default=None):
            visited.append(1)
            return super().get(key, default)

    signal._by_sender = Counting(signal._by_sender)
    receivers.clear()
    gc.collect()
    # One look per receiver, not one per sender ever seen.
    assert sum(visited) <= 200
    assert not signal.receivers


def test_it_reaches_the_receivers_blinker_reaches():
    rng = random.Random(7)
    senders = [f"uid-{i}" for i in range(12)]
    pool = [Receiver() for _ in range(8)]
    pairs = {}
    for cls in (Signal, SenderSignal):
        signal = cls()
        got = []
        rng.seed(7)
        for _ in range(400):
            r = rng.choice(pool)
            s = rng.choice([*senders, Signal.ANY])
            op = rng.random()
            if op < 0.45:
                signal.connect(r.on, sender=s)
            elif op < 0.8:
                signal.disconnect(r.on, sender=s)
            else:
                sender = rng.choice(senders)
                got.append(
                    (
                        sender,
                        sorted(
                            id(x.__self__)
                            for x in signal.receivers_for(sender)
                        ),
                    )
                )
        pairs[cls] = got
    assert pairs[Signal] == pairs[SenderSignal]


def test_send_reaches_a_receiver_for_its_sender_only():
    signal, receivers = _per_sender(SenderSignal, 3)
    signal.send("uid-1")
    assert [r.calls for r in receivers] == [[], ["uid-1"], []]
