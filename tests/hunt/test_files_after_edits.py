"""A project saved after any edits opens as it was, with the same job.

The edits are the editor's own commands, in random order. Left out:
stock pasted on a layer, which is lost on reopening and has its own
test in test_edits_copies.py.
"""

import copy
import json

import numpy as np
import pytest
from edits_actions import ACTIONS, run_action
from files_harness import add_shape, add_step, job_bytes, lab_machine
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pipeline_harness import commands, strokes

from swiftcut.core.doc import Doc
from swiftcut.core.layer import Layer
from swiftcut.core.stock import StockItem

edits = st.lists(
    st.tuples(st.sampled_from(sorted(ACTIONS)), st.integers(0, 10_000)),
    min_size=1,
    max_size=8,
)


@pytest.fixture
def bench(doc_editor, context_initializer):
    doc_editor.pipeline.auto_pipeline = False
    machine = lab_machine(context_initializer)
    doc = Doc()
    doc.add_layer(Layer("other"))
    for layer in doc.layers:
        layer.workflow.set_steps([])
        add_step(context_initializer, layer)
        add_shape(layer, "a")
        add_shape(layer, "b", x=90.0)
    return doc_editor, machine, copy.deepcopy(doc.to_dict())


def _as_saved(doc) -> dict:
    return json.loads(json.dumps(doc.to_dict()))


def _settings_sent(blob: bytes) -> list[bytes]:
    """The power, speed and layer commands of a job, in order."""
    return [c for c in commands(blob) if c[:1] in (b"\xc6", b"\xc9", b"\xca")]


def _assert_same_job(one: bytes, other: bytes) -> None:
    """The same strokes in the same order, but for a last digit (1 um)."""
    assert bool(one) == bool(other)
    if not one:
        return
    assert _settings_sent(one) == _settings_sent(other)
    lines, others = strokes(one), strokes(other)
    assert [len(line) for line in lines] == [len(line) for line in others]
    for line, twin in zip(lines, others, strict=True):
        assert np.allclose(line, twin, atol=0.0021)


@settings(
    max_examples=40,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(edits)
def test_a_project_saved_after_edits_opens_as_it_was(bench, sequence):
    editor, machine, start = bench
    editor.edit._clipboard_snapshot = []
    editor.set_doc(Doc.from_dict(copy.deepcopy(start)))
    for name, seed in sequence:
        run_action(editor, name, seed)
    doc = editor.doc
    for layer in doc.layers:
        layer.set_children(
            [c for c in layer.children if not isinstance(c, StockItem)]
        )

    saved = _as_saved(doc)
    opened = Doc.from_dict(copy.deepcopy(saved))

    assert _as_saved(opened) == saved
    assert opened.active_layer.uid == doc.active_layer.uid
    _assert_same_job(job_bytes(opened, machine), job_bytes(doc, machine))
