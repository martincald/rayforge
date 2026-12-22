"""SwiftCut can be opened again right after it was closed."""

import socket

import pytest

from swiftcut.single_instance import SingleInstanceGuard


@pytest.fixture
def port():
    with socket.create_server(("127.0.0.1", 0)) as free:
        return free.getsockname()[1]


@pytest.mark.parametrize(
    "opened_twice",
    [
        False,
        pytest.param(
            True,
            marks=pytest.mark.xfail(
                strict=True, reason="the closed connection holds the port"
            ),
        ),
    ],
)
def test_swiftcut_opens_again_once_it_was_closed(port, opened_twice):
    """The student may have opened it twice before closing the window.

    Which side of the second launch's connection closes first is up to
    the system; here it is the running app, 5 times in 20 when measured
    with notify_primary in two processes.
    """
    running = SingleInstanceGuard(port)
    assert running.acquire()
    running.listen(lambda: None)
    if opened_twice:
        address = ("127.0.0.1", port)
        with socket.create_connection(address, timeout=5) as second:
            second.sendall(b"present")
            assert second.recv(1) == b""  # the running app has closed it
    assert running._sock is not None
    assert running._thread is not None
    running._sock.shutdown(socket.SHUT_RDWR)  # the running app ends
    running._thread.join(5)
    running._sock.close()

    again = SingleInstanceGuard(port)
    opened = again.acquire()
    if again._sock is not None:
        again._sock.close()

    assert opened
