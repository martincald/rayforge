"""A blinker Signal whose receivers each listen to their own sender."""

from collections.abc import Hashable

from blinker import Signal
from blinker.base import ANY_ID


class KeyedSignal(Signal):
    """
    A Signal for receivers connected with a sender each (a workpiece
    uid, say), many of them. It delivers exactly as a Signal does.

    blinker's own disconnect from ANY sender, which is also what runs
    when a weakly held receiver dies, visits the receiver set of every
    sender ever connected, and a sender's empty set is never dropped:
    N receivers leaving one by one cost N times N. Here a disconnect
    visits only the receiver's own senders, and drops the sets it
    empties, and a receiver left with no sender is forgotten, so its
    death later costs nothing.
    """

    def _disconnect(self, receiver_id: Hashable, sender_id: Hashable) -> None:
        if sender_id == ANY_ID:
            senders = self._by_receiver.pop(receiver_id, set())
        else:
            senders = {sender_id}
            own = self._by_receiver.get(receiver_id)
            if own is not None:
                own.discard(sender_id)
                if not own:
                    del self._by_receiver[receiver_id]
        for sid in senders:
            bucket = self._by_sender.get(sid)
            if bucket is None:
                continue
            bucket.discard(receiver_id)
            if not bucket and sid != ANY_ID:
                del self._by_sender[sid]
        if receiver_id not in self._by_receiver:
            self.receivers.pop(receiver_id, None)
