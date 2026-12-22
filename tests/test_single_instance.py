"""
Tests for the single-instance guard (see swiftcut.single_instance).

Pure socket-level tests: no Gtk/Adw import and no GTK application is
ever created here, per the guard's own design goal of detecting a
duplicate launch before any GTK object exists.
"""

import errno
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import ModuleType

import pytest

from swiftcut import single_instance
from swiftcut.single_instance import SingleInstanceGuard


def _free_port() -> int:
    """An ephemeral port free right now, for test isolation."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def test_first_guard_acquires_and_second_does_not():
    port = _free_port()
    first = SingleInstanceGuard(port=port)
    second = SingleInstanceGuard(port=port)
    try:
        assert first.acquire() is True
        assert second.acquire() is False
    finally:
        assert first._sock is not None
        first._sock.close()


def test_second_instance_notifies_the_primary():
    port = _free_port()
    first = SingleInstanceGuard(port=port)
    second = SingleInstanceGuard(port=port)
    assert first.acquire() is True

    received = threading.Event()
    first.listen(lambda: received.set())

    assert second.acquire() is False
    second.notify_primary()

    assert received.wait(timeout=2.0), (
        "the primary instance was never notified of the second launch"
    )
    assert first._sock is not None
    first._sock.close()


def test_notify_primary_does_not_raise_when_nothing_is_listening():
    """
    Best-effort: if the primary vanished between acquire() failing and
    notify_primary() running, this must not crash the exiting launch.
    """
    port = _free_port()
    guard = SingleInstanceGuard(port=port)
    guard.notify_primary()


@pytest.fixture
def held_port():
    """
    A port somebody else has. Give it what that program does with a
    connection; without, it never answers.
    """
    listener = socket.create_server(("127.0.0.1", 0))

    def serve(handle):
        def run():
            while True:
                try:
                    conn, _address = listener.accept()
                except OSError:
                    return
                with conn:
                    handle(conn)

        threading.Thread(target=run, daemon=True).start()

    yield listener.getsockname()[1], serve
    listener.close()


def _close(*guards):
    for guard in guards:
        guard._release_lock()
        if guard._sock is not None:
            guard._sock.close()


def _answer(text):
    def handle(conn):
        conn.recv(64)
        conn.sendall(text)

    return handle


@pytest.mark.parametrize(
    "handle",
    [
        None,
        _answer(b"swiftcut somebody-else"),
        _answer(b"HTTP/1.1 400 Bad Request"),
    ],
    ids=["silent", "another user's SwiftCut", "another program"],
)
def test_a_port_somebody_else_has_does_not_stop_swiftcut(
    held_port, monkeypatch, handle
):
    monkeypatch.setattr(single_instance, "_ANSWER_TIMEOUT_S", 0.2)
    port, serve = held_port
    if handle is not None:
        serve(handle)
    first = SingleInstanceGuard(port)
    second = SingleInstanceGuard(port)
    presented = threading.Event()
    try:
        assert first.acquire() is True
        first.listen(presented.set)

        # This user's own second launch still finds the first.
        assert second.acquire() is False
        second.notify_primary()
        assert presented.wait(2)
    finally:
        _close(first, second)


def test_a_swiftcut_from_before_the_lock_file_is_still_found(held_port):
    """It has the port, no lock, and closes without an answer."""
    port, serve = held_port
    heard = []
    serve(lambda conn: heard.append(conn.recv(64)))
    guard = SingleInstanceGuard(port)

    assert guard.acquire() is False
    guard.notify_primary()

    assert guard._lock_fd is None
    assert heard[0] == b"who"


def test_this_users_swiftcut_is_found_without_its_lock_file(
    monkeypatch, tmp_path
):
    """Its folder was cleaned, or the two were started with another
    folder for temporary files each."""
    port = _free_port()
    first = SingleInstanceGuard(port)
    presented = threading.Event()
    try:
        assert first.acquire() is True
        first.listen(presented.set)
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))

        assert SingleInstanceGuard(port).acquire() is False

        # Being asked is not being opened a second time.
        assert not presented.wait(0.2)
    finally:
        _close(first)


def test_it_is_found_on_another_port_without_its_lock_file(
    held_port, monkeypatch, tmp_path
):
    """Somebody else has the port and the lock file got lost."""
    monkeypatch.setattr(single_instance, "_ANSWER_TIMEOUT_S", 0.5)
    port, _serve = held_port
    first = SingleInstanceGuard(port)
    second = SingleInstanceGuard(port)
    presented = threading.Event()
    try:
        assert first.acquire() is True
        first.listen(presented.set)
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))

        assert second.acquire() is False

        second.notify_primary()
        assert presented.wait(2)
    finally:
        _close(first, second)


def test_the_running_swiftcut_keeps_its_lock_file_fresh(monkeypatch, tmp_path):
    """The system deletes temporary files nobody touched for days."""
    monkeypatch.setattr(single_instance, "_REFRESH_S", 0.05)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    guard = SingleInstanceGuard(_free_port())
    try:
        assert guard.acquire() is True
        (lock_file,) = tmp_path.iterdir()
        os.utime(lock_file, (0, 0))
        guard.listen(lambda: None)

        deadline = time.monotonic() + 5
        while lock_file.stat().st_mtime == 0:
            assert time.monotonic() < deadline
            time.sleep(0.01)
    finally:
        _close(guard)


def test_without_a_lock_file_the_port_decides(
    held_port, monkeypatch, tmp_path
):
    """As before there was one: a second SwiftCut never opens."""
    missing = tmp_path / "missing"
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(missing))
    port, _serve = held_port
    guard = SingleInstanceGuard(_free_port())
    try:
        assert guard.acquire() is True
        assert SingleInstanceGuard(port).acquire() is False
    finally:
        _close(guard)


def test_a_failed_connection_does_not_end_the_guard(monkeypatch):
    """The lock must not be given back while the window is open."""
    port = _free_port()
    first = SingleInstanceGuard(port)
    second = SingleInstanceGuard(port)
    assert first.acquire() is True
    listener = first._sock
    assert listener is not None

    class _Flaky:
        failures = 1

        def settimeout(self, seconds):
            pass

        def accept(self):
            if self.failures:
                self.failures -= 1
                raise OSError(errno.EMFILE, "Too many open files")
            return listener.accept()

    first._sock = _Flaky()  # type: ignore[assignment]
    presented = threading.Event()
    first.listen(presented.set)
    first._sock = listener
    try:
        assert second.acquire() is False
        second.notify_primary()
        assert presented.wait(2)
    finally:
        _close(first, second)


@pytest.mark.skipif(sys.platform == "win32", reason="ends it by a signal")
def test_a_killed_swiftcut_leaves_nothing_that_stops_the_next():
    """Not even with a child process of its own still running."""
    port = _free_port()
    child = "import time; time.sleep(60)"
    code = f"""
import subprocess, sys, time
from swiftcut.single_instance import SingleInstanceGuard
guard = SingleInstanceGuard({port})
assert guard.acquire()
print(subprocess.Popen([sys.executable, "-c", {child!r}]).pid, flush=True)
time.sleep(60)
"""
    running = subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, text=True
    )
    assert running.stdout is not None
    worker = int(running.stdout.readline())
    guard = SingleInstanceGuard(port)
    try:
        assert SingleInstanceGuard(port).acquire() is False
        running.kill()
        running.wait(10)

        assert guard.acquire() is True
    finally:
        running.kill()
        running.stdout.close()
        os.kill(worker, signal.SIGKILL)
        _close(guard)


def test_an_answer_in_two_pieces_is_understood(held_port):
    port, serve = held_port
    name = SingleInstanceGuard(port)._name()

    def handle(conn):
        conn.recv(64)
        conn.sendall(name[:5])
        time.sleep(0.05)
        conn.sendall(name[5:])

    serve(handle)
    guard = SingleInstanceGuard(port)
    try:
        assert guard.acquire() is False
    finally:
        _close(guard)


def test_a_read_only_lock_file_still_locks(held_port, monkeypatch, tmp_path):
    """Somebody else has the port, so SwiftCut listens on another one."""
    monkeypatch.setattr(single_instance, "_ANSWER_TIMEOUT_S", 0.2)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    port, _serve = held_port
    first = SingleInstanceGuard(port)
    try:
        assert first.acquire() is True
        (lock_file,) = tmp_path.iterdir()
        lock_file.chmod(0o444)
        second = SingleInstanceGuard(port)
        assert second.acquire() is False
        assert second._listen_port == first._listen_port
    finally:
        _close(first)


def test_a_swiftcut_past_four_taken_ports_is_found_without_its_lock(
    monkeypatch, tmp_path
):
    """Four other programs had the first ports when it started."""
    monkeypatch.setattr(single_instance, "_ANSWER_TIMEOUT_S", 0.5)
    port = _free_port()
    others = []
    for taken in range(port, port + 4):
        try:
            others.append(socket.create_server(("127.0.0.1", taken)))
        except OSError:
            pass  # Taken as it is.
    first = SingleInstanceGuard(port)
    second = SingleInstanceGuard(port)
    try:
        assert first.acquire() is True
        assert first._listen_port >= port + 4
        first.listen(lambda: None)
        for other in others:
            other.close()
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))

        assert second.acquire() is False
    finally:
        _close(first, second)


def test_two_windows_accounts_of_one_name_are_two_users(monkeypatch):
    """The school's alex and the laptop's own."""
    source = Path(single_instance.__file__).read_text()
    windows: dict = {}
    with monkeypatch.context() as patch:
        patch.setattr(sys, "platform", "win32")
        patch.setitem(sys.modules, "msvcrt", ModuleType("msvcrt"))
        code = compile(source, "single_instance", "exec")
        exec(code, windows)  # noqa: S102 - the module itself, as on Windows
    monkeypatch.setenv("USERNAME", "alex")
    names = set()
    for domain in ("SCHOOL", "LAPTOP"):
        monkeypatch.setenv("USERDOMAIN", domain)
        names.add(windows["SingleInstanceGuard"]()._name())
    assert len(names) == 2


def test_a_question_in_two_pieces_is_answered():
    """Taken for another message, it opened a second window later on."""
    guard = SingleInstanceGuard(_free_port())
    question = single_instance._WHO_MESSAGE
    shown = []
    assert guard.acquire()
    try:
        guard.listen(lambda: shown.append(True))
        address = ("127.0.0.1", guard._listen_port)
        with socket.create_connection(address, timeout=2) as conn:
            for part in (question[:1], question[1:]):
                conn.sendall(part)
                time.sleep(0.05)
            conn.shutdown(socket.SHUT_WR)
            assert conn.recv(64) == guard._name()
        assert not shown
    finally:
        _close(guard)
