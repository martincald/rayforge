import logging
import uuid
from collections.abc import Sequence
from dataclasses import replace
from gettext import gettext as _
from typing import (
    TYPE_CHECKING,
    Optional,
    cast,
)

from raygeo.geo import Geometry, Matrix, Move

from ..core.item import DocItem
from ..core.item_group import (
    AddItemGroupCommand,
    ItemGroup,
    copy_groups,
    map_copy_uids,
)
from ..core.path_fills import PathFills, paths_of
from ..core.stock import StockItem
from ..core.undo import (
    AddItemsCommand,
    ChangePropertyCommand,
    ListItemCommand,
    RemoveItemsCommand,
    ReorderListCommand,
)
from ..core.workflow import Workflow
from ..core.workpiece import WorkPiece

if TYPE_CHECKING:
    from ..core.asset import IAsset
    from ..core.geometry_provider import IGeometryProvider
    from ..core.layer import Layer
    from ..core.source_asset import SourceAsset
    from .editor import DocEditor

logger = logging.getLogger(__name__)


def _without_segments(
    geometry: Geometry, removed: set[int]
) -> tuple[Geometry, dict[int, int]]:
    """
    The geometry without some of its commands, and the new index of
    each one that is left.

    A segment starts where the one before it ends, so one that has lost
    its predecessor gets a move to its own start.
    """
    data = geometry.data
    result = Geometry()
    new_index: dict[int, int] = {}
    run: set[int] = set()

    def flush() -> None:
        if run:
            result.extend(geometry.filter(run))
            run.clear()

    size = 0
    for i, command in enumerate(data):
        is_move = isinstance(command, Move)
        if i in removed or (is_move and i + 1 in removed):
            continue
        if not is_move and i > 0 and i - 1 not in new_index:
            flush()
            result.move_to(*data[i - 1].end)
            size += 1
        run.add(i)
        new_index[i] = size
        size += 1
    flush()
    return result, new_index


def _fills_left(
    geometry: Geometry,
    path_fills: PathFills,
    left: Geometry,
    new_index: dict[int, int],
) -> PathFills | None:
    """
    The path fills of what _without_segments left of a geometry: each
    contour, or piece of one, is filled as the path it came from.
    """
    paths = paths_of(geometry, path_fills)
    if paths is None:
        return None
    path_of = [
        number
        for number, (contours, _rule) in enumerate(paths)
        for contour in contours
        for _command in contour.data
    ]
    old_index = {new: old for old, new in new_index.items()}
    result: PathFills = []
    last = None
    end = 0
    for contour in left.split_into_contours():
        end += len(contour)
        number = path_of[old_index[end - 1]]
        if number == last:
            result[-1] = (result[-1][0] + 1, result[-1][1])
        else:
            result.append((1, paths[number][1]))
        last = number
    return result


class EditCmd:
    """Handles clipboard, duplication, and removal of document items."""

    def __init__(self, editor: "DocEditor"):
        self._editor = editor
        # Module-level state for the clipboard is now instance state
        self._clipboard_snapshot: list[dict] = []
        # The groups wholly inside the copied items, and each item's
        # layer, by the items' uids at the time of the copy.
        self._clipboard_groups: list[dict] = []
        # The assets they use, for a paste into another document.
        self._clipboard_assets: list[IAsset] = []
        self._clipboard_layers: dict[str, str] = {}
        self._paste_counter = 0
        self._paste_increment_mm: tuple[float, float] = (10.0, -10.0)

    def can_paste(self) -> bool:
        """Checks if there is anything on the clipboard to paste."""
        return len(self._clipboard_snapshot) > 0

    def _refuse_hidden_layer(self, layer: "Layer") -> bool:
        """
        A hidden layer is inert: nothing is pasted or duplicated into
        it. Says so, and returns True, when the layer is hidden.
        """
        if layer.visible:
            return False
        self._editor.notification_requested.send(
            self,
            message=_(
                'Layer "{name}" is hidden. Show it to paste or '
                "duplicate into it."
            ).format(name=layer.name),
        )
        return True

    def _source_layer(self, source, fallback: "Layer") -> "Layer":
        """
        The layer a copy of a grouped item goes to: its source's (a
        layer, or the uid of one) if that is still in the document and
        visible, else the fallback.
        """
        for layer in self._editor.doc.layers:
            if layer is source or layer.uid == source:
                return layer if layer.visible else fallback
        return fallback

    def _add_groups(self, t, groups: list[ItemGroup]) -> None:
        """Adds the groups of a set of copies, in the transaction."""
        for group in groups:
            t.execute(AddItemGroupCommand(self._editor.doc.item_groups, group))

    def _get_top_level_items(
        self, all_items: Sequence[DocItem]
    ) -> list[DocItem]:
        """From a list of items, returns only the top-level ones."""
        if not all_items:
            return []

        item_set = set(all_items)
        top_level = []
        for item in all_items:
            has_selected_ancestor = False
            parent = item.parent
            while parent:
                if parent in item_set:
                    has_selected_ancestor = True
                    break
                parent = parent.parent
            if not has_selected_ancestor:
                top_level.append(item)
        return top_level

    def copy_items(self, items: list[DocItem]):
        """
        Snapshots the current state of the selected items for the clipboard
        and resets the paste sequence. It only copies the top-level items
        from the selection to avoid redundancy.
        """
        if not items:
            return

        top_level_items = self._get_top_level_items(items)

        self._clipboard_snapshot = [item.to_dict() for item in top_level_items]
        groups = self._editor.doc.item_groups.contained(
            item.uid for item in top_level_items
        )
        self._clipboard_groups = [g.to_dict() for g in groups]
        copied = [
            d
            for item in top_level_items
            for d in (item, *item.get_descendants())
        ]
        self._clipboard_assets = [
            asset
            for asset in self._editor.doc.get_all_assets()
            if any(item.depends_on_asset(asset) for item in copied)
        ]
        self._clipboard_layers = {
            item.uid: layer.uid
            for item in top_level_items
            if (layer := getattr(item, "layer", None)) is not None
        }
        self._paste_counter = 1  # For a copy, the next paste should be offset.
        logger.debug(
            f"Copied {len(self._clipboard_snapshot)} top-level items. "
            "Paste counter set to 1."
        )

    def cut_items(self, items: list[DocItem]):
        """
        Copies the selected items to the clipboard and then removes them
        from the document in a single undoable transaction.
        """
        if not items:
            return

        self.copy_items(items)
        # For a cut, the next paste should be at the original location.
        self._paste_counter = 0

        self.remove_items(items, "Cut item(s)")

    def _add_asset_command(self, asset: "IAsset") -> ListItemCommand:
        return ListItemCommand(
            owner_obj=self._editor.doc,
            item=asset,
            undo_command="remove_asset",
            redo_command="add_asset",
            name=_("Add asset"),
        )

    def paste_items(self) -> list[DocItem]:
        """
        Pastes a new set of items from the clipboard snapshot. It creates new
        unique IDs for all pasted items and their children, and applies a
        cumulative offset for each subsequent paste.

        Returns:
            A list of the newly created top-level items.
        """
        target_layer = self._editor.doc.active_layer
        if self._refuse_hidden_layer(target_layer) or not self.can_paste():
            return []

        history = self._editor.history_manager
        newly_pasted_items = []
        source_layers: dict[str, str] = {}
        uid_map: dict[str, str] = {}

        with history.transaction(_("Paste item(s)")) as t:
            offset_x = self._paste_increment_mm[0] * self._paste_counter
            offset_y = self._paste_increment_mm[1] * self._paste_counter

            for item_dict in self._clipboard_snapshot:
                # Recreate item from dictionary using factory method
                new_item = DocItem.create_from_dict(item_dict)
                old_uid = new_item.uid

                # Assign new UIDs to the pasted item and all its children
                # recursively
                def assign_new_uids(item: DocItem):
                    item.uid = str(uuid.uuid4())
                    for child in item.children:
                        assign_new_uids(child)

                assign_new_uids(new_item)
                uid_map[old_uid] = new_item.uid
                if old_uid in self._clipboard_layers:
                    source_layers[new_item.uid] = self._clipboard_layers[
                        old_uid
                    ]
                newly_pasted_items.append(new_item)

                # Apply offset to the top-level pasted item's position
                original_pos = new_item.pos
                new_item.pos = (
                    original_pos[0] + offset_x,
                    original_pos[1] + offset_y,
                )

            # Keep the pasted items, together, inside the bed.
            shift = Matrix.translation(
                *self._editor.transform.bed_move(newly_pasted_items, 0.0, 0.0)
            )
            for new_item in newly_pasted_items:
                new_item.matrix = shift @ new_item.matrix

            # Copies of a group stay on their source layers, and are a
            # new group of their own.
            new_groups = copy_groups(
                (ItemGroup.from_dict(d) for d in self._clipboard_groups),
                uid_map,
            )
            grouped = {uid for g in new_groups for uid in g.member_uids}
            doc = self._editor.doc
            placements = []
            for new_item in newly_pasted_items:
                owner = target_layer
                if isinstance(new_item, StockItem):
                    owner = doc
                elif new_item.uid in grouped:
                    owner = self._source_layer(
                        source_layers.get(new_item.uid), target_layer
                    )
                placements.append((owner, new_item))
            for asset in self._clipboard_assets:
                if asset.uid not in doc.assets:
                    t.execute(self._add_asset_command(asset))
            t.execute(AddItemsCommand(placements))
            self._add_groups(t, new_groups)

        # Increment counter for the *next* paste
        self._paste_counter += 1

        return newly_pasted_items

    def duplicate_items(self, items: list[DocItem]) -> list[DocItem]:
        """
        Creates an exact copy of the selected items in the same location.
        This operation is a single undoable transaction.

        Returns:
            A list of the newly created top-level items.
        """
        if not items:
            return []

        history = self._editor.history_manager
        newly_duplicated_items = []

        target_layer = self._editor.doc.active_layer
        if self._refuse_hidden_layer(target_layer):
            return []

        top_level_items = self._get_top_level_items(items)
        uid_map: dict[str, str] = {}
        source_layers: dict[str, Layer | None] = {}
        sources = self._editor.doc.item_groups.contained(
            item.uid for item in top_level_items
        )
        grouped = {uid for g in sources for uid in g.member_uids}

        with history.transaction(_("Duplicate item(s)")) as t:
            placements = []
            for item in top_level_items:
                new_item = item.duplicate()
                newly_duplicated_items.append(new_item)
                map_copy_uids(item, new_item, uid_map)
                source_layers[new_item.uid] = getattr(item, "layer", None)

                if isinstance(new_item, StockItem):
                    owner = self._editor.doc
                    # duplicate() has added it; this is for the undo.
                    asset = owner.get_asset_by_uid(new_item.stock_asset_uid)
                    if asset is not None:
                        t.execute(self._add_asset_command(asset))
                elif item.uid in grouped:
                    owner = self._source_layer(
                        source_layers[new_item.uid], target_layer
                    )
                else:
                    owner = target_layer
                placements.append((owner, new_item))
            t.execute(AddItemsCommand(placements))
            self._add_groups(t, copy_groups(sources, uid_map))

        return newly_duplicated_items

    def add_items(
        self,
        items: list[DocItem],
        source_assets: list["SourceAsset"] | None = None,
        assets: list["IAsset"] | None = None,
        name: str = "Add item(s)",
    ) -> list[DocItem]:
        """
        Adds a list of items and their associated source assets to the
        document.
        """
        if not items:
            return []

        history = self._editor.history_manager
        target_layer = self._editor.doc.active_layer

        with history.transaction(_(name)) as t:
            # Add source assets. This is not currently undoable in this simple
            # command, but matches the import logic.
            if source_assets:
                for asset in source_assets:
                    self._editor.doc.add_asset(asset)

            # Register assets.
            if assets:
                for asset in assets:
                    self._editor.doc.add_asset(asset)

            t.execute(AddItemsCommand((target_layer, item) for item in items))
        return items

    def remove_items(
        self,
        items: list[DocItem],
        transaction_name: str = "Remove item(s)",
    ):
        """Removes a list of items from the document."""
        if not items:
            return

        history = self._editor.history_manager
        top_level_items = self._get_top_level_items(items)

        with history.transaction(_(transaction_name)) as t:
            to_remove = []
            for item in top_level_items:
                if not item.parent:
                    logger.warning(
                        f"Attempted to remove item '{item.name}' which "
                        "has no parent."
                    )
                    continue
                to_remove.append(item)
            if to_remove:
                t.execute(RemoveItemsCommand(to_remove))

    def clear_all_items(self):
        """
        Removes all workpieces and groups from all layers in the document in a
        single undoable transaction.
        """
        doc = self._editor.doc
        if not doc.has_workpiece():
            return

        with doc.history_manager.transaction(_("Remove all workpieces")) as t:
            for layer in doc.layers:
                # A layer is considered "not empty" if it has any children
                # besides its mandatory workflow.
                if any(
                    not isinstance(child, Workflow) for child in layer.children
                ):
                    command = ReorderListCommand(
                        target_obj=layer,
                        list_property_name="children",
                        new_list=[layer.workflow],
                        setter_method_name="set_children",
                        name=_("Clear Layer Items"),
                    )
                    t.execute(command)

    def reset_paste_counter(self):
        """
        Resets the paste counter. This is typically called when the context
        changes, such as selecting a new layer, to ensure the next paste
        operation does not continue an offset chain from a previous context.
        The next paste will be "in place".
        """
        if self._paste_counter != 0:
            logger.debug("Paste counter reset to 0 due to context change.")
            self._paste_counter = 0

    def delete_contours(
        self,
        workpiece: WorkPiece,
        indices_to_remove: set[int],
    ):
        """Removes selected contours from a workpiece's boundaries.

        This sets the ``_edited_boundaries`` on the workpiece to a geometry
        that excludes the contours at the given indices, in an undoable
        transaction.

        Args:
            workpiece: The workpiece to modify.
            indices_to_remove: Set of contour indices to remove.
        """
        if not indices_to_remove:
            return

        boundaries = workpiece.boundaries
        if boundaries is None or boundaries.is_empty():
            return

        doomed: set[int] = set()
        start = 0
        for i, contour in enumerate(boundaries.split_into_contours()):
            if i in indices_to_remove:
                doomed.update(range(start, start + len(contour)))
            start += len(contour)
        self._remove_segments(workpiece, doomed, _("Delete contour(s)"))

    def delete_segments(
        self,
        workpiece: WorkPiece,
        segment_indices: set[int],
    ):
        """Removes selected segments from a workpiece's boundaries.

        Each segment index refers to a command in the geometry. What is
        left stays where it was drawn.

        Args:
            workpiece: The workpiece to modify.
            segment_indices: Set of command indices to remove.
        """
        if not segment_indices:
            return

        boundaries = workpiece.boundaries
        if boundaries is None or boundaries.is_empty():
            return

        self._remove_segments(
            workpiece, segment_indices, _("Delete segment(s)")
        )

    def _remove_segments(
        self, workpiece: WorkPiece, segment_indices: set[int], name: str
    ):
        """Drops segments from the outline and keeps each tab in place."""
        boundaries = workpiece.boundaries
        assert boundaries is not None
        if not any(
            i in segment_indices and not isinstance(command, Move)
            for i, command in enumerate(boundaries.data)
        ):
            return
        new_geo, new_index = _without_segments(boundaries, segment_indices)
        segment = workpiece.source_segment
        tabs = [
            replace(tab, segment_index=new_index[tab.segment_index])
            for tab in workpiece.tabs
            if tab.segment_index in new_index
        ]

        def _on_changed():
            workpiece.clear_render_cache()
            workpiece.updated.send(workpiece)

        with self._editor.history_manager.transaction(name) as t:
            t.execute(
                ChangePropertyCommand(
                    target=workpiece,
                    property_name="_edited_boundaries",
                    new_value=new_geo,
                    old_value=workpiece._edited_boundaries,
                    on_change_callback=_on_changed,
                    name=name,
                )
            )
            if tabs != workpiece.tabs:
                t.execute(
                    ChangePropertyCommand(
                        target=workpiece,
                        property_name="tabs",
                        new_value=tabs,
                        old_value=workpiece.tabs,
                        name=name,
                    )
                )
            if segment is not None and segment.path_fills is not None:
                fills = _fills_left(
                    boundaries, segment.path_fills, new_geo, new_index
                )
                t.execute(
                    ChangePropertyCommand(
                        target=workpiece,
                        property_name="source_segment",
                        new_value=replace(segment, path_fills=fills),
                        old_value=segment,
                        name=name,
                    )
                )

    def add_geometry_provider_instance(
        self,
        provider_uid: str,
        position_mm: tuple[float, float],
        target_layer: Optional["Layer"] = None,
    ) -> WorkPiece:
        """
        Creates a new WorkPiece instance from a geometry provider.

        Args:
            provider_uid: The UID of the geometry provider to instantiate
            position_mm: The (x, y) position in mm where to place the instance
            target_layer: The layer to add the instance to. If None, uses
                the active layer.

        Returns:
            The newly created WorkPiece instance
        """
        history = self._editor.history_manager
        target_layer = target_layer or self._editor.doc.active_layer

        provider = cast(
            Optional["IGeometryProvider"],
            self._editor.doc.get_asset_by_uid(provider_uid),
        )
        if not provider:
            raise ValueError(
                f"Geometry provider with UID {provider_uid} not found."
            )

        # Create new WorkPiece using the factory method which handles
        # correct sizing and initialization.
        new_workpiece = WorkPiece.from_geometry_provider(provider)

        width, height = new_workpiece.natural_size
        new_workpiece.pos = (
            position_mm[0] - width / 2,
            position_mm[1] - height / 2,
        )

        with history.transaction(
            _("Add {} Instance").format(provider.name)
        ) as t:
            command = ListItemCommand(
                owner_obj=target_layer,
                item=new_workpiece,
                undo_command="remove_child",
                redo_command="add_child",
                name=_("Add {} Instance").format(provider.name),
            )
            t.execute(command)

        return new_workpiece
