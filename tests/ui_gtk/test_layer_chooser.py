# flake8: noqa: E402
"""
The Layer row of the Item Properties panel: a chip per layer with its
colour and name, the current one marked, one click moves the selection
there in one undo step; a selection on several layers marks none.
"""

import os
import sys
import time

import pytest

if sys.platform.startswith("linux"):
    os.environ.setdefault("PYOPENGL_PLATFORM", "egl")
    if not os.environ.get("DISPLAY"):
        pytest.skip(
            "DISPLAY not set on Linux, skipping UI tests. Run with xvfb-run.",
            allow_module_level=True,
        )

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk
from raygeo.geo import Geometry

from swiftcut.core.layer import Layer
from swiftcut.core.workpiece import WorkPiece
from swiftcut.ui_gtk.doceditor.property_providers import (
    LayerPropertyProvider,
)
from swiftcut.ui_gtk.mainwindow import MainWindow

pytestmark = pytest.mark.ui


def _iterate(duration: float = 0.2):
    """Runs the main loop for a while."""
    context = GLib.main_context_default()
    end = time.monotonic() + duration
    while time.monotonic() < end:
        while context.pending():
            context.iteration(False)
        time.sleep(0.01)


@pytest.fixture
def win(ui_context_initializer, request):
    """The main window; its active layer is renamed A, and layers B and
    C come after the document's own."""

    class TestApp(Adw.Application):
        def do_activate(self):
            self.win = MainWindow(application=self)
            self.win.set_default_size(1280, 800)

    test_name = request.node.name.replace("_", "-")
    app = TestApp(application_id=f"org.swiftcut.swiftcut.test.{test_name}")
    app.register(None)
    app.activate()
    window = app.win
    window.present()
    _iterate(0.5)

    doc = window.doc_editor.doc
    doc.active_layer.set_name("A")
    doc.add_child(Layer(name="B"))
    doc.add_child(Layer(name="C"))
    _iterate()

    yield window

    window.doc_editor.cleanup()
    # The document has unsaved changes: closing would leave an Unsaved
    # Changes dialog open for the tests after this one.
    window.destroy()
    app.quit()
    _iterate()


def _layer(win, name) -> Layer:
    return next(lyr for lyr in win.doc_editor.doc.layers if lyr.name == name)


def _shape(win, layer_name, pos=(50, 50)) -> WorkPiece:
    """A 20 mm square on the named layer."""
    geo = Geometry()
    geo.move_to(0.0, 0.0)
    geo.line_to(1.0, 0.0)
    geo.line_to(1.0, 1.0)
    geo.line_to(0.0, 1.0)
    geo.close_path()
    wp = WorkPiece(name="square")
    wp._edited_boundaries = geo
    wp.set_size(20, 20)
    wp.pos = pos
    _layer(win, layer_name).add_child(wp)
    _iterate()
    return wp


def _provider(win) -> LayerPropertyProvider:
    return next(
        p
        for p in win.item_props_widget.providers
        if isinstance(p, LayerPropertyProvider)
    )


def _select(win, items):
    win.surface.select_items(items)
    _iterate()


def _chips(win) -> dict[str, Gtk.ToggleButton]:
    """The chips by layer name."""
    provider = _provider(win)
    layers = {la.uid: la.name for la in win.doc_editor.doc.layers}
    return {
        layers[uid]: button
        for uid, button in provider.chooser._buttons.items()
    }


def _current(win) -> list[str]:
    return [n for n, b in _chips(win).items() if b.get_active()]


def _click(win, name):
    _chips(win)[name].emit("clicked")
    _iterate()


class TestTheLayerRow:
    def test_lists_every_layer_in_order_with_its_colour(self, win):
        doc = win.doc_editor.doc
        for i, layer in enumerate(doc.layers):
            layer.set_color(["#ff0000", "#00ff00", "#0000ff"][i])
        wp = _shape(win, "A")
        _select(win, [wp])

        provider = _provider(win)
        assert provider.box.get_visible()
        assert list(_chips(win)) == ["A", "B", "C"]
        # The same chip the layers panel draws: a layer icon on its
        # colour, one class per layer and colour.
        for layer in doc.layers:
            button = provider.chooser._buttons[layer.uid]
            chip = button.get_child().get_first_child()
            assert any(
                c.startswith(f"layer-chip-{layer.uid[:8]}")
                for c in chip.get_css_classes()
            )

    def test_marks_the_layer_the_selection_is_on(self, win):
        wp = _shape(win, "B")
        _select(win, [wp])
        assert _current(win) == ["B"]
        assert not _provider(win).caption.get_visible()

    def test_a_click_moves_the_selection_in_one_undo_step(self, win):
        wp1 = _shape(win, "A", (20, 20))
        wp2 = _shape(win, "A", (80, 20))
        _select(win, [wp1, wp2])
        history = win.doc_editor.history_manager
        before = len(history.undo_stack)

        _click(win, "B")

        assert wp1.layer is _layer(win, "B")
        assert wp2.layer is _layer(win, "B")
        assert set(win.surface.get_selected_items()) == {wp1, wp2}
        assert len(history.undo_stack) == before + 1
        assert _current(win) == ["B"]

        history.undo()
        _iterate()
        assert wp1.layer is _layer(win, "A")
        assert wp2.layer is _layer(win, "A")
        assert _current(win) == ["A"]

    def test_the_current_layer_click_changes_nothing(self, win):
        wp = _shape(win, "A")
        _select(win, [wp])
        history = win.doc_editor.history_manager
        before = len(history.undo_stack)

        _click(win, "A")

        assert wp.layer is _layer(win, "A")
        assert len(history.undo_stack) == before
        assert _current(win) == ["A"]

    def test_a_selection_across_layers_marks_none_and_says_so(self, win):
        on_a = _shape(win, "A", (20, 20))
        on_c = _shape(win, "C", (80, 20))
        _select(win, [on_a, on_c])

        assert _current(win) == []
        assert _provider(win).caption.get_visible()
        history = win.doc_editor.history_manager
        before = len(history.undo_stack)

        _click(win, "B")

        assert on_a.layer is _layer(win, "B")
        assert on_c.layer is _layer(win, "B")
        assert len(history.undo_stack) == before + 1
        assert _current(win) == ["B"]

        history.undo()
        _iterate()
        assert on_a.layer is _layer(win, "A")
        assert on_c.layer is _layer(win, "C")

    def test_a_group_across_layers_moves_whole_in_one_step(self, win):
        on_a = _shape(win, "A", (20, 20))
        on_b = _shape(win, "B", (80, 20))
        group = win.doc_editor.group.group_items([on_a, on_b])
        _iterate()
        # One member selected: the group's others are on another layer.
        _select(win, [on_a])
        assert _current(win) == []
        history = win.doc_editor.history_manager
        before = len(history.undo_stack)

        _click(win, "C")

        assert on_a.layer is _layer(win, "C")
        assert on_b.layer is _layer(win, "C")
        assert win.doc_editor.doc.item_groups.items_of(group)
        assert len(history.undo_stack) == before + 1

        history.undo()
        _iterate()
        assert on_a.layer is _layer(win, "A")
        assert on_b.layer is _layer(win, "B")

    def test_a_hidden_layer_is_shown_dimmed_and_still_a_target(self, win):
        wp = _shape(win, "A")
        _layer(win, "C").set_visible(False)
        _select(win, [wp])

        chip = _chips(win)["C"]
        assert chip.has_css_class("dim-label")
        assert not _chips(win)["B"].has_css_class("dim-label")
        assert "hidden" in chip.get_tooltip_text()

        # As the Move to Layer menu does: hidden layers take items too.
        _click(win, "C")
        assert wp.layer is _layer(win, "C")

    def test_follows_a_renamed_and_a_new_layer(self, win):
        wp = _shape(win, "A")
        _select(win, [wp])
        _layer(win, "B").set_name("Engrave")
        win.doc_editor.doc.add_child(Layer(name="D"))
        _iterate()
        assert list(_chips(win)) == ["A", "Engrave", "C", "D"]

    def test_one_layer_has_nothing_to_choose(self, win):
        doc = win.doc_editor.doc
        wp = _shape(win, "A")
        _select(win, [wp])
        assert _provider(win).box.get_visible()
        win.doc_editor.layer.delete_layer(_layer(win, "B"))
        win.doc_editor.layer.delete_layer(_layer(win, "C"))
        _iterate()
        assert len(doc.layers) == 1
        assert not _provider(win).box.get_visible()

    def test_no_selection_no_row(self, win):
        _shape(win, "A")
        _select(win, [])
        assert not _provider(win).box.get_visible()

    def test_reachable_and_movable_from_the_keyboard(self, win):
        wp = _shape(win, "A")
        _select(win, [wp])
        chips = _chips(win)
        assert all(b.get_focusable() for b in chips.values())

        chips["B"].grab_focus()
        _iterate()
        assert chips["B"].has_focus()
        # Enter and Space on a button activate it.
        chips["B"].activate()
        _iterate(0.5)
        assert wp.layer is _layer(win, "B")
        # The chip keeps the focus, so the next key press acts on it.
        assert _chips(win)["B"].has_focus()
