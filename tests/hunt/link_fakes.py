"""
Stand-ins for the link tests: a Ruida controller behind the client's
transport seam, and the pieces that wire a real RuidaDriver (and a real
MachineCmd) to it. Nothing here opens a port or a socket.
"""

import asyncio
import functools
import time
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

from blinker import Signal
from raygeo.ops import Ops

from swiftcut.machine.cmd import MachineCmd
from swiftcut.machine.driver.driver import DeviceState
from swiftcut.machine.driver.ruida import ruida_client
from swiftcut.machine.driver.ruida.ruida_client import RuidaClient
from swiftcut.machine.driver.ruida.ruida_driver import RuidaDriver
from swiftcut.machine.driver.ruida.ruida_usb_transport import (
    UsbDeviceAbsentError,
)
from swiftcut.machine.driver.ruida.ruida_util import decode35, encode35
from swiftcut.machine.models.machine import Origin, StartCorner
from swiftcut.pipeline.artifact import JobArtifact
from swiftcut.pipeline.encoder.base import EncodedOutput, MachineCodeOpMap

STOP = b"\xd8\x01"
PAUSE = b"\xd8\x02"
RESUME = b"\xd8\x03"
HOME_XY = b"\xd8\x2a"
SPEED = b"\xc9\x02"
RAPID = b"\xd9\x10"
READ = b"\xda\x00"
READ_X = b"\xda\x00\x04\x21"
READ_Y = b"\xda\x00\x04\x31"
READ_Z = b"\xda\x00\x04\x41"
STATUS = b"\xda\x00\x04\x00"
# What makes the machine go somewhere, whatever the head is doing.
MOTION = (HOME_XY, RAPID)

STATUS_RUNNING, STATUS_IDLE = 21, 22

# Where the head is when a test starts, in micrometres.
HEAD = (700_000, 400_000)


class Controller:
    """
    A RuidaTransport stand-in with a controller behind it.

    Commands are logged unswizzled, in the order they were sent. A job
    chunk sets the job-running bit until finish_job(); a home sets it
    until finish_homing(); D8 01 clears both, as the documented Stop
    does. A D9 10 rapid lands at once, unless `travelling` keeps the
    head on its way until `arrive()`. `hold(prefix)` parks the reply to
    the next command that starts with prefix until `release()`.
    `unplug()` is a pulled USB cable: every send fails and the device
    is absent until `plug()`; the job goes on without the cable.
    """

    def __init__(self, position=HEAD):
        self.decoded_received = Signal()
        self.status_changed = Signal()
        self.is_connected = True
        self.sent: list[bytes] = []
        self.position = list(position)
        self.job_running = False
        self.homing = False
        self.mute = False
        self.plugged = True
        self.connects = 0
        self.travelling = False
        self.target = list(position)
        self._hold: bytes | None = None
        self._held_reply: bytes | None = None
        self.held = False
        self._loop: asyncio.AbstractEventLoop | None = None

    async def connect(self):
        self.connects += 1
        if not self.plugged:
            raise UsbDeviceAbsentError("No FTDI USB device found")
        self.is_connected = True

    async def disconnect(self):
        self.is_connected = False

    def unplug(self) -> None:
        self.plugged = False

    def plug(self) -> None:
        self.plugged = True

    def _check_link(self) -> None:
        if not self.is_connected:
            raise ConnectionError("Not connected")
        if not self.plugged:
            raise OSError(5, "Input/output error")

    async def send_command(self, command: bytes):
        self._check_link()
        # The USB backend writes in an executor thread, so every send
        # lets the loop turn; the order of what follows depends on it.
        await asyncio.get_running_loop().run_in_executor(None, int)
        self._take(command)

    async def stream_command(self, chunk: bytes, should_stop) -> bool:
        self._check_link()
        await asyncio.get_running_loop().run_in_executor(None, int)
        self._take(chunk)
        return True

    @staticmethod
    def is_chunk(command: bytes) -> bool:
        return len(command) > 20

    def chunks(self) -> list[bytes]:
        return [c for c in self.sent if self.is_chunk(c)]

    def after(self, mark: bytes) -> list[bytes]:
        """Everything sent after the first `mark`."""
        return self.sent[self.sent.index(mark) + 1 :]

    def arrive(self) -> None:
        self.travelling = False
        self.position = list(self.target)

    def finish_job(self) -> None:
        self.job_running = False

    def finish_homing(self) -> None:
        self.homing = False

    def hold(self, prefix: bytes) -> None:
        self._hold = prefix

    def release(self) -> None:
        reply, self._held_reply = self._held_reply, None
        self.held = False
        if reply is not None and self._loop is not None:
            self._loop.call_soon_threadsafe(self._emit, reply)

    def _emit(self, data: bytes) -> None:
        self.decoded_received.send(self, data=data)

    def _take(self, command: bytes) -> None:
        self._loop = asyncio.get_running_loop()
        self.sent.append(command)
        reply = self._answer(command)
        if self.mute or reply is None:
            return
        if self._hold is not None and command.startswith(self._hold):
            self._hold, self._held_reply = None, reply
            self.held = True
            return
        self._loop.call_soon(self._emit, reply)

    def _answer(self, command: bytes) -> bytes | None:
        if self.is_chunk(command):
            self.job_running = True
            return b"\xcc"
        if command == STOP:
            self.job_running = self.homing = False
        elif command == HOME_XY:
            self.homing = True
            self.position = [0, 0]
        elif command.startswith(RAPID):
            self.target = [decode35(command[3:8]), decode35(command[8:13])]
            if not self.travelling:
                self.position = list(self.target)
        elif command.startswith(READ):
            address = (command[2] << 8) | command[3]
            value = {0x0421: self.position[0], 0x0431: self.position[1]}.get(
                address, 0
            )
            if command == STATUS:
                busy = self.job_running or self.homing
                value = STATUS_RUNNING if busy else STATUS_IDLE
            return b"\xda\x01" + command[2:4] + encode35(value)
        return b"\xcc"


async def until(predicate, timeout: float = 5.0, what: str = "") -> None:
    """Polls; safe for conditions another thread's loop makes true."""
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, f"timed out: {what}"
        await asyncio.sleep(0.005)


def rapid_target(command: bytes) -> tuple[int, int]:
    """Where a D9 10 sends the head, in micrometres."""
    return decode35(command[3:8]), decode35(command[8:13])


def quick(monkeypatch) -> None:
    """The driver's own waits, short: the order is what is tested."""
    for name, value in (
        ("STATUS_POLL_INTERVAL", 0.01),
        ("FRAME_POLL_INTERVAL", 0.01),
        ("JOG_SETTLE_POLL_INTERVAL", 0.005),
        ("LOOP_TICK_INTERVAL", 0.01),
        ("POSITION_POLL_INTERVAL", 0.03),
        ("USB_KEEPALIVE_INTERVAL", 0.05),
        ("KEEPALIVE_INTERVAL", 0.05),
        ("RECONNECT_INTERVAL", 0.05),
        ("USB_ABSENT_RETRY_INTERVAL", 0.05),
        ("CONNECTION_TIMEOUT", 0.3),
    ):
        monkeypatch.setattr(RuidaDriver, name, value)


def lab_axes(machine) -> None:
    """The lab profiles' convention: every top-left Start pre-moves."""
    machine.set_axis_extents(1400, 900)
    machine.set_origin(Origin.TOP_LEFT)
    machine.set_start_corner(StartCorner.TOP_LEFT)


def usb_driver(context, machine, fake: Controller) -> RuidaDriver:
    """A real USB RuidaDriver on the fake, wired as _setup_usb wires."""
    driver = RuidaDriver(context, machine)
    client = RuidaClient(fake)
    client.state_changed.connect(driver._on_state_changed)
    client.position_updated.connect(driver._on_position_updated)
    driver._connection = "usb"
    driver.host = "fake-controller"
    driver._ruida_transport = fake
    driver._client = client
    driver._init_coordinate_systems()
    return driver


def square_job(width: float = 20.0, height: float = 10.0) -> Ops:
    ops = Ops()
    ops.move_to(5, 5, 0)
    ops.line_to(5 + width, 5, 0)
    ops.line_to(5 + width, 5 + height, 0)
    return ops


def encoded() -> EncodedOutput:
    return EncodedOutput(
        text="", op_map=MachineCodeOpMap.from_lists([], []), driver_data={}
    )


def start_cmd(task_mgr, ops: Ops) -> MachineCmd:
    """A real MachineCmd whose pipeline hands Start the given job."""
    artifact = JobArtifact(
        ops=ops,
        distance=ops.distance(),
        generation_id=1,
        encoded_output=encoded(),
    )
    editor = MagicMock()
    editor.task_manager = task_mgr
    editor.pipeline.generate_job_artifact_async = AsyncMock(
        return_value=MagicMock()
    )
    store = editor.pipeline.artifact_store
    store.checkout_handle.return_value.__enter__.return_value = artifact
    return MachineCmd(editor)


class Rig:
    """MachineCmd -> RuidaDriver -> Controller, as the lab runs them."""

    def __init__(self, context, task_mgr, machine, monkeypatch):
        quick(monkeypatch)
        monkeypatch.setattr(ruida_client, "JOB_STREAM_REPLY_WINDOW", 0.05)
        self.tm = task_mgr
        self.machine = machine
        lab_axes(machine)
        self.fake = Controller()
        self.driver = usb_driver(context, machine, self.fake)
        self.driver._last_known_pos = HEAD
        # A register read the controller never answers takes 2 s; the
        # order of things is what is tested, so it takes 0.1 s here.
        client = self.driver._client
        client._read_memory_wait = functools.partial(
            self._quick_read, client._read_memory_wait
        )
        _ = machine.controller
        machine.set_device_state(
            DeviceState(machine_pos=(HEAD[0] / 1000, HEAD[1] / 1000, 0.0))
        )
        self.cmd = start_cmd(task_mgr, square_job())

    @staticmethod
    async def _quick_read(read, address, timeout=2.0):
        return await read(address, timeout=min(timeout, 0.1))

    @property
    def pipeline(self):
        return self.cmd._editor.pipeline

    @property
    def notify(self) -> MagicMock:
        """What puts a message in front of the user."""
        return self.cmd._editor.notification_requested.send

    async def idle(self) -> None:
        await until(lambda: not self.tm.has_tasks(), what="tasks to end")
        await asyncio.sleep(0.02)

    async def connect(self) -> None:
        """Run the driver's own connection loop, on the task loop."""
        self.fake.is_connected = False
        asyncio.run_coroutine_threadsafe(
            self.driver._connect_implementation(), self.tm.loop
        )
        await until(lambda: self.driver.is_connected, what="the link")
        await until(lambda: READ_X in self.fake.sent, what="a poll")

    async def start_and_run(self) -> None:
        """Press Start; back once the job is running and watched."""
        self.cmd.run_send_job(self.machine)
        await until(self.fake.chunks, what="the upload")
        seen = len(self.fake.sent)
        await until(
            lambda: STATUS in self.fake.sent[seen:], what="the status wait"
        )

    async def bump_the_cable(self) -> int:
        """
        Out and in again mid-job. The send task fails, the driver
        reconnects. Returns how much had been sent by then.
        """
        self.fake.unplug()
        await until(lambda: not self.driver.is_connected, what="the drop")
        await self.idle()
        self.fake.plug()
        mark = len(self.fake.sent)
        await until(lambda: self.driver.is_connected, what="the reconnect")
        return mark


@asynccontextmanager
async def running_rig(context, task_mgr, machine, monkeypatch):
    rig = Rig(context, task_mgr, machine, monkeypatch)
    with patch.object(machine.controller, "driver", rig.driver):
        yield rig
        rig.fake.mute = False
        rig.fake.plug()
        rig.fake.release()
        rig.fake.arrive()
        while task_mgr.has_tasks():
            rig.fake.finish_job()
            rig.fake.finish_homing()
            await asyncio.sleep(0.01)
        cleanup = asyncio.run_coroutine_threadsafe(
            rig.driver.cleanup(), task_mgr.loop
        )
        await asyncio.wait_for(asyncio.wrap_future(cleanup), 5)
