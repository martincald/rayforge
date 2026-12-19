import pytest

from swiftcut.core.layer import Layer
from swiftcut.core.tab import Tab
from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.tab_cmd import TabCmd


@pytest.fixture
def tab_cmd(doc_editor):
    """Provides a TabCmd instance."""
    return TabCmd(doc_editor)


@pytest.fixture
def sample_workpiece(doc_editor):
    """Provides a sample WorkPiece instance."""
    layer = Layer(name="Test Layer")
    doc_editor.doc.add_child(layer)
    workpiece = WorkPiece(name="Test WP")
    layer.add_child(workpiece)
    return workpiece


def test_set_workpiece_tab_width(tab_cmd, sample_workpiece):
    """Test setting the tab width for a workpiece."""
    # Add some initial tabs
    initial_tabs = [Tab(width=1.0, segment_index=0, pos=0.5)]
    sample_workpiece.tabs = initial_tabs

    initial_history_len = len(tab_cmd._editor.history_manager.undo_stack)

    tab_cmd.set_workpiece_tab_width(sample_workpiece, 2.5)

    assert len(sample_workpiece.tabs) == 1
    assert sample_workpiece.tabs[0].width == 2.5
    hm = tab_cmd._editor.history_manager
    assert len(hm.undo_stack) == initial_history_len + 1

    # Test undo
    hm.undo()
    assert sample_workpiece.tabs[0].width == 1.0


def test_set_workpiece_tab_width_no_change(tab_cmd, sample_workpiece):
    """Test that setting the same tab width does not create a command."""
    initial_tabs = [Tab(width=1.0, segment_index=0, pos=0.5)]
    sample_workpiece.tabs = initial_tabs

    initial_history_len = len(tab_cmd._editor.history_manager.undo_stack)

    tab_cmd.set_workpiece_tab_width(sample_workpiece, 1.0)

    hm = tab_cmd._editor.history_manager
    assert len(hm.undo_stack) == initial_history_len


def test_set_workpiece_tab_width_no_tabs(tab_cmd, sample_workpiece):
    """Test that setting width on a workpiece with no tabs does nothing."""
    initial_history_len = len(tab_cmd._editor.history_manager.undo_stack)

    tab_cmd.set_workpiece_tab_width(sample_workpiece, 2.5)

    hm = tab_cmd._editor.history_manager
    assert len(hm.undo_stack) == initial_history_len


def test_set_workpiece_tabs_enabled(tab_cmd, sample_workpiece):
    """Test enabling/disabling tabs for a workpiece."""
    initial_history_len = len(tab_cmd._editor.history_manager.undo_stack)
    initial_state = sample_workpiece.tabs_enabled

    # Toggle the state
    tab_cmd.set_workpiece_tabs_enabled(sample_workpiece, not initial_state)

    assert sample_workpiece.tabs_enabled is not initial_state
    hm = tab_cmd._editor.history_manager
    assert len(hm.undo_stack) == initial_history_len + 1

    # Test undo
    hm.undo()
    assert sample_workpiece.tabs_enabled is initial_state


def test_set_workpiece_tabs_enabled_no_change(tab_cmd, sample_workpiece):
    """Test that setting the same enabled state does not create a command."""
    initial_state = sample_workpiece.tabs_enabled
    initial_history_len = len(tab_cmd._editor.history_manager.undo_stack)

    tab_cmd.set_workpiece_tabs_enabled(sample_workpiece, initial_state)

    hm = tab_cmd._editor.history_manager
    assert len(hm.undo_stack) == initial_history_len


def test_clear_tabs(tab_cmd, sample_workpiece):
    """Test clearing all tabs from a workpiece."""
    # Add some initial tabs
    initial_tabs = [Tab(width=1.0, segment_index=0, pos=0.5)]
    sample_workpiece.tabs = initial_tabs

    initial_history_len = len(tab_cmd._editor.history_manager.undo_stack)

    tab_cmd.clear_tabs(sample_workpiece)

    assert len(sample_workpiece.tabs) == 0
    hm = tab_cmd._editor.history_manager
    assert len(hm.undo_stack) == initial_history_len + 1

    # Test undo
    hm.undo()
    assert len(sample_workpiece.tabs) == 1


def _square_workpiece(name):
    from raygeo.geo import Geometry

    geo = Geometry()
    geo.move_to(0.0, 0.0)
    geo.line_to(1.0, 0.0)
    geo.line_to(1.0, 1.0)
    geo.line_to(0.0, 1.0)
    geo.close_path()
    wp = WorkPiece(name=name)
    wp._edited_boundaries = geo
    return wp


def test_tabs_on_many_shapes_do_not_walk_the_document(
    tab_cmd, doc_editor, monkeypatch
):
    """
    A tab command finds its shape without a walk over every item: one
    command per shape over N shapes made N walks of N (the cardinal
    tabs of 3000 shapes spent 0.3 s finding them, again on undo).
    """
    from swiftcut.core.item import DocItem

    layer = Layer(name="Many")
    doc_editor.doc.add_child(layer)
    shapes = [_square_workpiece(f"wp{i}") for i in range(200)]
    for wp in shapes:
        layer.add_child(wp)
    walks = []
    find = DocItem.find_descendant_by_uid

    def counting(item, uid):
        if item is doc_editor.doc:
            walks.append(uid)
        return find(item, uid)

    monkeypatch.setattr(DocItem, "find_descendant_by_uid", counting)
    hm = doc_editor.history_manager

    with hm.transaction("Add Cardinal Tabs"):
        for wp in shapes:
            tab_cmd.add_cardinal_tabs(wp, width=2.0)
    hm.undo()
    hm.redo()

    assert all(len(wp.tabs) == 4 for wp in shapes)
    assert walks == []


def test_a_tab_command_finds_a_shape_put_back_by_uid(tab_cmd, doc_editor):
    """
    A shape replaced by another of the same uid (a project read again)
    is found by its uid, and a shape no longer in the document is not
    changed.
    """
    layer = Layer(name="One")
    doc_editor.doc.add_child(layer)
    old = _square_workpiece("wp")
    layer.add_child(old)
    tab_cmd.add_cardinal_tabs(old, width=2.0)
    hm = doc_editor.history_manager
    hm.undo()
    layer.remove_child(old)
    new = WorkPiece.from_dict(old.to_dict())
    assert new.uid == old.uid and new is not old
    layer.add_child(new)

    hm.redo()

    assert len(new.tabs) == 4
    assert old.tabs == []
