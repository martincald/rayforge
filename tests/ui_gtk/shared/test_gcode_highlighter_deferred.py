"""
The G-code editor sets its text and highlights it in idle slices: the
result is the one a synchronous highlight gives, nothing runs twice, and a
later edit or stop() ends a deferred pass.
"""

import time

import pytest
from gi.repository import GLib, Gtk

from swiftcut.shared.gcodeedit.highlighter import GcodeHighlighter

pytestmark = pytest.mark.ui

PROGRAM = "\n".join(
    f"G1 X{i}.5 Y{i * 2} F3000 ; move {i}\nM3 S{i % 255}\n(comment {i})"
    for i in range(1500)
)


def _make():
    view = Gtk.TextView()
    hl = GcodeHighlighter(view)
    hl.start()
    return view, hl


def _run_until(predicate, timeout_s=10.0):
    ctx = GLib.MainContext.default()
    end = time.monotonic() + timeout_s
    while time.monotonic() < end and not predicate():
        ctx.iteration(False)
        time.sleep(0.001)
    return predicate()


def _tags(buffer):
    """(offset, tag name) of every tag start in the buffer."""
    out = []
    it = buffer.get_start_iter()
    while True:
        for tag in it.get_toggled_tags(True):
            out.append((it.get_offset(), tag.props.name))
        if not it.forward_to_tag_toggle(None):
            break
    return out


def test_deferred_result_equals_the_synchronous_highlight():
    view_a, _hl_a = _make()
    buf_a = view_a.get_buffer()
    buf_a.set_text(PROGRAM, -1)  # the live handler highlights it (sync)
    expected = _tags(buf_a)
    assert expected

    view_b, hl_b = _make()
    hl_b.replace_text(PROGRAM)
    assert hl_b.deferred_pending
    assert _run_until(lambda: not hl_b.deferred_pending)
    assert _tags(view_b.get_buffer()) == expected


def test_replace_text_highlights_in_slices_not_in_the_call():
    view, hl = _make()
    calls = []
    original = hl._highlight_line
    hl._highlight_line = lambda it, text: (calls.append(1), original(it, text))
    hl.replace_text(PROGRAM)
    assert calls == []  # nothing ran inside the call
    assert _run_until(lambda: not hl.deferred_pending)
    # Once per line, not twice (the changed signal was blocked).
    assert len(calls) == view.get_buffer().get_line_count()


def test_an_edit_during_a_deferred_pass_cancels_it_and_highlights_all():
    view, hl = _make()
    hl.replace_text(PROGRAM)
    assert hl.deferred_pending
    buf = view.get_buffer()
    buf.insert(buf.get_start_iter(), "G0 X1\n")
    assert not hl.deferred_pending
    assert any(name == "gcode" for _o, name in _tags(buf)[:3])


def test_stop_cancels_and_a_stopped_highlighter_only_sets_the_text():
    view, hl = _make()
    hl.replace_text(PROGRAM)
    hl.stop()
    assert not hl.deferred_pending
    hl.replace_text("G1 X1")
    assert not hl.deferred_pending
    assert view.get_buffer().get_char_count() == 5
    assert _tags(view.get_buffer()) == []
