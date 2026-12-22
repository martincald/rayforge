import logging
from gettext import gettext as _
from typing import TYPE_CHECKING

from blinker import Signal
from gi.repository import Gdk, GLib, Gtk

from ...core.doc import Doc
from ...core.layer import Layer
from ...shared.util.memory import defer
from ..layout import COMPACT_SPACE_CONTROL, COMPACT_SPACE_GROUP, icon_button
from ..shared.gtk import release_tree_steps
from .groups_column import GroupsColumn
from .layer_column import _LAYER_UID_PREFIX, LayerColumn

if TYPE_CHECKING:
    from ...doceditor.editor import DocEditor

logger = logging.getLogger(__name__)


class LayersTab(Gtk.Box):
    def __init__(self, editor: "DocEditor"):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL)
        self.editor = editor
        self.doc = editor.doc
        self._columns = []
        self._layer_drop_index = -1
        self._pan_offset_x = 0.0
        self._reveal_id: int | None = None
        self._focus_active = False
        self._selected_items = []
        # Whether a move takes the rest of the items' groups along; the
        # window clears it while the canvas edits inside a group.
        self.propagate_moves = True

        self.edit_item_requested = Signal()
        self.select_items_requested = Signal()

        self.scrolled = Gtk.ScrolledWindow()
        self.scrolled.set_policy(
            Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER
        )
        self.scrolled.set_hexpand(True)
        self.scrolled.set_vexpand(True)
        # Cards past the edge: a shadow says there is more to scroll.
        self.scrolled.add_css_class("sc-more")

        self.columns_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=0
        )
        self.columns_box.set_margin_start(COMPACT_SPACE_GROUP)
        self.columns_box.set_margin_top(COMPACT_SPACE_CONTROL)
        self.columns_box.set_margin_bottom(COMPACT_SPACE_CONTROL)
        self.columns_box.set_valign(Gtk.Align.FILL)
        self.scrolled.set_child(self.columns_box)
        self._pointer = Gtk.EventControllerMotion()
        self.scrolled.add_controller(self._pointer)
        self.append(self.scrolled)

        # Before the layer cards; the layer columns come and go after it.
        self.groups_column = GroupsColumn(self.doc, editor)
        self.groups_column.select_items_requested.connect(
            self._on_column_select_items
        )
        self.columns_box.append(self.groups_column)

        self._pan_gesture = Gtk.GestureDrag.new()
        self._pan_gesture.set_button(Gdk.BUTTON_MIDDLE)
        self._pan_gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self._pan_gesture.connect("drag-begin", self._on_pan_begin)
        self._pan_gesture.connect("drag-update", self._on_pan_update)
        self.scrolled.add_controller(self._pan_gesture)

        drop_target = Gtk.DropTarget.new(str, Gdk.DragAction.MOVE)
        drop_target.connect("accept", self._on_layer_drop_accept)
        drop_target.connect("enter", self._on_layer_drop_enter)
        drop_target.connect("drop", self._on_layer_drop)
        drop_target.connect("motion", self._on_layer_drop_motion)
        drop_target.connect("leave", self._on_layer_drop_leave)
        self.scrolled.add_controller(drop_target)

        # Level with the card headers, which are one row tall.
        add_button = icon_button("add-symbolic", _("Add New Layer"))
        add_button.set_valign(Gtk.Align.START)
        add_button.set_margin_top(COMPACT_SPACE_CONTROL)
        add_button.set_margin_start(COMPACT_SPACE_GROUP)
        add_button.set_margin_end(COMPACT_SPACE_GROUP)
        add_button.connect("clicked", self._on_add_clicked)
        self.append(add_button)

        self._connect_signals()
        self._rebuild()

    def do_measure(self, orientation, for_size):
        minimum, natural, min_bl, nat_bl = super().do_measure(
            orientation, for_size
        )
        # The cards scroll inside whatever height the dock has; a long
        # layer never makes the dock taller than its controls.
        if orientation == Gtk.Orientation.VERTICAL:
            natural = minimum
        return minimum, natural, min_bl, nat_bl

    def set_doc(self, doc: Doc):
        if self.doc == doc:
            return
        self._disconnect_signals()
        self.doc = doc
        self._selected_items = []
        self._connect_signals()
        self.groups_column.set_doc(doc)
        self._rebuild()

    def _connect_signals(self):
        self.doc.descendant_added.connect(self._on_structure_changed)
        self.doc.descendant_removed.connect(self._on_structure_changed)
        self.doc.updated.connect(self._on_doc_updated)
        self.doc.active_layer_changed.connect(self._on_active_layer_changed)

    def _disconnect_signals(self):
        self.doc.descendant_added.disconnect(self._on_structure_changed)
        self.doc.descendant_removed.disconnect(self._on_structure_changed)
        self.doc.updated.disconnect(self._on_doc_updated)
        self.doc.active_layer_changed.disconnect(self._on_active_layer_changed)

    def do_destroy(self):
        self._disconnect_signals()
        self.groups_column.do_destroy()

    def _on_structure_changed(self, sender, **kwargs):
        """
        A column follows its own layer's content, so only a change in
        the layers themselves rebuilds the columns.
        """
        self._on_doc_updated(sender)

    def _on_doc_updated(self, sender, **kwargs):
        current = [col.layer for col in self._columns]
        if current != list(self.doc.layers):
            self._rebuild()

    def _rebuild(self):
        # GTK hands the focus of a removed card to the first one, and
        # scrolls back to it.
        self._focus_active |= self._has_focus_in_a_card()
        for col in self._columns:
            self.columns_box.remove(col)
            # GTK 4 never calls do_destroy, and a column left connected
            # to its layer stays alive and keeps rebuilding its rows.
            col.do_destroy()
            # Its handlers are its own methods (a cycle through C):
            # the column, its rows and its document lived on. Released
            # in idle slices: thousands of rows are tens of thousands
            # of widgets.
            defer(release_tree_steps(col))
        self._columns.clear()

        can_delete = len(list(self.doc.layers)) > 1
        for child in self.doc.children:
            if not isinstance(child, Layer):
                continue
            col = LayerColumn(
                self.doc, child, self.editor, can_delete=can_delete
            )
            col.edit_item_requested.connect(self._on_column_edit_item)
            col.select_items_requested.connect(self._on_column_select_items)
            col.move_to_layer_requested.connect(self._on_column_move_to_layer)
            self._columns.append(col)
            self.columns_box.append(col)
        self._reveal_active_column()

    def _has_focus_in_a_card(self) -> bool:
        root = self.get_root()
        focus = root.get_focus() if root is not None else None
        return focus is not None and focus.is_ancestor(self.columns_box)

    def _on_active_layer_changed(self, sender, **kwargs):
        # A click on a card must not slide the card away under the
        # pointer; a layer made active from elsewhere comes into view.
        if not self._pointer.props.contains_pointer:
            self._reveal_active_column()

    def _reveal_active_column(self):
        """Scroll the active layer's card into view, if it is not."""
        if self._reveal_id is None:
            self._reveal_id = self.scrolled.add_tick_callback(self._reveal)

    def _reveal(self, widget, frame_clock):
        for col in self._columns:
            if col.layer.active:
                # A card just added has a place only after a layout.
                placed, card = col.compute_bounds(self.columns_box)
                if not placed or not card.get_width():
                    return GLib.SOURCE_CONTINUE
                # Its margins too, or the shadow would say that more
                # follows the last card.
                left = card.get_x()
                margins = COMPACT_SPACE_GROUP + COMPACT_SPACE_CONTROL
                self.scrolled.get_hadjustment().clamp_page(
                    left, left + card.get_width() + margins
                )
                if self._focus_active and self._has_focus_in_a_card():
                    col.child_focus(Gtk.DirectionType.TAB_FORWARD)
        self._reveal_id = None
        self._focus_active = False
        return GLib.SOURCE_REMOVE

    def _on_column_edit_item(self, sender, **kwargs):
        self.edit_item_requested.send(sender, **kwargs)

    def _on_column_select_items(self, sender, **kwargs):
        items = kwargs.get("items", [])
        extend = kwargs.get("extend", False)
        if extend:
            other_layer = [
                i for i in self._selected_items if i.layer is not sender.layer
            ]
            same_layer = [
                i for i in self._selected_items if i.layer is sender.layer
            ]
            new_uids = {i.uid for i in items}
            for i in same_layer:
                if i.uid not in new_uids:
                    items.append(i)
            items = other_layer + items
        self._selected_items = items
        self.select_items_requested.send(sender, items=items)

    def _on_column_move_to_layer(self, sender, **kwargs):
        items = kwargs.get("items", [])
        target_layer = kwargs.get("target_layer")
        if not target_layer:
            return
        moved_uids = {i.uid for i in items}
        selected_uids = {i.uid for i in self._selected_items}
        # A member dragged off the Groups card moves alone, though a
        # click on it selected its whole group.
        dragging_member = self.groups_column.dragging
        if moved_uids & selected_uids and not dragging_member:
            items = list(self._selected_items)
        self.editor.layer.move_items_to_layer(
            items,
            target_layer,
            propagate=self.propagate_moves and not dragging_member,
        )

    def update_row_selection(self, selected_uids: set):
        # The selected items in order are made when asked for (a click
        # or a drop on a card), from the cards' items of this moment:
        # the selection is sent again on every history change.
        self._selected_items = []
        self._selection_due = (
            set(selected_uids),
            [col._ordered_items for col in self._columns],
        )
        for col in self._columns:
            col.update_row_selection(selected_uids)

    @property
    def _selected_items(self) -> list:
        if self._selection_due is not None:
            uids, lists = self._selection_due
            self._selection_due = None
            self._selected_list = [
                item for items in lists for item in items if item.uid in uids
            ]
        return self._selected_list

    @_selected_items.setter
    def _selected_items(self, items: list):
        self._selection_due = None
        self._selected_list = items

    def get_selected_items(self) -> list:
        return list(self._selected_items)

    def get_ordered_items(self) -> list:
        """
        Every layer card's items in order: the layers', also those
        whose rows are still being made.
        """
        return [item for col in self._columns for item in col._ordered_items]

    def _on_add_clicked(self, button):
        self.editor.layer.add_layer_and_set_active()

    def _find_column_at(self, x, y):
        picked = self.scrolled.pick(x, y, Gtk.PickFlags.DEFAULT)
        while picked:
            if isinstance(picked, LayerColumn):
                return picked
            picked = picked.get_parent()
        return None

    def _remove_layer_drop_markers(self):
        LayerColumn._remove_layer_drop_markers_from(self.columns_box)
        self._layer_drop_index = -1

    @staticmethod
    def _parse_layer_uid(value):
        if value and value.startswith(_LAYER_UID_PREFIX):
            return value[len(_LAYER_UID_PREFIX) :]
        return None

    def _on_layer_drop(self, drop_target, value, x, y):
        uid = self._parse_layer_uid(value)
        if not uid:
            return False

        layers = list(self.doc.layers)
        source = None
        for layer in layers:
            if layer.uid == uid:
                source = layer
                break
        if not source:
            self._remove_layer_drop_markers()
            return False

        drop_index = self._layer_drop_index
        self._remove_layer_drop_markers()

        if drop_index == -1 or drop_index > len(layers):
            return False

        source_index = layers.index(source)

        insert_index = drop_index
        if source_index < insert_index:
            insert_index -= 1

        if source_index == insert_index:
            return True

        new_order = list(layers)
        new_order.pop(source_index)
        new_order.insert(insert_index, source)
        self.editor.layer.reorder_layers(new_order)
        return True

    def _on_layer_drop_accept(self, drop_target, drop):
        formats = drop.get_formats() if drop else None
        logger.debug(
            "Accept(columns_box): formats=%s",
            formats.to_string() if formats else None,
        )
        return True

    def _on_layer_drop_enter(self, drop_target, x, y):
        logger.debug("Enter(columns_box): x=%d y=%d", x, y)
        return Gdk.DragAction.MOVE

    def _on_layer_drop_motion(self, drop_target, x, y):
        if not LayerColumn.dragging:
            logger.debug("Motion(scrolled): rejected, not layer drag")
            return 0

        self._remove_layer_drop_markers()

        col = self._find_column_at(x, y)
        if not col:
            self._layer_drop_index = len(self._columns)
            if self._columns:
                self._columns[-1].add_css_class("drop-right")
            return Gdk.DragAction.MOVE

        coords = self.scrolled.translate_coordinates(self.columns_box, x, y)
        if not coords:
            return Gdk.DragAction.MOVE
        cb_x, _ = coords

        col_alloc = col.get_allocation()
        col_center_x = col_alloc.x + col_alloc.width / 2

        if cb_x < col_center_x:
            col.add_css_class("drop-left")
            self._layer_drop_index = self._columns.index(col)
        else:
            col.add_css_class("drop-right")
            self._layer_drop_index = self._columns.index(col) + 1

        return Gdk.DragAction.MOVE

    def _on_layer_drop_leave(self, drop_target):
        self._remove_layer_drop_markers()

    def _on_pan_begin(self, gesture, start_x, start_y):
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        adj = self.scrolled.get_hadjustment()
        self._pan_offset_x = adj.get_value()

    def _on_pan_update(self, gesture, offset_x, offset_y):
        adj = self.scrolled.get_hadjustment()
        adj.set_value(self._pan_offset_x - offset_x)
