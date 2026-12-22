"""
Stop during an Ethernet upload, against the Ruida simulator on a local
UDP socket. The lab's machines are on USB; this is the other link.
"""

import asyncio

import pytest
import pytest_asyncio
from link_fakes import STOP, encoded, square_job, until

from swiftcut.core.doc import Doc
from swiftcut.machine.driver.ruida import ruida_client
from swiftcut.machine.driver.ruida.ruida_driver import RuidaDriver
from swiftcut.machine.driver.ruida.ruida_simulator import RuidaSimulator
from swiftcut.machine.driver.ruida.ruida_transport import (
    RuidaServerTransport,
)
from swiftcut.machine.transport.udp_server import UdpServerTransport


class Device:
    """The simulator on a socket; chosen job chunks go unanswered."""

    def __init__(self):
        self.sim = RuidaSimulator()
        self.received: list[bytes] = []
        self.deaf_to_chunks = 0

    @staticmethod
    def is_chunk(data: bytes) -> bool:
        return len(data) > 20

    async def start(self):
        udp = UdpServerTransport("127.0.0.1", 0)
        self.main = RuidaServerTransport(udp, magic=0x88)
        self.main.decoded_received.connect(self._on_data, weak=False)
        await self.main.connect()
        self.port = udp.port

    async def stop(self):
        await self.main.disconnect()

    def _on_data(self, sender, data, addr):
        self.received.append(bytes(data))
        if self.is_chunk(data) and self.deaf_to_chunks:
            self.deaf_to_chunks -= 1
            return
        asyncio.ensure_future(self._answer(data, addr))

    async def _answer(self, data, addr):
        response = self.sim.process_commands(data)
        await self.main.send_response(b"\xcc", addr)
        if response and response != b"\xcc":
            await self.main.send_response(response, addr)


@pytest_asyncio.fixture
async def device():
    device = Device()
    await device.start()
    yield device
    await device.stop()


@pytest_asyncio.fixture
async def driver(lite_context, machine, device, monkeypatch):
    monkeypatch.setattr(RuidaDriver, "STATUS_POLL_INTERVAL", 0.01)
    monkeypatch.setattr(ruida_client, "JOB_ACK_TIMEOUT", 0.2)
    driver = RuidaDriver(lite_context, machine)
    driver._setup_implementation(
        host="127.0.0.1", port=device.port, jog_port=1, response_port=0
    )
    await driver._connect_implementation()
    await until(lambda: driver.is_connected)
    yield driver
    await driver.cleanup()


@pytest.mark.asyncio
async def test_a_stop_during_the_upload_is_the_last_word(driver, device):
    """
    One ACK is lost and Stop is pressed while the driver waits for it.
    "Once it returns True nothing more is sent, so a Stop that went out
    between two chunks is the last thing on the wire" (RuidaClient.
    send_job): the unanswered chunk must not follow the D8 01.
    """
    device.deaf_to_chunks = 1
    run = asyncio.create_task(driver.run(encoded(), Doc(), square_job()))
    await until(lambda: any(map(device.is_chunk, device.received)))
    await driver.cancel()
    await asyncio.wait_for(run, 5)
    await asyncio.sleep(0.05)
    after = device.received[device.received.index(STOP) + 1 :]

    assert [c for c in after if device.is_chunk(c)] == []


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Ethernet: a Stop waits its turn behind a lost chunk reply",
)
async def test_a_stop_does_not_wait_for_a_lost_reply(
    driver, device, monkeypatch
):
    """
    The chunk is not repeated after the Stop (LNK-17), but D8 01 goes out
    only once the reply has been waited for: 4 s as shipped. Whether the
    controller takes it before the chunk is answered is not known here.
    """
    monkeypatch.setattr(ruida_client, "JOB_ACK_TIMEOUT", 2.0)
    device.deaf_to_chunks = 1
    run = asyncio.create_task(driver.run(encoded(), Doc(), square_job()))
    await until(lambda: any(map(device.is_chunk, device.received)))
    loop = asyncio.get_running_loop()
    pressed = loop.time()
    stop = asyncio.create_task(driver.cancel())
    await until(lambda: STOP in device.received, timeout=20)
    waited = loop.time() - pressed
    await asyncio.gather(stop, run)

    assert waited < 1.0, f"D8 01 went out {waited:.1f} s after the press"
