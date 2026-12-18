"""Showing G-code in the preview dock costs one highlight, and none for a job
that did not change.

A pipeline recompute that changes nothing (layer hide/show, recalculate)
refreshes the preview with the same text; Gtk's ``set_text`` emits
"changed" twice and each one used to re-highlight the whole buffer.
"""

from unittest.mock import patch

import pytest
from gi.repository import GLib, Gtk

from swiftcut.shared.gcodeedit.highlighter import GcodeHighlighter
from swiftcut.shared.gcodeedit.viewer import GcodeViewer

pytestmark = pytest.mark.ui

GCODE = "G0 X1 Y2 ; move\nM3 S100\nG1 X5 F300\n" * 20


def _shown_viewer():
    viewer = GcodeViewer()
    window = Gtk.Window()
    window.set_default_size(400, 300)
    window.set_child(viewer)
    window.present()
    context = GLib.MainContext.default()
    for _ in range(50):
        while context.iteration(False):
            pass
        if viewer.get_mapped():
            break
    assert viewer.get_mapped()
    return viewer, window


def _drain(highlighter):
    context = GLib.MainContext.default()
    for _ in range(100000):
        context.iteration(False)
        if not highlighter.deferred_pending:
            return
    raise AssertionError("highlight never finished")


def _tags(viewer):
    buffer = viewer.editor.text_view.get_buffer()
    out = []
    it = buffer.get_start_iter()
    while not it.is_end():
        out.append(tuple(sorted(t.props.name for t in it.get_tags())))
        it.forward_char()
    return out


BIG = "G0 X1 Y2 ; move\nM3 S100\nG1 X5 F300 (c)\n" * 4000


def test_big_text_is_highlighted_in_slices_with_the_same_result():
    viewer, window = _shown_viewer()
    try:
        highlighter = viewer.editor.highlighter
        viewer.set_gcode(BIG)
        # Not done inside the call: the main loop was given back.
        assert highlighter.deferred_pending
        slices = 0
        context = GLib.MainContext.default()
        while highlighter.deferred_pending:
            context.iteration(False)
            slices += 1
        assert slices > 3
        sliced = _tags(viewer)
        # The one-shot highlight of the whole buffer is the oracle.
        buffer = viewer.editor.text_view.get_buffer()
        buffer.remove_all_tags(buffer.get_start_iter(), buffer.get_end_iter())
        highlighter.highlight(buffer.get_start_iter(), buffer.get_end_iter())
        assert sliced == _tags(viewer)
        assert any(sliced)
    finally:
        window.destroy()


def test_a_new_text_ends_the_running_pass_and_unmapping_stops_it():
    viewer, window = _shown_viewer()
    try:
        highlighter = viewer.editor.highlighter
        viewer.set_gcode(BIG)
        assert highlighter.deferred_pending
        viewer.set_gcode(GCODE)
        _drain(highlighter)
        reference = _tags(viewer)
        assert viewer.editor.text == GCODE
        assert any(reference)
        viewer.set_gcode(BIG)
        assert highlighter.deferred_pending
        highlighter.stop()
        assert not highlighter.deferred_pending
        highlighter.start()
    finally:
        window.destroy()


def test_one_highlight_per_set_and_none_for_unchanged_text():
    viewer, window = _shown_viewer()
    try:
        calls = []
        real = GcodeHighlighter.highlight_deferred

        def counted(self):
            calls.append(1)
            return real(self)

        with patch.object(GcodeHighlighter, "highlight_deferred", counted):
            viewer.set_gcode(GCODE)
            assert len(calls) == 1
            viewer.set_gcode(GCODE)
            assert len(calls) == 1
            viewer.set_gcode(GCODE + "G0 X9\n")
            assert len(calls) == 2
        assert viewer.editor.text == GCODE + "G0 X9\n"
        _drain(viewer.editor.highlighter)
        # The live handler is back: typing still highlights.
        assert viewer.editor.highlighter.is_live
        buffer = viewer.editor.text_view.get_buffer()
        assert buffer.get_tag_table().lookup("comment") is not None
        _, it = buffer.get_iter_at_line(0)
        assert any(t.props.name == "gcode" for t in it.get_tags())
    finally:
        window.destroy()


def test_clear_then_same_text_shows_it_again():
    viewer, window = _shown_viewer()
    try:
        viewer.set_gcode(GCODE)
        viewer.clear()
        assert viewer.editor.text == ""
        viewer.set_gcode(GCODE)
        assert viewer.editor.text == GCODE
    finally:
        window.destroy()
