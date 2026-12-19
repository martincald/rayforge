from swiftcut.core.undo import HistoryManager
from swiftcut.core.undo.command import Command
from swiftcut.core.undo.property_cmd import ChangePropertyCommand


class MockObj:
    def __init__(self):
        self.value = 0
        self.other_value = 0


class SkipUndoCommand(Command):
    """Command that should be skipped from undo stack."""

    def __init__(self, skip=False):
        super().__init__()
        self._skip = skip
        self.executed = False

    def execute(self):
        self.executed = True

    def undo(self):
        pass

    def should_skip_undo(self):
        return self._skip


def test_checkpoint_initial_state():
    """Test that a new HistoryManager is at checkpoint by default."""
    hm = HistoryManager()
    assert hm.is_at_checkpoint() is True


def test_set_checkpoint_with_empty_history():
    """Test setting checkpoint when history is empty."""
    hm = HistoryManager()
    hm.set_checkpoint()
    assert hm.is_at_checkpoint() is True


def test_set_checkpoint_with_commands():
    """Test setting checkpoint after executing commands."""
    hm = HistoryManager()
    obj = MockObj()

    cmd1 = ChangePropertyCommand(obj, "value", 1)
    hm.execute(cmd1)

    assert hm.is_at_checkpoint() is False

    hm.set_checkpoint()
    assert hm.is_at_checkpoint() is True


def test_checkpoint_after_undo():
    """Test that undoing past checkpoint returns to not at checkpoint."""
    hm = HistoryManager()
    obj = MockObj()

    cmd1 = ChangePropertyCommand(obj, "value", 1)
    hm.execute(cmd1)

    hm.set_checkpoint()
    assert hm.is_at_checkpoint() is True
    assert obj.value == 1

    hm.undo()
    assert obj.value == 0
    assert hm.is_at_checkpoint() is False


def test_checkpoint_after_redo():
    """Test that redoing to checkpoint returns to at checkpoint."""
    hm = HistoryManager()
    obj = MockObj()

    cmd1 = ChangePropertyCommand(obj, "value", 1)
    hm.execute(cmd1)

    hm.set_checkpoint()
    assert hm.is_at_checkpoint() is True

    hm.undo()
    assert hm.is_at_checkpoint() is False

    hm.redo()
    assert hm.is_at_checkpoint() is True


def test_clear_checkpoint():
    """Test clearing the checkpoint."""
    hm = HistoryManager()
    obj = MockObj()

    cmd1 = ChangePropertyCommand(obj, "value", 1)
    hm.execute(cmd1)

    hm.set_checkpoint()
    assert hm.is_at_checkpoint() is True

    hm.clear_checkpoint()
    assert hm.is_at_checkpoint() is True


def test_unreachable_checkpoint():
    """No state is the saved one, whatever undo or redo does."""
    hm = HistoryManager()
    assert hm.is_at_checkpoint() is True
    hm.set_unreachable_checkpoint()
    assert hm.is_at_checkpoint() is False

    obj = MockObj()
    hm.execute(ChangePropertyCommand(obj, "value", 1))
    assert hm.is_at_checkpoint() is False
    hm.undo()
    assert hm.is_at_checkpoint() is False
    hm.redo()
    assert hm.is_at_checkpoint() is False

    # Until a save sets a real one.
    hm.set_checkpoint()
    assert hm.is_at_checkpoint() is True


def test_checkpoint_with_multiple_commands():
    """Test checkpoint behavior with multiple commands."""
    hm = HistoryManager()
    obj = MockObj()

    cmd1 = ChangePropertyCommand(obj, "value", 1)
    hm.execute(cmd1)

    cmd2 = ChangePropertyCommand(obj, "value", 2)
    hm.execute(cmd2)

    hm.set_checkpoint()
    assert hm.is_at_checkpoint() is True
    assert obj.value == 2

    hm.undo()
    assert hm.is_at_checkpoint() is False
    assert obj.value == 0

    hm.redo()
    assert hm.is_at_checkpoint() is True
    assert obj.value == 2


def test_checkpoint_after_new_command():
    """Test that executing new command after checkpoint moves away."""
    hm = HistoryManager()
    obj = MockObj()

    cmd1 = ChangePropertyCommand(obj, "value", 1)
    hm.execute(cmd1)

    hm.set_checkpoint()
    assert hm.is_at_checkpoint() is True

    cmd2 = ChangePropertyCommand(obj, "value", 2)
    hm.execute(cmd2)

    # Not merged into the saved command (it was, within the coalescing
    # window, and the change looked saved: Codex finding 2).
    assert hm.is_at_checkpoint() is False
    assert obj.value == 2


def test_checkpoint_clears_on_history_clear():
    """Test that clearing history also clears checkpoint."""
    hm = HistoryManager()
    obj = MockObj()

    cmd1 = ChangePropertyCommand(obj, "value", 1)
    hm.execute(cmd1)

    hm.set_checkpoint()
    assert hm.is_at_checkpoint() is True

    hm.clear()
    assert hm.is_at_checkpoint() is True


def test_checkpoint_with_transactions():
    """Test checkpoint behavior with transactions."""
    hm = HistoryManager()
    obj = MockObj()

    with hm.transaction("Batch") as t:
        t.execute(ChangePropertyCommand(obj, "value", 1))
        t.execute(ChangePropertyCommand(obj, "value", 2))

    hm.set_checkpoint()
    assert hm.is_at_checkpoint() is True
    assert obj.value == 2

    hm.undo()
    assert hm.is_at_checkpoint() is False
    assert obj.value == 0

    hm.redo()
    assert hm.is_at_checkpoint() is True
    assert obj.value == 2


def test_should_skip_undo_not_skipped():
    """Test that commands with should_skip_undo=False are added to history."""
    hm = HistoryManager()
    cmd = SkipUndoCommand(skip=False)
    hm.execute(cmd)

    assert hm.can_undo() is True
    assert len(hm.undo_stack) == 1
    assert cmd.executed is True


def test_should_skip_undo_skipped():
    """Test commands with should_skip_undo=True are not added to history."""
    hm = HistoryManager()
    cmd = SkipUndoCommand(skip=True)
    hm.execute(cmd)

    assert hm.can_undo() is False
    assert len(hm.undo_stack) == 0
    assert cmd.executed is True


def test_should_skip_undo_mixed_commands():
    """Test history with mix of skip and non-skip commands."""
    hm = HistoryManager()
    obj = MockObj()

    cmd1 = ChangePropertyCommand(obj, "value", 1)
    hm.execute(cmd1)

    skip_cmd = SkipUndoCommand(skip=True)
    hm.execute(skip_cmd)

    cmd2 = ChangePropertyCommand(obj, "other_value", 2)
    hm.execute(cmd2)

    assert len(hm.undo_stack) == 2
    assert hm.can_undo() is True
    assert obj.value == 1
    assert obj.other_value == 2


def test_should_skip_undo_with_transactions():
    """Test that skip-undo commands in transactions are handled correctly."""
    hm = HistoryManager()
    obj = MockObj()

    with hm.transaction("Mixed") as t:
        t.execute(ChangePropertyCommand(obj, "value", 1))
        t.execute(SkipUndoCommand(skip=True))
        t.execute(ChangePropertyCommand(obj, "value", 2))

    assert len(hm.undo_stack) == 1
    assert hm.can_undo() is True
    assert obj.value == 2


def test_should_skip_undo_all_skipped_in_transaction():
    """Test transaction with only skip-undo commands."""
    hm = HistoryManager()

    with hm.transaction("All Skip") as t:
        t.execute(SkipUndoCommand(skip=True))
        t.execute(SkipUndoCommand(skip=True))

    assert len(hm.undo_stack) == 1
    assert hm.can_undo() is True


def test_a_change_after_a_save_is_not_coalesced_into_the_saved_state():
    """
    Codex finding 2: a save, then the same property changed again
    within the coalescing window. The checkpoint names the last
    command; merged into it, the document still looked saved (no
    snapshot, no prompt on New/Open/exit) and undo skipped the saved
    state. The first change after a save is its own undo step.
    """
    hm = HistoryManager()
    obj = MockObj()
    hm.execute(ChangePropertyCommand(obj, "value", 1))
    hm.set_checkpoint()
    assert hm.is_at_checkpoint()

    second = ChangePropertyCommand(obj, "value", 2)
    second.timestamp = hm.undo_stack[-1].timestamp  # within the window
    hm.execute(second)

    assert obj.value == 2
    assert not hm.is_at_checkpoint(), "the second change is unsaved"
    assert len(hm.undo_stack) == 2
    hm.undo()
    assert obj.value == 1, "undo lands on the saved value"
    assert hm.is_at_checkpoint()


def test_changes_after_a_save_still_coalesce_with_each_other():
    hm = HistoryManager()
    obj = MockObj()
    hm.execute(ChangePropertyCommand(obj, "value", 1))
    hm.set_checkpoint()
    second = ChangePropertyCommand(obj, "value", 2)
    second.timestamp = hm.undo_stack[-1].timestamp
    hm.execute(second)
    third = ChangePropertyCommand(obj, "value", 3)
    third.timestamp = second.timestamp
    hm.execute(third)
    assert len(hm.undo_stack) == 2
    hm.undo()
    assert obj.value == 1 and hm.is_at_checkpoint()


def test_a_change_coalesced_after_an_undo_drops_the_redo_branch():
    """
    Codex review of the final diff: save with B as the checkpoint, undo
    B, change A again within the coalescing window: the change merged
    into A's command and kept B on the redo stack. Redoing B then put
    the checkpoint's command back on top, so the document looked saved
    although A differed from the saved file. A new change, merged or
    not, ends the redo branch.
    """
    hm = HistoryManager()
    a, b = MockObj(), MockObj()
    hm.execute(ChangePropertyCommand(a, "value", 1))
    hm.execute(ChangePropertyCommand(b, "value", 1))
    hm.set_checkpoint()
    hm.undo()

    again = ChangePropertyCommand(a, "value", 2)
    again.timestamp = hm.undo_stack[-1].timestamp  # within the window
    hm.execute(again)

    assert a.value == 2
    assert not hm.can_redo(), "a change after an undo ends the redo branch"
    hm.redo()
    assert not hm.is_at_checkpoint(), "A differs from the saved file"


def test_a_change_after_an_undo_is_its_own_undo_step():
    """
    Codex review of the review fixes: change A, change B, undo B, change
    A again within the coalescing window. Merged into A's first change,
    one undo took A from 2 straight back to 0: the state just before the
    last action (A at 1) was lost. An undo ends coalescing.
    """
    hm = HistoryManager()
    a, b = MockObj(), MockObj()
    a.value = b.value = 0
    hm.execute(ChangePropertyCommand(a, "value", 1))
    hm.execute(ChangePropertyCommand(b, "value", 1))
    hm.undo()

    again = ChangePropertyCommand(a, "value", 2)
    again.timestamp = hm.undo_stack[-1].timestamp  # within the window
    hm.execute(again)
    hm.undo()

    assert a.value == 1
    assert not hm.can_redo() or hm.redo_stack[-1] is again
    hm.undo()
    assert a.value == 0


def test_a_change_after_a_redo_is_its_own_undo_step():
    """
    Codex review of 72909e5bf: change A, undo, redo, change A again
    within the coalescing window. The redo put the first change back on
    top, with its old time, and the new change merged into it: one undo
    took A from 2 straight back to 0, past 1. A redo ends coalescing.
    """
    hm = HistoryManager()
    a = MockObj()
    a.value = 0
    first = ChangePropertyCommand(a, "value", 1)
    hm.execute(first)
    hm.undo()
    hm.redo()

    again = ChangePropertyCommand(a, "value", 2)
    again.timestamp = first.timestamp  # within the window
    hm.execute(again)
    hm.undo()

    assert a.value == 1
    hm.undo()
    assert a.value == 0
