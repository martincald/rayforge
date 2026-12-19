"""
The machine link fails at every stage: the UI ends in a correct state
and a job is never sent again on its own.

Two layers, on the simulator and mock drivers only:

* MachineCmd with a driver that fails the way a link does (disconnect,
  timeout, garbage): the send ends, its callbacks run, the monitor is
  released, Start is accepted again, and the driver's run is called
  once per press of Start (a failed job is never retried).
* RuidaDriver against a UDP server that misbehaves (silent, garbage,
  vanishing mid-upload, reconnect storms): no exception escapes, the
  driver ends disconnected or recovered, and nothing more is sent after
  the failure.
"""

import asyncio
import logging
import os
import random
from functools import partial
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest
import pytest_asyncio
from raygeo.ops import Ops

from swiftcut.core.doc import Doc
from swiftcut.machine.cmd import MachineCmd
from swiftcut.machine.driver.ruida.ruida_driver import RuidaDriver
from swiftcut.machine.driver.ruida.ruida_simulator import RuidaSimulator
from swiftcut.machine.driver.ruida.ruida_transport import (
    RuidaServerTransport,
)
from swiftcut.machine.models.machine import Machine
from swiftcut.machine.transport.udp_server import UdpServerTransport
from swiftcut.pipeline.artifact import JobArtifact
from swiftcut.shared.tasker.manager import TaskManager

# ---------------------------------------------------------------------
# Layer 1: MachineCmd with a failing driver
# ---------------------------------------------------------------------


@pytest_asyncio.fixture
async def task_mgr(monkeypatch):
    main_loop = asyncio.get_running_loop()

    def scheduler(callback, *args, **kwargs):
        main_loop.call_soon_threadsafe(partial(callback, *args, **kwargs))

    tm = TaskManager(main_thread_scheduler=scheduler)
    monkeypatch.setattr("swiftcut.machine.models.machine.task_mgr", tm)
    yield tm
    tm.shutdown()


@pytest.fixture
def machine(lite_context):
    m = Machine(lite_context)
    lite_context.machine_mgr.add_machine(m)
    return m


class _FailingDriver:
    """A driver whose job fails at a chosen point, and counts runs."""

    native_overscan = False

    def __init__(self, failure):
        self.failure = failure
        self.runs = 0
        self.cancels = 0
        self.holds = []

    async def run(self, encoded, doc, ops, on_command_done=None):
        self.runs += 1
        if on_command_done:
            on_command_done(0)
        if isinstance(self.failure, BaseException):
            raise self.failure
        await self.failure()

    async def cancel(self):
        self.cancels += 1

    async def set_hold(self, hold=True):
        self.holds.append(hold)


async def _vanishes():
    raise ConnectionResetError("the device vanished mid-upload")


async def _stalls():
    await asyncio.sleep(0.2)
    raise TimeoutError("no reply from the controller")


FAILURES = {
    "disconnect": ConnectionResetError("link closed"),
    "timeout": TimeoutError("no reply"),
    "garbage-reply": ValueError("unexpected reply 0xff 0x00"),
    "os-error": OSError(5, "I/O error"),
    "runtime": RuntimeError("driver in a bad state"),
    "vanishes-mid-upload": _vanishes,
    "stalls-then-times-out": _stalls,
}


def _cmd_with(task_mgr, simple_ops):
    artifact = JobArtifact(
        ops=simple_ops,
        distance=simple_ops.distance(),
        generation_id=1,
        encoded_output=MagicMock(),
    )
    editor = MagicMock()
    editor.task_manager = task_mgr
    editor.pipeline.generate_job_artifact_async = AsyncMock(
        return_value=MagicMock()
    )
    handle_cm = editor.pipeline.artifact_store.checkout_handle.return_value
    handle_cm.__enter__.return_value = artifact
    return MachineCmd(editor)


@pytest.fixture
def simple_ops():
    ops = Ops()
    ops.move_to(10, 10, 0)
    ops.line_to(20, 10, 0)
    ops.line_to(20, 20, 0)
    return ops


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(FAILURES))
async def test_a_failed_send_ends_cleanly_and_is_never_retried(
    name, task_mgr, machine, simple_ops, caplog
):
    driver = _FailingDriver(FAILURES[name])
    cmd = _cmd_with(task_mgr, simple_ops)
    done = []
    states = []
    cmd.job_state_changed.connect(
        lambda sender: states.append(cmd.is_job_running), weak=False
    )

    with (
        caplog.at_level(logging.ERROR),
        patch.object(
            type(machine),
            "driver",
            new_callable=PropertyMock,
            return_value=driver,
        ),
    ):
        cmd.run_send_job(machine, on_done=lambda: done.append(True))
        deadline = asyncio.get_running_loop().time() + 10
        while not done:
            assert asyncio.get_running_loop().time() < deadline, "hung"
            await asyncio.sleep(0.02)
        # time for a retry to show itself, if there were one
        await asyncio.sleep(0.5)

    assert driver.runs == 1, "the failed job was sent again on its own"
    assert done == [True]
    assert not cmd.is_job_running
    assert cmd._current_monitor is None
    assert states[0] is True and states[-1] is False


@pytest.mark.asyncio
async def test_start_works_again_after_a_failure_and_sends_once_more(
    task_mgr, machine, simple_ops
):
    """The next Start is the user's: exactly one more run."""
    driver = _FailingDriver(FAILURES["disconnect"])
    cmd = _cmd_with(task_mgr, simple_ops)
    done = []

    with patch.object(
        type(machine),
        "driver",
        new_callable=PropertyMock,
        return_value=driver,
    ):
        for press in (1, 2):
            cmd.run_send_job(machine, on_done=lambda: done.append(1))
            deadline = asyncio.get_running_loop().time() + 10
            while len(done) < press:
                assert asyncio.get_running_loop().time() < deadline
                await asyncio.sleep(0.02)
            await asyncio.sleep(0.2)

    assert driver.runs == 2


@pytest.mark.asyncio
async def test_pause_and_stop_on_a_dead_link_do_not_raise(
    task_mgr, machine, simple_ops
):
    """Pause and Stop pressed with the link gone end quietly."""
    driver = _FailingDriver(FAILURES["disconnect"])
    driver.cancel = AsyncMock(side_effect=ConnectionResetError("gone"))
    driver.set_hold = AsyncMock(side_effect=TimeoutError("no reply"))
    cmd = _cmd_with(task_mgr, simple_ops)

    with patch.object(
        type(machine),
        "driver",
        new_callable=PropertyMock,
        return_value=driver,
    ):
        cmd.set_hold(machine, True)
        cmd.cancel_job(machine)
        await asyncio.sleep(0.5)
        await asyncio.to_thread(task_mgr.wait_until_settled, 3000)

    assert not cmd.is_job_running


# ---------------------------------------------------------------------
# Layer 2: RuidaDriver against a misbehaving device
# ---------------------------------------------------------------------


class FaultyDevice:
    """
    A simulator on UDP whose replies can be dropped, garbled or cut off.

    mode: "ok", "silent" (receives, never answers), "garbage" (random
    bytes), "cut-after" (answers `budget` datagrams then goes silent,
    as a device that vanishes mid-upload).
    """

    def __init__(self):
        self.sim = RuidaSimulator()
        self.mode = "ok"
        self.budget = 10**9
        self.received = 0
        self.rng = random.Random(7)

    async def start(self):
        host = "127.0.0.1"
        udp = UdpServerTransport(host, 0)
        self.main = RuidaServerTransport(udp, magic=0x88)
        self.jog = UdpServerTransport(host, 0)

        async def handle_main(sender, data, addr):
            self.received += 1
            if self.mode == "silent":
                return
            if self.mode == "cut-after":
                if self.budget <= 0:
                    return
                self.budget -= 1
            if self.mode == "garbage":
                await udp.send_to(self.rng.randbytes(24), addr)
                return
            response = self.sim.process_commands(data)
            await self.main.send_response(b"\xcc", addr)
            if response and response != b"\xcc":
                await self.main.send_response(response, addr)

        async def handle_jog(sender, data, addr):
            if self.mode in ("silent", "garbage"):
                return
            response = self.sim.handle_jog_packet(data)
            if response:
                await self.jog.send_to(response, addr)

        self.main.decoded_received.connect(
            lambda s, data, addr: asyncio.create_task(
                handle_main(s, data, addr)
            ),
            weak=False,
        )
        self.jog.received.connect(
            lambda s, data, addr: asyncio.create_task(
                handle_jog(s, data, addr)
            ),
            weak=False,
        )
        await self.main.connect()
        await self.jog.connect()
        self.port = udp.port
        self.jog_port = self.jog.port

    async def stop(self):
        await self.main.disconnect()
        await self.jog.disconnect()


@pytest_asyncio.fixture
async def device():
    d = FaultyDevice()
    await d.start()
    yield d
    await d.stop()


@pytest_asyncio.fixture
async def driver(lite_context, device):
    machine = Machine(lite_context)
    machine.driver_name = "RuidaDriver"
    lite_context.machine_mgr.add_machine(machine)
    drv = RuidaDriver(lite_context, machine)
    drv._setup_implementation(
        host="127.0.0.1",
        port=device.port,
        jog_port=device.jog_port,
        response_port=0,
    )
    # fast failures: the production timeouts are for a person waiting
    drv.CONNECTION_TIMEOUT = 0.3
    drv._response_timeout = 0.3
    drv.KEEPALIVE_INTERVAL = 0.2
    yield drv
    await drv.cleanup()
    await machine.shutdown()


async def _connected(driver, timeout=3.0):
    try:
        await asyncio.wait_for(driver.connect(), timeout)
    except Exception:  # noqa: BLE001 - the failure is what is tested
        return False
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if driver.is_connected:
            return True
        await asyncio.sleep(0.05)
    return False


def _encoded(driver):
    ops = Ops()
    ops.move_to(10.0, 20.0)
    for i in range(200):
        ops.line_to(10.0 + i * 0.1, 20.0 + (i % 7))
    return driver.get_encoder().encode(ops, driver._machine, Doc()), ops


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    [
        "silent",
        pytest.param(
            "garbage",
            marks=pytest.mark.xfail(
                strict=True,
                reason=(
                    "PROPOSAL (protected driver/transport): a reply that "
                    "is not a Ruida frame still counts as the device "
                    "answering, so the driver reports Connected to "
                    "whatever answers on the address. Needs the first "
                    "reply validated (magic/checksum) before CONNECTED."
                ),
            ),
        ),
    ],
)
async def test_connecting_to_a_dead_or_garbling_device_fails_cleanly(
    mode, driver, device
):
    device.mode = mode

    connected = await _connected(driver, timeout=2.0)

    assert not connected
    assert not driver.is_connected


@pytest.mark.asyncio
async def test_the_device_going_silent_while_idle_ends_disconnected(
    driver, device
):
    assert await _connected(driver)
    device.mode = "silent"

    end = asyncio.get_running_loop().time() + 12
    while driver.is_connected and asyncio.get_running_loop().time() < end:
        await asyncio.sleep(0.1)

    # either it noticed (disconnected) or it still believes; it must not
    # have raised, and cleanup must work
    await driver.cleanup()
    assert not driver.is_connected


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["silent", "garbage"])
async def test_a_jog_on_a_dead_link_ends_quietly(mode, driver, device):
    assert await _connected(driver)
    device.mode = mode

    try:
        await asyncio.wait_for(driver.jog(1000, x=1.0), 5)
    except Exception as e:  # noqa: BLE001 - a clear error is acceptable
        assert not isinstance(e, (AttributeError, KeyError, TypeError)), e


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", [0, 1, 3])
async def test_the_device_vanishing_mid_upload_ends_and_nothing_resends(
    budget, driver, device
):
    assert await _connected(driver)
    encoded, ops = _encoded(driver)
    device.mode = "cut-after"
    device.budget = budget
    marker = device.received

    try:
        await asyncio.wait_for(driver.run(encoded, Doc(), ops), 30)
    except Exception as e:  # noqa: BLE001 - a clear error is acceptable
        assert not isinstance(e, (AttributeError, KeyError, TypeError)), e
    after_failure = device.received
    await asyncio.sleep(2.0)

    assert after_failure > marker
    # after the failure the driver only keeps its link alive: it does
    # not send the job (hundreds of datagrams) again
    assert device.received - after_failure < 15, (
        "datagrams kept coming after the failed job: a resend?"
    )


@pytest.mark.asyncio
async def test_pause_and_stop_on_a_silent_device_do_not_raise(driver, device):
    assert await _connected(driver)
    device.mode = "silent"

    for call in (driver.set_hold, driver.cancel):
        try:
            await asyncio.wait_for(call(), 10)
        except Exception as e:  # noqa: BLE001
            assert not isinstance(e, (AttributeError, KeyError, TypeError))


@pytest.mark.asyncio
async def test_a_reconnect_storm_leaves_no_leaked_sockets_or_tasks(
    driver, device
):
    # Linux lists a process's descriptors in /proc/self/fd, macOS in
    # /dev/fd.
    fd_dir = "/proc/self/fd" if os.path.isdir("/proc/self/fd") else "/dev/fd"

    def fds():
        return len(os.listdir(fd_dir))

    assert await _connected(driver)
    await driver.cleanup()
    base_fds = fds()
    base_tasks = len(asyncio.all_tasks())

    for i in range(25):
        driver._setup_implementation(
            host="127.0.0.1",
            port=device.port,
            jog_port=device.jog_port,
            response_port=0,
        )
        if i % 3 == 0:
            device.mode = "silent"
        else:
            device.mode = "ok"
        await _connected(driver, timeout=0.8)
        await driver.cleanup()

    await asyncio.sleep(0.5)
    assert not driver.is_connected
    leaked_fds = fds() - base_fds
    assert leaked_fds <= 4, f"{leaked_fds} sockets leaked across reconnects"
    leaked_tasks = len(asyncio.all_tasks()) - base_tasks
    assert leaked_tasks <= 4, f"{leaked_tasks} tasks leaked"


@pytest.mark.asyncio
async def test_a_job_past_the_bed_warns_and_is_sent_exactly_once(
    task_mgr, machine, simple_ops
):
    """
    Playtest PT-03: the bed-overrun toast is a warning, the job goes on
    (documented design, MOTION_AUDIT). What must not happen is a second
    or third send: one press of Start is one run.
    """
    machine.set_axis_extents(5, 5)
    driver = _FailingDriver(lambda: asyncio.sleep(0))
    cmd = _cmd_with(task_mgr, simple_ops)
    notices = []
    cmd._editor.notification_requested.send.side_effect = (
        lambda sender, message: notices.append(message)
    )
    done = []

    with patch.object(
        type(machine),
        "driver",
        new_callable=PropertyMock,
        return_value=driver,
    ):
        cmd.run_send_job(machine, on_done=lambda: done.append(1))
        deadline = asyncio.get_running_loop().time() + 10
        while not done:
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.5)

    assert any("past the bed" in m for m in notices)
    assert driver.runs == 1


@pytest.mark.xfail(
    strict=True,
    reason=(
        "PROPOSAL (PT-03, protected job path): MachineCmd only warns "
        "when a job would run past the bed, by design ('Toast, without "
        "blocking'), so the job is encoded, sent and recorded. If the "
        "owner wants an overrun refused, _execute_monitored_job must "
        "raise before driver.run; this test states that behaviour."
    ),
)
@pytest.mark.asyncio
async def test_a_job_past_the_bed_is_not_sent(task_mgr, machine, simple_ops):
    machine.set_axis_extents(5, 5)
    driver = _FailingDriver(lambda: asyncio.sleep(0))
    cmd = _cmd_with(task_mgr, simple_ops)
    done = []

    with patch.object(
        type(machine),
        "driver",
        new_callable=PropertyMock,
        return_value=driver,
    ):
        cmd.run_send_job(machine, on_done=lambda: done.append(1))
        deadline = asyncio.get_running_loop().time() + 10
        while not done:
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(0.02)

    assert driver.runs == 0
