"""
Keeps a list box's rows in step with a list of keys, one row per key,
by changing only the rows that differ.

A card that rebuilt every row on each change made 14 475 rows to
ungroup 50 shapes into 500 pieces (each split shape rebuilt the whole
layer). Here rows of keys gone are removed and rows out of order put
back in place, at once; rows of new keys are made at once when they
are few, else in idle slices (the idle scheduler's tag PANEL_TAG),
in order, so a row never appears out of place. A sync while slices
are pending replaces them: it starts from the rows there are.
"""

from bisect import bisect_left
from collections.abc import Callable, Hashable, Sequence

from gi.repository import Gtk

from ...shared.util.idle_scheduler import INLINE_UNITS, idle_scheduler

#: The idle scheduler tag of the cards' row jobs.
PANEL_TAG = "layers-panel"
#: Rows made in one slice, at most, per card.
SLICE_ROWS = 24


def _stable(positions: Sequence[int]) -> set[int]:
    """
    The indexes of a longest increasing run of positions (not
    necessarily adjacent): the rows that may stay where they are.
    """
    tails: list[int] = []
    tail_at: list[int] = []
    back = [-1] * len(positions)
    for i, p in enumerate(positions):
        k = bisect_left(tails, p)
        if k == len(tails):
            tails.append(p)
            tail_at.append(i)
        else:
            tails[k] = p
            tail_at[k] = i
        back[i] = tail_at[k - 1] if k else -1
    keep = set()
    i = tail_at[-1] if tail_at else -1
    while i >= 0:
        keep.add(i)
        i = back[i]
    return keep


class RowSync:
    """The rows of a list box, by key, in the order of the last sync."""

    def __init__(
        self,
        listbox: Gtk.ListBox,
        make_row: Callable[[Hashable], Gtk.ListBoxRow | None],
        on_removed: Callable[[Hashable, Gtk.ListBoxRow], None] | None = None,
    ):
        self.listbox = listbox
        self._make_row = make_row
        self._on_removed = on_removed
        self.rows: dict[Hashable, Gtk.ListBoxRow] = {}
        # Rows taken out by a removal of most rows, to be put back.
        self._detached: dict[Hashable, Gtk.ListBoxRow] = {}
        # The keys of the rows, in the list box's order.
        self._order: list[Hashable] = []

    def sync(self, keys: Sequence[Hashable]) -> None:
        """
        Makes the rows those of keys, in that order (rows of new keys
        maybe later, in idle slices). Keys whose make_row gives None
        have no row.
        """
        wanted = {key: n for n, key in enumerate(keys)}
        for key in [k for k in self._detached if k not in wanted]:
            row = self._detached.pop(key)
            if self._on_removed is not None:
                self._on_removed(key, row)
        kept = [key for key in self._order if key in wanted]
        stay = _stable([wanted[key] for key in kept])
        moved = {key for i, key in enumerate(kept) if i not in stay}
        gone = [
            key for key in self._order if key not in wanted or key in moved
        ]
        if len(gone) > len(self._order) - len(gone):
            # Most rows go: all of them at once, in one call, and the
            # rows kept are put back (each removal alone is a call into
            # GTK, thousands of them for a delete all).
            self.listbox.remove_all()
            detached = {
                key: self.rows[key] for key in self._order if key in wanted
            }
            for key in gone:
                if key not in detached and self._on_removed is not None:
                    self._on_removed(key, self.rows[key])
            self.rows = {}
            self._order = []
            self._detached.update(detached)
        else:
            for key in gone:
                row = self.rows.pop(key)
                self.listbox.remove(row)
                if self._on_removed is not None:
                    self._on_removed(key, row)
            if gone:
                self._order = [key for key in self._order if key in self.rows]
        missing = sum(1 for key in keys if key not in self.rows)
        work = self._fill(list(keys))
        if missing <= INLINE_UNITS:
            idle_scheduler.cancel(self)
            for _ in work:
                pass
            return
        idle_scheduler.submit(
            self, work, missing, PANEL_TAG, slice_units=SLICE_ROWS
        )

    def _fill(self, keys: list[Hashable]):
        """Makes the missing rows in order; one row per step."""
        pos = 0
        for key in keys:
            if key in self.rows:
                pos += 1
                continue
            row = self._detached.pop(key, None) or self._make_row(key)
            if row is None:
                continue
            self.listbox.insert(row, pos)
            self.rows[key] = row
            self._order.insert(pos, key)
            pos += 1
            yield

    def cancel(self) -> None:
        """Drops the pending slices, keeping the rows made."""
        idle_scheduler.cancel(self)

    def keys(self) -> list[Hashable]:
        """The keys of the rows there are, in order."""
        return list(self._order)
