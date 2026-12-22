"""Entering sketch mode while a sketch is open attaches its shortcuts once."""

from unittest.mock import MagicMock, patch

import pytest
from gi.repository import Gtk
from sketcher.core import Sketch
from sketcher.ui_gtk import sketch_mode_cmd


@pytest.mark.ui
def test_entering_a_sketch_twice_adds_the_shortcut_controller_once():
    window = Gtk.Window()
    studio = MagicMock()
    studio.shortcut_controller = Gtk.ShortcutController()
    win = MagicMock()
    win.add_controller.side_effect = window.add_controller
    cmd = sketch_mode_cmd.SketchModeCmd(win, MagicMock())

    with patch.object(
        sketch_mode_cmd, "_get_sketch_studio", return_value=studio
    ):
        cmd.enter_sketch_definition_mode(Sketch())
        cmd.enter_sketch_definition_mode(Sketch())

    assert win.add_controller.call_count == 1
