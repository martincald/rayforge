"""
A blinker Signal for receivers connected per sender, by the thousand.
"""

from collections.abc import Hashable

from blinker import Signal
from blinker.base import ANY_ID


class SenderSignal(Signal):
    """
    A :class:`blinker.Signal` whose disconnections cost what the
    receiver was connected to, not what the signal ever saw.

    Blinker keeps a set of receivers for every sender ever connected,
    emptied but never dropped, and drops a receiver that goes (its
    weak reference dies, or it is disconnected from every sender) from
    each of those sets. With one sender per shape, and one receiver per
    shape (the canvas element), n shapes leaving cost n x n set
    operations: 36 million at 3000, most of a second of File > New.

    Here a receiver is dropped from its own senders' sets only, and a
    set left empty goes. Sending, connecting and the receivers a sender
    reaches are blinker's.
    """

    def _disconnect(self, receiver_id: Hashable, sender_id: Hashable) -> None:
        if sender_id == ANY_ID:
            for sid in self._by_receiver.pop(receiver_id, ()):
                self._discard(sid, receiver_id)
            self.receivers.pop(receiver_id, None)
            return
        self._discard(sender_id, receiver_id)
        senders = self._by_receiver.get(receiver_id)
        if senders is not None:
            senders.discard(sender_id)
            if not senders:
                del self._by_receiver[receiver_id]

    def _discard(self, sender_id: Hashable, receiver_id: Hashable) -> None:
        bucket = self._by_sender.get(sender_id)
        if bucket is None:
            return
        bucket.discard(receiver_id)
        if not bucket:
            del self._by_sender[sender_id]
