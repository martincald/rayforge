"""
Edits made while the job is being worked out on another thread.

The pipeline reads the document on worker threads while the student goes
on editing. Whatever the timing, once things have settled the job must be
the one of the document on screen. The timing is forced here with a gate
in the builder, never with a sleep: the edit runs on the main thread at
one exact point of the build.
"""

import threading

import pytest
from pipeline_harness import (
    F_SHAPE,
    add_shape,
    add_step,
    commands,
    empty_doc,
    lab_machine,
    place,
    sent_ops,
)
from raygeo.ops.types import CommandType

from swiftcut.core.undo import ChangePropertyCommand
from swiftcut.doceditor.editor import DocEditor
from swiftcut.machine.driver.ruida.ruida_encoder import build_rd_bytes
from swiftcut.pipeline.intent_builder import IntentBuilder


@pytest.fixture(autouse=True)
def _no_debounce(zero_debounce_delay):
    pass


class EditDuringBuild:
    """
    Runs `before` on the main thread just before the builder reads the
    first shape of the next build, and `after` just after it. The build
    goes on once each is complete.
    """

    def __init__(self, monkeypatch, task_mgr):
        self.before = self.after = None
        self.ran = 0
        self._lock = threading.Lock()
        self._tasks = task_mgr
        original = IntentBuilder._wp_stage

        def gated(builder, step, wp):
            with self._lock:
                before, self.before = self.before, None
                after, self.after = self.after, None
            self._on_main(before)
            stage = original(builder, step, wp)
            self._on_main(after)
            return stage

        monkeypatch.setattr(IntentBuilder, "_wp_stage", gated)

    def _on_main(self, edit):
        if edit is None:
            return
        done = threading.Event()

        def run():
            try:
                edit()
            finally:
                done.set()

        self._tasks.schedule_on_main_thread(run)
        if not done.wait(10):
            raise RuntimeError("the edit never ran")
        self.ran += 1


class Bench:
    def __init__(self, task_mgr, context, kind):
        self.machine = lab_machine(context, "ilab-614")
        self.doc = empty_doc()
        self.editor = DocEditor(task_mgr, context, doc=self.doc)
        layer = self.doc.active_layer
        self.shapes = [
            add_shape(layer, F_SHAPE, place(20 + 60 * i, 30, 40, 50))
            for i in range(2)
        ]
        self.step = add_step(context, layer, kind)

    def resize_shapes(self):
        """Both, so that every shape is worked out anew."""
        for i, shape in enumerate(self.shapes):
            shape.matrix = place(20 + 60 * i, 30, 40, 60)

    def set(self, key, value):
        """What a row of the step's settings does."""
        self.editor.history_manager.execute(
            ChangePropertyCommand(
                target=self.step,
                property_name=key,
                new_value=value,
                setter_method_name=f"set_{key}",
                name=key,
            )
        )

    async def powers(self) -> set[int]:
        """The maximum powers of the job a Start sends, in percent."""
        ops = await sent_ops(self.editor.pipeline)
        # An engraving's rows carry their power per sample.
        if not ops.indices_of(CommandType.LINE_TO) and not ops.indices_of(
            CommandType.SCAN_LINE
        ):
            raise RuntimeError("the job cuts nothing")
        blob = build_rd_bytes(ops, self.machine, self.doc)
        return {
            round((c[-2] << 7 | c[-1]) / 16383 * 100)
            for c in commands(blob)
            if c[0] == 0xC6 and c[1] in (0x02, 0x32)
        }


async def _start(task_mgr, context, monkeypatch, kind):
    gate = EditDuringBuild(monkeypatch, task_mgr)
    bench = Bench(task_mgr, context, kind)
    bench.set("power", 0.80)
    if await bench.powers() != {80}:
        raise RuntimeError("the job does not start out at 80 %")
    return gate, bench


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["ContourStep", "EngraveStep"])
async def test_a_power_set_during_the_build_reaches_the_job(
    kind, task_mgr, context_initializer, monkeypatch
):
    """
    The student resizes the shapes, and sets the power to 35 % while
    that is still being worked out. The builder read the old power for
    the first shape, then files what it made under the new one, so
    every later job finds the old cut under the new settings.
    """
    gate, bench = await _start(
        task_mgr, context_initializer, monkeypatch, kind
    )
    gate.after = lambda: bench.set("power", 0.35)
    bench.resize_shapes()
    sent = await bench.powers()
    if gate.ran != 1 or bench.step.power != 0.35:
        raise RuntimeError("the edit did not run during a build")
    assert sent == {35}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["ContourStep", "EngraveStep"])
async def test_a_power_changed_back_during_the_build_is_not_in_the_job(
    kind, task_mgr, context_initializer, monkeypatch
):
    """The same with a change taken back, both during one build."""
    gate, bench = await _start(
        task_mgr, context_initializer, monkeypatch, kind
    )
    gate.before = lambda: bench.set("power", 0.35)
    gate.after = lambda: bench.set("power", 0.80)
    bench.resize_shapes()
    sent = await bench.powers()
    if gate.ran != 2 or bench.step.power != 0.80:
        raise RuntimeError("the edits did not run during a build")
    assert sent == {80}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["ContourStep", "EngraveStep"])
async def test_a_power_set_after_the_build_reaches_the_job(
    kind, task_mgr, context_initializer
):
    """The same edits one after the other: the check above is sound."""
    bench = Bench(task_mgr, context_initializer, kind)
    bench.set("power", 0.80)
    assert await bench.powers() == {80}
    bench.resize_shapes()
    assert await bench.powers() == {80}
    bench.set("power", 0.35)
    assert await bench.powers() == {35}
