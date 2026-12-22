"""The jobs MachineCmd builds itself, and its bed check, against what
the encoder and the controller do with the same ops."""

import asyncio
from unittest.mock import MagicMock

import pytest
from blinker import Signal
from encoder_production import (
    ClientSpy,
    bundled_machine,
    document,
    job_ops,
)
from encoder_rd_decode import read_job, split, unswizzle
from raygeo.ops import Ops

from swiftcut.core.doc import Doc
from swiftcut.machine.cmd import MachineCmd
from swiftcut.machine.driver.driver import DeviceState
from swiftcut.machine.models.machine import StartCorner
from swiftcut.pipeline.artifact import JobArtifact

HEAD_UM = (500_000, 400_000)


@pytest.fixture(params=["ilab-614", "ilab-626"])
def machine(request, context_initializer):
    return bundled_machine(context_initializer, request.param)


def _cmd(doc=None) -> MachineCmd:
    editor = MagicMock()
    editor.doc = doc or Doc()
    editor.notification_requested = Signal()
    return MachineCmd(editor)


def _artifact(ops: Ops) -> JobArtifact:
    return JobArtifact(ops=ops, distance=ops.distance(), generation_id=1)


@pytest.fixture
def spy(machine):
    """The machine's own driver with a client that goes nowhere."""
    driver = machine.driver
    client = ClientSpy(HEAD_UM)
    driver._client = client
    yield client
    driver._client = None


@pytest.mark.xfail(
    strict=True,
    reason="the Frame ops carry no job or layer start, so the encoder "
    "sends bare moves and cuts with no job header",
)
@pytest.mark.asyncio
async def test_frame_sends_a_whole_job(machine, spy, context_initializer):
    """Machine > Frame, once Frame Power is set above its default 0.

    What makes a job is the reference file's: D8 12 and F0 first, the
    bounds and a part table before the body, coordinates from 0,0.
    """
    machine.get_default_laser_head().set_frame_power(0.1)
    doc = document(context_initializer, ("ContourStep", {}))
    ops = job_ops(doc, machine)
    await asyncio.wait_for(
        _cmd(doc)._run_frame_action(_artifact(ops), machine, None), 20
    )
    (blob,) = spy.blobs
    commands = split(unswizzle(blob))
    assert commands[0] == b"\xd8\x12"
    job = read_job(blob)
    assert len(job.parts) >= 1
    xs, ys = [c.x for c in job.cuts], [c.y for c in job.cuts]
    assert (min(xs), min(ys)) == (0, 0)
    assert (max(xs), max(ys)) == pytest.approx((49_000, 30_000), abs=200)
    assert {c.max_power for c in job.cuts} == {1638}


def _raster(down: bool, speed: int) -> Ops:
    """A 40 mm long, 10 mm wide engraving, rows across or down."""
    ops = Ops()
    ops.job_start()
    ops.layer_start("L")
    ops.set_power(0.2)
    ops.set_feed_rate(speed)
    for n in range(11):
        if down:
            ops.move_to(n, 0.0, 0.0)
            ops.scan_to(n, 40.0, 0.0, bytearray([255] * 40))
        else:
            ops.move_to(0.0, n, 0.0)
            ops.scan_to(40.0, n, 0.0, bytearray([255] * 40))
    ops.layer_end("L")
    ops.job_end()
    return ops


def _warnings(ops: Ops, machine, head_mm) -> list[str]:
    machine.set_start_corner(StartCorner.TOP_RIGHT)  # no pre-move
    machine.set_device_state(DeviceState(machine_pos=(*head_mm, 0.0)))
    cmd = _cmd()
    seen: list[str] = []

    def keep(sender, message="", **kwargs):
        seen.append(message)

    cmd._editor.notification_requested.connect(keep)
    cmd._warn_if_job_overruns_bed(ops, machine)
    return seen


# 12000 mm/min = 200 mm/s: 200^2 / (2 * 1000 mm/s2) = 20 mm of run-up.
# The jobs start 10 mm from a bed edge.
def test_a_run_up_across_past_the_edge_is_warned_about(machine):
    ops = _raster(False, 12_000)
    assert len(_warnings(ops, machine, (10.0, 300.0))) == 1
    assert _warnings(ops, machine, (300.0, 10.0)) == []


@pytest.mark.xfail(
    strict=True,
    reason="_job_motion_extent adds the raster run-up to X whatever way "
    "the rows run",
)
def test_a_run_up_down_the_bed_past_the_edge_is_warned_about(machine):
    """Scan angle 90, or the second half of a cross hatch."""
    ops = _raster(True, 12_000)
    assert len(_warnings(ops, machine, (300.0, 10.0))) == 1


@pytest.mark.xfail(
    strict=True,
    reason="_job_motion_extent adds the raster run-up to X whatever way "
    "the rows run",
)
def test_a_run_up_down_the_bed_is_no_overrun_sideways(machine):
    ops = _raster(True, 12_000)
    assert _warnings(ops, machine, (10.0, 300.0)) == []
