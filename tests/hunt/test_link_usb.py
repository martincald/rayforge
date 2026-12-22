"""
The USB link itself: what an unlucky open, one failed read, a flapping
cable or a quit leaves behind. The transport is the real one; below it
is a fake FTDI library, or a fake pyserial port with a controller.
"""

import asyncio
import queue
import threading
import time
from types import SimpleNamespace

import pytest
import pytest_asyncio
import serial
from link_fakes import (
    Controller,
    lab_axes,
    quick,
    square_job,
    start_cmd,
    until,
)

from swiftcut.machine.driver.ruida import ruida_client
from swiftcut.machine.driver.ruida import ruida_usb_transport as usb
from swiftcut.machine.driver.ruida.ruida_codec import RuidaCodec
from swiftcut.machine.driver.ruida.ruida_driver import RuidaDriver
from swiftcut.machine.driver.ruida.ruida_usb_transport import (
    FT_OK,
    D2xxDeviceInfo,
    D2xxError,
    RuidaUsbTransport,
)

FT_DEVICE_NOT_OPENED = 3


class _Library:
    """
    The FTDI DLL with one device. FT_Open refuses a device that is
    already open, which is how a handle nobody closed is noticed.
    """

    def __init__(self, failing: str, times: int = 1):
        self.failing = failing
        self.times = times
        self.open_handles: set[int] = set()
        self.opened = 0

    def _fails(self, name: str) -> bool:
        if name != self.failing or not self.times:
            return False
        self.times -= 1
        return True

    def list_devices(self):
        return [D2xxDeviceInfo(index=0, description="Ruida", serial="A1")]

    def open(self, index):
        if self.open_handles:
            raise D2xxError("FT_Open", FT_DEVICE_NOT_OPENED)
        self.opened += 1
        self.open_handles.add(self.opened)
        return self.opened

    def close(self, handle):
        self.open_handles.discard(handle)

    def reset_device(self, handle):
        return 1 if self._fails("reset_device") else FT_OK

    def read(self, handle, size):
        return b""

    def write(self, handle, data):
        return len(data)

    def __getattr__(self, name):
        def call(*args):
            if self._fails(name):
                raise D2xxError(name, 4)

        return call


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failing", ["reset_device", "set_usb_parameters", "purge"]
)
@pytest.mark.xfail(strict=True, reason="a failed D2XX open leaks its handle")
async def test_a_failed_open_closes_the_handle_it_opened(monkeypatch, failing):
    """
    RDWorks closes the handle when FT_ResetDevice fails, before it
    gives up (docs/reference/rdcam_usb.md, "The open sequence"). Kept
    open, the device is held by this process and no retry gets it.
    """
    monkeypatch.setattr(usb.time, "sleep", lambda s: None)
    library = _Library(failing)
    transport = RuidaUsbTransport(backend="d2xx", d2xx_library=library)

    with pytest.raises((ConnectionError, D2xxError)):
        await transport.connect()
    # What the driver's connection loop does after a failed connect.
    await transport.disconnect()

    assert library.opened == 1
    assert library.open_handles == set()


@pytest.mark.asyncio
@pytest.mark.xfail(strict=True, reason="a failed D2XX open leaks its handle")
async def test_one_failed_reset_does_not_end_every_later_connect(
    monkeypatch,
):
    """The reset failed once; the retry must find a free device."""
    monkeypatch.setattr(usb.time, "sleep", lambda s: None)
    library = _Library("reset_device")
    transport = RuidaUsbTransport(backend="d2xx", d2xx_library=library)
    with pytest.raises((ConnectionError, D2xxError)):
        await transport.connect()
    await transport.disconnect()

    try:
        await transport.connect()
        assert transport.is_connected
    finally:
        await transport.disconnect()


class _Port:
    """A pyserial-shaped port with the fake controller behind it."""

    def __init__(self, controller: Controller):
        self._controller = controller
        self._codec = RuidaCodec(0x88)
        self._replies: queue.Queue[bytes] = queue.Queue()
        self.in_waiting = 0
        self.rts = self.dtr = True
        self.fail_next_read = False
        self.closed = False

    def read(self, size=1):
        if self.fail_next_read or not self._controller.plugged:
            self.fail_next_read = False
            raise serial.SerialException("read failed")
        try:
            return self._replies.get(timeout=0.01)
        except queue.Empty:
            return b""

    def write(self, data):
        if not self._controller.plugged:
            raise serial.SerialException("write failed")
        plain = self._codec.unswizzle(bytes(data))
        self._controller.sent.append(plain)
        reply = self._controller._answer(plain)
        # Over USB the controller answers no job chunk.
        if reply is not None and not self._controller.is_chunk(plain):
            self._replies.put(self._codec.swizzle(reply))
        return len(data)

    def reset_input_buffer(self):
        pass

    def reset_output_buffer(self):
        pass

    def close(self):
        self.closed = True


def _reader_threads() -> int:
    return sum("usb-reader" in t.name for t in threading.enumerate())


@pytest_asyncio.fixture
async def link(lite_context, task_mgr, machine, monkeypatch):
    """A machine connected through the real VCP backend."""
    quick(monkeypatch)
    monkeypatch.setattr(ruida_client, "JOB_STREAM_REPLY_WINDOW", 0.05)
    monkeypatch.setattr(usb.time, "sleep", lambda s: None)
    lab_axes(machine)
    controller = Controller()
    ports: list[_Port] = []

    def open_port(**kwargs):
        ports.append(_Port(controller))
        return ports[-1]

    def list_ports():
        if not controller.plugged:
            return []
        return [
            SimpleNamespace(
                device="/dev/fake-ftdi",
                vid=0x0403,
                pid=0x6001,
                description="FT245R USB FIFO",
                serial_number="A1",
            )
        ]

    monkeypatch.setattr(usb.serial, "Serial", open_port)
    monkeypatch.setattr(usb.list_ports, "comports", list_ports)
    monkeypatch.setattr(
        usb._VcpBackend,
        "_raw_write_some",
        lambda self, data: self._serial.write(data),
    )
    driver = RuidaDriver(lite_context, machine)
    driver._setup_implementation(connection="usb", usb_backend="vcp")
    driver.did_setup = True
    machine.controller._disconnect_driver_signals()
    machine.controller.driver = driver
    machine.controller._connect_driver_signals()

    def on_loop(coroutine):
        return asyncio.wrap_future(
            asyncio.run_coroutine_threadsafe(coroutine, task_mgr.loop)
        )

    await on_loop(driver._connect_implementation())
    await until(machine.is_connected, what="the link")
    await until(lambda: driver._last_known_pos is not None)
    yield SimpleNamespace(
        machine=machine,
        driver=driver,
        controller=controller,
        ports=ports,
        cmd=start_cmd(task_mgr, square_job()),
        quit=lambda: on_loop(driver.cleanup()),
        tasks=task_mgr,
    )
    controller.finish_job()
    await asyncio.wait_for(on_loop(driver.cleanup()), 5)


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason="the USB reader dies on its first error",
)
async def test_one_failed_read_does_not_take_stop_away(link):
    """
    A single read fails while a job runs; the port still writes. The
    panel's Stop follows machine.is_connected(), and "any motion the
    app starts, the app can stop" (MOTION_AUDIT.md), so the link must
    be up again soon, while the machine is still cutting.
    """
    link.cmd.run_send_job(link.machine)
    await until(link.controller.chunks, what="the upload")
    await asyncio.sleep(0.1)
    assert link.machine.is_connected()

    link.ports[-1].fail_next_read = True
    await until(lambda: not link.ports[-1].fail_next_read)
    await asyncio.sleep(0.5)

    assert link.controller.job_running
    assert link.machine.is_connected()


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason="the USB parser drops a raw CF or CD",
)
@pytest.mark.parametrize("reject", [b"\xcf", b"\xcd"])
async def test_a_raw_reject_fails_the_job(link, monkeypatch, reject):
    """
    A job reply is a NAK "for 0xCF or 0xCD, raw or unswizzled"
    (ruida_client._JOB_NAK_BYTES). The swizzled form fails the job
    (test_a_reject_after_the_stream_raises); so must the raw one.
    """
    monkeypatch.setattr(ruida_client, "JOB_STREAM_REPLY_WINDOW", 0.5)
    link.cmd.run_send_job(link.machine)
    await until(link.controller.chunks, what="the upload")
    link.ports[-1]._replies.put(reject)
    await asyncio.sleep(0.7)

    assert link.cmd._editor.notification_requested.send.called


# Passing: what the link already cleans up.


@pytest.mark.asyncio
async def test_a_flapping_cable_leaks_no_port_and_no_reader(link):
    """Ten times out and in: one open port and one reader remain."""
    for _ in range(10):
        link.controller.plugged = False
        await until(lambda: not link.machine.is_connected(), what="drop")
        link.controller.plugged = True
        await until(link.machine.is_connected, what="the reconnect")

    assert len(link.ports) > 10
    assert sum(not port.closed for port in link.ports) == 1
    assert _reader_threads() == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("cable", ["in", "out"])
async def test_quitting_while_a_job_runs_ends_everything(link, cable):
    """Quit mid-job: no task, port or reader is left, and no wait."""
    link.cmd.run_send_job(link.machine)
    await until(link.controller.chunks, what="the upload")
    link.controller.plugged = cable == "in"
    started = time.monotonic()
    await asyncio.wait_for(link.quit(), 5)
    await until(lambda: not link.tasks.has_tasks(), what="the send to end")

    assert time.monotonic() - started < 3
    assert len(link.controller.chunks()) == 1
    assert not link.cmd.is_job_running
    assert all(port.closed for port in link.ports)
    assert _reader_threads() == 0
