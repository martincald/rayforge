"""While a rubber band is dragged, the selection is reported at a limited
rate; the elements' selected flags and the handles follow every motion,
and the release reports the final selection."""

import time

import pytest
from gi.repository import GLib

from swiftcut.ui_gtk.canvas.element import CanvasElement

pytestmark = pytest.mark.ui


@pytest.fixture
def surface(world_surface_factory):
    s = world_surface_factory(widget_w=400, widget_h=300)
    s.FRAMING_NOTICE_S = 0.05
    elems = []
    for i in range(6):
        e = CanvasElement(10 * i, 10, 5, 5, selectable=True)
        s.root.add(e)
        elems.append(e)
    return s, elems


def _run(ms):
    ctx = GLib.MainContext.default()
    end = time.monotonic() + ms / 1000
    while time.monotonic() < end:
        ctx.iteration(False)
        time.sleep(0.002)


def _listen(s):
    seen = []
    s.selection_changed.connect(
        lambda sender, elements, active_element: seen.append(len(elements)),
        weak=False,
    )
    return seen


def test_a_burst_reports_once_then_the_last_state_after_the_window(surface):
    s, elems = surface
    seen = _listen(s)
    s._framing_selection = True
    for n, e in enumerate(elems[:4]):
        e.selected = True
        s._notify_framing_selection()
        # Internal state is current at every step.
        assert len(s.get_selected_elements()) == n + 1
    assert seen == [1]  # the first at once, the rest held back
    _run(150)
    assert seen == [1, 4]  # the last state, once


def test_the_release_reports_the_final_selection_and_drops_the_wait(surface):
    s, elems = surface
    seen = _listen(s)
    s._framing_selection = True
    elems[0].selected = True
    s._notify_framing_selection()
    elems[1].selected = True
    elems[2].selected = True
    s._notify_framing_selection()
    assert seen == [1]
    s._finalize_selection_state()  # what the release does
    assert seen == [1, 3]
    _run(150)
    assert seen == [1, 3]  # no second report from the waiting timer
    assert s._framing_notice_id is None
