"""
Quitting while the job is being worked out.

The window is gone, so the process must go too: while it lives it holds
the port that tells a second launch "SwiftCut is already running", and
that launch exits without a word.
"""

import asyncio
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import pytest
from pipeline_harness import (
    F_SHAPE,
    add_shape,
    add_step,
    empty_doc,
    lab_machine,
    place,
)

from swiftcut.doceditor.editor import DocEditor
from swiftcut.pipeline.intent_controller import IntentController

ROOT = Path(__file__).resolve().parents[2]
SHAPES = 200


@pytest.mark.asyncio
async def test_quitting_stops_the_job_being_worked_out(
    task_mgr, context_initializer, monkeypatch, zero_debounce_delay
):
    """
    Quit cleans up the editor after its first shape of 200 is done. The
    shapes in hand may finish (one per core); the rest must not be
    started, for nobody is left to see them.
    """
    first_done, quit_done = threading.Event(), threading.Event()
    finished = []
    original = IntentController._on_completed

    def on_completed(controller, node):
        if node.error is None and node.key.startswith("workpiece:"):
            finished.append(node.key)
            first_done.set()
            quit_done.wait(10)
        original(controller, node)

    monkeypatch.setattr(IntentController, "_on_completed", on_completed)
    lab_machine(context_initializer, "ilab-614")
    doc = empty_doc()
    editor = DocEditor(task_mgr, context_initializer, doc=doc)
    for i in range(SHAPES):
        at = place(5 + i % 40 * 12, 5 + i // 40 * 14, 10, 12)
        add_shape(doc.active_layer, F_SHAPE, at)
    add_step(context_initializer, doc.active_layer)
    while not first_done.is_set():
        await asyncio.sleep(0.01)
    in_hand = len(finished)

    editor.cleanup()
    quit_done.set()
    while task_mgr.has_tasks():
        await asyncio.sleep(0.01)

    after = len(finished) - in_hand
    assert after <= SHAPES / 2, (
        f"{after} of {SHAPES} shapes were worked out after the quit"
    )


# The real builder and the real task manager. The shapes are stand-ins,
# and so is the task that takes a moment to end: in the app that is a
# USB port still opening (ruida_usb_transport.connect waits for it).
QUIT = """
    import asyncio, threading, time
    from swiftcut.pipeline.intent_builder import IntentBuilder
    from swiftcut.shared.tasker.manager import TaskManager

    class Step:
        uid = "step"
        def is_position_sensitive(self):
            return False

    class Shape:
        uid = "shape"

    class Builder(IntentBuilder):
        def _wp_stage(self, step, wp):
            time.sleep(0.6)
        def _compute_token(self, *args):
            return 1
        def _make_request(self, *args, **kwargs):
            pass

    quitting = threading.Event()

    async def port_still_opening(context):
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            quitting.set()
            await asyncio.sleep(0.3)
            raise

    def build():
        quitting.wait({wait})
        builder = Builder(machine=None, loop=manager.loop)
        builder._build_workpiece_nodes(Step(), [Shape(), Shape()], [])

    manager = TaskManager(lambda f, *a, **k: f(*a, **k))
    manager.add_coroutine(port_still_opening)
    manager.run_thread(build, key="intent-rebuild")
    time.sleep(0.2)
    manager.shutdown()
    print("quit", flush=True)
"""


def _quit_and_exit(wait: float) -> str:
    """Whether a process that quits like this ends within 15 s."""
    code = textwrap.dedent(QUIT.replace("{wait}", str(wait)))
    process = subprocess.Popen(
        [sys.executable, "-c", code],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        output, _ = process.communicate(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        output, _ = process.communicate()
        assert "quit" in output, output
        return "still running"
    assert "quit" in output, output
    return "ended"


def test_the_process_ends_after_a_quit_between_two_steps():
    """
    The builder hands each step's shapes to the task loop and waits for
    the answer without a limit. A loop that is closing takes them and
    never answers: the thread waits for ever, and Python waits for the
    thread. Seen without any gate in 2 of 400 quits (30 steps).
    """
    assert _quit_and_exit(wait=30) == "ended"


def test_the_process_ends_after_a_quit_during_a_step():
    """The usual case: the wait is cancelled with the loop's tasks."""
    assert _quit_and_exit(wait=0) == "ended"
