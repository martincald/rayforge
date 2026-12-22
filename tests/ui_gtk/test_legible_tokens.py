"""Everything a student has to read clears a WCAG contrast.

The ratios are worked out from the theme's own tokens, composited over
every surface the text or glyph is drawn on, in both themes: small text
4.5:1, glyphs and disabled controls 3:1 (docs/design/swift-cut-tokens.md,
section 1.6).
"""

import gc
import re
import weakref
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace

import cairo
import pytest
from gi.repository import Adw, GLib, GObject, Gtk
from raygeo.geo import Matrix

from swiftcut.core.layer import Layer
from swiftcut.core.material import Material
from swiftcut.shared.gcodeedit.editor import GcodeEditor
from swiftcut.shared.util.glib import connect_weak
from swiftcut.ui_gtk import theme
from swiftcut.ui_gtk.canvas.overlays import (
    ACCENT_RGB,
    render_selection_frame,
)
from swiftcut.ui_gtk.canvas.worldsurface import _GRID_ALPHA
from swiftcut.ui_gtk.doceditor.material_list import MaterialRow
from swiftcut.ui_gtk.doceditor.material_selector import MaterialSelectorRow
from swiftcut.ui_gtk.doceditor.property_providers.layer import ChipChooser
from swiftcut.ui_gtk.machine.console import Console
from swiftcut.ui_gtk.machine.jog_widget import JogWidget
from swiftcut.ui_gtk.settings.color_presets_page import ColorPresetRow
from tests.ui_gtk.test_overlay_material import (
    _contrast,
    _over,
    _resolve,
    _tokens,
)

pytestmark = pytest.mark.ui

BLACK, WHITE = (0, 0, 0), (255, 255, 255)
BOTH_THEMES = pytest.mark.parametrize("dark", (False, True))


def _surfaces(tokens) -> dict[str, tuple[float, ...]]:
    """The colours text and glyphs sit on, each composited opaque."""
    window = _resolve("@sc_window_bg", tokens)[:3]
    panel = _resolve("@sc_panel_bg", tokens)[:3]

    def on(name, below):
        return _over(_resolve(f"@{name}", tokens), below)

    return {
        "toolbar": on("sc_header_bg", window),
        "panel": panel,
        "rail": _resolve("@sc_rail_bg", tokens)[:3],
        "card": on("sc_card_bg", panel),
        "overlay over black": on("sc_overlay_bg", BLACK),
        "overlay over white": on("sc_overlay_bg", WHITE),
    }


@BOTH_THEMES
def test_dim_text_is_readable_on_every_surface(dark):
    tokens = _tokens(dark)
    css = theme._css_for(dark)
    opacity = float(re.search(r"--dim-opacity:\s*(\d+)%", css).group(1)) / 100
    r, g, b, _alpha = _resolve("@sc_fg", tokens)
    for name, surface in _surfaces(tokens).items():
        caption = _over(_resolve("@sc_fg_dim", tokens), surface)
        subtitle = _over((r, g, b, opacity), surface)

        assert _contrast(caption, surface) >= 4.5, name
        assert _contrast(subtitle, surface) >= 4.5, name


def test_increase_contrast_keeps_libadwaitas_own_dimming():
    for dark in (False, True):
        assert "--dim-opacity" not in theme._css_for(dark, high_contrast=True)


def test_no_label_is_dimmed_twice():
    # .dim-label is an opacity and .sc-caption an ink: together they
    # left "No Operations" at 1.8:1.
    adds = re.compile(r"(\w+)\.add_css_class\(\"(dim-label|sc-caption)\"\)")
    for path in Path(theme.__file__).parent.rglob("*.py"):
        lines = path.read_text().splitlines()
        for number, (one, two) in enumerate(pairwise(lines), 1):
            first, second = adds.search(one), adds.search(two)
            if first and second:
                assert first.group(1) != second.group(1), f"{path}:{number}"


@BOTH_THEMES
def test_a_disabled_control_is_readable_and_looks_disabled(dark):
    tokens = _tokens(dark)
    surfaces = _surfaces(tokens)
    # Start keeps a tint of the accent while it is off.
    surfaces["disabled Start"] = _over(
        _resolve("@sc_accent_soft", tokens), surfaces["panel"]
    )
    for name, surface in surfaces.items():
        off = _over(_resolve("@sc_fg_disabled", tokens), surface)
        on = _over(_resolve("@sc_fg", tokens), surface)

        assert _contrast(off, surface) >= 3, name
        assert _contrast(off, surface) <= _contrast(on, surface) / 2, name


def test_no_rule_dims_a_disabled_control_a_second_time():
    # libadwaita fades a disabled button itself; an opacity here
    # multiplies with it, which left the jog pad at 1.2:1.
    for match in re.finditer(r"([^{}]+)\{([^}]*)\}", theme._css_for(False)):
        if ":disabled" in match.group(1):
            assert "opacity" not in match.group(2), match.group(1).strip()


def test_a_disabled_jog_button_takes_the_disabled_ink(ui_context_initializer):
    theme.install()
    jog = JogWidget()
    window = Gtk.Window(child=jog)
    dark = Adw.StyleManager.get_default().get_dark()
    r, g, b, a = _resolve("@sc_fg_disabled", _tokens(dark))
    for button in (jog.east_btn, jog.home_all_btn, jog.stop_btn):
        button.set_sensitive(False)
        color = button.get_color()
        found = (color.red * 255, color.green * 255, color.blue * 255)
        assert found == pytest.approx((r, g, b), abs=1)
        assert color.alpha == pytest.approx(a, abs=0.01)
    window.destroy()


def _pump(times=40):
    context = GLib.MainContext.default()
    for _ in range(times):
        context.iteration(False)


def _rgba(tokens, name):
    r, g, b, alpha = _resolve(f"@{name}", tokens)
    return round(r), round(g), round(b), round(alpha, 2)


def _ink(widget):
    c = widget.get_color()
    return (
        round(c.red * 255),
        round(c.green * 255),
        round(c.blue * 255),
        round(c.alpha, 2),
    )


def test_no_rule_names_a_node_gtk_does_not_have():
    # Seven rules waited for a `togglebutton` node. A toggle button's
    # node is `button`, so the pressed looks never showed.
    assert Gtk.ToggleButton().get_css_name() == "button"
    assert "togglebutton" not in re.sub(
        r"/\*.*?\*/", "", theme._css_for(False), flags=re.DOTALL
    )


@BOTH_THEMES
def test_a_selected_control_stands_out(dark):
    tokens = _tokens(dark)
    for name, surface in _surfaces(tokens).items():
        fill = _over(_resolve("@sc_accent_soft", tokens), surface)
        ink = _over(_resolve("@sc_accent_text", tokens), fill)

        assert _contrast(ink, fill) >= 4.5, name


@pytest.mark.parametrize(
    "host", ("sc-toolbar", "visibility-overlay", "linked")
)
def test_a_live_toggle_wears_the_selected_look(ui_context_initializer, host):
    theme.install()
    box = Gtk.Box()
    box.add_css_class(host)
    on, off = Gtk.ToggleButton(active=True), Gtk.ToggleButton()
    box.append(on)
    box.append(off)
    window = Gtk.Window(child=box)
    window.present()
    _pump()
    tokens = _tokens(Adw.StyleManager.get_default().get_dark())
    try:
        assert _ink(on) == _rgba(tokens, "sc_accent_text")
        assert _ink(off) != _ink(on)
    finally:
        window.destroy()


def test_the_current_layer_chip_wears_the_selected_look(
    ui_context_initializer,
):
    theme.install()
    layers = [Layer("Cut"), Layer("Engrave")]
    chooser = ChipChooser(lambda layer: None)
    chooser.update(layers, {layers[0].uid})
    window = Gtk.Window(child=chooser.widget)
    window.present()
    _pump()
    tokens = _tokens(Adw.StyleManager.get_default().get_dark())
    try:
        on, off = (chooser._buttons[layer.uid] for layer in layers)
        assert _ink(on) == _rgba(tokens, "sc_accent_text")
        # The icon sits on the layer's own colour, not on the accent.
        for button in (on, off):
            icon = button.get_child().get_first_child()
            assert _ink(icon) == _rgba(tokens, "sc_fg")
    finally:
        window.destroy()


@BOTH_THEMES
def test_text_on_a_filled_button_is_readable(dark):
    tokens = _tokens(dark)
    for fill in ("sc_accent_fill", "sc_danger"):
        assert _contrast(WHITE, _resolve(f"@{fill}", tokens)[:3]) >= 4.5


@BOTH_THEMES
def test_status_and_code_colours_are_readable(dark):
    tokens = _tokens(dark)
    # Stop, the console and the G-code view: panels, never the canvas.
    surfaces = _surfaces(tokens)
    for ink in (
        "sc_danger_text",
        "sc_ok_text",
        "sc_warn_text",
        "sc_info_text",
    ):
        for name in ("toolbar", "panel", "rail", "card"):
            surface = surfaces[name]
            found = _over(_resolve(f"@{ink}", tokens), surface)
            assert _contrast(found, surface) >= 4.5, f"{ink} on {name}"


def test_code_and_console_follow_a_theme_switch(ui_context_initializer):
    theme.install()
    manager = Adw.StyleManager.get_default()
    views = GcodeEditor().highlighter, Console()
    inks = {}
    try:
        for scheme in (
            Adw.ColorScheme.FORCE_LIGHT,
            Adw.ColorScheme.FORCE_DARK,
        ):
            manager.set_color_scheme(scheme)
            inks[scheme] = [
                tag.get_property("foreground-rgba").to_string()
                for view in views
                for tag in view._tags.values()
            ]
    finally:
        manager.set_color_scheme(Adw.ColorScheme.DEFAULT)
    light, dark = inks.values()
    assert all(one != other for one, other in zip(light, dark, strict=True))


def test_a_theme_switch_hook_keeps_nothing_alive():
    """The style manager outlives every window: it must not hold them."""
    calls = []

    class Follower:
        def restyle(self, *_args):
            calls.append(self)

    source = Gtk.Adjustment()
    follower = Follower()
    gone = weakref.ref(follower)
    connect_weak(source, "value-changed", follower.restyle)
    source.set_upper(9)
    source.set_value(1)
    assert calls == [follower]

    calls.clear()
    del follower
    gc.collect()

    assert gone() is None
    assert not GObject.signal_has_handler_pending(
        source, GObject.signal_lookup("value-changed", Gtk.Adjustment), 0, True
    )


def test_an_empty_console_says_what_it_is_for(ui_context_initializer):
    console = Console()
    buffer = console.terminal.get_buffer()
    buffer.set_text("")
    assert console.empty_label.get_visible()

    buffer.set_text("Homing")

    assert not console.empty_label.get_visible()


@BOTH_THEMES
def test_the_canvas_shows_the_selection_over_the_grid(dark):
    tokens = _tokens(dark)
    fg = _resolve("@sc_fg", tokens)[:3]
    canvas = _resolve("@sc_canvas_bg", tokens)[:3]
    accent = tuple(255 * c for c in ACCENT_RGB)
    grid = _over((*fg, _GRID_ALPHA), canvas)

    # The frame has to stand out on the bed and inside black artwork.
    for surface in (canvas, BLACK):
        assert _contrast(accent, surface) >= 3
    assert _contrast(accent, canvas) > 2 * _contrast(grid, canvas)
    assert 1.2 <= _contrast(grid, canvas) <= 1.8


def test_the_selection_frame_is_drawn_in_the_accent():
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 40, 40)
    target = SimpleNamespace(width=20, height=20)
    render_selection_frame(
        cairo.Context(surface), target, Matrix.translation(10.5, 10.5)
    )
    surface.flush()
    row = bytes(surface.get_data())[10 * surface.get_stride() :]
    blue, green, red, alpha = row[12 * 4 : 13 * 4]

    assert alpha == 255
    assert (red, green, blue) == tuple(round(255 * c) for c in ACCENT_RGB)


@BOTH_THEMES
def test_the_keyboard_focus_ring_stands_out(dark):
    """One colour everywhere, at full strength; libadwaita's own is half
    of it."""
    rings = re.findall(
        r":focus-visible[^{]*\{\s*outline[^:]*: (?:\S+ solid )?(@\w+);",
        theme._RULES,
    )
    assert len(rings) == 2 and len(set(rings)) == 1
    tokens = _tokens(dark)
    drawn = _resolve(rings[0], tokens)
    for name, surface in _surfaces(tokens).items():
        assert _contrast(drawn[:3], surface) >= 3.0, name
        assert drawn[3] == 1.0


@BOTH_THEMES
def test_a_swatch_has_an_edge_where_its_colour_has_none(dark):
    """White acrylic in the light theme, black acrylic in the dark one."""
    tokens = _tokens(dark)
    edge = re.search(
        r"^\.sc-swatch \{\s*border: \S+ solid (@\w+);",
        theme._RULES,
        re.MULTILINE,
    )
    assert edge is not None
    for name, surface in _surfaces(tokens).items():
        drawn = _over(_resolve(edge.group(1), tokens), surface)
        assert _contrast(drawn, surface) >= 3.0, name


def test_every_list_outlines_its_swatches(ui_context_initializer):
    material = Material(uid="black", name="Black Acrylic")
    material.appearance.color = "#1A1A1A"
    library = SimpleNamespace(read_only=True)
    row = MaterialRow(material, library, None, None)
    chooser = MaterialSelectorRow(material)
    preset = ColorPresetRow._create_swatch("#000000")

    def swatches(widget):
        if widget.has_css_class("sc-swatch"):
            yield widget
        child = widget.get_first_child()
        while child is not None:
            yield from swatches(child)
            child = child.get_next_sibling()

    for widget in (row, chooser, preset):
        assert len(list(swatches(widget))) == 1, widget
