import json
import logging
from gettext import gettext as _
from typing import TYPE_CHECKING, cast

from blinker import Signal
from gi.repository import Adw, Gdk, Gio, Gtk, Pango

from ...context import get_context
from ...core.doc import Doc
from ...core.group import Group
from ...core.item import DocItem
from ...core.layer import Layer
from ...core.source_asset import SourceAsset
from ...core.stock_asset import StockAsset
from ...core.workpiece import WorkPiece
from ...shared.util.idle_scheduler import idle_scheduler
from ..canvas2d.context_menu import build_move_to_layer_menu
from ..icons import get_icon
from ..layout import (
    COMPACT_SPACE_CONTROL,
    LAYER_CARD_MAX_WIDTH,
    ROW_MIN_HEIGHT_COMPACT,
    icon_button,
    stylesheet,
)
from ..shared.gtk import apply_css
from . import import_handler
from .group_row import GroupRow
from .layer_settings_dialog import LayerSettingsDialog
from .material_picker import MaterialPicker
from .row_sync import PANEL_TAG, RowSync
from .workflow_row import (
    WorkflowRow,
    drop_copies,
    find_step,
    parse_step_payload,
)
from .workpiece_row import WorkpieceRow

if TYPE_CHECKING:
    from ...doceditor.editor import DocEditor
    from ...ui_gtk.mainwindow import MainWindow

logger = logging.getLogger(__name__)

css = stylesheet("""
.layer-card {
    background-color: alpha(@theme_fg_color, 0.03);
    border-radius: $radius_inner;
    border: $hairline solid @borders;
    min-width: $layer_card_min_width;
}
.layer-column.active-layer-column > .layer-card {
    border-color: @accent_bg_color;
    background-color: alpha(@accent_bg_color, 0.05);
}
.layer-column-header {
    min-height: $compact_row;
    padding: 0 $compact_space_control;
    border-bottom: $hairline solid @borders;
    border-radius: $radius_inner $radius_inner 0 0;
    background-color: alpha(@theme_fg_color, 0.05);
}
.layer-column.active-layer-column .layer-column-header {
    background-color: alpha(@accent_bg_color, 0.1);
}
/* The open or crossed-out eye says it; a pressed look on nearly every
card said nothing. */
.layer-column-header .toggle:checked:not(:hover):not(:active) {
    background-color: transparent;
}
.layer-column.hidden-layer,
.layer-column.hidden-layer .layer-workpiece-list {
    color: @sc_fg_dim;
}
.layer-card.step-drop-target {
    border-color: @accent_bg_color;
    box-shadow: inset 0 0 0 $stroke @accent_bg_color;
}
.layer-material-row {
    min-height: $compact_row;
    padding: 0 $compact_space_control;
}
.layer-workpiece-list {
    background-color: transparent;
    padding: 0;
}
.layer-workpiece-list > row {
    background-color: transparent;
    border-radius: $radius_chip;
    padding: $compact_space_control;
    margin: 0;
    border: none;
}
.layer-workpiece-list > row > * {
    margin: -$hairline -$compact_space_control;
    padding: $compact_space_control;
}
.layer-workpiece-list > row:drop(active) {
    background-color: transparent;
    outline: none;
}
.layer-workpiece-list > row.drop-above {
    box-shadow: inset 0 $stroke 0 0 @accent_bg_color;
}
.layer-workpiece-list > row.drop-below {
    box-shadow: inset 0 -$stroke 0 0 @accent_bg_color;
}
.layer-workpiece-list > row.selected-row {
    background-color: alpha(@accent_bg_color, 0.2);
}
.layer-column.drop-left {
    box-shadow: inset $stroke_wide 0 0 0 @accent_bg_color;
}
.layer-column.drop-right {
    box-shadow: inset -$stroke_wide 0 0 0 @accent_bg_color;
}
/* The list is one row at its smallest. The stock slider alone is
   taller than that, and a scrollbar's height is a floor under the
   list's. */
.layer-column scrollbar.vertical > range > trough > slider {
    min-height: $space_control;
}
""")

_LAYER_UID_PREFIX = "layer:"

# What a squeezed card still shows of its name, and of "Rotary".
_NAME_CHARS = 13
_ROTARY_CHARS = 6


class _RowsScroller(Gtk.ScrolledWindow):
    """
    The scroller of a layer's rows. It grows with its rows, from one
    row (the dock gives it what it needs, up to its own height).

    A list taller than any dock (FILL_PX at the rows' minimum height)
    asks for FILL_PX instead of the natural height of every row: the
    same size on screen, but the layout no longer measures thousands of
    rows in every frame while the document changes.
    """

    #: Taller than any dock, in px.
    FILL_PX = 4096

    def __init__(self):
        super().__init__()
        self._fill = False
        self.set_propagate_natural_height(True)

    def fit_rows(self, count: int):
        fill = count * ROW_MIN_HEIGHT_COMPACT >= self.FILL_PX
        if fill == self._fill:
            return
        self._fill = fill
        self.set_propagate_natural_height(not fill)
        self.queue_resize()

    def do_measure(self, orientation, for_size):
        minimum, natural, min_bl, nat_bl = Gtk.ScrolledWindow.do_measure(
            self, orientation, for_size
        )
        if orientation == Gtk.Orientation.HORIZONTAL:
            # GTK warns about any baseline reported for a width.
            min_bl = nat_bl = -1
        elif self._fill:
            natural = max(natural, minimum, self.FILL_PX)
        if orientation == Gtk.Orientation.HORIZONTAL:
            # GTK warns of a horizontal baseline; there is none.
            min_bl = nat_bl = -1
        return minimum, natural, min_bl, nat_bl


class LayerColumn(Gtk.Box):
    dragging = False
    # The items the rows were last marked for (by uid in _uid_items)
    # and the anchor of a Shift-click (due: the last selected, when
    # asked).
    _marked_items: list | None = None
    _anchor = None
    _anchor_due = False

    def __init__(
        self,
        doc: Doc,
        layer: Layer,
        editor: "DocEditor",
        can_delete: bool = True,
    ):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        apply_css(css)
        self.add_css_class("layer-column")
        self.set_margin_end(COMPACT_SPACE_CONTROL)
        self.set_hexpand(False)
        # The column is the dock's full height, so a drop, a click or a
        # right-click anywhere in it still lands on this layer. The card
        # drawn in it is only as tall as its content: an empty layer is
        # a header, its operations and one row, not a column of nothing.
        self.card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.card.add_css_class("layer-card")
        self.card.set_valign(Gtk.Align.START)
        self.append(self.card)

        self.doc = doc
        self.layer = layer
        self.editor = editor
        self._row_items = {}
        self._ordered_items: list = []
        self._selected_uids: set = set()
        self._uid_items: dict = {}
        self._selection_anchor = None
        self._potential_drop_index = -1
        self._drop_shift_held = False

        self.edit_item_requested = Signal()
        self.select_items_requested = Signal()
        self.move_to_layer_requested = Signal()

        self._build_header(can_delete)
        self._build_material_row()
        self._build_workflow_row()
        self._build_workpiece_list()
        self._setup_layer_drag_source()

        self._click_gesture = Gtk.GestureClick()
        self._click_gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self._click_gesture.connect("pressed", self._on_column_clicked)
        self._click_gesture.connect("released", self._on_column_released)
        self.add_controller(self._click_gesture)

        self._context_popover: Gtk.PopoverMenu | None = None
        self._row_drag_happened: bool = False

        right_click = Gtk.GestureClick()
        right_click.set_button(Gdk.BUTTON_SECONDARY)
        right_click.connect("pressed", self._on_right_click_pressed)
        self.add_controller(right_click)

        self._connect_signals()
        self._update_style()
        self._update_subtitle()

    def do_measure(self, orientation, for_size):
        min_, nat, min_bl, nat_bl = super().do_measure(orientation, for_size)
        if orientation == Gtk.Orientation.HORIZONTAL:
            nat = min(nat, LAYER_CARD_MAX_WIDTH)
        return min_, nat, min_bl, nat_bl

    def _build_header(self, can_delete: bool):
        # One line: the colour chip, the name and what the layer is,
        # then its actions. The subtitle rides beside the name as a
        # caption instead of under it, which is what kept the header
        # two rows tall.
        self.header = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=COMPACT_SPACE_CONTROL,
        )
        self.header.add_css_class("layer-column-header")
        self.header.set_hexpand(True)

        self.drag_label = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=COMPACT_SPACE_CONTROL,
        )

        self.icon_container = Gtk.Box()
        self.icon_container.set_valign(Gtk.Align.CENTER)
        self.drag_label.append(self.icon_container)

        self.name_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=COMPACT_SPACE_CONTROL,
        )
        self.name_box.set_hexpand(True)
        self.name_box.set_halign(Gtk.Align.START)
        self.name_box.set_valign(Gtk.Align.CENTER)

        name_label = Gtk.Label(xalign=0)
        name_label.set_text(self.layer.name)
        name_label.set_halign(Gtk.Align.START)
        name_label.set_valign(Gtk.Align.BASELINE_CENTER)
        name_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.name_label = name_label
        self._fit_name()
        self.name_box.append(name_label)

        subtitle_label = Gtk.Label()
        subtitle_label.set_halign(Gtk.Align.START)
        subtitle_label.set_valign(Gtk.Align.BASELINE_CENTER)
        subtitle_label.set_ellipsize(Pango.EllipsizeMode.END)
        subtitle_label.set_width_chars(_ROTARY_CHARS)
        subtitle_label.add_css_class("sc-caption")
        self.subtitle_label = subtitle_label
        self.name_box.append(subtitle_label)

        self.drag_label.append(self.name_box)

        self.header.append(self.drag_label)

        self.settings_button = icon_button(
            "settings-symbolic", _("Layer Settings")
        )
        self.settings_button.connect("clicked", self._on_settings_clicked)
        self.header.append(self.settings_button)

        self.delete_button = icon_button(
            "delete-symbolic", _("Delete this layer")
        )
        self.delete_button.set_visible(can_delete)
        self.delete_button.connect("clicked", self._on_delete_clicked)
        self.header.append(self.delete_button)

        self.visibility_on_icon = get_icon("visibility-on-symbolic")
        self.visibility_off_icon = get_icon("visibility-off-symbolic")

        self.visibility_button = icon_button(
            "visibility-on-symbolic", _("Toggle layer visibility"), toggle=True
        )
        self.visibility_button.set_active(self.layer.visible)
        self.visibility_button.set_child(
            self.visibility_on_icon
            if self.layer.visible
            else self.visibility_off_icon
        )
        self.visibility_button.connect("clicked", self._on_visibility_clicked)
        self.header.append(self.visibility_button)

        self.card.append(self.header)
        self._update_icon()

    def _build_material_row(self):
        row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=COMPACT_SPACE_CONTROL,
        )
        row.add_css_class("layer-material-row")
        label = Gtk.Label(label=_("Material"))
        label.add_css_class("sc-caption")
        row.append(label)
        self.material_picker = MaterialPicker(self.editor, self.layer)
        self.material_picker.set_hexpand(True)
        self.material_picker.set_valign(Gtk.Align.CENTER)
        row.append(self.material_picker)
        self.card.append(row)

    def _build_workflow_row(self):
        self.workflow_row = WorkflowRow(self.editor, self.layer)
        self.card.append(self.workflow_row)

    def _build_workpiece_list(self):
        scrolled = _RowsScroller()
        self._rows_scrolled = scrolled
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        # Grows with its rows, from one row, and scrolls once the dock
        # is shorter than the list.
        scrolled.set_propagate_natural_height(True)
        scrolled.set_min_content_height(ROW_MIN_HEIGHT_COMPACT)
        scrolled.set_hexpand(True)

        self.listbox = Gtk.ListBox()
        self.listbox.add_css_class("layer-workpiece-list")
        self.listbox.set_selection_mode(Gtk.SelectionMode.NONE)

        drop_target = Gtk.DropTarget.new(
            str,
            Gdk.DragAction.MOVE | Gdk.DragAction.COPY,
        )
        drop_target.connect("accept", self._on_drop_accept)
        drop_target.connect("enter", self._on_drop_enter)
        drop_target.connect("motion", self._on_drop_motion)
        drop_target.connect("drop", self._on_drop)
        drop_target.connect("leave", self._on_drop_leave)
        self.add_controller(drop_target)

        scrolled.set_child(self.listbox)
        self.card.append(scrolled)

        self._rows = RowSync(self.listbox, self._make_row, self._row_removed)
        # A sync of the rows waits for the end of a document batch (see
        # _sync_rows).
        self._sync_due = False
        self._rebuild_workpiece_list()

    def _setup_layer_drag_source(self):
        drag_source = Gtk.DragSource()
        drag_source.set_actions(Gdk.DragAction.MOVE)
        drag_source.connect("prepare", self._on_layer_drag_prepare)
        drag_source.connect("drag-begin", self._on_layer_drag_begin)
        drag_source.connect("drag-end", self._on_layer_drag_end)
        drag_source.connect("drag-cancel", self._on_layer_drag_end)
        self.header.add_controller(drag_source)

    @staticmethod
    def _setup_row_drag_source(row, item_row):
        drag_source = Gtk.DragSource()
        drag_source.set_actions(Gdk.DragAction.MOVE)
        drag_source.connect("prepare", item_row._on_drag_prepare)
        row.add_controller(drag_source)

    @staticmethod
    def _on_layer_drag_begin(drag_source, drag):
        LayerColumn.dragging = True

    @staticmethod
    def _on_layer_drag_end(drag_source, drag, delete):
        LayerColumn.dragging = False

    @staticmethod
    def _on_layer_drag_cancel(drag_source, drag, reason):
        LayerColumn.dragging = False

    def _on_layer_drag_prepare(self, drag_source, x, y):
        snapshot = Gtk.Snapshot()
        Gtk.Widget.do_snapshot(self.drag_label, snapshot)
        paintable = snapshot.to_paintable()
        if paintable:
            drag_source.set_icon(paintable, x, y)
        return Gdk.ContentProvider.new_for_value(
            _LAYER_UID_PREFIX + self.layer.uid
        )

    @staticmethod
    def _parse_layer_uid(value):
        if value and value.startswith(_LAYER_UID_PREFIX):
            return value[len(_LAYER_UID_PREFIX) :]
        return None

    @staticmethod
    def _remove_layer_drop_markers_from(widget):
        child = widget.get_first_child()
        while child:
            child.remove_css_class("drop-left")
            child.remove_css_class("drop-right")
            child = child.get_next_sibling()

    def _rebuild_workpiece_list(self):
        """
        Brings the rows in step with the layer's items: rows of items
        gone or moved change at once, rows of new items are made at
        once when few, else in idle slices (see RowSync). The order and
        the selection follow the layer at once, rows or not yet.
        """
        self._ordered_items = self._content_items()
        self._rows.sync(self._ordered_items)
        self._rows_scrolled.fit_rows(len(self._ordered_items))

    def _content_items(self) -> list:
        return [
            item
            for item in self.layer.get_content_items()
            if isinstance(item, (Group, WorkPiece))
        ]

    def _make_row(self, item) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        if isinstance(item, Group):
            item_row = GroupRow(item)
        else:
            item_row = WorkpieceRow(item)
        row.set_child(item_row)
        if item.uid in self._selected_uids:
            row.add_css_class("selected-row")
        self._row_items[row] = item
        self._setup_row_drag_source(row, item_row)
        return row

    def _row_removed(self, item, row: Gtk.ListBoxRow):
        self._row_items.pop(row, None)

    def update_row_selection(self, selected_uids: set):
        """
        Marks the rows of the selected items. Every history change sends
        the selection again: when the card's items are those of the last
        call, only the rows whose mark changes are touched, none when
        the selection is as it was (one pass over every row per change
        made a command per shape over N shapes N passes of N rows).
        """
        items = self._ordered_items
        if items is not self._marked_items:
            self._uid_items = {i.uid: i for i in items}
            own = {uid for uid in selected_uids if uid in self._uid_items}
            self._set_selected(items, own)
            child = self.listbox.get_first_child()
            while child:
                if isinstance(child, Gtk.ListBoxRow):
                    item = self._row_items.get(child)
                    if item and item.uid in selected_uids:
                        child.add_css_class("selected-row")
                    else:
                        child.remove_css_class("selected-row")
                child = child.get_next_sibling()
            return
        own = selected_uids & self._uid_items.keys()
        changed = own ^ self._selected_uids
        self._set_selected(items, own)
        for uid in changed:
            item = self._uid_items.get(uid)
            row = self._rows.rows.get(item) if item is not None else None
            if row is None:
                continue
            if uid in own:
                row.add_css_class("selected-row")
            else:
                row.remove_css_class("selected-row")

    def _set_selected(self, items: list, own: set):
        """
        The selected items of the card, as of items. The anchor of a
        Shift-click becomes the last of them in order, as it is asked
        for; none selected keeps the one there was.
        """
        if own:
            self._anchor_due = True
        elif self._anchor_due:
            self._anchor = self._last_selected()
            self._anchor_due = False
        self._marked_items = items
        self._selected_uids = own

    def _last_selected(self):
        for item in reversed(self._marked_items or ()):
            if item.uid in self._selected_uids:
                return item
        return None

    @property
    def _selection_anchor(self):
        if self._anchor_due:
            self._anchor = self._last_selected()
            self._anchor_due = False
        return self._anchor

    @_selection_anchor.setter
    def _selection_anchor(self, item):
        self._anchor = item
        self._anchor_due = False

    def _update_icon(self):
        if old := self.icon_container.get_first_child():
            self.icon_container.remove(old)
        icon = get_icon("layer-symbolic")
        rgba = Gdk.RGBA()
        rgba.parse(self.layer.color)
        dark = Adw.StyleManager.get_default().get_dark()
        alpha = 0.35 if dark else 0.9
        bg = (
            f"rgba({int(rgba.red * 255)},{int(rgba.green * 255)},"
            f"{int(rgba.blue * 255)},{alpha})"
        )
        css_class = f"layer-icon-{self.layer.uid[:8]}"
        icon.set_css_classes([css_class])
        apply_css(
            stylesheet(
                f".{css_class} "
                f"{{ background: {bg}; border-radius: $radius_chip; "
                "padding: $compact_space_control; }"
            )
        )
        self.icon_container.append(icon)

    def _update_style(self):
        if self.layer.active:
            self.add_css_class("active-layer-column")
        else:
            self.remove_css_class("active-layer-column")

    def _fit_name(self):
        # The layers scroller squeezes columns to their minimum before
        # it scrolls, and an ellipsized label's minimum is "...": keep
        # the name readable and scroll on a narrow window instead.
        self.name_label.set_width_chars(min(len(self.layer.name), _NAME_CHARS))

    def _update_ui(self):
        self.name_label.set_text(self.layer.name)
        self._fit_name()
        self._update_icon()
        self._update_subtitle()
        self.visibility_button.set_active(self.layer.visible)
        if self.layer.visible:
            self.remove_css_class("hidden-layer")
            self.visibility_button.set_child(self.visibility_on_icon)
        else:
            self.add_css_class("hidden-layer")
            self.visibility_button.set_child(self.visibility_off_icon)

    def _update_subtitle(self):
        # Nearly every layer is flat, and squeezed beside the name the
        # word only ever read "...": the card names the exception, and
        # the tooltip says both in full.
        subtitle = self.layer.get_subtitle()
        self.subtitle_label.set_text(subtitle)
        self.subtitle_label.set_visible(self.layer.rotary_enabled)
        self.name_box.set_tooltip_text(f"{self.layer.name} · {subtitle}")

    def _connect_signals(self):
        self.layer.updated.connect(self._on_layer_updated)
        self.layer.descendant_added.connect(self._on_layer_structure_changed)
        self.layer.descendant_removed.connect(self._on_layer_structure_changed)
        self.doc.active_layer_changed.connect(self._on_active_layer_changed)
        self.doc.history_manager.changed.connect(self._on_history_changed)

    def do_destroy(self):
        self._rows.cancel()
        self._sync_due = False
        self.layer.updated.disconnect(self._on_layer_updated)
        self.layer.descendant_added.disconnect(
            self._on_layer_structure_changed
        )
        self.layer.descendant_removed.disconnect(
            self._on_layer_structure_changed
        )
        self.doc.active_layer_changed.disconnect(self._on_active_layer_changed)
        self.doc.history_manager.changed.disconnect(self._on_history_changed)
        self.workflow_row.do_destroy()

    def _on_layer_updated(self, sender, **kwargs):
        self._update_ui()
        self.material_picker.sync()
        self._sync_rows()

    def _on_layer_structure_changed(self, sender, **kwargs):
        # A step dropped on the card's operations row lands here
        # without the card hearing of the drop.
        self._mark_step_target(False)
        self.workflow_row.refresh()
        self._sync_rows()

    def _sync_rows(self):
        """
        The rows follow the layer at once, or once the document's batch
        (a command, an undo) is over while one is open: an array of a
        group sent 26 changes, each a pass over every row. The order
        follows the layer at once either way. Once over: when the
        history says so, or at the next idle call for a batch outside
        the history.
        """
        if self.doc.in_batch:
            self._ordered_items = self._content_items()
            if not self._sync_due:
                self._sync_due = True
                idle_scheduler.call_soon(self._sync_due_rows)
            return
        self._sync_due = False
        self._rebuild_workpiece_list()

    def _sync_due_rows(self):
        if not self._sync_due:
            return
        if self.doc.in_batch:
            idle_scheduler.call_soon(self._sync_due_rows)
            return
        self._sync_due = False
        self._rebuild_workpiece_list()

    def _finish_rows(self):
        """
        Completes the rows now (a sync still due, rows still to come):
        a press or a drop lands on the rows of the layer as it is.
        """
        self._sync_due_rows()
        idle_scheduler.flush(PANEL_TAG)

    def _on_history_changed(self, sender, **kwargs):
        # A command, an undo or a redo is over: its rows now, not an
        # idle call later.
        if self._sync_due and not self.doc.in_batch:
            self._sync_due = False
            self._rebuild_workpiece_list()

    def _on_active_layer_changed(self, sender, **kwargs):
        self._update_style()

    def _on_settings_clicked(self, button):
        toplevel = self.get_ancestor(Gtk.Window)
        if not toplevel:
            return
        dialog = LayerSettingsDialog(
            self.layer, transient_for=toplevel, editor=self.editor
        )
        dialog.present()

    def _on_delete_clicked(self, button):
        self.editor.layer.delete_layer(self.layer)

    def _on_visibility_clicked(self, button):
        new_visibility = button.get_active()
        if new_visibility == self.layer.visible:
            return
        self.editor.layer.set_layer_visibility(self.layer, new_visibility)

    def _on_column_clicked(self, gesture, n_press, x, y):
        self._finish_rows()
        self._pressed_clicked_item = None
        picked = self.pick(x, y, Gtk.PickFlags.DEFAULT)
        if picked is not None:
            widget = picked
            while widget and widget is not self:
                if isinstance(widget, Gtk.ListBoxRow):
                    item = self._row_items.get(widget)
                    if item is None:
                        break
                    if n_press == 1:
                        if not self._handle_item_click(item, gesture):
                            return
                    elif n_press == 2 and isinstance(item, WorkPiece):
                        self._on_workpiece_double_clicked(item)
                    gesture.set_state(Gtk.EventSequenceState.DENIED)
                    return
                if isinstance(widget, Gtk.Button):
                    gesture.set_state(Gtk.EventSequenceState.DENIED)
                    return
                widget = widget.get_parent()
        if self.doc.active_layer is not self.layer:
            self.editor.layer.set_active_layer(self.layer)

    def _on_column_released(self, gesture, n_press, x, y):
        if (
            self._pressed_clicked_item
            and self._pressed_clicked_item.uid in self._selected_uids
            and len(self._selected_uids) > 1
        ):
            self._selection_anchor = self._pressed_clicked_item
            self.select_items_requested.send(
                self,
                items=[self._pressed_clicked_item],
                extend=False,
            )
        self._pressed_clicked_item = None

    def _handle_item_click(self, item, gesture) -> bool:
        event = gesture.get_current_event()
        modifiers = (
            event.get_modifier_state() if event else Gdk.ModifierType(0)
        )
        shift = bool(modifiers & Gdk.ModifierType.SHIFT_MASK)
        ctrl = bool(modifiers & Gdk.ModifierType.CONTROL_MASK)

        if shift:
            if (
                not self._selection_anchor
                or self._selection_anchor not in self._ordered_items
            ):
                self._selection_anchor = item
            if item in self._ordered_items:
                anchor_idx = self._ordered_items.index(self._selection_anchor)
                click_idx = self._ordered_items.index(item)
                lo = min(anchor_idx, click_idx)
                hi = max(anchor_idx, click_idx)
                selected = self._ordered_items[lo : hi + 1]
            else:
                selected = [item]
            self.select_items_requested.send(
                self,
                items=selected,
                extend=True,
            )
            return True
        elif ctrl:
            self._selection_anchor = item
            selected = [
                i for i in self._ordered_items if i.uid in self._selected_uids
            ]
            if item in selected:
                selected = [i for i in selected if i is not item]
            else:
                selected.append(item)
            self.select_items_requested.send(
                self,
                items=selected,
                extend=True,
            )
            return True
        elif item.uid not in self._selected_uids:
            self._selection_anchor = item
            self.select_items_requested.send(
                self,
                items=[item],
                extend=False,
            )
            return True
        elif len(self._selected_uids) > 1:
            self._pressed_clicked_item = item
            return False
        return False

    def _on_workpiece_double_clicked(self, wp):
        if not wp.geometry_provider_uid:
            return
        asset = self.doc.get_asset_by_uid(wp.geometry_provider_uid)
        if not asset:
            return
        action_name = type(asset).edit_item_action
        if not action_name:
            return
        self.edit_item_requested.send(self, item=wp, action_name=action_name)

    def _on_right_click_pressed(self, gesture, n_press, x, y):
        self._finish_rows()
        widget = self.pick(x, y, Gtk.PickFlags.DEFAULT)
        clicked_item = None
        while widget and widget is not self:
            if isinstance(widget, Gtk.ListBoxRow):
                clicked_item = self._row_items.get(widget)
                break
            widget = widget.get_parent()

        if clicked_item is None:
            self._show_empty_context_menu(gesture)
        else:
            if clicked_item.uid not in self._selected_uids:
                self.select_items_requested.send(
                    self,
                    items=[clicked_item],
                    extend=False,
                )
            self._show_item_context_menu(gesture)

    def _popup_context_menu(self, menu: Gio.Menu, gesture: Gtk.Gesture):
        if self._context_popover:
            self._context_popover.unparent()
        popover = Gtk.PopoverMenu.new_from_model(menu)
        popover.set_parent(self)
        popover.set_has_arrow(False)
        ok, rect = gesture.get_bounding_box()
        if ok:
            popover.set_pointing_to(rect)
        self._context_popover = popover
        popover.popup()

    def _show_empty_context_menu(self, gesture):
        menu = Gio.Menu.new()
        menu.append_item(Gio.MenuItem.new(_("Paste"), "win.paste"))
        self._popup_context_menu(menu, gesture)

    def _show_item_context_menu(self, gesture):
        menu = Gio.Menu.new()
        menu.append_item(Gio.MenuItem.new(_("Duplicate"), "win.duplicate"))
        menu.append_submenu(
            _("Move to Layer"), build_move_to_layer_menu(self.doc)
        )
        menu.append_section(None, Gio.Menu.new())
        menu.append_item(Gio.MenuItem.new(_("Copy"), "win.copy"))
        menu.append_item(Gio.MenuItem.new(_("Cut"), "win.cut"))
        menu.append_section(None, Gio.Menu.new())
        menu.append_item(Gio.MenuItem.new(_("Delete"), "win.remove"))
        self._popup_context_menu(menu, gesture)

    def _on_drop(self, drop_target, value, x, y):
        self._finish_rows()
        if not value:
            logger.debug("Drop: rejected, empty value")
            return False

        step_uids = parse_step_payload(value)
        if step_uids is not None:
            self._mark_step_target(False)
            return self._handle_step_drop(drop_target, step_uids)

        asset_uids = self._parse_asset_uids(value)
        if asset_uids is not None:
            self._remove_drop_markers()
            return self._handle_asset_drop(asset_uids)

        dragged_item = self._find_item_by_uid(value)
        if not dragged_item:
            self._remove_drop_markers()
            logger.debug("Drop: rejected, item not found uid=%r", value[:8])
            return False

        drop_index = self._potential_drop_index
        self._remove_drop_markers()
        self._drop_shift_held = False

        if dragged_item.uid in self._selected_uids:
            items_to_move = [
                i for i in self._ordered_items if i.uid in self._selected_uids
            ]
        else:
            items_to_move = [dragged_item]

        if not items_to_move:
            return False

        source_layer = cast(WorkPiece, items_to_move[0]).layer
        if source_layer is self.layer:
            return self._handle_reorder_drop(items_to_move, drop_index)

        self.move_to_layer_requested.send(
            self, items=items_to_move, target_layer=self.layer
        )
        return True

    def _handle_step_drop(self, drop_target, step_uids) -> bool:
        step = find_step(self.doc, step_uids)
        copy = drop_copies(drop_target)
        if step is None or not self._takes_step(step, copy):
            return False
        moved = self.editor.layer.move_step_to_layer(
            step, self.layer, copy=copy
        )
        return moved is not None

    def _takes_step(self, step, copy: bool) -> bool:
        """
        Whether a step dropped on the card lands on this layer: one
        that is visible, and not a plain move onto the step's own.
        """
        workflow = self.layer.workflow
        if workflow is None or not self.layer.visible:
            return False
        return copy or step.parent is not workflow

    def _mark_step_target(self, marked: bool):
        if marked:
            self.card.add_css_class("step-drop-target")
        else:
            self.card.remove_css_class("step-drop-target")

    def _handle_reorder_drop(self, items, drop_index):
        current_items = list(self.layer.get_content_items())
        if drop_index == -1:
            drop_index = len(current_items)

        # The gap is counted with the dragged rows still in the list.
        above = [i for i in current_items[:drop_index] if i not in items]
        below = [i for i in current_items[drop_index:] if i not in items]
        moved = [i for i in current_items if i in items]
        new_order = above + moved + below
        if new_order != current_items:
            self.editor.layer.reorder_content_items(self.layer, new_order)
        return True

    def _remove_drop_markers(self):
        child = self.listbox.get_first_child()
        while child:
            child.remove_css_class("drop-above")
            child.remove_css_class("drop-below")
            child = child.get_next_sibling()
        self._potential_drop_index = -1

    def _parse_asset_uids(self, value: str):
        try:
            uids = json.loads(value)
            if isinstance(uids, list) and len(uids) > 0:
                return uids
        except (json.JSONDecodeError, ValueError):
            pass
        return None

    def _handle_asset_drop(self, asset_uids: list) -> bool:
        for asset_uid in asset_uids:
            asset = self.doc.get_asset_by_uid(asset_uid)
            if isinstance(asset, StockAsset):
                return False
            if not asset or not asset.is_draggable_to_canvas:
                continue

        success = False
        for asset_uid in asset_uids:
            asset = self.doc.get_asset_by_uid(asset_uid)
            if not asset or not asset.is_draggable_to_canvas:
                continue
            pos = self._get_center_position()
            try:
                if isinstance(asset, SourceAsset):
                    self._create_source_instance(asset, pos)
                    success = True
                else:
                    self.editor.edit.add_geometry_provider_instance(
                        asset_uid, pos, target_layer=self.layer
                    )
                    success = True
            except Exception:
                logger.exception(
                    "Error creating instance from asset %s", asset_uid[:8]
                )
        return success

    def _create_source_instance(
        self,
        asset: SourceAsset,
        pos: tuple,
    ):
        win = self.get_ancestor(Gtk.Window)
        if not win:
            return
        import_handler.start_reimport(
            cast("MainWindow", win),
            self.editor,
            asset,
            pos,
            target_layer=self.layer,
        )

    def _get_center_position(self) -> tuple:
        machine = get_context().machine
        if machine:
            return machine.panel.work_area_center()
        return (50.0, 50.0)

    def _on_drop_accept(self, drop_target, drop):
        if LayerColumn.dragging:
            return False
        formats = drop.get_formats() if drop else None
        logger.debug(
            "Accept(%s): formats=%s",
            self.layer.name,
            formats.to_string() if formats else None,
        )
        return True

    def _on_drop_enter(self, drop_target, x, y):
        # A drop's place is a row index: every row there first.
        self._finish_rows()
        logger.debug("Enter(%s): x=%d y=%d", self.layer.name, x, y)
        return Gdk.DragAction.MOVE

    def _on_drop_motion(self, drop_target, x, y):
        if LayerColumn.dragging:
            return 0

        step = WorkflowRow.dragged_step
        if step is not None:
            return self._on_step_drag_motion(drop_target, step)

        drop = drop_target.get_drop()
        if drop and drop.get_actions() & Gdk.DragAction.COPY:
            self._remove_drop_markers()
            return Gdk.DragAction.COPY

        self._remove_drop_markers()

        fallback_index = len(self.layer.get_content_items())
        coords = self.translate_coordinates(self.listbox, x, y)
        if not coords:
            logger.debug(
                "Motion(%s): translate_coordinates returned None, "
                "x=%d y=%d fallback=%d",
                self.layer.name,
                x,
                y,
                fallback_index,
            )
            self._potential_drop_index = fallback_index
            return Gdk.DragAction.MOVE

        lb_x, lb_y = coords
        target_row = self._find_row_at(lb_x, lb_y)
        if not target_row:
            logger.debug(
                "Motion(%s): no row at (%d, %d), fallback=%d",
                self.layer.name,
                lb_x,
                lb_y,
                fallback_index,
            )
            self._potential_drop_index = fallback_index
            return Gdk.DragAction.MOVE

        row_alloc = target_row.get_allocation()
        row_center = row_alloc.y + row_alloc.height / 2

        if lb_y < row_center:
            target_row.add_css_class("drop-above")
            self._potential_drop_index = target_row.get_index()
        else:
            target_row.add_css_class("drop-below")
            self._potential_drop_index = target_row.get_index() + 1

        return Gdk.DragAction.MOVE

    def _on_step_drag_motion(self, drop_target, step):
        self._remove_drop_markers()
        copy = drop_copies(drop_target)
        if not self._takes_step(step, copy):
            self._mark_step_target(False)
            return 0
        self._mark_step_target(True)
        return Gdk.DragAction.COPY if copy else Gdk.DragAction.MOVE

    def _on_drop_leave(self, drop_target):
        logger.debug("Leave(%s)", self.layer.name)
        self._remove_drop_markers()
        self._mark_step_target(False)

    def _find_row_at(self, x, y):
        picked = self.listbox.pick(x, y, Gtk.PickFlags.DEFAULT)
        while picked:
            if isinstance(picked, Gtk.ListBoxRow):
                return picked
            picked = picked.get_parent()
        return None

    def _find_item_by_uid(self, uid: str) -> DocItem | None:
        for layer in self.doc.layers:
            for item in layer.get_content_items():
                if item.uid == uid:
                    return item
            for wp in layer.all_workpieces:
                if wp.uid == uid:
                    return wp
        return None
