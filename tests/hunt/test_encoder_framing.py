"""What goes on the wire is the exported file, whole commands only.

Real jobs of an exact size, sent through the client and both L2
transports to a stand-in port, then taken apart here: no swizzle table,
checksum or command splitter of the driver is used to judge them.
"""

import asyncio

import pytest
from encoder_rd_decode import read_job, split, unswizzle
from raygeo.ops import Ops
from test_encoder_random_jobs import DOC, MACHINE

from swiftcut.machine.driver.ruida import ruida_client
from swiftcut.machine.driver.ruida.ruida_client import RuidaClient
from swiftcut.machine.driver.ruida.ruida_encoder import (
    build_rd_bytes,
    export_rd,
)
from swiftcut.machine.driver.ruida.ruida_transport import RuidaTransport
from swiftcut.machine.driver.ruida.ruida_usb_transport import (
    RuidaUsbTransport,
)
from swiftcut.machine.transport.transport import Transport

LIMIT = 1000  # bytes of job in one chunk


class _Port(Transport):
    """Keeps what is written; answers each datagram as told."""

    def __init__(self, replies=None):
        super().__init__()
        self.written: list[bytes] = []
        self.replies = replies

    @property
    def is_connected(self):
        return True

    async def connect(self):
        pass

    async def disconnect(self):
        pass

    async def purge(self):
        pass

    async def send(self, data):
        self.written.append(bytes(data))
        if self.replies is not None:
            reply = next(self.replies, 0xCC)
            asyncio.get_running_loop().call_soon(
                lambda: self.received.send(self, data=bytes([reply]))
            )


class _SlowUsb(_Port):
    """An FTDI FIFO that takes a few bytes, or none, at a time."""

    device = None

    def __init__(self, takes):
        super().__init__()
        self.takes = takes

    async def send_some(self, data):
        taken = data[: next(self.takes)]
        if taken:
            self.written.append(bytes(taken))
        return len(taken)


def _job(long_moves: int, diagonal: int, straight: int) -> Ops:
    """Cuts of 11, 5 and 3 bytes on the wire."""
    ops = Ops()
    ops.job_start()
    ops.layer_start("L0")
    ops.set_power(0.5)
    ops.set_feed_rate(600)
    ops.move_to(0.0, 0.0, 0.0)
    x = y = 0.0
    for n in range(long_moves):
        x = 0.0 if x else 100.0
        ops.line_to(x, y, 0.0)
    for n in range(diagonal):
        x, y = x + (1 if n % 2 else -1), y + 1
        ops.line_to(x, y, 0.0)
    for n in range(straight):
        x += 1 if n % 2 else -1
        ops.line_to(x, y, 0.0)
    ops.layer_end("L0")
    ops.job_end()
    return ops


def _blob_of(size: int) -> bytes:
    """A real job of exactly this many bytes."""
    base = len(build_rd_bytes(_job(2, 0, 0), MACHINE, DOC))
    left = size - base
    for straight in range(5):
        if left >= 3 * straight and (left - 3 * straight) % 5 == 0:
            ops = _job(2, (left - 3 * straight) // 5, straight)
            blob = build_rd_bytes(ops, MACHINE, DOC)
            assert len(blob) == size
            return blob
    raise AssertionError(size)


SIZES = [999, 1000, 1001, 1999, 2000, 2001, 16_384]


def _check_chunks(chunks: list[bytes], blob: bytes) -> None:
    assert b"".join(chunks) == blob
    whole = split(unswizzle(blob))
    assert [c for chunk in chunks for c in split(unswizzle(chunk))] == whole
    for chunk, after in zip(chunks, [*chunks[1:], None]):
        assert 0 < len(chunk) <= LIMIT
        assert unswizzle(chunk)[0] & 0x80
        if after:
            # No chunk is cut short for nothing.
            first = split(unswizzle(after))[0]
            assert len(chunk) + len(first) > LIMIT


@pytest.mark.asyncio
@pytest.mark.parametrize("size", SIZES)
async def test_udp_datagrams_are_the_file_with_a_byte_sum_each(size):
    blob = _blob_of(size)
    port = _Port(replies=iter(()))
    client = RuidaClient(RuidaTransport(port))
    assert await asyncio.wait_for(client.send_job(blob), 5)
    for datagram in port.written:
        assert int.from_bytes(datagram[:2]) == sum(datagram[2:]) & 0xFFFF
    _check_chunks([d[2:] for d in port.written], blob)
    if size <= LIMIT:
        assert len(port.written) == 1


@pytest.mark.asyncio
async def test_a_refused_datagram_is_sent_again_unchanged_and_in_place():
    blob = _blob_of(2001)
    port = _Port(replies=iter([0xCC, 0xCF, 0xCF, 0xCC]))
    client = RuidaClient(RuidaTransport(port))
    assert await asyncio.wait_for(client.send_job(blob), 5)
    assert port.written[1] == port.written[2] == port.written[3]
    once = [port.written[0], *port.written[3:]]
    _check_chunks([d[2:] for d in once], blob)


@pytest.mark.asyncio
@pytest.mark.parametrize("size", SIZES)
async def test_usb_writes_the_file_and_nothing_else(size, monkeypatch):
    """No checksum prefix, no byte twice, whatever the FIFO takes."""
    monkeypatch.setattr(ruida_client, "JOB_STREAM_REPLY_WINDOW", 0.0)
    blob = _blob_of(size)
    transport = RuidaUsbTransport(backend="vcp", port="/dev/none")
    takes = iter([1, 0, 0, 62, 0, 511] * 1000)
    transport._raw = port = _SlowUsb(takes)
    client = RuidaClient(transport)
    assert await asyncio.wait_for(client.stream_job(blob, lambda: False), 5)
    assert b"".join(port.written) == blob


@pytest.mark.asyncio
async def test_an_ack_and_a_memory_reply_leave_the_swizzle_alone():
    """The replies a client gets: one byte, or DA 01 and a value."""
    port = _Port(replies=iter(()))
    transport = RuidaTransport(port)
    for payload in (b"\xcc", b"\xda\x01\x05\x7e\x06\x28\x41\x4a\x10"):
        port.received.send(port, data=bytes(_swizzled(b) for b in payload))
    blob = _blob_of(1001)
    await asyncio.wait_for(RuidaClient(transport).send_job(blob), 5)
    _check_chunks([d[2:] for d in port.written], blob)


def _swizzled(byte: int) -> int:
    return next(
        b for b in range(256) if unswizzle(bytes([b])) == bytes([byte])
    )


def test_the_exported_file_is_a_whole_job_of_the_same_bytes(tmp_path):
    ops = _job(3, 7, 2)
    path = tmp_path / "job.rd"
    export_rd(ops, MACHINE, DOC, path)
    assert path.read_bytes() == build_rd_bytes(ops, MACHINE, DOC)
    assert len(read_job(path.read_bytes()).cuts) == 12


def test_no_data_byte_of_a_job_starts_a_command():
    """A payload byte with its top bit set would be read as an opcode."""
    commands = split(unswizzle(_blob_of(16_384)))
    assert all(b < 0x80 for c in commands for b in c[1:])
