import logging
import weakref
from gettext import gettext as _
from typing import TYPE_CHECKING, Optional

from gi.repository import GLib, GObject, Gtk
from raygeo.geo import Matrix

from ...context import get_context
from ...core.group import Group
from ...core.item import DocItem
from ...core.item_group import ItemGroup
from ...core.stock import StockItem
from ...core.workpiece import WorkPiece
from ..layout import (
    ROW_MIN_HEIGHT_COMPACT,
    SPACE_CONTROL,
    compact_spin_button,
)
from ..shared.expander import Expander
from ..shared.pref_rows.base import SpinRow
from .property_providers import (
    PropertyProvider,
    property_provider_registry,
)

if TYPE_CHECKING:
    from ...doceditor.editor import DocEditor


logger = logging.getLogger(__name__)


class DocItemPropertiesWidget(Gtk.Box):
    """
    An orchestrator widget that displays properties for selected document
    items.

    It composes its UI from a set of registered "Property Provider" components,
    each responsible for a specific aspect of an item (e.g., transformation,
    source file, tabs). It manages persistent widgets to avoid interrupting
    user edits.

    Providers with ``separate_group = True`` each get their own Expander
    card, visually separated from the main item properties card.
    """

    def __init__(
        self,
        editor: "DocEditor",
        items: list[DocItem] | None = None,
        *args,
        **kwargs,
    ):
        super().__init__(*args, orientation=Gtk.Orientation.VERTICAL, **kwargs)

        self.editor = editor
        self.items: list[DocItem] = []

        self._main_expander = Expander()
        self._main_expander.set_expanded(True)
        self._main_expander.set_title(_("Item Properties"))
        self.append(self._main_expander)

        self._rows_container = Gtk.ListBox()
        self._rows_container.set_selection_mode(Gtk.SelectionMode.NONE)
        # Past its cap the list scrolls inside the card, under a header
        # that stays put.
        self.scroller = Gtk.ScrolledWindow()
        self.scroller.set_policy(
            Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC
        )
        self.scroller.set_propagate_natural_height(True)
        self.scroller.set_propagate_natural_width(True)
        self.scroller.add_css_class("sc-more")
        self.scroller.set_child(self._rows_container)
        self._main_expander.set_child(self.scroller)

        self.providers: list[PropertyProvider] = (
            property_provider_registry.create_instances()
        )
        self._provider_widget_map: list[
            tuple[PropertyProvider, list[Gtk.Widget]]
        ] = []
        self._separate_groups: list[
            tuple[PropertyProvider, list[Gtk.Widget], Expander]
        ] = []
        self._initialize_providers_ui()

        self._machine = None
        self._connect_signals()

        self.set_items(items)

    def set_max_height(self, cap: int):
        """Hold the main card, header included, to cap pixels tall."""
        header = (
            self._main_expander.header.get_height() or ROW_MIN_HEIGHT_COMPACT
        )
        self.scroller.set_max_content_height(
            max(ROW_MIN_HEIGHT_COMPACT, cap - header)
        )

    def _connect_signals(self):
        """Connect to config and machine signals."""
        config = get_context().config
        config.changed.connect(self._on_config_changed)
        self._connect_machine_signals()
        self.editor.document_changed.connect(self._on_document_changed)

    def _on_document_changed(self, sender=None, **kwargs):
        """
        File > New and Open: no provider keeps the old document's items
        (a hidden provider kept the last ones, and the old document
        with them, alive).
        """
        for provider in self.providers:
            provider.items = []

    def _connect_machine_signals(self):
        """Connect to machine signals to update UI when WCS changes."""
        machine = get_context().machine
        if machine and machine != self._machine:
            if self._machine:
                self._machine.changed.disconnect(self._on_machine_changed)
            self._machine = machine
            machine.changed.connect(self._on_machine_changed)

    def _on_config_changed(self, config):
        """Handle config changes (including machine switching)."""
        self._connect_machine_signals()
        if self.items:
            self._update_ui()

    def _on_machine_changed(self, machine):
        """Handle machine changes (including WCS selection/offset changes)."""
        if self.items:
            self._update_ui()

    def _initialize_providers_ui(self):
        """
        Creates all widgets for all providers one time and adds them to the
        appropriate container in a hidden state.
        """
        for provider in self.providers:
            widgets = provider.create_widgets()
            # This panel floats over the canvas, so its fields are the
            # dock's.
            for widget in widgets:
                if isinstance(widget, SpinRow):
                    compact_spin_button(widget.get_spin_button())
            if provider.separate_group:
                expander = Expander()
                expander.set_expanded(True)
                if provider.group_title:
                    expander.set_title(provider.group_title)
                container = Gtk.ListBox()
                container.set_selection_mode(Gtk.SelectionMode.NONE)
                expander.set_child(container)
                for widget in widgets:
                    widget.set_visible(False)
                    container.append(widget)
                self._separate_groups.append((provider, widgets, expander))
                expander.set_margin_top(SPACE_CONTROL)
                self.append(expander)
            else:
                self._provider_widget_map.append((provider, widgets))
                for widget in widgets:
                    widget.set_visible(False)
                    self._rows_container.append(widget)
                    row = widget.get_parent()
                    if row not in (None, self._rows_container):
                        # The list wraps a plain widget in a row of its
                        # own, which stayed as an empty gap when the
                        # widget hid.
                        widget.bind_property(
                            "visible",
                            row,
                            "visible",
                            GObject.BindingFlags.SYNC_CREATE,
                        )

    def set_items(self, items: list[DocItem] | None, propagate: bool = True):
        """
        Sets the currently selected items and updates the UI. Without
        propagate a transform typed in moves the items alone, not the
        rest of their groups.
        """
        for provider in self.providers:
            provider.propagate = propagate
        new_items = items or []
        same = len(new_items) == len(self.items) and all(
            a is b for a, b in zip(new_items, self.items)
        )
        # Only the items that left lose the receivers and only the ones
        # that arrived get them: a rubber band that grows the selection
        # by a few items does not reconnect the thousand it holds.
        old_ids = {id(item) for item in self.items}
        new_ids = {id(item) for item in new_items}
        if not same:
            for item in self.items:
                if id(item) not in new_ids:
                    item.updated.disconnect(self._on_item_data_changed)
                    item.transform_changed.disconnect(
                        self._on_item_data_changed
                    )

        self.items = new_items

        count = len(self.items)
        if count == 1:
            self._main_expander.set_subtitle(_("1 item selected"))
        elif count > 1:
            self._main_expander.set_subtitle(
                _("{count} items selected").format(count=count)
            )
        else:
            self._main_expander.set_subtitle("")

        if not same:
            for item in self.items:
                if id(item) not in old_ids:
                    item.updated.connect(self._on_item_data_changed)
                    item.transform_changed.connect(self._on_item_data_changed)

        # The refresh below shows the current state, so a pending one is
        # redundant.
        self._cancel_pending_refresh()
        self._update_ui()

    def _cancel_pending_refresh(self):
        source_id = getattr(self, "_refresh_source", 0)
        if source_id:
            self._refresh_source = 0
            GLib.source_remove(source_id)

    def do_dispose(self):
        self._cancel_pending_refresh()
        for item in self.items:
            item.updated.disconnect(self._on_item_data_changed)
            item.transform_changed.disconnect(self._on_item_data_changed)
        self.items = []
        Gtk.Box.do_dispose(self)

    @staticmethod
    def _run_refresh(ref) -> bool:
        self = ref()
        if self is None:
            return GLib.SOURCE_REMOVE
        self._refresh_source = 0
        self._update_ui()
        return GLib.SOURCE_REMOVE

    def _on_item_data_changed(
        self, item, *, old_matrix: Optional["Matrix"] = None
    ):
        """
        Handles data changes from the DocItem model by updating the UI to
        reflect the new state.
        """
        # A move of N items sends N signals in a row, and every refresh
        # walks all N items. Only note that one is due: a single refresh
        # runs from the main loop. HIGH_IDLE is above the redraw priority,
        # so the panel is current before the frame that shows the change.
        if getattr(self, "_refresh_source", 0):
            return
        self._refresh_source = GLib.idle_add(
            self._run_refresh,
            weakref.ref(self),
            priority=GLib.PRIORITY_HIGH_IDLE,
        )

    def _update_ui(self):
        """
        Updates the UI by querying all registered property providers and
        managing the visibility and content of their persistent widgets.
        """
        if not self.items:
            self._main_expander.set_sensitive(False)
            self._main_expander.set_title(_("Item Properties"))
            for provider, widgets in self._provider_widget_map:
                for widget in widgets:
                    widget.set_visible(False)
            for provider, widgets, expander in self._separate_groups:
                for widget in widgets:
                    widget.set_visible(False)
                expander.set_visible(False)
            return

        self._main_expander.set_sensitive(True)
        self._update_title(self.items[0])

        for provider, widgets in self._provider_widget_map:
            can_handle = provider.can_handle(self.items)
            for widget in widgets:
                widget.set_visible(can_handle)

            if can_handle:
                provider.update_widgets(self.editor, self.items)

        for provider, widgets, expander in self._separate_groups:
            can_handle = provider.can_handle(self.items)
            for widget in widgets:
                widget.set_visible(can_handle)
            expander.set_visible(can_handle)

            if can_handle:
                provider.update_widgets(self.editor, self.items)
                expander.set_subtitle(provider.group_subtitle)

    def _is_one_whole_group(self) -> bool:
        """The selection is every item of one group, and nothing else."""
        groups = self.editor.doc.item_groups
        units = groups.units(self.items)
        if len(units) != 1 or not isinstance(units[0], ItemGroup):
            return False
        return len(groups.items_of(units[0])) == len(self.items)

    def _update_title(self, item: DocItem):
        """Sets the main title of the expander based on selection."""
        if len(self.items) > 1:
            self._main_expander.set_title(
                _("Group Properties")
                if self._is_one_whole_group()
                else _("Multiple Items")
            )
        elif isinstance(item, StockItem):
            self._main_expander.set_title(_("Stock Properties"))
        elif isinstance(item, WorkPiece):
            self._main_expander.set_title(_("Workpiece Properties"))
        elif isinstance(item, Group):
            self._main_expander.set_title(_("Group Properties"))
        else:
            self._main_expander.set_title(_("Item Properties"))
