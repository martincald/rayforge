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
then listens on one of the next ones and leaves its number in the lock
file. Should that file get lost, those few ports still tell.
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
# So many from there on are tried when somebody else has the first. A
# lost lock file leaves only them to look at, so they have to be enough.
_PORT_COUNT = 16
_PRESENT_MESSAGE = b"present"
# Asks whose SwiftCut has the port. One from before this message closes
# the connection without an answer.
_WHO_MESSAGE = b"who"
_ANSWER_TIMEOUT_S = 2.0
# A lock file is written again this often: systems delete temporary
# files that nobody has touched for some days.
_REFRESH_S = 600.0
# What accept() raises once the listener is shut down or closed. Any
# other error passes, and the listener is still there.
_CLOSED_ERRNOS = frozenset({errno.EBADF, errno.EINVAL, errno.ENOTSOCK})

if sys.platform == "win32":
    import msvcrt

    # Windows lets nobody else read a locked byte: one after the text.
    _LOCKED_BYTE = 1024

    def _user() -> str:
        # A school account and a local one can have the same name.
        parts = (os.environ.get(k, "") for k in ("USERDOMAIN", "USERNAME"))
        return ".".join(parts)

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


def _read(sock: socket.socket) -> bytes:
    """All that the other side sends, up to 64 bytes."""
    message = b""
    while part := sock.recv(64 - len(message)):
        message += part
    return message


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
        self._listen_port = port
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
        if self._lock_fd is None:
            sock = self._bind(self._port)
        else:
            sock = self._claim_port()
        if sock is None:
            self._release_lock()
            return False
        self._sock = sock
        self._listen_port = sock.getsockname()[1]
        self._write_port()
        return True

    def _claim_port(self) -> socket.socket | None:
        """
        The first free port, once none of them is a SwiftCut of this
        user; None if one is. To be called with the lock in hand.
        """
        free = None
        for port in range(self._port, self._port + _PORT_COUNT):
            sock = self._bind(port)
            if sock is None:
                if self._is_ours(port):
                    self._listen_port = port
                    if free is not None:
                        free.close()
                    return None
                logger.info(f"Port {port} is not this user's SwiftCut")
            elif free is None:
                free = sock
            else:
                sock.close()
        return free or self._bind(0)

    @staticmethod
    def _bind(port: int) -> socket.socket | None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", port))
            sock.listen(1)
        except (OSError, OverflowError):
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
        no_link = getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT | no_link, 0o600)
        except PermissionError:
            # A read-only file can be locked and read all the same.
            fd = os.open(path, os.O_RDONLY | no_link)
        try:
            _lock(fd)
        except BlockingIOError:
            self._listen_port = self._read_port(fd)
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
            os.write(self._lock_fd, f"{self._listen_port:<16}".encode())
        except OSError as e:
            logger.warning(f"Could not write the instance lock: {e}")

    def _is_ours(self, port: int) -> bool:
        """
        Whether what has the port may be this user's SwiftCut. Asked
        with the lock in hand, so silence is not one that is busy.
        """
        try:
            with socket.create_connection(
                ("127.0.0.1", port), timeout=_ANSWER_TIMEOUT_S
            ) as sock:
                sock.sendall(_WHO_MESSAGE)
                sock.shutdown(socket.SHUT_WR)
                answer = _read(sock)
        except OSError:
            return False
        # One from before the lock file only ever has the first port.
        return answer == self._name() or (not answer and port == self._port)

    def _name(self) -> bytes:
        return f"swiftcut {self._port} {_user()}".encode()[:64]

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
        listener.settimeout(_REFRESH_S)

        def _serve() -> None:
            while True:
                try:
                    conn, _addr = listener.accept()
                except TimeoutError:
                    self._write_port()
                    continue
                except OSError as e:
                    if e.errno in _CLOSED_ERRNOS:
                        self._release_lock()
                        return
                    time.sleep(0.1)
                    continue
                with conn:
                    try:
                        conn.settimeout(_ANSWER_TIMEOUT_S)
                        message = _read(conn)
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
                ("127.0.0.1", self._listen_port), timeout=1.0
            ) as sock:
                sock.sendall(_PRESENT_MESSAGE)
        except OSError as e:
            logger.warning(f"Could not notify the running instance: {e}")
