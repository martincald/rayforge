"""The layer list's scroller reported a baseline for its width, which
GTK warns about on every start ("reported a horizontal baseline")."""

import pytest
from gi.repository import GLib, Gtk

from swiftcut.ui_gtk.doceditor.layer_column import _RowsScroller

pytestmark = pytest.mark.ui


@pytest.mark.parametrize("rows", [1, 1000])
def test_laying_out_the_scroller_raises_no_gtk_warning(rows, capfd):
    window = Gtk.Window()
    scroller = _RowsScroller()
    scroller.set_child(Gtk.Label(label="row"))
    window.set_child(scroller)
    window.present()
    scroller.fit_rows(rows)
    context = GLib.MainContext.default()
    for _ in range(50):
        context.iteration(False)
    window.destroy()

    assert "horizontal baseline" not in capfd.readouterr().err
