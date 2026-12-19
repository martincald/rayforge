"""
A layer's row scroller asks for the natural height of its rows while the
list is short, and for a fixed tall height once it is longer than any
dock: the layout then no longer measures every row.
"""

import pytest
from gi.repository import Gtk

from swiftcut.ui_gtk.doceditor.layer_column import _RowsScroller
from swiftcut.ui_gtk.layout import ROW_MIN_HEIGHT_COMPACT

pytestmark = pytest.mark.ui


def _scroller(rows: int) -> tuple[_RowsScroller, Gtk.ListBox]:
    scroller = _RowsScroller()
    scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroller.set_min_content_height(ROW_MIN_HEIGHT_COMPACT)
    box = Gtk.ListBox()
    for i in range(rows):
        box.append(Gtk.Label(label=f"row {i}"))
    scroller.set_child(box)
    return scroller, box


def _natural(scroller):
    return scroller.measure(Gtk.Orientation.VERTICAL, -1)[1]


def test_a_short_list_grows_with_its_rows():
    scroller, box = _scroller(5)
    scroller.fit_rows(5)
    assert scroller.get_propagate_natural_height()
    assert _natural(scroller) == box.measure(Gtk.Orientation.VERTICAL, -1)[1]


def test_a_long_list_asks_for_a_fixed_tall_height():
    count = _RowsScroller.FILL_PX // ROW_MIN_HEIGHT_COMPACT + 1
    scroller, _box = _scroller(count)
    scroller.fit_rows(count)
    assert not scroller.get_propagate_natural_height()
    assert _natural(scroller) >= _RowsScroller.FILL_PX
    # Its minimum stays one row: the dock is never forced taller.
    minimum = scroller.measure(Gtk.Orientation.VERTICAL, -1)[0]
    assert minimum <= 2 * ROW_MIN_HEIGHT_COMPACT


def test_shrinking_below_the_limit_goes_back_to_the_natural_height():
    big = _RowsScroller.FILL_PX // ROW_MIN_HEIGHT_COMPACT + 1
    scroller, box = _scroller(3)
    scroller.fit_rows(big)
    scroller.fit_rows(3)
    assert scroller.get_propagate_natural_height()
    assert _natural(scroller) == box.measure(Gtk.Orientation.VERTICAL, -1)[1]


def test_it_reports_no_horizontal_baseline():
    """GTK logs a warning for a horizontal baseline; there is none."""
    scroller, _box = _scroller(5)
    _min, _nat, min_bl, nat_bl = scroller.do_measure(
        Gtk.Orientation.HORIZONTAL, -1
    )
    assert (min_bl, nat_bl) == (-1, -1)
