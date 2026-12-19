"""
Commands that add or remove many document items in one step, through
DocItem.insert_children / detach_children: one pass per parent, and
one descendant_added or descendant_removed per parent naming all of
its items in `origins`.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from .command import Command

if TYPE_CHECKING:
    from ..item import DocItem


def _by_parent(
    pairs: Iterable[tuple[DocItem, DocItem]],
) -> list[tuple[DocItem, list[DocItem]]]:
    """(parent, item) pairs as each parent's items, in first-seen order."""
    grouped: dict[int, tuple[DocItem, list[DocItem]]] = {}
    for parent, item in pairs:
        grouped.setdefault(id(parent), (parent, []))[1].append(item)
    return list(grouped.values())


class RemoveItemsCommand(Command):
    """
    Removes items from their parents in one step. Undo puts each back
    at its index, so the order (z-order, cut order) is as before.
    Items without a parent are left alone.
    """

    def __init__(self, items: Iterable[DocItem], name: str | None = None):
        super().__init__(name)
        self.items = list(dict.fromkeys(items))
        self._removed: list[tuple[DocItem, list[tuple[int, DocItem]]]] = []

    def execute(self) -> None:
        pairs = [
            (item.parent, item)
            for item in self.items
            if item.parent is not None
        ]
        self._removed = []
        for parent, items in _by_parent(pairs):
            indices = parent.detach_children(items)
            placed = sorted(zip(indices, items), key=lambda p: p[0])
            self._removed.append((parent, placed))

    def undo(self) -> None:
        for parent, placed in reversed(self._removed):
            parent.insert_children(placed)
        self._removed = []


class AddItemsCommand(Command):
    """
    Appends items to parents, given as (parent, item) pairs in order,
    in one step; undo removes them again.
    """

    def __init__(
        self,
        placements: Iterable[tuple[DocItem, DocItem]],
        name: str | None = None,
    ):
        super().__init__(name)
        # An item is added once, where it is first placed.
        seen: set[int] = set()
        self.placements: list[tuple[DocItem, DocItem]] = []
        for parent, item in placements:
            if id(item) not in seen:
                seen.add(id(item))
                self.placements.append((parent, item))

    def execute(self) -> None:
        for parent, items in _by_parent(self.placements):
            parent.insert_children([(None, item) for item in items])

    def undo(self) -> None:
        for parent, items in reversed(_by_parent(self.placements)):
            parent.detach_children(
                [item for item in items if item.parent is parent]
            )
