"""
Stop while the app is busy.

Everything the app does off the main thread shares one pool of threads:
the pipeline puts one job per shape and step in it, and a USB write is a
job in the same queue. The red Stop button must not have to wait for the
drawing.
"""

import asyncio
import threading

import pytest
from link_fakes import STOP, until
from pipeline_harness import F_SHAPE, add_shape, add_step, empty_doc, place
from test_link_usb import link  # noqa: F401 - a fixture

from swiftcut.doceditor.editor import DocEditor
from swiftcut.pipeline.intent_builder import IntentBuilder

SHAPES = 64


@pytest.fixture
def slow_shapes(monkeypatch):
    """Every shape the pipeline works out takes until `go_on` is set."""
    go_on = threading.Event()
    started = []
    original = IntentBuilder._wp_stage

    def slow(builder, step, wp):
        started.append(wp)
        go_on.wait(30)
        return original(builder, step, wp)

    monkeypatch.setattr(IntentBuilder, "_wp_stage", slow)
    yield started, go_on
    go_on.set()


@pytest.mark.asyncio
async def test_stop_does_not_wait_for_the_drawing(
    link,  # noqa: F811
    lite_context,
    slow_shapes,
):
    """
    A job runs; meanwhile the student goes on with the next drawing,
    64 shapes to engrave. Stop must reach the laser while those are
    still being worked out ("any motion the app starts, the app can
    stop", MOTION_AUDIT.md).
    """
    started, go_on = slow_shapes
    link.cmd.run_send_job(link.machine)
    await until(link.controller.chunks, what="the upload")
    doc = empty_doc()
    editor = DocEditor(link.tasks, lite_context, doc=doc)
    try:
        for i in range(SHAPES):
            add_shape(
                doc.active_layer, F_SHAPE, place(5 + i % 16 * 12, 5, 10, 10)
            )
        add_step(lite_context, doc.active_layer, "EngraveStep")
        await until(lambda: started, what="the pipeline")
        await asyncio.sleep(0.3)

        link.cmd.cancel_job(link.machine)
        await asyncio.sleep(1.0)
        waiting = SHAPES - len(started)
        assert not go_on.is_set()
        assert STOP in link.controller.sent, (
            f"Stop is still behind {len(started)} shapes being worked out "
            f"and {waiting} more"
        )
    finally:
        go_on.set()
        editor.cleanup()
