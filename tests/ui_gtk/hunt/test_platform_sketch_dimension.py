"""Typing a dimension in the sketch editor's Edit Constraint dialog on a
Mac whose region writes decimals with a comma.
"""

import locale

import pytest

pytestmark = pytest.mark.ui


# Both after ui_context_initializer: GTK sets the locale as it starts.
@pytest.fixture
def decimal_comma(ui_context_initializer):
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
def decimal_point(ui_context_initializer):
    before = locale.setlocale(locale.LC_NUMERIC)
    locale.setlocale(locale.LC_NUMERIC, "C")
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
    ["80.5", "80,5"],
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


@pytest.mark.parametrize(
    "typed, width, stored",
    [
        ("80,5", 80.5, None),
        ("161 / 2,5", 64.4, "161 / 2.5"),
        ("hypot(30,40) + 0,5", 50.5, "hypot(30,40) + 0.5"),
    ],
)
def test_a_decimal_comma_is_applied(
    decimal_comma, plate, typed, width, stored
):
    """What is kept has a point, so the file reads the same anywhere."""
    plate._on_constraint_edit_requested(None, plate.width)
    dialog = plate._active_dialog
    dialog.get_extra_child().set_text(typed)
    assert dialog.get_response_enabled("ok")

    dialog.response("ok")

    x0, _y0, x1, _y1 = plate.sketch_element.sketch.to_geometry().rect()
    assert x1 - x0 == pytest.approx(width, abs=0.01)
    assert plate.width.expression == stored


def test_a_comma_is_refused_where_decimals_have_a_point(decimal_point, plate):
    plate._on_constraint_edit_requested(None, plate.width)
    dialog = plate._active_dialog

    dialog.get_extra_child().set_text("80,5")

    assert not dialog.get_response_enabled("ok")
    dialog.response("cancel")
