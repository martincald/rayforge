"""
Keeps a list box's rows in step with a list of keys, one row per key,
by changing only the rows that differ.

A card that rebuilt every row on each change made 14 475 rows to
ungroup 50 shapes into 500 pieces (each split shape rebuilt the whole
layer). Here rows of keys gone are removed and rows out of order put
back in place, at once; rows of new keys are made at once when they
are few, else in idle slices (the idle scheduler's tag PANEL_TAG),
in order, so a row never appears out of place. A sync while slices
are pending replaces them: it starts from the rows there are. Many
rows taken out are let go of in idle slices too.
"""

from bisect import bisect_left
from collections.abc import Callable, Hashable, Sequence

from gi.repository import Gtk

from ...shared.util.idle_scheduler import INLINE_UNITS, idle_scheduler

#: The idle scheduler tag of the cards' row jobs.
PANEL_TAG = "layers-panel"
#: Rows made in one slice, at most, per card.
SLICE_ROWS = 24
#: The tag of the jobs that let go of rows taken out: nothing waits on
#: them (a flush of PANEL_TAG leaves them be).
FREE_TAG = "layers-panel-free"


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
        # The keys of the rows, in the list box's order.
        self._order: list[Hashable] = []
        # Rows taken out, still to be let go of (see _free).
        self._dead: list[Gtk.ListBoxRow] = []

    def sync(self, keys: Sequence[Hashable]) -> None:
        """
        Makes the rows those of keys, in that order (rows of new keys
        maybe later, in idle slices). Keys whose make_row gives None
        have no row.
        """
        wanted = {key: n for n, key in enumerate(keys)}
        kept = [key for key in self._order if key in wanted]
        stay = _stable([wanted[key] for key in kept])
        moved = {key for i, key in enumerate(kept) if i not in stay}
        gone = [
            key for key in self._order if key not in wanted or key in moved
        ]
        every = bool(gone) and len(gone) == len(self._order)
        if every:
            # Every row goes (an ungroup of everything empties the Groups
            # card): one call, not one per row.
            self.listbox.remove_all()
        dead = []
        for key in gone:
            row = self.rows.pop(key)
            if not every:
                self.listbox.remove(row)
            if self._on_removed is not None:
                self._on_removed(key, row)
            dead.append(row)
        self._free(dead)
        if gone:
            self._order = [key for key in self._order if key in self.rows]
        missing = sum(1 for key in keys if key not in self.rows)
        work = self._fill(list(keys))
        if missing <= INLINE_UNITS:
            for _ in work:
                pass
            # Dropped after the rows are made: its end may end the busy
            # period.
            idle_scheduler.cancel(self)
            return
        idle_scheduler.submit(
            self, work, missing, PANEL_TAG, slice_units=SLICE_ROWS
        )

    def _free(self, dead: list[Gtk.ListBoxRow]) -> None:
        """
        Lets go of rows taken out: at once when few, else in idle
        slices. Freeing a row's widgets takes about 26 us, 90 ms for
        the 3 500 rows of an ungroup of everything.
        """
        self._dead.extend(dead)
        if len(self._dead) <= INLINE_UNITS:
            self._dead.clear()
            return
        idle_scheduler.submit(
            (self, "free"), self._free_slices(), len(self._dead), FREE_TAG
        )

    def _free_slices(self):
        while self._dead:
            self._dead.pop()
            yield

    def _fill(self, keys: list[Hashable]):
        """Makes the missing rows in order; one row per step."""
        pos = 0
        for key in keys:
            if key in self.rows:
                pos += 1
                continue
            row = self._make_row(key)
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
