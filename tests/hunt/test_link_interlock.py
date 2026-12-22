"""
Stop against the motions the fixes left out: a real MachineCmd and a
real RuidaDriver, with the controller stand-in of link_fakes below the
client. The rules are MOTION_AUDIT.md's: "Any motion the app starts, the
app can stop"; a Start during an interactive motion is refused.
"""

import asyncio
import functools
import threading

import pytest
import pytest_asyncio
from link_fakes import (
    HOME_XY,
    MOTION,
    RAPID,
    READ_X,
    SPEED,
    STATUS,
    STOP,
    rapid_target,
    running_rig,
    until,
)

from swiftcut.machine.driver.ruida import ruida_driver
from swiftcut.machine.driver.ruida.ruida_driver import RuidaDriver


@pytest_asyncio.fixture
async def rig(lite_context, task_mgr, machine, monkeypatch):
    async with running_rig(
        lite_context, task_mgr, machine, monkeypatch
    ) as rig:
        yield rig


def slow_encoder(monkeypatch) -> tuple[threading.Event, threading.Event]:
    """One event for "a job is being encoded", one to let it go on."""
    encoding = threading.Event()
    go_on = threading.Event()
    build = ruida_driver.build_rd_bytes

    def slow_build(*args):
        encoding.set()
        go_on.wait(5)
        return build(*args)

    monkeypatch.setattr(ruida_driver, "build_rd_bytes", slow_build)
    return encoding, go_on


def motion(commands: list[bytes]) -> list[bytes]:
    return [c for c in commands if c.startswith(MOTION)]


@pytest.mark.asyncio
async def test_a_stop_right_after_home_is_the_last_word(rig, monkeypatch):
    """
    Home streams the travel speed first and then the D8 2A. Stop is
    pressed while that speed command is still on the wire: the homing
    must not go out behind the D8 01 (LNK-07, for Home).
    """
    on_the_wire = asyncio.Event()
    go_on = asyncio.Event()
    send = rig.fake.send_command
    loop = asyncio.get_running_loop()

    async def slow_send(command):
        if command.startswith(SPEED):
            loop.call_soon_threadsafe(on_the_wire.set)
            while not go_on.is_set():
                await asyncio.sleep(0.005)
        await send(command)

    monkeypatch.setattr(rig.fake, "send_command", slow_send)
    rig.cmd.home(rig.machine)
    await asyncio.wait_for(on_the_wire.wait(), 5)
    epoch = rig.driver._frame_epoch
    rig.cmd.cancel_job(rig.machine)
    await until(lambda: rig.driver._frame_epoch != epoch, what="the Stop")
    await asyncio.sleep(0.05)
    go_on.set()
    await until(lambda: STOP in rig.fake.sent, what="D8 01")
    await asyncio.sleep(0.3)

    assert motion(rig.fake.after(STOP)) == [], "the head homes after Stop"


@pytest.mark.asyncio
async def test_a_stopped_home_leaves_the_next_move_guarded(rig, monkeypatch):
    """
    Home, Stop, Move To, and Start while the head is on its way. The
    stopped Home still waits for its next status read; when that ends
    it must not free the interlock the Move To holds by then, or the
    Start is cut on the way (LNK-04 again).
    """
    monkeypatch.setattr(RuidaDriver, "STATUS_POLL_INTERVAL", 0.5)
    rig.cmd.home(rig.machine)
    await until(lambda: HOME_XY in rig.fake.sent, what="the homing")
    await until(lambda: STATUS in rig.fake.sent, what="its status read")
    rig.cmd.cancel_job(rig.machine)
    await until(lambda: STOP in rig.fake.sent, what="D8 01")
    await until(lambda: not rig.driver._jog_busy, what="the Stop to end")
    rig.fake.travelling = True
    rig.cmd.move_to(rig.machine, 1000.0, 600.0)
    await until(
        lambda: rig.fake.target == [1_000_000, 600_000], what="the Move To"
    )
    await asyncio.sleep(0.8)
    # The head is a third of the way, and Start is pressed.
    passing = (300_000, 200_000)
    rig.fake.position = list(passing)
    await asyncio.sleep(0.1)
    before = len(rig.fake.sent)
    rig.cmd.run_send_job(rig.machine)
    await asyncio.sleep(0.3)
    sent = [
        rapid_target(c) for c in rig.fake.sent[before:] if c.startswith(RAPID)
    ]

    assert sent == [], (
        f"Start was accepted during the Move To and drives the head to {sent}"
    )


@pytest.mark.asyncio
async def test_no_job_starts_before_the_last_stop_is_over(rig, monkeypatch):
    """
    Stop, Start, Stop, while the first Stop still waits for the head's
    position (up to 2 s an axis when a reply is lost). A Start accepted
    there lost its interlock when the first Stop ended, and the second
    Stop was taken for a double click.
    """
    client = rig.driver._client
    real = type(client)._read_memory_wait
    monkeypatch.setattr(
        client, "_read_memory_wait", functools.partial(real, client)
    )
    rig.fake.mute = True
    rig.cmd.cancel_job(rig.machine)
    await until(lambda: READ_X in rig.fake.sent, what="the first Stop's read")
    rig.fake.travelling = True
    rig.cmd.run_send_job(rig.machine)
    await asyncio.sleep(0.5)
    rig.cmd.cancel_job(rig.machine)
    await asyncio.sleep(0.1)
    rig.fake.mute = False
    rig.fake.arrive()
    await asyncio.sleep(5.0)

    assert rig.fake.chunks() == []
    assert motion(rig.fake.sent) == []
    assert not rig.driver._jog_busy


@pytest.mark.asyncio
async def test_a_start_survives_a_click_into_another_window(rig, monkeypatch):
    """
    The window that loses the focus lets go of every jog key. That is no
    Stop for a job that is being encoded, which nothing moves for yet.
    """
    encoding, go_on = slow_encoder(monkeypatch)
    rig.cmd.run_send_job(rig.machine)
    await until(encoding.is_set, what="the encoding")
    rig.cmd.release_all_jog_keys(rig.machine)
    await asyncio.sleep(0.2)
    go_on.set()
    await until(rig.fake.chunks, what="the job")
    assert STOP not in rig.fake.sent
    rig.fake.finish_job()


@pytest.mark.asyncio
async def test_a_start_does_not_outlive_its_link(rig, monkeypatch):
    """The cable comes out and goes back in while the job is encoded: the
    head may have been moved, or it is another machine."""
    encoding, go_on = slow_encoder(monkeypatch)
    rig.cmd.run_send_job(rig.machine)
    await until(encoding.is_set, what="the encoding")
    await rig.driver._disconnect_transports()
    rig.fake.plug()
    await rig.driver._client.connect()
    go_on.set()
    await asyncio.sleep(0.6)

    assert rig.fake.chunks() == []
    assert not rig.driver._jog_busy


@pytest.mark.asyncio
async def test_a_stopped_encoding_does_not_shield_the_next_move(
    rig, monkeypatch
):
    """Start, Stop, Move To, and a click into another window, while the
    stopped job is still being encoded: the move is stopped as ever."""
    encoding, go_on = slow_encoder(monkeypatch)
    rig.cmd.run_send_job(rig.machine)
    await until(encoding.is_set, what="the encoding")
    rig.cmd.cancel_job(rig.machine)
    await until(lambda: STOP in rig.fake.sent, what="the first D8 01")
    await until(lambda: not rig.driver._jog_busy, what="the Stop to end")
    rig.fake.travelling = True
    rig.cmd.move_to(rig.machine, 1000.0, 600.0)
    await until(lambda: motion(rig.fake.sent), what="the Move To")
    rig.cmd.release_all_jog_keys(rig.machine)
    await until(lambda: rig.fake.sent.count(STOP) == 2, what="its D8 01")
    go_on.set()
    await asyncio.sleep(0.3)

    assert rig.fake.chunks() == []
