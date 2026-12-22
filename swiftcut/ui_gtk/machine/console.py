import logging
import warnings
from gettext import gettext as _

from gi.repository import Adw, Gdk, GLib, Gtk

from ...logging_setup import (
    UILogFilter,
    get_ui_formatter,
    get_ui_log_records,
)
from ...machine.models.machine import Machine
from ...shared.util.glib import connect_weak
from ..icons import get_icon
from ..layout import COMPACT_SPACE_CONTROL, COMPACT_SPACE_GROUP, stylesheet
from ..shared.gtk import apply_css

logger = logging.getLogger(__name__)

css = stylesheet("""
.terminal {
    font-family: Monospace;
    font-size: $caption_font;
}
""")


# What a line can hold, to the theme colour it is written in and a
# fallback.
_TAG_COLORS = {
    "timestamp": ("dim_label_color", "#888A85"),
    "user_command": ("accent_color", "#729FCF"),
    "error": ("error_color", "#EF2929"),
    "warning": ("warning_color", "#F57900"),
    "status_dim": ("dim_label_color", "#888A85"),
    "status_state": ("success_color", "#8AE234"),
    "status_coord": ("accent_color", "#729FCF"),
}


class Console(Gtk.Box):
    def __init__(self, **kwargs):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, **kwargs)

        self.set_margin_start(0)
        self.set_margin_end(0)
        self.set_margin_top(COMPACT_SPACE_CONTROL)
        self.set_margin_bottom(COMPACT_SPACE_CONTROL)

        self._show_verbose = False
        self._machine: Machine | None = None
        self._auto_scroll = True

        self._setup_ui()
        self._setup_tags()
        self._populate_history()

    def _setup_ui(self):
        self.terminal = Gtk.TextView()
        self.terminal.set_editable(False)
        self.terminal.set_cursor_visible(False)
        self.terminal.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.terminal.add_css_class("terminal")
        apply_css(css)

        self.scrolled_window = Gtk.ScrolledWindow()
        self.scrolled_window.set_vexpand(True)
        self.scrolled_window.set_hexpand(True)
        self.scrolled_window.set_child(self.terminal)

        scroll_controller = Gtk.EventControllerScroll(
            flags=Gtk.EventControllerScrollFlags.VERTICAL
        )
        scroll_controller.connect("scroll", self._on_user_scroll)
        self.scrolled_window.add_controller(scroll_controller)

        self.overlay = Gtk.Overlay()
        self.overlay.set_child(self.scrolled_window)

        # What the empty box is for, until there is something in it.
        self.empty_label = Gtk.Label(
            label=_("Messages from the machine show here"),
            can_target=False,
        )
        self.empty_label.add_css_class("dim-label")
        self.overlay.add_overlay(self.empty_label)
        self.terminal.get_buffer().connect(
            "changed",
            lambda buffer: self.empty_label.set_visible(
                buffer.get_char_count() == 0
            ),
        )

        self.verbose_toggle = Gtk.ToggleButton()
        self.verbose_toggle.add_css_class("sc-choice")
        self.verbose_toggle.set_active(False)
        self.verbose_toggle.set_tooltip_text(
            _("Show verbose output (status polls)")
        )
        self.verbose_toggle.connect("toggled", self._on_verbose_toggled)
        self.verbose_toggle.set_margin_top(COMPACT_SPACE_GROUP)
        self.verbose_toggle.set_margin_end(COMPACT_SPACE_GROUP)
        self.verbose_toggle.set_halign(Gtk.Align.END)
        self.verbose_toggle.set_valign(Gtk.Align.START)
        verbose_icon = get_icon("code-symbolic")
        self.verbose_toggle.set_child(verbose_icon)
        self.overlay.add_overlay(self.verbose_toggle)

        self.search_entry = Gtk.SearchEntry()
        self.search_bar = Gtk.SearchBar(child=self.search_entry)
        self.search_bar.set_key_capture_widget(self)
        self.search_entry.connect("search-changed", self._on_search_changed)
        self.search_entry.connect("stop-search", self._on_stop_search)

        self.append(self.search_bar)
        self.append(self.overlay)

        search_ctrl = Gtk.EventControllerKey()
        search_ctrl.connect("key-pressed", self._on_search_key_pressed)
        self.add_controller(search_ctrl)

    def _setup_tags(self):
        tag_table = self.terminal.get_buffer().get_tag_table()
        self._tags = {name: Gtk.TextTag.new(name) for name in _TAG_COLORS}
        self._tags["user_command"].set_property("weight", 700)
        self.search_tag = Gtk.TextTag.new("search")
        for tag in (*self._tags.values(), self.search_tag):
            tag_table.add(tag)
        self._apply_theme_colors()
        # A tag holds a colour, not its name, so a switch between light
        # and dark has to set it again.
        connect_weak(
            Adw.StyleManager.get_default(),
            "notify::dark",
            self._apply_theme_colors,
        )

    def _apply_theme_colors(self, *_args):
        # GTK deprecates get_style_context()/lookup_color() in 4.10, but the
        # replacement (gtk_widget_lookup_color) is not exposed by PyGObject.
        # The GTK authors clarified that these warnings only mean the code
        # breaks on GTK 5 which does not even exist yet, so they are safe
        # to ignore for now.
        # https://gitlab.gnome.org/GNOME/gtk/-/work_items/5262#note_1575295
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            style_context = self.terminal.get_style_context()
            for name, (color, fallback) in _TAG_COLORS.items():
                self._tags[name].set_property(
                    "foreground",
                    self._lookup_theme_color(style_context, color, fallback),
                )
            self.search_tag.set_property(
                "background",
                self._lookup_theme_color(
                    style_context, "theme_selected_bg_color", "#4A90D9"
                ),
            )

    def _lookup_theme_color(
        self, context: Gtk.StyleContext, name: str, fallback: str
    ) -> str:
        found, color = context.lookup_color(name)
        if found and color:
            return color.to_string()
        return fallback

    def set_machine(self, machine: Machine | None):
        self._machine = machine

    def _populate_history(self):
        ui_formatter = get_ui_formatter()
        if not ui_formatter:
            return

        ui_filter = UILogFilter()
        machine_id = self._machine.id if self._machine else None
        log_records = [
            record
            for record in get_ui_log_records()
            if ui_filter.filter(record)
            and (
                self._show_verbose
                or record.__dict__.get("log_category")
                not in UILogFilter.VERBOSE_CATEGORIES
            )
            and (
                machine_id is None
                or record.__dict__.get("machine_id") is None
                or record.__dict__.get("machine_id") == machine_id
            )
        ]

        text_buffer = self.terminal.get_buffer()
        text_buffer.set_text("", -1)
        for record in log_records:
            formatted = ui_formatter.format(record)
            category = record.__dict__.get("log_category")
            self._append_highlighted(formatted, category)
        GLib.idle_add(self._scroll_to_bottom_and_track)

    def _is_at_bottom(self) -> bool:
        vadjustment = self.scrolled_window.get_vadjustment()
        page_size = vadjustment.get_page_size()
        if page_size == 0:
            return True
        max_value = vadjustment.get_upper() - page_size
        threshold = min(page_size * 0.1, 50.0)
        return vadjustment.get_value() >= max_value - threshold

    def _on_user_scroll(self, controller, dx, dy):
        if dy < 0:
            self._auto_scroll = False
        elif self._is_at_bottom():
            self._auto_scroll = True
        return False

    def _highlight_status_poll(
        self, text_buffer, message: str, base_offset: int
    ):
        if not (message.startswith("<") and message.endswith(">")):
            text_buffer.insert(text_buffer.get_end_iter(), f"{message}\n", -1)
            return

        content = message[1:-1]
        parts = content.split("|")
        full_text = "<" + "|".join(parts) + ">\n"

        text_buffer.insert(text_buffer.get_end_iter(), full_text, -1)

        offset = base_offset
        text_buffer.apply_tag_by_name(
            "status_dim",
            text_buffer.get_iter_at_offset(offset),
            text_buffer.get_iter_at_offset(offset + 1),
        )
        offset += 1

        for i, part in enumerate(parts):
            if ":" in part:
                key, value = part.split(":", 1)
                text_buffer.apply_tag_by_name(
                    "status_coord",
                    text_buffer.get_iter_at_offset(offset),
                    text_buffer.get_iter_at_offset(offset + len(key)),
                )
                offset += len(key) + 1 + len(value)
            else:
                text_buffer.apply_tag_by_name(
                    "status_state",
                    text_buffer.get_iter_at_offset(offset),
                    text_buffer.get_iter_at_offset(offset + len(part)),
                )
                offset += len(part)

            if i < len(parts) - 1:
                text_buffer.apply_tag_by_name(
                    "status_dim",
                    text_buffer.get_iter_at_offset(offset),
                    text_buffer.get_iter_at_offset(offset + 1),
                )
                offset += 1

        text_buffer.apply_tag_by_name(
            "status_dim",
            text_buffer.get_iter_at_offset(offset),
            text_buffer.get_iter_at_offset(offset + 1),
        )

    def _append_highlighted(self, message: str, category: str | None):
        text_buffer = self.terminal.get_buffer()
        end_iter = text_buffer.get_end_iter()

        if category == "USER_COMMAND":
            start_offset = end_iter.get_offset()
            text_buffer.insert(end_iter, f"{message}\n", -1)
            start_iter = text_buffer.get_iter_at_offset(start_offset)
            end_iter = text_buffer.get_end_iter()
            text_buffer.apply_tag_by_name("user_command", start_iter, end_iter)
        elif category == "STATUS_POLL":
            if message and len(message) > 19 and message[19] == " ":
                timestamp = message[:19]
                rest = message[20:]
                start_offset = end_iter.get_offset()
                text_buffer.insert(end_iter, f"{timestamp} ", -1)
                tag_start = text_buffer.get_iter_at_offset(start_offset)
                tag_end = text_buffer.get_iter_at_offset(start_offset + 20)
                text_buffer.apply_tag_by_name("timestamp", tag_start, tag_end)
                self._highlight_status_poll(
                    text_buffer, rest, start_offset + 20
                )
            else:
                start_offset = end_iter.get_offset()
                self._highlight_status_poll(text_buffer, message, start_offset)
        elif category == "ERROR":
            if message.startswith("ERROR "):
                start_offset = end_iter.get_offset()
                text_buffer.insert(end_iter, "ERROR ", -1)
                tag_start = text_buffer.get_iter_at_offset(start_offset)
                tag_end = text_buffer.get_iter_at_offset(start_offset + 5)
                text_buffer.apply_tag_by_name("error", tag_start, tag_end)
                end_iter = text_buffer.get_end_iter()
                text_buffer.insert(end_iter, f"{message[6:]}\n", -1)
            else:
                text_buffer.insert(end_iter, f"{message}\n", -1)
        elif category == "WARNING":
            if message.startswith("WARN "):
                start_offset = end_iter.get_offset()
                text_buffer.insert(end_iter, "WARN ", -1)
                tag_start = text_buffer.get_iter_at_offset(start_offset)
                tag_end = text_buffer.get_iter_at_offset(start_offset + 4)
                text_buffer.apply_tag_by_name("warning", tag_start, tag_end)
                end_iter = text_buffer.get_end_iter()
                text_buffer.insert(end_iter, f"{message[5:]}\n", -1)
            else:
                text_buffer.insert(end_iter, f"{message}\n", -1)
        elif message and len(message) > 19 and message[19] == " ":
            timestamp = message[:19]
            rest = message[20:]
            start_offset = end_iter.get_offset()
            text_buffer.insert(end_iter, f"{timestamp} ", -1)
            tag_start = text_buffer.get_iter_at_offset(start_offset)
            tag_end = text_buffer.get_iter_at_offset(start_offset + 20)
            text_buffer.apply_tag_by_name("timestamp", tag_start, tag_end)
            end_iter = text_buffer.get_end_iter()
            text_buffer.insert(end_iter, f"{rest}\n", -1)
        else:
            text_buffer.insert(end_iter, f"{message}\n", -1)

    def append_to_terminal(self, message: str, category: str | None = None):
        self._append_highlighted(message, category)
        if self._auto_scroll:
            self._scroll_to_bottom()

    def _scroll_to_bottom(self):
        text_buffer = self.terminal.get_buffer()
        end_iter = text_buffer.get_end_iter()
        mark = text_buffer.create_mark("end_mark", end_iter, False)
        self.terminal.scroll_to_mark(mark, 0.0, False, 0.0, 0.0)
        text_buffer.delete_mark(mark)

    def _scroll_to_bottom_and_track(self):
        self._auto_scroll = True
        self._scroll_to_bottom()

    def on_log_received(
        self,
        sender,
        message: str | None = None,
        category: str | None = None,
        machine_id: str | None = None,
    ):
        if not message:
            return
        if self._machine and machine_id and machine_id != self._machine.id:
            return
        if (
            category in UILogFilter.VERBOSE_CATEGORIES
            and not self._show_verbose
        ):
            return
        GLib.idle_add(self.append_to_terminal, message, category)

    def _on_verbose_toggled(self, button):
        self._show_verbose = button.get_active()
        self._populate_history()

    def _on_search_changed(self, search_entry):
        buffer = self.terminal.get_buffer()
        text = search_entry.get_text()

        buffer.remove_tag(
            self.search_tag, buffer.get_start_iter(), buffer.get_end_iter()
        )

        if not text:
            return

        first_match = None
        current_iter = buffer.get_start_iter()
        while True:
            try:
                result = current_iter.forward_search(
                    text, Gtk.TextSearchFlags.CASE_INSENSITIVE, None
                )
                if result is None:
                    break
                start, end = result
                if first_match is None:
                    first_match = start
                buffer.apply_tag(self.search_tag, start, end)
                current_iter = end
            except GLib.Error:
                break

        if first_match is not None:
            self.terminal.scroll_to_iter(first_match, 0.0, True, 0.5, 0.5)

    def _on_stop_search(self, search_entry):
        self.search_bar.set_search_mode(False)

    def _on_search_key_pressed(self, controller, keyval, keycode, state):
        if keyval == Gdk.KEY_f and state & Gdk.ModifierType.CONTROL_MASK:
            self.search_bar.set_search_mode(True)
            self.search_entry.grab_focus()
            return True
        return False
