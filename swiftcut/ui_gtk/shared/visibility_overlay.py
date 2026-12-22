from gettext import gettext as _

from gi.repository import Gdk, Gtk

from ..icons import get_icon
from ..layout import SPACE_CONTROL, SPACE_TIGHT, stylesheet
from .gtk import apply_css

# Size, radius and material come from the theme's .sc-overlay.
css = stylesheet("""
.visibility-overlay {
    padding: $space_tight;
}
""")


class VisibilityOverlay(Gtk.Box):
    """
    A row of visibility toggle buttons meant to be placed as an overlay
    on top of a canvas widget.
    """

    def __init__(
        self,
        show_workpiece=True,
        show_grid=False,
        show_tabs=False,
        show_side_panel=False,
        shortcuts=None,
        **kwargs,
    ):
        super().__init__(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=SPACE_TIGHT,
            **kwargs,
        )
        apply_css(css)
        self.add_css_class("visibility-overlay")
        self.add_css_class("sc-overlay")
        self.set_halign(Gtk.Align.END)
        self.set_valign(Gtk.Align.START)
        self.set_margin_top(SPACE_CONTROL)
        self.set_margin_end(SPACE_CONTROL)
        self._shortcuts = shortcuts or {}

        if show_workpiece:
            self._vis_on_icon = get_icon("visibility-on-symbolic")
            self._vis_off_icon = get_icon("visibility-off-symbolic")
            self.workpiece_button = Gtk.ToggleButton()
            self.workpiece_button.add_css_class("sc-icon-button")
            self.workpiece_button.set_active(True)
            self.workpiece_button.set_child(self._vis_on_icon)
            self.workpiece_button.set_tooltip_text(
                self._format_tooltip(
                    _("Toggle workpiece visibility"),
                    "win.show_workpieces",
                )
            )
            self.workpiece_button.set_action_name("win.show_workpieces")
            self.workpiece_button.connect(
                "toggled", self._on_workpiece_toggled
            )
            self.append(self.workpiece_button)

        if show_tabs:
            self.tabs_button = Gtk.ToggleButton()
            self.tabs_button.add_css_class("sc-icon-button")
            self.tabs_button.set_child(get_icon("tabs-visible-symbolic"))
            self.tabs_button.set_active(True)
            self.tabs_button.set_tooltip_text(
                self._format_tooltip(
                    _("Toggle tab visibility"), "win.show_tabs"
                )
            )
            self.tabs_button.set_action_name("win.show_tabs")
            self.append(self.tabs_button)

        if show_grid:
            self.grid_button = Gtk.ToggleButton()
            self.grid_button.add_css_class("sc-icon-button")
            self.grid_button.set_child(get_icon("sketch-grid-symbolic"))
            self.grid_button.set_active(True)
            self.grid_button.set_tooltip_text(
                self._format_tooltip(
                    _("Toggle grid visibility"), "win.show_grid"
                )
            )
            self.grid_button.set_action_name("win.show_grid")
            self.append(self.grid_button)

        self.travel_button = Gtk.ToggleButton()
        self.travel_button.add_css_class("sc-icon-button")
        self.travel_button.set_child(get_icon("travel-path-symbolic"))
        self.travel_button.set_active(False)
        self.travel_button.set_tooltip_text(
            self._format_tooltip(
                _("Toggle travel move visibility"),
                "win.toggle_travel_view",
            )
        )
        self.travel_button.set_action_name("win.toggle_travel_view")
        self.append(self.travel_button)

        self.nogo_button = Gtk.ToggleButton()
        self.nogo_button.add_css_class("sc-icon-button")
        self.nogo_button.set_child(get_icon("block-symbolic"))
        self.nogo_button.set_active(True)
        self.nogo_button.set_tooltip_text(
            self._format_tooltip(
                _("Toggle no-go zone visibility"), "win.show_nogo_zones"
            )
        )
        self.nogo_button.set_action_name("win.show_nogo_zones")
        self.append(self.nogo_button)

        if show_side_panel:
            self.side_panel_button = Gtk.ToggleButton()
            self.side_panel_button.add_css_class("sc-icon-button")
            self.side_panel_button.set_child(get_icon("panel-right-symbolic"))
            self.side_panel_button.set_tooltip_text(
                self._format_tooltip(
                    _("Show the steps and properties panel"),
                    "win.toggle_right_panel",
                )
            )
            self.side_panel_button.set_action_name("win.toggle_right_panel")
            separator = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
            self.append(separator)
            self.append(self.side_panel_button)

    def _format_tooltip(self, text, action_name):
        if action_name in self._shortcuts:
            shortcut_str = self._shortcuts[action_name]
            trigger = Gtk.ShortcutTrigger.parse_string(shortcut_str)
            if trigger is None:
                return text
            display = Gdk.Display.get_default()
            if display is not None:
                label = trigger.to_label(display)
                if label is not None:
                    return f"{text} ({label})"
        return text

    def _on_workpiece_toggled(self, button):
        if button.get_active():
            button.set_child(self._vis_on_icon)
        else:
            button.set_child(self._vis_off_icon)
