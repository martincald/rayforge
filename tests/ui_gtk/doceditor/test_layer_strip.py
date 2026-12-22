"""The layer strip on a small window: every card keeps a readable name,
a layer made active elsewhere scrolls into view, and one the pointer is
on stays where it is.
"""

import pytest
from gi.repository import GLib, Gtk

from swiftcut.core.layer import Layer
from swiftcut.doceditor.editor import DocEditor
from swiftcut.ui_gtk import theme
from swiftcut.ui_gtk.doceditor.layers_tab import LayersTab

pytestmark = pytest.mark.ui

#: What the dock leaves for the strip in an 1100 px window.
STRIP_WIDTH = 480


@pytest.fixture
def tab(ui_context_initializer, ui_task_mgr):
    theme.install()
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    tab = LayersTab(editor)
    window = Gtk.Window(child=tab)
    window.set_default_size(STRIP_WIDTH, 240)
    window.present()
    # A click takes the focus along; GTK scrolls to a focused card.
    tab.get_last_child().grab_focus()
    _settle()
    yield tab
    window.destroy()
    editor.cleanup()


def _settle(rounds=60):
    context = GLib.MainContext.default()
    for _ in range(rounds):
        context.iteration(False)
        GLib.usleep(2000)


def _in_view(tab, column):
    ok, rect = column.compute_bounds(tab.scrolled)
    assert ok
    return (
        rect.get_x() >= -1
        and rect.get_x() + rect.get_width() <= tab.scrolled.get_width() + 1
    )


def _click_add(tab):
    tab.get_last_child().emit("clicked")


def _active_column(tab):
    (column,) = [c for c in tab._columns if c.layer.active]
    return column


def test_a_squeezed_card_keeps_its_name(tab):
    doc = tab.editor.doc
    for name in ("Engrave logo", "Score lines", "Outline cut"):
        doc.add_layer(Layer(name))
    _settle()

    for column in tab._columns:
        shown = column.name_label.get_layout()
        assert not shown.is_ellipsized(), column.layer.name
        # "Flat" is what nearly every layer is: in the tooltip only.
        assert not column.subtitle_label.get_visible()
        assert column.layer.name in column.name_box.get_tooltip_text()


def test_a_rotary_layer_says_so_on_its_card(tab):
    layer = tab.editor.doc.active_layer
    layer.set_rotary_enabled(True)
    _settle()

    assert _active_column(tab).subtitle_label.get_visible()


def test_a_new_layer_scrolls_into_view(tab):
    for _ in range(5):
        _click_add(tab)
        _settle()
        assert _in_view(tab, _active_column(tab))
    assert tab.scrolled.get_hadjustment().get_value() > 0

    tab.editor.layer.set_active_layer(tab.editor.doc.layers[0])
    _settle()
    assert _in_view(tab, _active_column(tab))


def test_a_new_layer_scrolls_into_view_after_work_in_a_card(tab):
    """The focus was in a card, and the rebuild takes that card away."""
    editor = tab.editor
    assert tab._columns[0].material_picker.child_focus(
        Gtk.DirectionType.TAB_FORWARD
    )
    for _ in range(5):
        editor.layer.add_layer_and_set_active()
        _settle()

        active = _active_column(tab)
        assert _in_view(tab, active)
        assert tab.get_root().get_focus().is_ancestor(active)


def test_a_card_under_the_pointer_does_not_slide_away(tab, monkeypatch):
    for _ in range(5):
        _click_add(tab)
    _settle()
    before = tab.scrolled.get_hadjustment().get_value()

    class Pointer:
        class props:
            contains_pointer = True

    monkeypatch.setattr(tab, "_pointer", Pointer)
    tab.editor.layer.set_active_layer(tab.editor.doc.layers[0])
    _settle()

    assert tab.scrolled.get_hadjustment().get_value() == before


def _labels(widget):
    if isinstance(widget, Gtk.Label):
        yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _labels(child)
        child = child.get_next_sibling()


def test_the_material_list_shows_every_name_whole(tab, monkeypatch):
    editor = tab.editor
    monkeypatch.setattr(
        type(editor.context.recipe_mgr),
        "material_choices",
        lambda _self, _machine: [("mdf", 3.0), ("mdf", 6.0)],
    )
    picker = tab._columns[0].material_picker
    picker.sync()
    names = [
        picker.get_model().get_string(i)
        for i in range(picker.get_model().get_n_items())
    ]
    assert "Medium-Density" in names[1]

    picker.activate()
    _settle()

    popover = picker.get_last_child()
    assert isinstance(popover, Gtk.Popover)
    listed = [
        label
        for label in _labels(popover)
        if label.get_ancestor(Gtk.ListView) is not None
    ]
    assert [label.get_text() for label in listed] == names
    assert not any(label.get_layout().is_ellipsized() for label in listed)
    assert picker.get_tooltip_text() == "Material: Manual"


def test_a_hidden_layer_looks_it(tab):
    """Its ink dims and its eye is crossed out; undo brings both back."""
    layer = tab.editor.doc.active_layer
    column = _active_column(tab)
    shown = column.name_label.get_color().to_string()

    tab.editor.layer.set_layer_visibility(layer, False)
    _settle()

    dimmed = column.name_label.get_color().to_string()
    assert dimmed != shown
    assert column.listbox.get_color().to_string() == dimmed
    assert column.visibility_button.get_child() is column.visibility_off_icon

    tab.editor.history_manager.undo()
    _settle()

    assert column.name_label.get_color().to_string() == shown
    assert column.visibility_button.get_child() is column.visibility_on_icon
