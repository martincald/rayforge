"""
A shape taken out of a drawing engraves itself, not its neighbours.

"Individual shapes" and Split give every piece a window into the
drawing it came from. What a piece engraves must be its own lines and
fills only: a neighbour in that window is either another piece, burnt
on its own, or was deleted.
"""

import asyncio

import numpy as np
import pytest
from pipeline_harness import add_step, cold_ops
from test_pipeline_warm_cache import Bench

from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.pipeline.intent_controller import CommandType

# A frame drawn as a line, with a black square in the middle.
FRAME_AND_SQUARE = b"""\
<svg width="100mm" height="60mm" viewBox="0 0 100 60"
 xmlns="http://www.w3.org/2000/svg">
<path d="M5 5 H95 V55 H5 Z" fill="none" stroke="#000" stroke-width="1"/>
<path d="M40 20 H60 V40 H40 Z" fill="#000"/></svg>"""


@pytest.fixture(autouse=True)
def _no_debounce(zero_debounce_delay):
    pass


@pytest.fixture
def bench(task_mgr, context_initializer):
    made = Bench(task_mgr, context_initializer)
    yield made
    task_mgr.wait_until_settled(5000)
    made.editor.cleanup()


async def imported(bench, tmp_path, split: bool) -> list:
    """The drawing opened from a file, with one Engrave step."""
    path = tmp_path / "drawing.svg"
    path.write_bytes(FRAME_AND_SQUARE)
    bench.editor.file.load_file_from_path(
        path, "image/svg+xml", PassthroughSpec(), split_paths=split
    )
    for _ in range(500):
        await asyncio.sleep(0.01)
        items = list(bench.layer.all_workpieces)
        if items and not bench.editor.task_manager.has_tasks():
            break
    bench.layer.workflow.set_steps([])
    add_step(bench.context, bench.layer, "EngraveStep", line_interval_mm=1.0)
    return sorted(items, key=lambda item: -item.size[0])


def burnt(bench) -> tuple[float, float]:
    """Millimetres of burnt row inside the square's place, and in all."""
    ops = cold_ops(bench.doc, bench.machine)
    bed_x, bed_y = (size / 2 for size in bench.machine.axis_extents)
    inside = total = x = 0.0
    for i in range(ops.len()):
        kind = ops.command_type(i)
        if kind not in (CommandType.MOVE_TO, CommandType.SCAN_LINE):
            continue
        end_x, y = ops.endpoint(i)[:2]
        if kind == CommandType.SCAN_LINE:
            powers = np.frombuffer(bytes(ops.scanline_data(i)), np.uint8)
            at = x + (np.arange(len(powers)) + 0.5) / len(powers) * (end_x - x)
            pixel = abs(end_x - x) / len(powers)
            total += pixel * np.count_nonzero(powers)
            if abs(y - bed_y) < 9:
                near = abs(at - bed_x) < 9
                inside += pixel * np.count_nonzero(powers[near])
        x = end_x
    return inside, total


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="a split shape engraves what else is in its window",
)
async def test_individual_shapes_burn_each_shape_once(bench, tmp_path):
    whole = await imported(bench, tmp_path, split=False)
    once, _total = burnt(bench)
    for item in whole:
        bench.layer.remove_child(item)

    pieces = await imported(bench, tmp_path, split=True)

    if len(pieces) != 2 or once < 300:
        raise RuntimeError("not the drawing this test is about")
    assert burnt(bench)[0] == pytest.approx(once, rel=0.02)


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="a split shape engraves what else is in its window",
)
async def test_a_removed_shape_is_not_engraved(bench, tmp_path):
    _frame, square = await imported(bench, tmp_path, split=True)

    bench.layer.remove_child(square)

    assert burnt(bench)[0] == 0


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="a deleted contour is still in the picture that is engraved",
)
async def test_a_deleted_contour_is_not_engraved(bench, tmp_path):
    """One shape for the whole drawing; its square deleted by a click."""
    (drawing,) = await imported(bench, tmp_path, split=False)

    bench.editor.edit.delete_contours(drawing, {1})

    assert burnt(bench)[0] == 0


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="deleting a contour forgets which paths are filled",
)
async def test_an_outline_stays_an_outline_after_a_deletion(bench, tmp_path):
    """The frame has no fill in the file, and As Drawn is chosen."""
    (drawing,) = await imported(bench, tmp_path, split=False)
    before = burnt(bench)[1]

    bench.editor.edit.delete_contours(drawing, {1})

    assert burnt(bench)[1] < before
