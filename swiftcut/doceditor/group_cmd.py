import asyncio
import logging
from collections import defaultdict
from collections.abc import Callable
from gettext import gettext as _
from typing import TYPE_CHECKING

from raygeo.geo import Matrix

from ..core.group import Group, GroupingResult
from ..core.item import DocItem
from ..core.item_group import (
    AddItemGroupCommand,
    ItemGroup,
    RemoveItemGroupCommand,
    UpdateItemGroupCommand,
)
from ..core.layer import Layer
from ..core.undo.command import Command
from ..core.workpiece import WorkPiece
from .split_cmd import PathSplitStrategy

if TYPE_CHECKING:
    from ..pipeline.pipeline import Pipeline
    from ..shared.tasker.context import ExecutionContext
    from ..shared.tasker.manager import TaskManager
    from ..shared.tasker.task import Task
    from .editor import DocEditor

logger = logging.getLogger(__name__)


class _CreateGroupCommand(Command):
    """An undoable command to group a list of DocItems into a new Group."""

    def __init__(
        self,
        layer: Layer,
        items_to_group: list[DocItem],
        pipeline: "Pipeline",
        name: str = "Group Items",
        precalculated_result: GroupingResult | None = None,
    ):
        super().__init__(name)
        self.layer = layer
        self.items_to_group = list(items_to_group)
        self.pipeline = pipeline
        self.new_group: Group | None = None
        self._original_parents: dict[str, DocItem] = {
            item.uid: item.parent
            for item in self.items_to_group
            if item.parent
        }
        self._original_matrices: dict[str, Matrix] = {
            item.uid: item.matrix.copy() for item in self.items_to_group
        }
        self._precalculated_result = precalculated_result

    def execute(self) -> None:
        """Performs the grouping operation."""
        # The result must be pre-calculated by the background task.
        if not self._precalculated_result:
            return

        result = self._precalculated_result

        # Pause the generator to prevent it from reacting to the storm of
        # add/remove signals during the model mutation.
        with self.pipeline.paused():
            self.new_group = result.new_group
            self.layer.add_child(self.new_group)

            # --- Bulk Reparenting to Prevent Signal Storm ---
            # 1. Group items by their original parent.
            items_by_parent = defaultdict(list)
            for item in self.items_to_group:
                if item.parent:
                    items_by_parent[item.parent].append(item)

            # 2. Remove items from old parents in batches.
            for parent, items in items_by_parent.items():
                parent.remove_children(items)

            # 3. Add all items to the new group in one batch.
            self.new_group.add_children(self.items_to_group)

            # 4. Set final local matrices *after* reparenting is complete.
            for item in self.items_to_group:
                item.matrix = result.child_matrices[item.uid]

    def undo(self) -> None:
        """Reverts the grouping operation."""
        if not self.new_group:
            return

        with self.pipeline.paused():
            # --- Bulk Reparenting for Undo ---
            # 1. Remove all children from the group in one batch.
            self.new_group.remove_children(self.items_to_group)

            # 2. Group items by their original parent for re-adding.
            items_by_original_parent = defaultdict(list)
            for item in self.items_to_group:
                original_parent = self._original_parents.get(item.uid)
                if original_parent:
                    items_by_original_parent[original_parent].append(item)

            # 3. Re-add items to their original parents in batches and
            # restore their original matrices.
            for parent, items in items_by_original_parent.items():
                parent.add_children(items)
            for item in self.items_to_group:
                item.matrix = self._original_matrices[item.uid]

            # 5. Finally, remove the now-empty group.
            self.layer.remove_child(self.new_group)


class _UngroupCommand(Command):
    """
    An undoable command to dissolve one or more Groups: each one's
    children take its place in its parent, in order. The groups that
    share a parent leave it in one pass and their children join it in
    one (one announcement each), and undo puts every group back at its
    index.
    """

    def __init__(
        self,
        groups_to_ungroup: list[Group],
        pipeline: "Pipeline",
        name: str = "Ungroup Items",
        precalculated_matrices: dict[str, dict[str, Matrix]] | None = None,
    ):
        super().__init__(name)
        self.groups_to_ungroup = list(dict.fromkeys(groups_to_ungroup))
        self.pipeline = pipeline
        self._precalculated_matrices = precalculated_matrices
        # Per parent, in the order done: the parent, then each group's
        # index in it, the group, its matrix, its children and their
        # matrices before the ungroup.
        self._undo_data: list[
            tuple[
                DocItem,
                list[tuple[int, Group, Matrix, list[DocItem], list[Matrix]]],
            ]
        ] = []

    @staticmethod
    def _calculate_ungroup_transforms(
        group: Group, parent_inv_world: Matrix
    ) -> dict[str, Matrix]:
        """
        Calculates the new local matrices for a group's children using a
        pre-calculated parent inverse transform.
        """
        group_world_transform = group.get_world_transform()
        new_child_matrices = {}
        for child in group.children:
            child_world_transform = group_world_transform @ child.matrix
            new_child_matrices[child.uid] = (
                parent_inv_world @ child_world_transform
            )
        return new_child_matrices

    def _new_matrices(self, group: Group) -> dict[str, Matrix] | None:
        if self._precalculated_matrices:
            return self._precalculated_matrices.get(group.uid)
        # Ungroup computes the matrices from the tree as it is.
        assert group.parent is not None
        parent_inv = group.parent.get_world_transform().invert()
        return _UngroupCommand._calculate_ungroup_transforms(group, parent_inv)

    def execute(self) -> None:
        """Performs the ungrouping operation."""
        self._undo_data = []
        with self.pipeline.paused():
            remaining = [g for g in self.groups_to_ungroup if g.parent]
            while remaining:
                # The groups in the first one's parent, as it is now: a
                # group in a group being ungrouped is in the next round.
                parent = remaining[0].parent
                assert parent is not None
                batch = [g for g in remaining if g.parent is parent]
                remaining = [g for g in remaining if g.parent is not parent]
                self._ungroup_in(parent, batch)

    def _ungroup_in(self, parent: DocItem, groups: list[Group]) -> None:
        moves = []
        for group in groups:
            matrices = self._new_matrices(group)
            if matrices is not None:
                moves.append((group, matrices))
        if not moves:
            return
        dissolved = {id(group) for group, _m in moves}
        placed: list[tuple[int | None, DocItem]] = []
        position = 0
        for child in parent.children:
            if id(child) not in dissolved:
                position += 1
                continue
            for grandchild in child.children:
                placed.append((position, grandchild))
                position += 1

        record = []
        for group, matrices in moves:
            children = list(group.children)
            record.append(
                (
                    group,
                    group.matrix.copy(),
                    children,
                    [c.matrix.copy() for c in children],
                )
            )
            # Set new matrices before reparenting
            for child in children:
                child.matrix = matrices[child.uid]

        indices = parent.detach_children([group for group, _m in moves])
        for group, _matrix, children, _old in record:
            group.detach_children(children)
        parent.insert_children(placed)
        self._undo_data.append(
            (
                parent,
                sorted(
                    ((i, *r) for i, r in zip(indices, record)),
                    key=lambda entry: entry[0],
                ),
            )
        )

    def undo(self) -> None:
        """Reverts the ungrouping by re-creating the original groups."""
        with self.pipeline.paused():
            for parent, entries in reversed(self._undo_data):
                freed = []
                for _i, group, group_matrix, children, matrices in entries:
                    group.matrix = group_matrix
                    for child, matrix in zip(children, matrices):
                        child.matrix = matrix
                    freed.extend(children)
                # The children stay in the document: they move back
                # into their groups without being announced as gone.
                parent.remove_children(freed)
                for _i, group, _m, children, _old in entries:
                    group.set_children(children)  # Fast: it starts empty
                parent.insert_children(
                    [(i, group) for i, group, _m, _c, _old in entries]
                )
            self._undo_data = []


class GroupCmd:
    """Handles grouping and ungrouping of document items."""

    def __init__(self, editor: "DocEditor", task_manager: "TaskManager"):
        self._editor = editor
        self._task_manager = task_manager

    def group_items(
        self, items: list[DocItem], name: str | None = None
    ) -> ItemGroup | None:
        """
        Groups the items as they are, each on its own layer, in one
        undoable step (see item_group): an item already in a group
        brings its outermost group along, as a member. None, with no
        history entry, unless that makes two members or more.
        """
        groups = self._editor.doc.item_groups
        units = groups.units(items)
        if len(units) < 2:
            return None
        if name is None:
            used = {g.name for g in groups}
            number = len(groups) + 1
            while _("Group {number}").format(number=number) in used:
                number += 1
            name = _("Group {number}").format(number=number)
        group = ItemGroup([unit.uid for unit in units], name=name)
        with self._editor.history_manager.transaction(_("Group")) as t:
            t.execute(AddItemGroupCommand(groups, group))
        return group

    def ungroup_groups(self, to_ungroup: list[ItemGroup]) -> list[DocItem]:
        """
        Dissolves the groups one level in one undoable step: the members
        of a group inside another take its place there. Returns the
        items the groups held.
        """
        if not to_ungroup:
            return []
        groups = self._editor.doc.item_groups
        freed = [item for g in to_ungroup for item in groups.items_of(g)]
        with self._editor.history_manager.transaction(_("Ungroup")) as t:
            for group in to_ungroup:
                parent = groups.parent_of(group.uid)
                # Removed first, so an undo puts the parent's members
                # back before the group claims its own again.
                t.execute(RemoveItemGroupCommand(groups, group))
                if parent is None:
                    continue
                uids = list(parent.member_uids)
                at = uids.index(group.uid)
                uids[at : at + 1] = group.member_uids
                t.execute(
                    UpdateItemGroupCommand(groups, parent, member_uids=uids)
                )
        return freed

    def rename_group(self, group: ItemGroup, name: str) -> None:
        """Renames a group in one undoable step."""
        if not name or name == group.name:
            return
        groups = self._editor.doc.item_groups
        with self._editor.history_manager.transaction(_("Rename Group")) as t:
            t.execute(UpdateItemGroupCommand(groups, group, new_name=name))

    def combine_items(
        self,
        layer: Layer,
        items_to_group: list[DocItem],
        on_done: Callable[[Group], None] | None = None,
    ):
        """
        Combines items of one layer into a Group container there (see
        core.group), in one undoable command. This operation runs as a
        background task; on_done then receives the new container.
        """
        if not items_to_group:
            return

        # Notify editor that we are starting a background task
        self._editor.notify_task_started()

        async def group_coro(context: "ExecutionContext"):
            context.set_message(_("Grouping items..."))
            context.flush()
            await asyncio.sleep(0.01)

            result = Group.create_from_items(items_to_group, layer)

            context.set_progress(1.0)
            return result

        def when_done(task: "Task"):
            try:
                if task.get_status() != "completed":
                    logger.error(
                        "Group task did not complete successfully. Status: %s",
                        task.get_status(),
                    )
                    return

                result: GroupingResult | None = task.result()
                if not result:
                    return

                command = _CreateGroupCommand(
                    layer=layer,
                    items_to_group=items_to_group,
                    pipeline=self._editor.pipeline,
                    precalculated_result=result,
                )
                self._editor.history_manager.execute(command)
                if on_done and command.new_group:
                    on_done(command.new_group)
            finally:
                # Always notify editor when done, even on failure
                self._editor.notify_task_ended()

        self._task_manager.add_coroutine(
            group_coro,
            when_done=when_done,
            key="group-items",
        )

    def ungroup_items(self, items: list[DocItem]) -> list[DocItem]:
        """
        Ungroups the items in one undoable step. When some of them are in
        a group (see item_group), only those outermost groups are
        dissolved one level (see ungroup_groups): nothing is split and no
        Group container is touched. Otherwise each Group container is
        dissolved one level, its children going back to its parent (the
        inverse of Combine), and each WorkPiece of several paths is split
        into one piece per path (see PathSplitStrategy). Nothing else is
        touched.

        Returns:
            The freed items, children and new pieces. Empty, with no
            history entry, when there is nothing to ungroup.
        """
        item_groups = self._editor.doc.item_groups
        tops = [
            unit
            for unit in item_groups.units(items)
            if isinstance(unit, ItemGroup)
        ]
        if tops:
            return self.ungroup_groups(tops)

        groups = [i for i in items if isinstance(i, Group) and i.parent]
        workpieces = [i for i in items if isinstance(i, WorkPiece)]
        children = [child for group in groups for child in group.children]

        with self._editor.history_manager.transaction(_("Ungroup")) as t:
            if groups:
                t.execute(_UngroupCommand(groups, self._editor.pipeline))
            pieces = self._editor.split.split_in_transaction(
                t, workpieces, PathSplitStrategy(), drop_dust=False
            )
        return children + pieces
