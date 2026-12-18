"""
A Ruida controller that is not plugged in over USB is waited for at
a short interval; every other failure keeps RECONNECT_INTERVAL. The
log hears about an absent device once a minute. Mock ports only.
"""

import asyncio
import logging
from types import SimpleNamespace

import pytest
from test_ruida_usb_wiring import (
    _FTDI_PORT,
    _USB,
    _ControllerPort,
    _wait_until,
)

from swiftcut.machine.driver.ruida import ruida_driver as rd
from swiftcut.machine.driver.ruida.ruida_driver import RuidaDriver
from swiftcut.machine.models.machine import Machine
from swiftcut.machine.transport import TransportStatus

SHORT = 0.05


@pytest.fixture
def usb(lite_context, mocker, monkeypatch):
    monkeypatch.setattr(RuidaDriver, "USB_ABSENT_RETRY_INTERVAL", SHORT)
    monkeypatch.setattr(RuidaDriver, "RECONNECT_INTERVAL", 30.0)
    mocker.patch(f"{_USB}.serial.Serial", return_value=_ControllerPort())
    comports = mocker.patch(f"{_USB}.list_ports.comports", return_value=[])
    driver = RuidaDriver(lite_context, Machine(lite_context))
    driver._setup_implementation(connection="usb", usb_backend="vcp")
    statuses: list[tuple] = []
    driver.connection_status_changed.connect(
        lambda sender, status, message="": statuses.append((status, message)),
        weak=False,
    )
    return driver, comports, statuses


@pytest.mark.asyncio
async def test_connects_within_one_short_interval_of_the_plug_in(usb):
    driver, comports, _ = usb
    await driver._connect_implementation()
    try:
        assert await _wait_until(lambda: comports.call_count >= 4)
        assert not driver.is_connected
        comports.return_value = [_FTDI_PORT]
        assert await _wait_until(
            lambda: driver.is_connected, timeout=3 * SHORT + 1.5
        )
    finally:
        await driver.cleanup()


@pytest.mark.asyncio
async def test_one_error_status_and_no_other_kind_for_the_banner(usb):
    driver, comports, statuses = usb
    await driver._connect_implementation()
    try:
        assert await _wait_until(lambda: comports.call_count >= 6)
    finally:
        await driver.cleanup()
    # The banner shows on ERROR or SLEEPING and stays; each retry
    # repeats the same cycle with the same message and nothing else.
    kinds = {s for s, _m in statuses}
    assert kinds <= {
        TransportStatus.CONNECTING,
        TransportStatus.ERROR,
        TransportStatus.SLEEPING,
        TransportStatus.CLOSING,
        TransportStatus.DISCONNECTED,
    }
    messages = {m for s, m in statuses if s == TransportStatus.ERROR}
    assert len(messages) == 1


@pytest.mark.asyncio
async def test_absent_device_is_logged_first_then_once_a_minute(
    usb, monkeypatch, caplog
):
    driver, comports, _ = usb
    clock = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(
        rd, "time", SimpleNamespace(monotonic=lambda: clock.now)
    )

    def errors():
        return [
            r
            for r in caplog.records
            if r.getMessage().startswith("Connection error")
        ]

    with caplog.at_level(logging.INFO):
        await driver._connect_implementation()
        try:
            assert await _wait_until(lambda: comports.call_count >= 6)
            assert len(errors()) == 1
            assert "No FTDI USB device" in errors()[0].getMessage()

            clock.now += 59.0
            n = comports.call_count
            assert await _wait_until(lambda: comports.call_count >= n + 3)
            assert len(errors()) == 1

            clock.now += 2.0
            assert await _wait_until(lambda: len(errors()) == 2)
            n = comports.call_count
            assert await _wait_until(lambda: comports.call_count >= n + 3)
            assert len(errors()) == 2

            comports.return_value = [_FTDI_PORT]
            assert await _wait_until(lambda: driver.is_connected, timeout=2)
        finally:
            await driver.cleanup()
    assert "Connected to Ruida controller over USB" in caplog.messages
    assert len(errors()) == 2


@pytest.mark.asyncio
async def test_cleanup_stops_the_loop_and_leaves_no_task(usb):
    driver, comports, _ = usb
    before = {t for t in asyncio.all_tasks() if not t.done()}
    await driver._connect_implementation()
    assert await _wait_until(lambda: comports.call_count >= 3)
    task = driver._connection_task
    await driver.cleanup()
    n = comports.call_count
    await asyncio.sleep(4 * SHORT)
    assert task.done()
    assert driver._connection_task is None
    assert comports.call_count == n
    after = {t for t in asyncio.all_tasks() if not t.done()}
    assert after - before == set()


@pytest.mark.asyncio
async def test_a_busy_port_keeps_the_normal_retry_interval(usb, mocker):
    """The device is there but held: not "absent", not the 1 s retry."""
    driver, comports, _ = usb
    comports.return_value = [_FTDI_PORT]
    mocker.patch(
        f"{_USB}.serial.Serial",
        side_effect=rd.ConnectionError("USB port in use")
        if hasattr(rd, "ConnectionError")
        else ConnectionError("USB port in use"),
    )
    await driver._connect_implementation()
    try:
        assert await _wait_until(lambda: comports.call_count >= 1)
        await asyncio.sleep(10 * SHORT)
    finally:
        await driver.cleanup()
    assert comports.call_count <= 2  # RECONNECT_INTERVAL is 30 s here
