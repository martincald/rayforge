"""
The link lost while something runs: a controller that goes silent, a
cable pulled and put back. A real MachineCmd and a real RuidaDriver,
its connection loop included, with a controller stand-in below.
"""

import asyncio

import pytest
import pytest_asyncio
from link_fakes import (
    HEAD,
    HOME_XY,
    RAPID,
    READ_X,
    READ_Y,
    READ_Z,
    running_rig,
    until,
)

from swiftcut.machine.driver.driver import DeviceStatus


@pytest_asyncio.fixture
async def rig(lite_context, task_mgr, machine, monkeypatch):
    async with running_rig(
        lite_context, task_mgr, machine, monkeypatch
    ) as rig:
        yield rig


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason="home parks after its status wait gave up",
)
async def test_a_home_nobody_saw_end_is_not_followed_by_a_move(rig):
    """
    The controller stops answering while it is still seeking its
    switches. Whether the home ended is then unknown, and so is where
    the head is; a D9 10 is an absolute target, so none may follow
    (RuidaDriver._jog_origin: callers "must refuse to move").
    """
    rig.cmd.home(rig.machine)
    await until(lambda: HOME_XY in rig.fake.sent)
    rig.fake.mute = True
    await rig.idle()

    assert [c for c in rig.fake.after(HOME_XY) if c.startswith(RAPID)] == []


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason="a job whose end was never seen counts as finished",
)
async def test_a_job_nobody_saw_end_is_reported(rig):
    """
    MOT-10, Expected: when the controller stops answering during a
    job, "the driver gives up within a bounded time, reports the
    failure, and emits job_finished so the app can start another job".
    Giving up works; the student is told nothing.
    """
    await rig.start_and_run()
    rig.fake.mute = True
    await rig.idle()

    assert not rig.cmd.is_job_running
    assert rig.fake.job_running, "the controller is still cutting"
    assert rig.notify.called, "nothing told the user the link was lost"


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason="position polls hit a running job after a reconnect",
)
async def test_a_replugged_cable_reads_no_position_during_the_job(rig):
    """
    The cable is bumped mid-job; the controller cuts on by itself.
    Back on the link, the job-running bit is still set, and until it
    clears no position may be read: those reads "locked the
    controller up" (MOTION_AUDIT.md, "No traffic but the job while it
    runs": from the first chunk until the job-running bit clears).
    """
    await rig.connect()
    await rig.start_and_run()
    back = await rig.bump_the_cable()
    await asyncio.sleep(0.3)
    since = rig.fake.sent[back:]

    assert rig.fake.job_running, "the controller is still cutting"
    assert READ_X not in since
    assert READ_Y not in since


@pytest.mark.asyncio
@pytest.mark.xfail(strict=True, reason="a reconnect always says idle")
async def test_a_replugged_cable_does_not_call_a_running_machine_idle(rig):
    """The status register says a job runs; the app must not say idle."""
    await rig.connect()
    await rig.start_and_run()
    await rig.bump_the_cable()
    await asyncio.sleep(0.2)

    assert rig.fake.job_running, "the controller is still cutting"
    assert (
        rig.driver.state.status != DeviceStatus.IDLE or rig.cmd.is_job_running
    )


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason="Start never asks whether the controller is busy",
)
async def test_a_start_is_refused_while_the_controller_still_cuts(rig):
    """
    The same cable bump, then Start. The controller is busy with the
    first job, which the job-running bit says; a job "holds the busy
    interlock for its whole upload and run" (MOTION_AUDIT.md), so
    neither a head move nor a second job may go out.
    """
    await rig.connect()
    await rig.start_and_run()
    await rig.bump_the_cable()
    back = len(rig.fake.sent)
    rig.cmd.run_send_job(rig.machine)
    await asyncio.sleep(0.6)
    since = rig.fake.sent[back:]

    assert rig.fake.job_running, "the controller is still cutting"
    assert [c for c in since if c.startswith(RAPID)] == []
    assert [c for c in since if rig.fake.is_chunk(c)] == []


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason="a cut-off read leaves a waiter that eats the next reply",
)
async def test_a_replugged_cable_connects_once(rig, monkeypatch):
    """
    Idle machine, cable out, cable in: one connect that holds. A read
    the unplugging cut short must not take the next link's first reply.
    """
    monkeypatch.setattr(type(rig.driver), "USB_KEEPALIVE_INTERVAL", 60)
    await rig.connect()
    # Between two polls, as it nearly always is: Z is the last read.
    await until(lambda: rig.fake.sent[-1] == READ_Z)
    rig.fake.unplug()
    await until(lambda: not rig.driver.is_connected, what="the drop")
    rig.fake.plug()
    await until(lambda: rig.driver.is_connected, what="the reconnect")
    connects = rig.fake.connects
    await asyncio.sleep(1.0)

    assert rig.fake.connects == connects
    assert rig.driver.is_connected


# A Start the driver refuses.


async def _refused_start(rig) -> None:
    """Start with a head that cannot be read: the driver sends no job."""
    rig.driver._last_known_pos = None
    rig.fake.mute = True
    rig.cmd.run_send_job(rig.machine)
    await rig.idle()
    assert rig.fake.chunks() == []


@pytest.mark.asyncio
@pytest.mark.xfail(strict=True, reason="a refused Start is silent")
async def test_a_refused_start_says_so(rig):
    """A Crawford Start refused for the same reason tells the user."""
    await _refused_start(rig)

    assert rig.notify.called


@pytest.mark.asyncio
@pytest.mark.xfail(strict=True, reason="a refused Start adds machine hours")
async def test_a_refused_start_adds_no_machine_hours(rig):
    """The laser never fired, so its maintenance clock must stand."""
    hours = rig.machine.machine_hours.total_hours
    await _refused_start(rig)

    assert rig.machine.machine_hours.total_hours == hours


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason="a refused Start replaces the last job's start",
)
async def test_a_refused_start_is_not_the_last_jobs_start(rig):
    """
    "No job ran, nothing to recall" (test_a_refused_job_records_nothing
    in tests/machine/test_machine_cmd.py, for a busy driver): starting
    again from the last job's start must find the job that was cut.
    """
    rig.machine.set_last_job_start((123.0, 45.0))
    await _refused_start(rig)

    assert rig.machine.last_job_start == (123.0, 45.0)


@pytest.mark.asyncio
@pytest.mark.xfail(strict=True, reason="a refused Start is silent")
async def test_a_start_dropped_when_the_window_loses_focus_says_so(rig):
    """
    Start, then another window while the head goes to the start corner.
    Losing focus stops the head by design (MOT-04), so the job is not
    sent; but the student pressed Start and must be told.
    """
    rig.fake.travelling = True
    rig.cmd.run_send_job(rig.machine)
    await until(lambda: rig.fake.target != list(HEAD), what="the move")
    # What JogWidget does when its window is no longer the active one.
    rig.cmd.release_all_jog_keys(rig.machine)
    await rig.idle()

    assert rig.fake.chunks() == []
    assert rig.notify.called


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason="the start-corner move gets a fixed 15 s",
)
async def test_a_slow_start_corner_move_is_waited_out(rig, monkeypatch):
    """
    A 20 mm wide job at a jog speed of 1 mm/s: the head needs 20 s to
    the start corner. A step jog is given "the move's own travel time
    plus a grace period, so a slow jog over a long step is not cut
    short" (_wait_for_jog_settled); the start corner is the same move.
    Time runs 100 times faster here: the fixed 15 s limit and the head
    alike.
    """
    monkeypatch.setattr(
        type(rig.driver), "FRAME_CORNER_TIMEOUT", 0.15, raising=False
    )
    await rig.driver.set_jog_speed(60)
    rig.fake.travelling = True
    rig.cmd.run_send_job(rig.machine)
    await until(lambda: rig.fake.target != list(HEAD), what="the move")
    await asyncio.sleep(0.2)
    rig.fake.arrive()
    await asyncio.sleep(0.5)

    assert len(rig.fake.chunks()) == 1
