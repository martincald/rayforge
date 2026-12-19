"""A tab handle added under an element that is not on a canvas (a
workpiece element that was removed but still hears the model) asserted
in on_attached: "Unhandled exception" in the monkey test (add tabs)."""

import pytest

from swiftcut.core.tab import Tab
from swiftcut.ui_gtk.canvas2d.elements.tab_handle import TabHandleElement

pytestmark = pytest.mark.ui


class _Parent:
    """What TabHandleElement needs of a parent that is off any canvas."""

    canvas = None
    children: list = []
    data = None


def test_a_handle_off_the_canvas_attaches_and_detaches_quietly():
    handle = TabHandleElement(
        tab_data=Tab(width=2.0, segment_index=0, pos=0.5), parent=_Parent()
    )
    assert handle.canvas is None

    handle.on_attached()
    handle.on_detached()
