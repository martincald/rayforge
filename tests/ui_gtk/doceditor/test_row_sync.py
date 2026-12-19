"""RowSync keeps a list box's rows in step with a list of keys,
changing only the rows that differ, making many new rows in idle
slices, in order."""

import time
import weakref

import pytest
from gi.repository import GLib, Gtk

from swiftcut.shared.util.idle_scheduler import INLINE_UNITS, idle_scheduler
from swiftcut.ui_gtk.doceditor.row_sync import RowSync, _stable

pytestmark = pytest.mark.ui


def _settle(timeout=10.0):
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + timeout
    while ctx.pending():
        assert time.monotonic() < deadline
        ctx.iteration(False)


class _Card:
    def __init__(self):
        self.listbox = Gtk.ListBox()
        self.made = []
        self.removed = []
        self.sync = RowSync(self.listbox, self._make, self._removed)

    def _make(self, key):
        self.made.append(key)
        row = Gtk.ListBoxRow()
        row.key = key
        return row

    def _removed(self, key, row):
        self.removed.append(key)

    def shown(self):
        keys = []
        row = self.listbox.get_first_child()
        while row:
            keys.append(row.key)
            row = row.get_next_sibling()
        return keys


def test_stable_is_a_longest_increasing_run():
    assert sorted(_stable([0, 1, 2])) == [0, 1, 2]
    assert len(_stable([2, 0, 1])) == 2
    assert len(_stable([3, 1, 2, 0, 4])) == 3
    assert _stable([]) == set()


def test_only_rows_that_differ_change():
    card = _Card()
    card.sync.sync(list("abcde"))
    card.made.clear()

    card.sync.sync(list("abXde"))

    assert card.shown() == list("abXde")
    assert card.made == ["X"] and card.removed == ["c"]


def test_a_move_remakes_the_moved_row_only():
    card = _Card()
    card.sync.sync(list("abcde"))
    card.made.clear()

    card.sync.sync(list("eabcd"))

    assert card.shown() == list("eabcd")
    assert card.made == ["e"]


def test_many_new_rows_come_in_slices_in_order():
    card = _Card()
    keys = list(range(INLINE_UNITS * 4))

    card.sync.sync(keys)
    assert card.shown() == []
    while not card.shown():
        GLib.MainContext.default().iteration(False)
    partial = card.shown()
    _settle()

    assert partial == keys[: len(partial)] and len(partial) < len(keys)
    assert card.shown() == keys
    assert sorted(card.made) == keys


def test_a_sync_while_rows_come_replaces_them():
    card = _Card()
    keys = list(range(INLINE_UNITS * 4))
    card.sync.sync(keys)
    GLib.MainContext.default().iteration(False)

    card.sync.sync(keys[::2])
    _settle()

    assert card.shown() == keys[::2]


def test_removing_most_rows_keeps_the_rows_kept():
    card = _Card()
    keys = list(range(40))
    card.sync.sync(keys)
    before = dict(card.sync.rows)
    card.made.clear()

    card.sync.sync([3, 7, 30])

    assert card.shown() == [3, 7, 30]
    assert card.made == []
    assert sorted(card.removed) == sorted(set(keys) - {3, 7, 30})
    assert all(card.sync.rows[k] is before[k] for k in (3, 7, 30))


def test_many_rows_taken_out_are_let_go_of_in_slices():
    card = _Card()
    keys = list(range(INLINE_UNITS * 4))
    card.sync.sync(keys)
    _settle()
    gone = weakref.ref(card.sync.rows[keys[-1]])

    card.sync.sync([])

    assert card.shown() == [] and card.removed == keys
    assert gone() is not None  # not yet: in idle slices
    assert idle_scheduler.busy
    _settle()
    assert gone() is None


def test_few_rows_taken_out_are_let_go_of_at_once():
    card = _Card()
    card.sync.sync(list("abcde"))
    gone = weakref.ref(card.sync.rows["c"])

    card.sync.sync(list("abde"))

    assert gone() is None
