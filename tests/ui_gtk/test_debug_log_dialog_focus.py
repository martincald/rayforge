"""The Save Debug Log dialog keeps its switch row in a list box."""

import pytest
from gi.repository import Adw, Gtk

from swiftcut.ui_gtk.debug_log_dialog import DebugLogDialog


@pytest.mark.ui
def test_the_include_project_row_sits_in_a_list_box():
    window = Gtk.Window()
    dialog = DebugLogDialog(parent=window)

    row = dialog._include_switch

    assert isinstance(row, Adw.SwitchRow)
    assert isinstance(row.get_parent(), Gtk.ListBox)
    dialog.destroy()
