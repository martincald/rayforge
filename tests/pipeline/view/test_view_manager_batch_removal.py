"""A batch of removed workpieces is one pass over the view entries.

Doc.batch names every removed item in `origins`; the ViewManager used
to collect all its keys once per removed workpiece (N x N at a delete
of everything).
"""

from unittest.mock import MagicMock, patch

import pytest

from swiftcut.core.workpiece import WorkPiece
from swiftcut.pipeline.view.view_manager import ViewManager


class _CountingEntries(dict):
    """A view-entry map that counts how often its keys are listed."""

    listings = 0

    def keys(self):
        self.listings += 1
        return super().keys()


@pytest.fixture
def view_manager():
    with patch.object(
        ViewManager, "_connect_pipeline_signals", lambda x: None
    ):
        return ViewManager(MagicMock(), MagicMock(), MagicMock())


def test_removing_many_workpieces_lists_the_entries_once(view_manager):
    pieces = [WorkPiece(name=f"wp{i}") for i in range(200)]
    kept = WorkPiece(name="kept")
    entries = _CountingEntries()
    for wp in [*pieces, kept]:
        for step in ("s1", "s2"):
            entries[(wp.uid, step)] = object()
    view_manager._view_entries = entries

    view_manager._on_doc_item_removed(
        None, origin=pieces[-1], parent_of_origin=None, origins=pieces
    )

    assert entries.listings == 1
    assert set(entries) == {(kept.uid, "s1"), (kept.uid, "s2")}


def test_one_removed_workpiece_still_loses_its_entries(view_manager):
    wp, other = WorkPiece(name="wp"), WorkPiece(name="other")
    view_manager._view_entries = {
        (wp.uid, "s1"): object(),
        (other.uid, "s1"): object(),
    }

    view_manager._on_doc_item_removed(None, origin=wp, parent_of_origin=None)

    assert set(view_manager._view_entries) == {(other.uid, "s1")}
