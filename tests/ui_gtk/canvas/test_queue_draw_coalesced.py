"""
Redraws asked for by background results are coalesced; the user's own
stay immediate and the last state is always drawn.
"""

import time

import pytest
from gi.repository import GLib

pytestmark = pytest.mark.ui


@pytest.fixture
def surface(world_surface_factory):
    s = world_surface_factory(widget_w=400, widget_h=300)
    s.COALESCE_MS = 40
    return s


def _run(ms: float):
    ctx = GLib.MainContext.default()
    end = time.monotonic() + ms / 1000
    while time.monotonic() < end:
        ctx.iteration(False)
        time.sleep(0.002)


def test_burst_draws_once_per_window_and_ends_with_a_draw(surface):
    start = surface._content_version
    for _ in range(500):
        surface.queue_draw_coalesced()
    # The first request drew at once, the rest wait for the window's end.
    assert surface._content_version == start + 1
    assert surface._coalesce_pending
    _run(100)
    assert surface._content_version == start + 2
    assert not surface._coalesce_pending
    _run(100)
    # The window closed: nothing more, and a new request draws at once.
    assert surface._content_version == start + 2
    assert surface._coalesce_source is None
    surface.queue_draw_coalesced()
    assert surface._content_version == start + 3


def test_a_single_request_draws_immediately_and_only_once(surface):
    start = surface._content_version
    surface.queue_draw_coalesced()
    assert surface._content_version == start + 1
    _run(120)
    assert surface._content_version == start + 1


def test_user_driven_draw_is_immediate_inside_a_window(surface):
    surface.queue_draw_coalesced()
    surface.queue_draw_coalesced()
    before = surface._content_version
    surface.queue_draw()
    assert surface._content_version == before + 1
    # It drew the state the waiting request asked for: no extra frame.
    assert not surface._coalesce_pending
    _run(100)
    assert surface._content_version == before + 1


def test_requests_during_continuous_events_draw_every_window(surface):
    start = surface._content_version
    end = time.monotonic() + 0.25
    while time.monotonic() < end:
        surface.queue_draw_coalesced()
        GLib.MainContext.default().iteration(False)
        time.sleep(0.001)
    _run(100)
    frames = surface._content_version - start
    assert 3 <= frames <= 9


def test_a_redraw_inside_a_view_change_does_not_cancel_the_waiting_one(
    surface,
):
    surface.queue_draw_coalesced()
    surface.queue_draw_coalesced()
    assert surface._coalesce_pending
    version = surface._content_version
    # The view moves: its redraws do not bump the content version, so
    # they must not count as drawing the content the request asked for.
    surface._view_change_depth += 1
    try:
        surface.queue_draw()
    finally:
        surface._view_change_depth -= 1
    surface.queue_view_draw()
    assert surface._content_version == version
    assert surface._coalesce_pending
    _run(100)
    assert surface._content_version == version + 1
