"""SwiftCut can be opened again right after it was closed."""

import socket
import subprocess
import sys

import pytest

from swiftcut.single_instance import SingleInstanceGuard

RUNNING_APP = """
import sys
from swiftcut.single_instance import SingleInstanceGuard
guard = SingleInstanceGuard(int(sys.argv[1]))
assert guard.acquire()
guard.listen(lambda: None)
print("open", flush=True)
sys.stdin.read()
"""


@pytest.fixture
def port():
    with socket.create_server(("127.0.0.1", 0)) as free:
        return free.getsockname()[1]


@pytest.mark.parametrize("opened_twice", [False, True])
def test_swiftcut_opens_again_once_it_was_closed(port, opened_twice):
    """The student may have opened it twice before closing the window.

    Which side of the second launch's connection closes first is up to
    the system; here it is the running app, 5 times in 20 when measured
    with notify_primary in two processes.
    """
    with subprocess.Popen(
        [sys.executable, "-c", RUNNING_APP, str(port)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as running:
        assert running.stdout is not None
        assert running.stdout.readline() == "open\n"
        if opened_twice:
            address = ("127.0.0.1", port)
            with socket.create_connection(address, timeout=5) as second:
                second.sendall(b"present")
                assert second.recv(1) == b""  # the running app closed it
        running.kill()  # the running app ends

    again = SingleInstanceGuard(port)
    opened = again.acquire()
    if again._sock is not None:
        again._sock.close()

    assert opened
