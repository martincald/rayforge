"""
An unexpected exception is logged with its traceback and shown to the
user once, not once per repeat, whichever thread it came from.
"""

import asyncio
import logging
import sys
import threading

import pytest

from swiftcut.shared.util import safety_net


@pytest.fixture
def net(monkeypatch):
    shown = []
    now = [1000.0]
    monkeypatch.setattr(safety_net, "_clock", lambda: now[0])
    monkeypatch.setattr(safety_net, "_last_notice", float("-inf"))
    monkeypatch.setattr(safety_net, "_suppressed", 0)
    monkeypatch.setattr(safety_net, "_installed", False)
    monkeypatch.setattr(safety_net, "_settings_failed", False)
    monkeypatch.setattr(safety_net, "_settings_told", False)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    monkeypatch.setattr(sys, "unraisablehook", sys.unraisablehook)
    safety_net.set_notifier(shown.append)
    yield shown, now
    safety_net.set_notifier(None)


def _raise(text="boom"):
    try:
        raise ValueError(text)
    except ValueError:
        return sys.exc_info()


def test_the_error_is_logged_with_its_traceback(net, caplog):
    with caplog.at_level(logging.ERROR):
        safety_net.report(*_raise("the one under test"), where="a click")

    text = caplog.text
    assert "Unexpected error in a click" in text
    assert "Traceback (most recent call last)" in text
    assert "ValueError: the one under test" in text


def test_the_user_is_told_once_per_interval(net, caplog):
    shown, now = net

    for _ in range(50):
        safety_net.report(*_raise())

    assert len(shown) == 1
    assert "still running" in shown[0]
    now[0] += safety_net.MIN_INTERVAL_S + 1
    safety_net.report(*_raise())
    assert len(shown) == 2


def test_every_repeat_still_reaches_the_log(net, caplog):
    with caplog.at_level(logging.ERROR):
        for _ in range(5):
            safety_net.report(*_raise())

    assert caplog.text.count("Unexpected error in") == 5


def test_no_window_no_message(net):
    shown, _now = net
    safety_net.set_notifier(None)

    safety_net.report(*_raise())

    assert shown == []
    assert not safety_net.is_active()


def test_settings_that_cannot_be_saved_are_told_once(net, caplog):
    shown, _now = net

    for _ in range(3):
        safety_net.settings_not_saved(OSError("the disk is full"))

    assert shown == [safety_net.settings_message()]
    assert caplog.text.count("the disk is full") == 3


def test_settings_not_saved_during_startup_are_told_with_the_window(net):
    shown, _now = net
    safety_net.set_notifier(None)

    safety_net.settings_not_saved(OSError("the disk is full"))
    assert shown == []
    safety_net.set_notifier(shown.append)

    assert shown == [safety_net.settings_message()]


def test_a_failing_notifier_does_not_raise(net):
    def broken(_text):
        raise RuntimeError("no window")

    safety_net.set_notifier(broken)

    safety_net.report(*_raise())


def test_a_worker_thread_exception_is_reported(net, caplog):
    shown, _now = net
    safety_net.install()

    def work():
        raise ValueError("in a thread")

    with caplog.at_level(logging.ERROR):
        t = threading.Thread(target=work, name="worker-x")
        t.start()
        t.join()

    assert "Unexpected error in worker-x" in caplog.text
    assert "in a thread" in caplog.text
    assert len(shown) == 1


def test_the_asyncio_loop_exception_is_reported(net, caplog):
    shown, _now = net
    loop = asyncio.new_event_loop()
    loop.set_exception_handler(safety_net.asyncio_handler)

    async def bad():
        raise ValueError("in the loop")

    async def run():
        task = loop.create_task(bad())
        task.add_done_callback(lambda t: None)
        # a fire-and-forget task nobody awaits: its error is only
        # reported when it is collected
        await asyncio.sleep(0)

    with caplog.at_level(logging.ERROR):
        loop.call_soon(
            lambda: loop.call_exception_handler(
                {"message": "x", "exception": ValueError("in the loop")}
            )
        )
        loop.run_until_complete(run())
    loop.close()

    assert "in the loop" in caplog.text
    assert len(shown) == 1


def test_a_callback_error_after_startup_keeps_the_app_and_its_log(
    net, monkeypatch, caplog
):
    """
    PyGObject hands a callback's exception to sys.excepthook. Once the
    window is up the app's hook must tell the user and leave logging
    open: it used to call logging.shutdown(), which silenced the session
    log for the rest of the session after the first such error.
    """
    from swiftcut import app

    shown, _now = net
    closed = []
    monkeypatch.setattr(logging, "shutdown", lambda: closed.append(True))

    with caplog.at_level(logging.ERROR):
        for _ in range(3):
            app.handle_exception(*_raise("in a callback"))

    assert closed == []
    assert len(shown) == 1
    assert caplog.text.count("Unhandled exception") == 3
