"""Typing a dimension in the sketch editor's Edit Constraint dialog on a
Mac whose region writes decimals with a comma.
"""

import locale

import pytest

pytestmark = pytest.mark.ui


@pytest.fixture
def decimal_comma():
    before = locale.setlocale(locale.LC_NUMERIC)
    for name in ("de_DE.UTF-8", "de_DE.utf8", "es_ES.UTF-8", "es_ES.utf8"):
        try:
            locale.setlocale(locale.LC_NUMERIC, name)
            break
        except locale.Error:
            continue
    else:
        pytest.skip("no locale with a decimal comma here")
    assert locale.localeconv()["decimal_point"] == ","
    yield
    locale.setlocale(locale.LC_NUMERIC, before)


@pytest.fixture
def plate(ui_context_initializer):
    """A 100 x 50 mm plate in the sketch editor, its width given."""
    from gi.repository import Gtk
    from sketcher.core import Sketch
    from sketcher.ui_gtk.sketchcanvas import SketchCanvas

    window = Gtk.Window()
    canvas = SketchCanvas(window)
    sketch = Sketch(name="plate")
    a = sketch.origin_id
    b = sketch.add_point(100, 0)
    c = sketch.add_point(100, 50)
    d = sketch.add_point(0, 50)
    for start, end in ((a, b), (b, c), (c, d), (d, a)):
        sketch.add_line(start, end)
    sketch.constrain_horizontal(a, b)
    sketch.constrain_vertical(b, c)
    sketch.constrain_horizontal(c, d)
    sketch.constrain_vertical(d, a)
    canvas.width = sketch.constrain_distance(a, b, 100.0)
    sketch.constrain_distance(b, c, 50.0)
    canvas.set_sketch(sketch)
    yield canvas
    window.destroy()


@pytest.mark.parametrize(
    "typed",
    [
        "80.5",
        pytest.param(
            "80,5",
            marks=pytest.mark.xfail(
                strict=True, reason="the comma is read as two values"
            ),
        ),
    ],
)
def test_a_typed_dimension_is_applied_or_refused(decimal_comma, plate, typed):
    """The number fields of the app take a point and the region's
    separator, and say so when they cannot read what was typed."""
    plate._on_constraint_edit_requested(None, plate.width)
    dialog = plate._active_dialog
    dialog.get_extra_child().set_text(typed)
    if not dialog.get_response_enabled("ok"):
        return  # refused, the student sees it

    dialog.response("ok")

    x0, _y0, x1, _y1 = plate.sketch_element.sketch.to_geometry().rect()
    assert x1 - x0 == pytest.approx(80.5, abs=0.01)
