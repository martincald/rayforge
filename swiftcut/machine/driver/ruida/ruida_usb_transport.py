"""
Ruida L2 transport for a direct USB link (RuidaUsbTransport).

Counterpart to RuidaTransport (ruida_transport.py), which wraps UDP.
This wraps one of two USB backends -- d2xx (ctypes binding of the
FTDI D2XX DLL, Windows default) or vcp (pyserial, macOS/Linux default,
Windows optional) -- behind a single duck-typed surface. See
docs/reference/rdcam_usb.md for the owner's decompile brief this
module implements. The vcp backend needs no driver install on macOS
(Apple's own FTDI driver exposes /dev/cu.usbserial-*) and finds the
controller itself: FTDI ports (VID 0x0403) are enumerated on every
connect, and a pinned usb_serial picks between several.

Two framing differences from the UDP path, both required because a
USB byte stream has neither a checksum nor datagram boundaries:

1. TX: send_command() swizzles the command but does NOT prepend the
   2-byte checksum frame_packet() adds for UDP. This mirrors
   RuidaTransport.send_response(), which is already swizzle-only.

2. RX: a read() returns an arbitrary slice of the byte stream, not one
   whole reply the way a UDP datagram is. Replies are reassembled from
   a buffer using the only two response shapes this repository's own
   Ruida code models: a single status byte (ack/nak/keepalive echo),
   or a 9-byte "DA 01 <addr> <encode35>" memory-read reply (see
   RuidaClient._handle_response's parser and ruida_server.py's
   response builder).

   ruida_util.estimate_packet_length() is deliberately NOT reused for
   this: it is calibrated for host->device job-stream commands (its
   own "DA 01" case is 14 bytes, a memory *write*), which is a
   different length than the 9-byte memory-*read* reply the
   controller actually sends back. Reusing it here would make
   read_position()/get_card_id() hang forever waiting for 5 bytes that
   never arrive.

Chunking (split_commands/build_datagrams, <=1000 bytes on command
boundaries) lives in RuidaClient. A job does not use its ACK-paced
send loop over USB: the controller answers no job chunk there, and a
re-sent chunk runs twice. RuidaClient.stream_job writes every chunk
once through stream_command() below, paced by the FTDI FIFO.
Passing an instance of this class as the `transport` argument to
RuidaClient(...) with no `jog_transport` (USB is a single stream; there
is no jog port) is sufficient: RuidaClient only type-hints its
transport under TYPE_CHECKING and never isinstance-checks it, so
duck-typing the same surface RuidaTransport already provides
(decoded_received, is_connected, connect/disconnect, send_command,
send, status_changed) is all that's required.

This supersedes the earlier ruida_serial_transport.py spike (absorbed
here: RuidaSerialTransport -> RuidaUsbTransport, backend names
"pyserial"/"ftd2xx" -> "vcp"/"d2xx" per the brief's own names, and the
"ftd2xx" backend's raw ftd2xx-package prototype replaced by a ctypes
D2XX binding -- see docs/reference/rdcam_usb.md appendix A for why the
PyPI ftd2xx package cannot be used in this environment).
"""

import asyncio
import ctypes
import errno
import glob
import logging
import os
import select
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Literal

import serial
from blinker import Signal
from serial.tools import list_ports

from swiftcut.machine.transport.transport import TransportStatus

from .ruida_codec import RuidaCodec

logger = logging.getLogger(__name__)

Backend = Literal["vcp", "d2xx"]

# Read chunk size for the d2xx backend's reader thread.
_READ_CHUNK_SIZE = 1024

# FT_STATUS success value, and FT_Purge mask bits (D2XX API constants).
FT_OK = 0
FT_PURGE_RX = 1
FT_PURGE_TX = 2

_SERIAL_BUF_LEN = 16
_DESC_BUF_LEN = 64

# FTDI's USB vendor ID: the Ruida controller's USB side is an FTDI
# FT245-style FIFO (docs/reference/rdcam_usb.md).
FTDI_VID = 0x0403

# The DLL is only staged in the Windows driver store on this
# development machine (see docs/reference/rdcam_usb.md appendix A); the
# hash suffix in the path is a per-package identifier that changes
# when the driver updates, so it is globbed rather than hardcoded.
_DRIVER_STORE_GLOB = (
    r"C:\Windows\System32\DriverStore\FileRepository"
    r"\ftdibus.inf_*\amd64\ftd2xx64.dll"
)


class UsbDeviceAbsentError(ConnectionError):
    """No matching USB device is present (unplugged, or powered off)."""


class D2xxNotAvailable(RuntimeError):
    """The FTDI D2XX DLL could not be located or loaded."""


class D2xxError(RuntimeError):
    """A D2XX call returned a non-zero FT_STATUS."""

    def __init__(self, function: str, status: int):
        self.function = function
        self.status = status
        super().__init__(f"{function} failed with FT_STATUS {status}")


def load_d2xx_dll() -> "ctypes.WinDLL":
    """
    Load the FTDI D2XX DLL.

    Tries the normal DLL search path first (ftd2xx64.dll, then
    ftd2xx.dll), then falls back to the Windows driver store, where
    the DLL is staged even before ftdibus.sys has bound to a device.
    """
    if sys.platform != "win32":
        raise D2xxNotAvailable(
            "The d2xx backend is only available on Windows; use "
            "backend='vcp' on this platform."
        )
    candidates = ["ftd2xx64.dll", "ftd2xx.dll"]
    candidates += sorted(glob.glob(_DRIVER_STORE_GLOB), reverse=True)
    tried = []
    for candidate in candidates:
        try:
            return ctypes.WinDLL(candidate)
        except OSError as e:
            tried.append(f"{candidate}: {e}")
    raise D2xxNotAvailable(
        "FTDI D2XX DLL not found. Install the FTDI D2XX driver "
        "(https://ftdichip.com/drivers/d2xx-drivers/), or plug the "
        "controller in so Windows binds ftdibus and stages "
        "ftd2xx64.dll on the DLL search path. Tried:\n  "
        + "\n  ".join(tried)
    )


@dataclass(frozen=True)
class D2xxDeviceInfo:
    """One entry from FT_GetDeviceInfoDetail."""

    index: int
    description: str
    serial: str


class D2xxLibrary:
    """
    Pythonic wrapper around the subset of the D2XX API this transport
    uses, bound via ctypes rather than the PyPI ftd2xx package -- see
    docs/reference/rdcam_usb.md appendix A for why: ftd2xx requires
    pywin32 (no MSYS2/MinGW build) and its sdist fails on Python 3.14,
    while ctypes.WinDLL loads the DLL directly and every needed
    FT_* export is verified present.
    """

    def __init__(self, dll: "ctypes.WinDLL"):
        self._dll = dll
        h = ctypes.c_void_p
        u = ctypes.c_ulong
        pu = ctypes.POINTER(u)

        dll.FT_Open.argtypes = [ctypes.c_int, ctypes.POINTER(h)]
        dll.FT_Open.restype = u
        dll.FT_Close.argtypes = [h]
        dll.FT_Close.restype = u
        dll.FT_ResetDevice.argtypes = [h]
        dll.FT_ResetDevice.restype = u
        dll.FT_SetDataCharacteristics.argtypes = [
            h,
            ctypes.c_ubyte,
            ctypes.c_ubyte,
            ctypes.c_ubyte,
        ]
        dll.FT_SetDataCharacteristics.restype = u
        dll.FT_SetUSBParameters.argtypes = [h, u, u]
        dll.FT_SetUSBParameters.restype = u
        dll.FT_SetDeadmanTimeout.argtypes = [h, u]
        dll.FT_SetDeadmanTimeout.restype = u
        dll.FT_SetTimeouts.argtypes = [h, u, u]
        dll.FT_SetTimeouts.restype = u
        dll.FT_SetBaudRate.argtypes = [h, u]
        dll.FT_SetBaudRate.restype = u
        dll.FT_Purge.argtypes = [h, u]
        dll.FT_Purge.restype = u
        dll.FT_ClrRts.argtypes = [h]
        dll.FT_ClrRts.restype = u
        dll.FT_ClrDtr.argtypes = [h]
        dll.FT_ClrDtr.restype = u
        dll.FT_SetResetPipeRetryCount.argtypes = [h, u]
        dll.FT_SetResetPipeRetryCount.restype = u
        dll.FT_Read.argtypes = [h, ctypes.c_void_p, u, pu]
        dll.FT_Read.restype = u
        dll.FT_Write.argtypes = [h, ctypes.c_void_p, u, pu]
        dll.FT_Write.restype = u
        dll.FT_CreateDeviceInfoList.argtypes = [pu]
        dll.FT_CreateDeviceInfoList.restype = u
        dll.FT_GetDeviceInfoDetail.argtypes = [
            u,
            pu,
            pu,
            pu,
            pu,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.POINTER(h),
        ]
        dll.FT_GetDeviceInfoDetail.restype = u

    def _check(self, function: str, status: int) -> None:
        if status != FT_OK:
            raise D2xxError(function, status)

    def list_devices(self) -> list[D2xxDeviceInfo]:
        num = ctypes.c_ulong(0)
        self._check(
            "FT_CreateDeviceInfoList",
            self._dll.FT_CreateDeviceInfoList(ctypes.byref(num)),
        )
        devices = []
        for i in range(num.value):
            flags = ctypes.c_ulong(0)
            dev_type = ctypes.c_ulong(0)
            dev_id = ctypes.c_ulong(0)
            loc_id = ctypes.c_ulong(0)
            serial_buf = ctypes.create_string_buffer(_SERIAL_BUF_LEN)
            desc_buf = ctypes.create_string_buffer(_DESC_BUF_LEN)
            handle = ctypes.c_void_p()
            self._check(
                "FT_GetDeviceInfoDetail",
                self._dll.FT_GetDeviceInfoDetail(
                    i,
                    ctypes.byref(flags),
                    ctypes.byref(dev_type),
                    ctypes.byref(dev_id),
                    ctypes.byref(loc_id),
                    serial_buf,
                    desc_buf,
                    ctypes.byref(handle),
                ),
            )
            devices.append(
                D2xxDeviceInfo(
                    index=i,
                    description=desc_buf.value.decode(
                        "ascii", errors="replace"
                    ),
                    serial=serial_buf.value.decode(
                        "ascii", errors="replace"
                    ),
                )
            )
        return devices

    def open(self, index: int):
        handle = ctypes.c_void_p()
        self._check("FT_Open", self._dll.FT_Open(index, ctypes.byref(handle)))
        return handle

    def close(self, handle) -> None:
        self._check("FT_Close", self._dll.FT_Close(handle))

    def reset_device(self, handle) -> int:
        """Returns the raw FT_STATUS; the brief calls out this one
        step as abort-on-failure, so the caller decides."""
        return self._dll.FT_ResetDevice(handle)

    def set_data_characteristics(
        self, handle, word_length: int, stop_bits: int, parity: int
    ) -> None:
        self._check(
            "FT_SetDataCharacteristics",
            self._dll.FT_SetDataCharacteristics(
                handle, word_length, stop_bits, parity
            ),
        )

    def set_usb_parameters(
        self, handle, in_transfer_size: int, out_transfer_size: int
    ) -> None:
        self._check(
            "FT_SetUSBParameters",
            self._dll.FT_SetUSBParameters(
                handle, in_transfer_size, out_transfer_size
            ),
        )

    def set_deadman_timeout(self, handle, timeout_ms: int) -> None:
        self._check(
            "FT_SetDeadmanTimeout",
            self._dll.FT_SetDeadmanTimeout(handle, timeout_ms),
        )

    def set_timeouts(
        self, handle, read_timeout_ms: int, write_timeout_ms: int
    ) -> None:
        self._check(
            "FT_SetTimeouts",
            self._dll.FT_SetTimeouts(
                handle, read_timeout_ms, write_timeout_ms
            ),
        )

    def set_baud_rate(self, handle, baud_rate: int) -> None:
        self._check(
            "FT_SetBaudRate", self._dll.FT_SetBaudRate(handle, baud_rate)
        )

    def purge(self, handle, mask: int) -> None:
        self._check("FT_Purge", self._dll.FT_Purge(handle, mask))

    def clr_rts(self, handle) -> None:
        self._check("FT_ClrRts", self._dll.FT_ClrRts(handle))

    def clr_dtr(self, handle) -> None:
        self._check("FT_ClrDtr", self._dll.FT_ClrDtr(handle))

    def set_reset_pipe_retry_count(self, handle, count: int) -> None:
        self._check(
            "FT_SetResetPipeRetryCount",
            self._dll.FT_SetResetPipeRetryCount(handle, count),
        )

    def read(self, handle, size: int) -> bytes:
        buf = ctypes.create_string_buffer(size)
        returned = ctypes.c_ulong(0)
        self._check(
            "FT_Read",
            self._dll.FT_Read(handle, buf, size, ctypes.byref(returned)),
        )
        return buf.raw[: returned.value]

    def write(self, handle, data: bytes) -> int:
        written = ctypes.c_ulong(0)
        self._check(
            "FT_Write",
            self._dll.FT_Write(
                handle, data, len(data), ctypes.byref(written)
            ),
        )
        return written.value


def _select_device_index(
    devices: list[D2xxDeviceInfo], pinned_serial: str | None
) -> int:
    """
    Pick a device index, better than RDWorks' FT_Open(0).

    Every detected device's description and serial is logged at INFO
    so the owner can pin one. A profile-pinned serial is the only
    device opened: when it is absent, no other device stands in.
    Otherwise index 0 is used, with a WARNING listing any other
    devices found (so a wrong-default connection is never silent).
    """
    for d in devices:
        logger.info(
            f"D2XX device {d.index}: description={d.description!r} "
            f"serial={d.serial!r}"
        )

    if pinned_serial:
        for d in devices:
            if d.serial == pinned_serial:
                return d.index
        found = ", ".join(
            f"{d.index}:{d.description!r}/{d.serial!r}" for d in devices
        )
        raise UsbDeviceAbsentError(
            f"Pinned USB device {pinned_serial!r} not found. D2XX "
            f"devices present: {found or 'none'}"
        )

    others = [d for d in devices if d.index != 0]
    if others:
        found = ", ".join(
            f"{d.index}:{d.description!r}/{d.serial!r}" for d in others
        )
        logger.warning(
            f"No usb_serial pinned; opening device index 0. Other "
            f"devices found: {found}"
        )
    return 0


@dataclass(frozen=True)
class VcpDeviceInfo:
    """One FTDI serial port, as pyserial's list_ports reports it."""

    port: str
    description: str
    serial: str


def list_vcp_devices() -> list[VcpDeviceInfo]:
    """Every serial port whose USB vendor is FTDI (VID 0x0403)."""
    return [
        VcpDeviceInfo(
            port=p.device,
            description=p.description or "",
            serial=p.serial_number or "",
        )
        for p in list_ports.comports()
        if p.vid == FTDI_VID
    ]


def list_usb_devices(
    backend: Backend,
) -> list[VcpDeviceInfo] | list[D2xxDeviceInfo]:
    """
    The FTDI devices the given backend could open, for the Device
    settings picker. A missing D2XX DLL just means none are listed.
    """
    if backend == "vcp":
        return list_vcp_devices()
    try:
        return D2xxLibrary(load_d2xx_dll()).list_devices()
    except (D2xxNotAvailable, D2xxError) as e:
        logger.warning(f"Cannot list D2XX devices: {e}")
        return []


def _select_vcp_device(
    devices: list[VcpDeviceInfo], pinned_serial: str | None
) -> VcpDeviceInfo:
    """
    Pick the FTDI port to open, better than RDWorks' FT_Open(0).

    A profile-pinned serial is the only port opened: when it is
    absent, no other port stands in. Otherwise the only FTDI port;
    and with several, the first, with a WARNING listing the others
    so a wrong-default connection is never silent.
    """
    if not devices:
        raise UsbDeviceAbsentError(
            "No FTDI USB device (VID 0x0403) found. Check that the "
            "laser's USB cable is plugged in and the controller is on."
        )

    listing = ", ".join(
        f"{d.port} {d.description!r}/{d.serial!r}" for d in devices
    )
    if pinned_serial:
        for d in devices:
            if d.serial == pinned_serial:
                return d
        raise UsbDeviceAbsentError(
            f"Pinned USB device {pinned_serial!r} not found. FTDI "
            f"devices present: {listing}"
        )

    if len(devices) > 1:
        logger.warning(
            f"{len(devices)} FTDI devices found and none pinned; opening "
            f"the first, {devices[0].port}. Pin usb_serial to choose. "
            f"Found: {listing}"
        )
    return devices[0]


class _UsbBackendBase:
    """
    Shared reader-thread scaffolding for the vcp and d2xx backends.

    Both backends read from a driver whose own read() call blocks up
    to a bounded timeout (100 ms for d2xx via FT_SetTimeouts, 0.1 s for
    vcp via pyserial's timeout=). That bound is what keeps the reader
    thread from spinning without yielding: no additional sleep is
    needed between empty reads, unlike a non-blocking (timeout=0)
    read loop would require.
    """

    def __init__(self) -> None:
        self.received = Signal()
        self.status_changed = Signal()
        # Its own: in the pool asyncio shares, a Stop waits behind every
        # shape the pipeline has put there.
        self._pool = ThreadPoolExecutor(thread_name_prefix="usb")
        self._running = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: threading.Event | None = None
        self._reader_thread: threading.Thread | None = None
        # The device the last open() chose, for Diagnostics.
        self.device: VcpDeviceInfo | D2xxDeviceInfo | None = None

    @property
    def is_connected(self) -> bool:
        return self._running

    def _open(self) -> None:
        raise NotImplementedError

    def _close(self) -> None:
        raise NotImplementedError

    def _raw_read(self) -> bytes:
        raise NotImplementedError

    def _raw_write(self, data: bytes) -> None:
        raise NotImplementedError

    def _raw_write_some(self, data: bytes) -> int:
        """
        Write what the device takes within the write timeout.

        Returns how many bytes it took, 0 when it took none. Unlike
        _raw_write, a timeout is not an error and the count is exact,
        so a job stream can wait out a full FIFO and carry on from the
        first byte not yet sent, never re-sending one.
        """
        raise NotImplementedError

    def _raw_purge(self) -> None:
        raise NotImplementedError

    async def connect(self) -> None:
        loop = asyncio.get_running_loop()
        self.status_changed.send(self, status=TransportStatus.CONNECTING)
        opening = loop.run_in_executor(self._pool, self._open)
        try:
            await asyncio.shield(opening)
        except asyncio.CancelledError:
            # Cancelling the await does not stop _open in its thread.
            # Wait for it, then close what it opened: a disconnect()
            # that ran first found nothing to close, and the port
            # stayed open with no owner.
            await asyncio.wait([opening])
            await loop.run_in_executor(self._pool, self._close)
            raise
        except Exception as e:
            self.status_changed.send(
                self, status=TransportStatus.ERROR, message=str(e)
            )
            raise
        self._running = True
        self._loop = loop
        self._stop_event = threading.Event()
        self.status_changed.send(self, status=TransportStatus.CONNECTED)
        # Each reader owns its stop event. Read through self, a reader
        # that outlived its join took up the next connection's event
        # and kept reading the next port.
        self._reader_thread = threading.Thread(
            target=self._reader_thread_func,
            args=(self._stop_event,),
            name="usb-reader",
            daemon=True,
        )
        self._reader_thread.start()

    async def disconnect(self) -> None:
        """
        Stop the reader thread before closing the device handle.

        Both backends' _raw_read() is bounded by a driver-level read
        timeout (100 ms for d2xx via FT_SetTimeouts, 0.1 s for vcp via
        pyserial's timeout=), so the reader thread is guaranteed to
        notice _stop_event and exit on its own within that bound --
        closing the handle first (the previous order) raced FT_Close/
        serial.close() against a read that might still be in flight on
        the reader thread, an undefined-behaviour race at the driver
        level, not just a Python-level one.
        """
        self.status_changed.send(self, status=TransportStatus.CLOSING)
        self._running = False
        if self._stop_event:
            self._stop_event.set()
        loop = asyncio.get_running_loop()
        if self._reader_thread and self._reader_thread.is_alive():
            await loop.run_in_executor(
                self._pool, self._reader_thread.join, 2.0
            )
            # Closed anyway: holding the port open would be worse. The
            # straggler's stop is already set, so its failing read
            # only logs at DEBUG.
            if self._reader_thread.is_alive():
                logger.warning("USB reader did not stop before close")
        self._reader_thread = None
        try:
            await loop.run_in_executor(self._pool, self._close)
        except Exception as e:
            logger.warning(f"Error closing USB device: {e}")
        self._loop = None
        self.status_changed.send(self, status=TransportStatus.DISCONNECTED)

    async def send(self, data: bytes) -> None:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(self._pool, self._raw_write, data)

    async def send_some(self, data: bytes) -> int:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._pool, self._raw_write_some, data
        )

    async def purge(self) -> None:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(self._pool, self._raw_purge)

    def _dispatch_received(self, data: bytes) -> None:
        self.received.send(self, data=data)

    def _dispatch_error(self, message: str) -> None:
        self.status_changed.send(
            self, status=TransportStatus.ERROR, message=message
        )

    def _reader_thread_func(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            try:
                data = self._raw_read()
            except Exception as e:
                # A read that fails once a stop was asked for is the
                # port going away under it, not a fault.
                if stop_event.is_set():
                    logger.debug(f"USB read ended by disconnect: {e}")
                    break
                logger.error(f"USB read error: {e}")
                if self._loop and not self._loop.is_closed():
                    self._loop.call_soon_threadsafe(
                        self._dispatch_error, str(e)
                    )
                break
            if not data:
                continue
            if self._loop and not self._loop.is_closed():
                self._loop.call_soon_threadsafe(self._dispatch_received, data)


class _VcpBackend(_UsbBackendBase):
    """
    vcp backend: pyserial over an FTDI VCP COM/tty device.

    The open is the VCP equivalent of FUN_10001C80
    (docs/reference/rdcam_usb.md, "The open sequence"): 8N1 at a
    nominal 19200 baud, the read and write timeouts of
    FT_SetTimeouts(100, 1000), no flow control, RTS and DTR cleared
    right after open (FT_ClrRts/FT_ClrDtr -- pyserial asserts both on
    open by default), both buffers purged (FT_Purge(RX | TX)), then
    the brief's 100 ms settle.
    """

    _READ_TIMEOUT_S = 0.1
    _WRITE_TIMEOUT_S = 1.0

    def __init__(
        self,
        port: str | None = None,
        usb_serial: str | None = None,
        baudrate: int = 19200,
    ):
        super().__init__()
        self._port = port
        self._usb_serial = usb_serial
        self._baudrate = baudrate
        self._serial: serial.Serial | None = None

    def _open(self) -> None:
        # Enumerated on every open, so a replug that renames the port
        # is picked up by the next reconnect.
        if self._port:
            self.device = VcpDeviceInfo(self._port, "", "")
        else:
            self.device = _select_vcp_device(
                list_vcp_devices(), self._usb_serial
            )
        logger.info(
            f"USB device: port={self.device.port} "
            f"description={self.device.description!r} "
            f"serial={self.device.serial!r}"
        )
        try:
            port = serial.Serial(
                port=self.device.port,
                baudrate=self._baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=self._READ_TIMEOUT_S,
                write_timeout=self._WRITE_TIMEOUT_S,
                rtscts=False,
                dsrdtr=False,
            )
        except serial.SerialException as e:
            # Busy or denied on a port that enumerated is not a
            # missing device; say the port is held.
            if e.errno in (errno.EBUSY, errno.EACCES):
                raise ConnectionError(
                    f"USB port in use (another app or a stale "
                    f"connection): {self.device.port}"
                ) from e
            raise
        port.rts = False
        port.dtr = False
        port.reset_input_buffer()
        port.reset_output_buffer()
        time.sleep(0.1)
        self._serial = port

    def _close(self) -> None:
        if self._serial:
            try:
                self._serial.close()
            except serial.SerialException as e:
                logger.warning(f"Error closing USB serial port: {e}")
        self._serial = None

    def _raw_read(self) -> bytes:
        # Asking for what is already buffered (at least one byte)
        # returns as soon as a reply lands. A fixed large size would
        # hold every ACK for the whole 0.1 s timeout.
        assert self._serial is not None
        return self._serial.read(max(1, self._serial.in_waiting))

    def _raw_write(self, data: bytes) -> None:
        # No flush(): tcdrain has no timeout, while write() is bounded
        # by write_timeout, like FT_Write by FT_SetTimeouts.
        if not self._serial:
            raise ConnectionError("USB serial port not open")
        self._serial.write(data)

    def _raw_write_some(self, data: bytes) -> int:
        # pyserial's write() raises on write_timeout without saying
        # how much went in, so it cannot be continued. Its posix port
        # is opened O_NONBLOCK, so waiting for room and then writing
        # what fits gives the exact count.
        if not self._serial:
            raise ConnectionError("USB serial port not open")
        if sys.platform == "win32":
            # serialwin32 has no fd to wait on. A timeout raises, and
            # the job fails rather than guess what the device took.
            self._serial.write(data)
            return len(data)
        fd = self._serial.fileno()
        _, writable, _ = select.select([], [fd], [], self._WRITE_TIMEOUT_S)
        if not writable:
            return 0
        try:
            return os.write(fd, data)
        except BlockingIOError:
            return 0

    def _raw_purge(self) -> None:
        if self._serial:
            self._serial.reset_input_buffer()


class _D2xxBackend(_UsbBackendBase):
    """
    d2xx backend: ctypes binding of the FTDI D2XX DLL.

    The open sequence matches FUN_10001C80 from the owner's decompile
    brief (docs/reference/rdcam_usb.md, "The open sequence") exactly,
    in order, including the asymmetric setUSBParameters(1024, 1204)
    reproduced
    verbatim rather than "corrected". FT_ResetDevice failing aborts
    the open with no further calls made, per the brief.
    """

    _READ_TIMEOUT_MS = 100
    _WRITE_TIMEOUT_MS = 1000
    _BAUD_RATE = 19200

    def __init__(
        self,
        usb_serial: str | None,
        library: D2xxLibrary | None = None,
    ):
        super().__init__()
        self._usb_serial = usb_serial
        self._library = library
        self._handle = None

    def _open(self) -> None:
        lib = self._library
        if lib is None:
            lib = D2xxLibrary(load_d2xx_dll())
            self._library = lib

        devices = lib.list_devices()
        index = _select_device_index(devices, self._usb_serial)
        self.device = next((d for d in devices if d.index == index), None)

        handle = lib.open(index)
        status = lib.reset_device(handle)
        if status != FT_OK:
            raise ConnectionError(
                f"FT_ResetDevice failed with FT_STATUS {status} for "
                f"device index {index}; aborting open."
            )
        time.sleep(0.1)
        lib.set_data_characteristics(handle, 8, 0, 0)
        lib.set_usb_parameters(handle, 1024, 1204)
        lib.set_deadman_timeout(handle, 0xFFFFFFFF)
        lib.set_timeouts(
            handle, self._READ_TIMEOUT_MS, self._WRITE_TIMEOUT_MS
        )
        lib.set_baud_rate(handle, self._BAUD_RATE)
        lib.purge(handle, FT_PURGE_RX | FT_PURGE_TX)
        lib.clr_rts(handle)
        lib.clr_dtr(handle)
        time.sleep(0.1)
        lib.set_reset_pipe_retry_count(handle, 100)
        self._handle = handle

    def _close(self) -> None:
        if self._handle is not None and self._library is not None:
            self._library.close(self._handle)
        self._handle = None

    def _raw_read(self) -> bytes:
        assert self._library is not None and self._handle is not None
        return self._library.read(self._handle, _READ_CHUNK_SIZE)

    def _raw_write(self, data: bytes) -> None:
        if self._handle is None or self._library is None:
            raise ConnectionError("D2XX device not open")
        self._library.write(self._handle, data)

    def _raw_write_some(self, data: bytes) -> int:
        # FT_Write returns, with what it wrote, once the write timeout
        # of FT_SetTimeouts runs out.
        if self._handle is None or self._library is None:
            raise ConnectionError("D2XX device not open")
        return self._library.write(self._handle, data)

    def _raw_purge(self) -> None:
        if self._handle is not None and self._library is not None:
            self._library.purge(self._handle, FT_PURGE_RX | FT_PURGE_TX)


class RuidaUsbTransport:
    """
    Ruida L2 transport over a direct USB link.

    Duck-type compatible with the subset of RuidaTransport's surface
    RuidaClient actually uses (decoded_received, is_connected,
    connect/disconnect, send_command, send, status_changed), so it can
    be passed directly to RuidaClient(transport) in place of a
    RuidaTransport(UdpTransport(...)). Pass jog_transport=None: USB is
    a single stream, there is no separate jog port.
    """

    # Length in bytes of a "DA 01" memory-read reply: opcode(2) +
    # address(2) + one encode35 value(5). Matches ruida_server.py's
    # response builder (`b"\xda\x01" + data[2:4] + encoded`) and
    # RuidaClient._handle_response's parser
    # (`len(data) >= 9 and data[0] == 0xDA and data[1] == 0x01`).
    _DA01_REPLY_LEN = 9

    def __init__(
        self,
        backend: Backend | None = None,
        port: str | None = None,
        baudrate: int = 19200,
        usb_serial: str | None = None,
        magic: int = 0x88,
        *,
        d2xx_library: D2xxLibrary | None = None,
    ):
        """
        Args:
            backend: "vcp" (pyserial) or "d2xx" (ctypes D2XX binding).
                Defaults to "d2xx" on Windows, "vcp" elsewhere.
            port: For backend="vcp", open this serial device path or
                COM port as given instead of enumerating FTDI ports.
            baudrate: Baud rate for backend="vcp" (nominal 19200; an
                FT245 FIFO ignores it). backend="d2xx" always uses a
                fixed 19200, per step 8 of the open sequence.
            usb_serial: FTDI serial number to pin. When set, only
                that device is opened. When unset, the only FTDI
                device is used, or with several the first, and the
                others are logged as a warning.
            magic: Swizzle magic key. Magic auto-detection, which
                RuidaTransport performs for UDP multi-controller
                discovery, is out of scope here.
            d2xx_library: Inject a D2xxLibrary-compatible object
                (for tests); when None, the real ctypes binding is
                lazily loaded on connect().
        """
        if backend is None:
            backend = "d2xx" if sys.platform == "win32" else "vcp"

        self._raw: _UsbBackendBase
        if backend == "vcp":
            self._raw = _VcpBackend(port, usb_serial, baudrate)
        elif backend == "d2xx":
            self._raw = _D2xxBackend(usb_serial, library=d2xx_library)
        else:
            raise ValueError(f"Unknown backend: {backend!r}")

        self._codec = RuidaCodec(magic)
        self._rx_buffer = bytearray()

        self.decoded_received = Signal()
        self.status_changed = Signal()

        self._raw.received.connect(self._on_raw_received)
        self._raw.status_changed.connect(self._on_status_changed)

    @property
    def is_connected(self) -> bool:
        return self._raw.is_connected

    @property
    def device(self) -> VcpDeviceInfo | D2xxDeviceInfo | None:
        """The device the last connect() opened, or None."""
        return self._raw.device

    async def connect(self) -> None:
        await self._raw.connect()

    async def disconnect(self) -> None:
        await self._raw.disconnect()

    async def purge(self) -> None:
        await self._raw.purge()
        self._rx_buffer.clear()

    async def send(self, data: bytes) -> None:
        """Send already-encoded bytes without framing/swizzling."""
        logger.debug(
            f"TX (raw): {data!r}",
            extra={
                "log_category": "RAW_IO",
                "direction": "TX",
                "data": data,
            },
        )
        await self._raw.send(data)

    async def send_command(self, command: bytes) -> None:
        """
        Swizzle a command and send it, with NO checksum prefix.

        This is the USB-specific deviation from
        RuidaTransport.send_command(), which additionally calls
        frame_packet() to add the 2-byte UDP checksum. It mirrors
        RuidaTransport.send_response(), which is already swizzle-only.

        Args:
            command: Unswizzled command bytes.
        """
        logger.debug(
            f"TX: {command!r}",
            extra={
                "log_category": "RAW_IO",
                "direction": "TX",
                "data": command,
            },
        )
        swizzled = self._codec.swizzle(command)
        await self._raw.send(swizzled)

    async def stream_command(
        self, command: bytes, should_stop: Callable[[], bool]
    ) -> bool:
        """
        Swizzle a job chunk and write all of it, paced by the FIFO.

        A full FIFO is waited out, one write timeout at a time, and
        the write carries on from the first byte the device has not
        taken: nothing is ever sent twice. The chunk is finished while
        bytes still flow, so it never ends on half a command; it is
        abandoned only when a stop is asked for while the FIFO takes
        nothing, since then nothing reaches the controller anyway.

        Args:
            command: Unswizzled job chunk, whole commands only.
            should_stop: Asked after every write that took nothing.

        Returns:
            True once every byte is in, False if abandoned.
        """
        logger.debug(
            f"TX: {command!r}",
            extra={
                "log_category": "RAW_IO",
                "direction": "TX",
                "data": command,
            },
        )
        swizzled = self._codec.swizzle(command)
        sent = 0
        while sent < len(swizzled):
            taken = await self._raw.send_some(swizzled[sent:])
            sent += taken
            if taken:
                continue
            logger.debug(
                f"USB FIFO full, {sent}/{len(swizzled)} bytes of the "
                f"chunk in; waiting"
            )
            if should_stop():
                return False
        return True

    def _on_raw_received(self, sender, data: bytes) -> None:
        """
        Buffer incoming bytes and emit whole, unswizzled replies.

        A USB read() boundary is not a message boundary: the
        controller's DA 01 reply has arrived as a 1-byte read, then an
        8-byte one. Bytes are unswizzled on arrival (the swizzle is
        per byte) and split on MSB-set opcodes, as split_commands
        splits a job. A DA 01 reply is emitted once all 9 bytes are
        in; any other opcode is a 1-byte status reply. Payload bytes
        with no opcode before them, and a DA reply cut short by the
        next opcode, are dropped.
        """
        self._rx_buffer.extend(self._codec.unswizzle(data))
        while self._rx_buffer:
            start = next(
                (i for i, b in enumerate(self._rx_buffer) if b >= 0x80),
                len(self._rx_buffer),
            )
            if start == 0 and self._rx_buffer[0] == 0xDA:
                body = self._rx_buffer[1 : self._DA01_REPLY_LEN]
                start = next(
                    (i for i, b in enumerate(body, 1) if b >= 0x80), 0
                )
            if start:
                logger.debug(
                    f"RX dropped, not a whole reply: "
                    f"{bytes(self._rx_buffer[:start])!r}"
                )
                del self._rx_buffer[:start]
                continue
            if self._rx_buffer[0] == 0xDA:
                if len(self._rx_buffer) < self._DA01_REPLY_LEN:
                    return  # wait for the rest of the reply
                msg_len = self._DA01_REPLY_LEN
            else:
                msg_len = 1
            unswizzled = bytes(self._rx_buffer[:msg_len])
            del self._rx_buffer[:msg_len]
            logger.debug(
                f"RX: {unswizzled!r}",
                extra={
                    "log_category": "RAW_IO",
                    "direction": "RX",
                    "data": unswizzled,
                },
            )
            self.decoded_received.send(self, data=unswizzled)

    def _on_status_changed(
        self, sender, status: TransportStatus, message: str = ""
    ) -> None:
        self.status_changed.send(self, status=status, message=message)
