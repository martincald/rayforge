"""A frame draws every tab handle: after Add Cardinal Tabs on 1000 shapes
that is 4000, and each looked up its three theme colours again (a
frame of the selection with its handles took about a second)."""

from typing import Any, cast

import cairo
import pytest
from gi.repository import Gdk

from swiftcut.core.tab import Tab
from swiftcut.ui_gtk.canvas2d.elements.tab_handle import TabHandleElement

pytestmark = pytest.mark.ui

HANDLES = 200


class _Clock:
    frame = 1

    def get_frame_counter(self):
        return self.frame


class _Style:
    def __init__(self):
        self.lookups = 0

    def lookup_color(self, name):
        self.lookups += 1
        rgba = {
            "accent_bg_color": Gdk.RGBA(
                red=0.2, green=0.4, blue=0.8, alpha=0.7
            ),
            "accent_color": Gdk.RGBA(red=0.1, green=0.3, blue=0.9, alpha=0.8),
            "accent_fg_color": Gdk.RGBA(red=1, green=1, blue=1, alpha=0.5),
        }[name]
        return True, rgba


class _Canvas:
    def __init__(self):
        self.clock = _Clock()
        self.style = _Style()

    def get_frame_clock(self):
        return self.clock

    def get_style_context(self):
        return self.style


class _Parent:
    data = None

    def __init__(self, canvas):
        self.canvas = canvas
        self.children = []


def _handles(canvas, n) -> list[TabHandleElement]:
    handles = []
    for _ in range(n):
        handle = TabHandleElement(
            tab_data=Tab(width=2.0, segment_index=0, pos=0.5),
            parent=cast(Any, _Parent(canvas)),
        )
        handle.canvas = canvas
        handles.append(handle)
    return handles


def _draw(handles) -> bytes:
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 64, 64)
    ctx = cairo.Context(surface)
    ctx.translate(32, 32)
    ctx.scale(8, 20)
    for handle in handles:
        handle.draw(ctx)
    surface.flush()
    return bytes(surface.get_data())


def test_a_frame_looks_the_colours_up_once_for_all_handles():
    canvas = _Canvas()
    handles = _handles(canvas, HANDLES)

    _draw(handles)
    assert canvas.style.lookups == 3

    canvas.clock.frame += 1
    _draw(handles)
    assert canvas.style.lookups == 6


def test_a_hovered_handle_does_not_change_the_others():
    canvas = _Canvas()
    plain, hovered = _handles(canvas, 2)
    hovered.hovered = True

    alone = _draw([plain])
    _draw([hovered])
    assert _draw([plain]) == alone
    assert _draw([hovered]) != alone
