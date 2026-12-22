"""Random edits through the editor's own commands.

After every action: one undo step if the document changed and none if
it did not, undo and redo of that step are exact, uids are unique, the
active layer is valid and a changed document is not called saved. After
all of them: undo all and redo all give the first and the last document
and job. The project is saved somewhere on the way. Grouping, splitting and reordering leave every point in place.

Left out, each with its own test in test_edits_undo.py: undo of Combine
and of a move to another layer (order), undo of deleting the active
layer, deleting an asset. Clear Tabs is only offered with tabs.
"""

import copy

import numpy as np
import pytest
from edits_actions import ACTIONS, run_action
from edits_harness import (
    SQUARE,
    add_shape,
    add_step,
    job_bytes,
    lab_machine,
    place,
    polygons,
    snapshot,
)
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from raygeo.geo import Matrix

from swiftcut.core.doc import Doc
from swiftcut.core.layer import Layer
from swiftcut.core.undo import command as command_module

BROKEN = {"combine", "move to layer", "delete layer", "clear tabs"}
STAYS = {"group", "ungroup", "dissolve", "split paths", "reorder items"}
HOLE = ((0.2, 0.2), (0.8, 0.2), (0.7, 0.8))
TWO_PARTS = (
    ((0.0, 0.0), (0.4, 0.0), (0.4, 1.0), (0.0, 1.0)),
    ((0.6, 0.0), (1.0, 0.0), (1.0, 1.0), (0.6, 1.0)),
)

actions = st.lists(
    st.tuples(
        st.sampled_from(sorted(set(ACTIONS) - BROKEN)),
        st.integers(0, 10_000),
    ),
    min_size=1,
    max_size=8,
)


class _Clock:
    """Every command a second after the last: none merges into it."""

    now = 0.0

    def time(self) -> float:
        self.now += 1.0
        return self.now


@pytest.fixture
def bench(doc_editor, context_initializer, monkeypatch):
    monkeypatch.setattr(command_module, "time", _Clock())
    doc_editor.pipeline.auto_pipeline = False
    doc = Doc()
    doc.add_layer(Layer("other"))
    for layer in doc.layers:
        layer.workflow.set_steps([])
        add_step(context_initializer, layer)
    first, second = doc.layers
    add_shape(first, "A", place(100, 100, 40, 30))
    add_shape(first, "B", place(200, 150, 30, 50, 30), polygons(SQUARE, HOLE))
    add_shape(second, "C", place(300, 200, 40, 40, 10, 15))
    add_shape(
        second,
        "D",
        Matrix.translation(420, 300) @ Matrix.scale(-40, 25),
        polygons(*TWO_PARTS),
    )
    return doc_editor, lab_machine(context_initializer), snapshot(doc)


def _world_points(doc) -> np.ndarray:
    points = [
        workpiece.get_world_transform().transform_point(command.end[:2])
        for workpiece in doc.all_workpieces
        if workpiece.boundaries is not None
        for command in workpiece.boundaries.data
    ]
    return np.array(sorted((round(x, 3), round(y, 3)) for x, y in points))


@settings(
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(actions, st.integers(0, 8))
@example([("group", 1), ("angle", 2), ("ungroup", 3), ("delete", 4)], 2)
@example([("tabs", 1), ("copy", 2), ("paste", 3), ("split paths", 1)], 0)
def test_undo_and_redo_are_exact(bench, sequence, save_at):
    editor, machine, start = bench
    editor.edit._clipboard_snapshot = []
    editor.set_doc(Doc.from_dict(copy.deepcopy(start)))
    editor.mark_as_saved()
    doc, history = editor.doc, editor.history_manager
    first = snapshot(doc)
    first_job = job_bytes(doc, machine)
    saved, saved_depth = first, 0

    for index, (name, seed) in enumerate(sequence):
        if index == save_at:
            editor.mark_as_saved()
            saved, saved_depth = snapshot(doc), len(history.undo_stack)
        before, points = snapshot(doc), _world_points(doc)
        depth = len(history.undo_stack)

        run_action(editor, name, seed)

        after = snapshot(doc)
        assert len(history.undo_stack) - depth == (after != before)
        assert after == saved or not editor.is_saved
        uids = [item.uid for item in doc.get_descendants()]
        assert len(uids) == len(set(uids))
        assert doc.active_layer in doc.layers
        if name in STAYS:
            moved = _world_points(doc)
            assert moved.shape == points.shape
            assert np.allclose(moved, points, atol=0.003)
        if after != before:
            history.undo()
            assert snapshot(doc) == before
            history.redo()
            assert snapshot(doc) == after

    last, last_job = snapshot(doc), job_bytes(doc, machine)
    while history.can_undo():
        history.undo()
        assert editor.is_saved == (len(history.undo_stack) == saved_depth)
        assert snapshot(doc) == saved or not editor.is_saved
    assert snapshot(doc) == first
    assert job_bytes(doc, machine) == first_job
    while history.can_redo():
        history.redo()
        assert snapshot(doc) == saved or not editor.is_saved
    assert snapshot(doc) == last
    assert job_bytes(doc, machine) == last_job
