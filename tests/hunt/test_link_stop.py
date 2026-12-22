"""
Stop, and what may reach the machine around a job (MOTION_AUDIT.md:
"Any motion the app starts, the app can stop"; "Input during motion is
ignored"; "No traffic but the job while it runs"). A real MachineCmd
and a real RuidaDriver, with a controller stand-in below the client.
"""

import asyncio
import threading
from unittest.mock import MagicMock

import pytest
import pytest_asyncio
from link_fakes import (
    HOME_XY,
    MOTION,
    RAPID,
    READ_X,
    STATUS,
    STOP,
    rapid_target,
    running_rig,
    until,
)

from swiftcut.machine.driver.driver import Axis
from swiftcut.machine.driver.ruida import ruida_driver


@pytest_asyncio.fixture
async def rig(lite_context, task_mgr, machine, monkeypatch):
    async with running_rig(
        lite_context, task_mgr, machine, monkeypatch
    ) as rig:
        yield rig


def motion(commands: list[bytes]) -> list[bytes]:
    return [c for c in commands if c.startswith(MOTION)]


# Stop while the job is still being prepared.


@pytest.mark.asyncio
async def test_a_stop_while_the_job_is_prepared_cuts_nothing(rig):
    """
    Start, then Stop while the pipeline is still at work: nothing may
    move or be sent afterwards. The scales and Crawford's start already
    keep this rule (MOT-02's latch); a plain Start is the same press.
    """
    preparing, release = threading.Event(), threading.Event()

    async def slow_pipeline():
        preparing.set()
        while not release.is_set():
            await asyncio.sleep(0.005)
        return MagicMock()

    rig.pipeline.generate_job_artifact_async = slow_pipeline
    rig.cmd.run_send_job(rig.machine)
    await until(preparing.is_set)
    rig.cmd.cancel_job(rig.machine)
    await until(lambda: STOP in rig.fake.sent)
    release.set()
    await asyncio.sleep(0.5)
    after = rig.fake.after(STOP)
    rig.fake.finish_job()

    assert [c for c in after if rig.fake.is_chunk(c)] == []
    assert motion(after) == []


@pytest.mark.asyncio
async def test_a_stop_while_the_job_is_encoded_moves_nothing(rig, monkeypatch):
    """
    The driver encodes the job on the task loop itself, so a Stop
    pressed meanwhile only gets its turn once the start-corner move is
    under way. Stop was pressed before anything was sent, so nothing
    may move at all.
    """
    encoding, release = threading.Event(), threading.Event()
    build = ruida_driver.build_rd_bytes

    def slow_build(ops, machine, doc):
        encoding.set()
        assert release.wait(5)
        return build(ops, machine, doc)

    monkeypatch.setattr(ruida_driver, "build_rd_bytes", slow_build)
    rig.cmd.run_send_job(rig.machine)
    await until(encoding.is_set)
    rig.cmd.cancel_job(rig.machine)
    # Its turn comes during the encoding, not after it.
    await until(lambda: STOP in rig.fake.sent, timeout=3, what="the Stop")
    release.set()
    await rig.idle()

    assert rig.fake.chunks() == []
    assert motion(rig.fake.sent) == []


@pytest.mark.asyncio
async def test_a_stop_while_the_start_corner_reads_the_head(rig):
    """
    The head's position is not cached right after a job, a home or a
    reconnect, so the corner move reads it first. A Stop pressed
    during that read must be the last thing that concerns the head.
    """
    rig.driver._last_known_pos = None
    rig.fake.hold(READ_X)
    rig.cmd.run_send_job(rig.machine)
    await until(lambda: rig.fake.held)
    rig.cmd.cancel_job(rig.machine)
    await until(lambda: STOP in rig.fake.sent)
    rig.fake.release()
    await rig.idle()

    assert rig.fake.chunks() == []
    assert motion(rig.fake.after(STOP)) == []


@pytest.mark.asyncio
async def test_a_stop_while_a_step_jog_reads_the_head(rig):
    """The same, for one click of a jog arrow."""
    rig.driver._last_known_pos = None
    rig.fake.hold(READ_X)
    rig.cmd.jog(rig.machine, {Axis.X: 50.0}, 6000)
    await until(lambda: rig.fake.held)
    rig.cmd.cancel_job(rig.machine)
    await until(lambda: STOP in rig.fake.sent)
    rig.fake.release()
    await rig.idle()

    assert motion(rig.fake.after(STOP)) == []


# What else the panel can send while a job or a trace runs.


@pytest.mark.asyncio
async def test_home_during_a_job_sends_nothing(rig):
    """
    A running job owns the head and the wire (MOTION_AUDIT.md: a job
    holds the busy interlock "for its whole upload and run"; "no
    traffic but the job while it runs"). The jog, the scales and Focus
    Z are ignored then, and the menu's own Home is disabled.
    """
    await rig.start_and_run()
    before = len(rig.fake.sent)
    rig.cmd.home(rig.machine)
    await asyncio.sleep(0.2)
    during = rig.fake.sent[before:]
    rig.fake.finish_job()

    assert HOME_XY not in during
    assert set(during) == {STATUS}


@pytest.mark.asyncio
async def test_home_during_go_scale_sends_nothing(rig):
    """Go Scale holds the same interlock for the whole trace."""
    rig.fake.travelling = True
    rig.cmd.run_go_scale(rig.machine, 6000)
    await until(lambda: motion(rig.fake.sent), what="the first corner")
    rig.cmd.home(rig.machine)
    await asyncio.sleep(0.2)
    sent = list(rig.fake.sent)
    rig.cmd.cancel_job(rig.machine)

    assert HOME_XY not in sent


@pytest.mark.asyncio
async def test_move_to_during_a_job_sends_nothing(rig):
    """The bottom panel's Move To buttons, pressed while a job runs."""
    await rig.start_and_run()
    before = len(rig.fake.sent)
    rig.cmd.move_to(rig.machine, 10.0, 10.0)
    await asyncio.sleep(0.2)
    during = rig.fake.sent[before:]
    rig.fake.finish_job()

    assert motion(during) == []
    assert set(during) == {STATUS}


@pytest.mark.asyncio
async def test_a_start_during_a_move_to_is_not_cut_on_the_way(rig):
    """
    Move To, then Start while the head is still travelling. A job is
    anchored at the head, so it must start from where Move To was
    sent, or be refused as it is during a jog ("the machine is busy");
    not from wherever the head happened to be passing.
    """
    await rig.connect()
    goal, passing = (1_000_000, 600_000), (800_000, 450_000)
    rig.fake.travelling = True
    rig.cmd.move_to(rig.machine, goal[0] / 1000, goal[1] / 1000)
    await until(lambda: rig.fake.target == list(goal))
    rig.fake.position = list(passing)
    # The background poll reads the head on its way.
    await until(lambda: rig.driver._last_known_pos == passing)
    rig.fake.travelling = False
    rig.cmd.run_send_job(rig.machine)
    await asyncio.sleep(0.5)
    sent = [rapid_target(c) for c in rig.fake.sent if c.startswith(RAPID)]
    rig.fake.finish_job()

    # The lab's start corner puts the head one job width toward -X.
    assert sent in ([goal], [goal, (goal[0] - 20_000, goal[1])])


@pytest.mark.asyncio
async def test_a_second_move_to_leaves_the_first_one_guarded(rig):
    """
    Two presses while the head travels: the second is ignored, and
    neither frees the interlock before the head has arrived.
    """
    rig.fake.travelling = True
    rig.cmd.move_to(rig.machine, 1000.0, 600.0)
    await until(lambda: motion(rig.fake.sent))
    rig.cmd.move_to(rig.machine, 10.0, 10.0)
    await asyncio.sleep(0.1)

    assert rig.driver._jog_busy
    assert len(motion(rig.fake.sent)) == 1

    rig.fake.arrive()
    await rig.idle()
    assert not rig.driver._jog_busy


# Passing: what Stop already does right, wherever the job is.


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["corner move", "quiet gap", "running"])
async def test_after_a_stop_nothing_moves_and_the_next_start_works(rig, phase):
    """
    Stop while the head travels to the start corner, in the quiet gap
    before the first chunk, and while the job runs: one D8 01, no
    motion and no job data after it, and the next Start cuts.
    """
    rig.fake.travelling = phase == "corner move"
    rig.cmd.run_send_job(rig.machine)
    if phase == "corner move":
        await until(lambda: motion(rig.fake.sent))
    elif phase == "quiet gap":
        await until(lambda: rig.driver._job_running)
    else:
        await until(rig.fake.chunks)
    rig.cmd.cancel_job(rig.machine)
    await rig.idle()
    after = rig.fake.after(STOP)

    assert rig.fake.sent.count(STOP) == 1
    assert motion(after) == []
    assert [c for c in after if rig.fake.is_chunk(c)] == []
    assert len(rig.fake.chunks()) == (1 if phase == "running" else 0)
    assert not rig.cmd.is_job_running
    assert not rig.driver._job_running
    assert not rig.driver._jog_busy

    rig.fake.arrive()
    rig.fake.position = [500_000, 400_000]
    rig.driver._last_known_pos = (500_000, 400_000)
    rig.fake.sent.clear()
    await rig.start_and_run()
    assert len(rig.fake.chunks()) == 1
    assert STOP not in rig.fake.sent
