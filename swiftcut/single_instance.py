"""
Single-instance guard for SwiftCut, for platforms where GApplication's
own uniqueness cannot be relied on.

GApplication normally uses D-Bus (Linux) or a platform-specific
backend to detect an already-running instance and hand off to it
instead of starting a duplicate. On this Windows build that backend
does not work: probing it (two processes registering
Gio.Application(application_id=...) with the same id) showed the
second process's get_is_remote() still False while the first was
alive and holding -- i.e. every launch believes it is the primary
instance. On the Ruida driver this matters more than for most GTK
apps: a second launch would try to bind the same fixed local UDP
response port (RuidaDriver.RESPONSE_PORT) the first already holds,
producing exactly the silent "port in use" symptom this package's
diagnostics were built to catch.

This is a minimal, GTK-independent replacement. A lock file of this
user, held by the system for as long as the process lives, says whether
SwiftCut is running. A fixed localhost TCP port is the signal channel: a
later launch connects to it and sends one message to ask the primary to
present its window. The port is the same for everybody on the computer,
so another program or another user's SwiftCut may have it; the primary
then listens on any free port and leaves its number in the lock file.
"""

import errno
import logging
import os
import socket
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger(__name__)

# Arbitrary and namespaced away from every port this application
# actually talks to (Ruida: 50200, 50207, 40200; the simulator/e2e
# tests use their own loopback ports again distinct from these).
GUARD_PORT = 51987
_PRESENT_MESSAGE = b"present"
# Asks whose SwiftCut has the port. One from before this message closes
# the connection without an answer.
_WHO_MESSAGE = b"who"
_ANSWER_TIMEOUT_S = 2.0
# What accept() raises once the listener is shut down or closed. Any
# other error passes, and the listener is still there.
_CLOSED_ERRNOS = frozenset({errno.EBADF, errno.EINVAL, errno.ENOTSOCK})

if sys.platform == "win32":
    import msvcrt

    # Windows lets nobody else read a locked byte: one after the text.
    _LOCKED_BYTE = 1024

    def _user() -> str:
        return os.environ.get("USERNAME", "")

    def _lock(fd: int) -> None:
        os.lseek(fd, _LOCKED_BYTE, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except PermissionError as e:
            raise BlockingIOError(e.errno, e.strerror) from e

else:
    import fcntl

    def _user() -> str:
        return str(os.getuid())

    def _lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


class SingleInstanceGuard:
    """
    Detects whether this is the first SwiftCut instance of this user.

    Usage::

        guard = SingleInstanceGuard()
        if guard.acquire():
            guard.listen(lambda: GLib.idle_add(present_window))
            # ... continue normal startup ...
        else:
            guard.notify_primary()
            # ... exit without creating a window ...
    """

    def __init__(self, port: int = GUARD_PORT):
        self._port = port
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._lock_fd: int | None = None

    def acquire(self) -> bool:
        """
        Try to become the primary instance.

        Returns True if this process is now the primary, False if
        another SwiftCut of this user is.
        """
        try:
            self._take_lock()
        except BlockingIOError:
            return False
        except OSError as e:
            # No way to tell who has the port: take it for SwiftCut.
            logger.warning(f"Could not use the instance lock: {e}")
        sock = self._bind(self._port)
        has_lock = self._lock_fd is not None
        if sock is None and has_lock and self._port_is_foreign():
            logger.info(f"Port {self._port} is not this user's SwiftCut")
            sock = self._bind(0)
        if sock is None:
            self._release_lock()
            return False
        self._sock = sock
        self._port = sock.getsockname()[1]
        self._write_port()
        return True

    @staticmethod
    def _bind(port: int) -> socket.socket | None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", port))
            sock.listen(1)
        except OSError:
            sock.close()
            return None
        return sock

    def _take_lock(self) -> None:
        """
        Locks this user's lock file. Raises BlockingIOError if a running
        SwiftCut has it, another OSError if there can be no lock here.
        """
        # On the computer itself, not in a home on the network. Never
        # deleted: a file made anew could be locked a second time.
        name = f"swiftcut-{_user()}-{self._port}.lock"
        path = Path(tempfile.gettempdir()) / name
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o600)
        try:
            _lock(fd)
        except BlockingIOError:
            self._port = self._read_port(fd)
            os.close(fd)
            raise
        except OSError:
            os.close(fd)
            raise
        self._lock_fd = fd

    def _release_lock(self) -> None:
        if self._lock_fd is not None:
            os.close(self._lock_fd)
            self._lock_fd = None

    def _read_port(self, fd: int) -> int:
        """Where the primary listens, by its lock file."""
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            port = int(os.read(fd, 16))
        except (OSError, ValueError):
            return self._port
        return port if 0 < port < 65536 else self._port

    def _write_port(self) -> None:
        if self._lock_fd is None:
            return
        try:
            os.lseek(self._lock_fd, 0, os.SEEK_SET)
            os.write(self._lock_fd, f"{self._port:<16}".encode())
        except OSError as e:
            logger.warning(f"Could not write the instance lock: {e}")

    def _port_is_foreign(self) -> bool:
        """
        Whether what has the port is clearly not this user's SwiftCut.
        Asked with this user's lock in hand, so no SwiftCut that uses
        the lock is running and silence is not one that is busy.
        """
        address = ("127.0.0.1", self._port)
        try:
            with socket.create_connection(
                address, timeout=_ANSWER_TIMEOUT_S
            ) as sock:
                sock.sendall(_WHO_MESSAGE)
                sock.shutdown(socket.SHUT_WR)
                answer = sock.recv(64)
        except OSError:
            return True
        return answer not in (b"", self._name())

    @staticmethod
    def _name() -> bytes:
        return f"swiftcut {_user()}".encode()[:64]

    def listen(self, on_second_instance: Callable[[], None]) -> None:
        """
        Start reacting to later launches, in a background thread.

        Only valid after a successful acquire(). ``on_second_instance``
        is called from that background thread, not the caller's -- a
        GTK caller must hop back to the main loop itself (e.g. via
        GLib.idle_add) before touching any widget.
        """
        assert self._sock is not None
        listener = self._sock

        def _serve() -> None:
            while True:
                try:
                    conn, _addr = listener.accept()
                except OSError as e:
                    if e.errno in _CLOSED_ERRNOS:
                        self._release_lock()
                        return
                    time.sleep(0.1)
                    continue
                with conn:
                    try:
                        conn.settimeout(_ANSWER_TIMEOUT_S)
                        message = conn.recv(64)
                        if message == _WHO_MESSAGE:
                            conn.sendall(self._name())
                            continue
                    except OSError:
                        continue
                on_second_instance()

        self._thread = threading.Thread(
            target=_serve, name="single-instance-guard", daemon=True
        )
        self._thread.start()

    def notify_primary(self) -> None:
        """
        Ask the primary instance (already holding the port) to
        present its window.

        Best-effort: a failure here just means this launch exits
        without raising the other window, which is no worse than the
        duplicate launch this guard exists to prevent.
        """
        try:
            with socket.create_connection(
                ("127.0.0.1", self._port), timeout=1.0
            ) as sock:
                sock.sendall(_PRESENT_MESSAGE)
        except OSError as e:
            logger.warning(f"Could not notify the running instance: {e}")
