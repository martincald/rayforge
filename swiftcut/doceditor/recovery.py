"""
Crash recovery: a snapshot of the unsaved document, offered once on
the next start after SwiftCut did not close normally.

Each running instance is a session with files of its own in
``<config dir>/recovery/`` (the config directory, so an instance
started with ``--config`` keeps its own; job history lives there too):

    <session>.lock   created at start, locked by the OS for the life of
                     the process, removed at a clean exit
    <session>.ryp    the snapshot: a .ryp project (File > Open reads
                     it) with recovery.json beside project.json

A lock file that another process can lock belongs to a process that has
died (the OS drops the lock with the process, however it ended). Its
snapshot, if any, is the one to offer; a live instance's files are
never touched. Locking the lock file is also how a starting instance
claims a dead one's snapshot, so two starting at once do not both
offer it.

A snapshot is taken while the document has unsaved changes, at most
every ``INTERVAL_S`` seconds. The main thread takes a frozen copy
(``freeze``: the document's dict with every item that is not a plain
str or number pickled; the dict alone is not a copy, it shares
containers with the live document). A worker thread turns it into
JSON item by item, so it never holds the interpreter lock for long,
and writes it atomically: temp file, fsync, rename. The snapshot is
removed once the document is saved (or replaced by a saved one) and
at a clean exit. Starting a session and looking for dead ones happen
under ``sessions.mutex``, so a session that has created its lock file
but not locked it yet is never taken for a dead one.
"""

from __future__ import annotations

import base64
import gc
import json
import logging
import math
import os
import pickle
import queue
import sys
import threading
import time
import uuid
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, Protocol

from .. import __version__
from ..core.item import reused_dicts

if TYPE_CHECKING:
    from ..core.doc import Doc
    from .editor import DocEditor

logger = logging.getLogger(__name__)

#: Seconds of unsaved changes before a snapshot, and between two.
INTERVAL_S = 60.0
#: Seconds between two checks of whether a snapshot is due.
TICK_S = 5
#: The entry of the snapshot's zip that holds what the offer shows.
META_NAME = "recovery.json"
#: The project's member, as file_cmd.write_project names it.
PROJECT_NAME = "project.json"
#: Where a declined snapshot is kept, replacing the last declined one.
DECLINED_NAME = "declined.ryp"
#: Seconds the writer waits before it starts, so the main loop runs
#: first (the writer competes with it for the interpreter lock).
WRITER_DELAY_S = 0.02
#: Held while a session starts or looks for dead ones, so a session
#: between creating its lock file and locking it is never taken for
#: a dead one. Not a ``.lock``: it belongs to no session.
MUTEX_NAME = "sessions.mutex"
#: Seconds to wait for that mutex before giving up.
MUTEX_WAIT_S = 5.0
#: Seconds of main-thread work per slice of a snapshot's capture.
SLICE_S = 0.006
#: Times a capture starts over because the document changed before it
#: gives up until the next tick.
MAX_RESTARTS = 3
#: Values that are kept as they are in a frozen copy (immutable).
_PLAIN = frozenset({str, int, float, bool, type(None)})
#: Longer strings are encoded in pieces of this many characters.
_PIECE = 1 << 18
#: File bytes are encoded in pieces of this many (a multiple of 3, so
#: the pieces' base64 joins into the whole's).
_B64_PIECE = 3 << 16
#: Characters of JSON text gathered before they go into the file.
_FLUSH_CHARS = 1 << 20

if sys.platform == "win32":
    import msvcrt

    def _try_lock(fd: int) -> bool:
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

else:
    import fcntl

    def _try_lock(fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True


@contextmanager
def _mutex(directory: Path) -> Iterator[None]:
    fd = os.open(directory / MUTEX_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + MUTEX_WAIT_S
        while not _try_lock(fd):
            if time.monotonic() > deadline:
                raise OSError(f"{directory / MUTEX_NAME} stays locked")
            time.sleep(0.01)
        yield
    finally:
        os.close(fd)


def file_stamp(path: Path) -> tuple[int, int] | None:
    """A file's (size, mtime_ns); None if it cannot be read."""
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return stat.st_size, stat.st_mtime_ns


def recovery_dir() -> Path:
    """The recovery folder of this config directory (read at call time)."""
    from .. import config

    return config.CONFIG_DIR / "recovery"


def _is_branch(value: Any) -> bool:
    """A document node: a dict of str keys holding a children list."""
    return (
        isinstance(value, dict)
        and isinstance(value.get("children"), list)
        and all(isinstance(k, str) for k in value)
    )


class _Frozen(dict):
    """A frozen node: freeze takes it as it is."""


class _Base64:
    """
    An imported file's bytes, kept as they are (bytes do not change):
    the writer thread turns them into the base64 text to_dict has.
    """

    __slots__ = ("data",)

    def __init__(self, data: bytes):
        self.data = data


def freeze(value: Any) -> Any:
    """
    A copy of a document dict that shares nothing mutable with the
    document: the same lists and node dicts, plain strs and numbers as
    they are, every other value pickled (numpy numbers stay numpy
    numbers). A document dict holds no bytes (JSON has none), so bytes
    mark a pickled value; those, frozen nodes and file bytes are taken
    as they are.
    """
    kind = type(value)
    if kind in _PLAIN or kind is bytes or kind is _Frozen or kind is _Base64:
        return value
    if isinstance(value, list):
        return [freeze(v) for v in value]
    if _is_branch(value):
        return _Frozen({k: freeze(v) for k, v in value.items()})
    return pickle.dumps(value, pickle.HIGHEST_PROTOCOL)


def _freeze_asset(asset: Any) -> Any:
    """An asset's dict, frozen; an imported file's bytes by reference."""
    raw_dict = getattr(asset, "raw_dict", None)
    if raw_dict is None:
        return freeze(asset.to_dict())
    return _Frozen(
        {
            k: _Base64(bytes(v) if type(v) is not bytes else v)
            if isinstance(v, bytes | bytearray | memoryview)
            else freeze(v)
            for k, v in raw_dict().items()
        }
    )


class _Pieces(Protocol):
    def append(self, piece: str, /) -> None: ...


class _Into:
    """
    JSON text pieces into a file, UTF-8, about a MiB at a time: neither
    the text of the whole document nor its bytes are ever made (with
    a large image each would be a copy of hundreds of MiB, under the
    interpreter lock all the while).
    """

    def __init__(self, stream: IO[bytes]):
        self._stream = stream
        self._pieces: list[str] = []
        self._size = 0

    def append(self, piece: str, /) -> None:
        self._pieces.append(piece)
        self._size += len(piece)
        if self._size >= _FLUSH_CHARS:
            self.flush()

    def flush(self) -> None:
        if self._pieces:
            self._stream.write("".join(self._pieces).encode("utf-8"))
            self._pieces.clear()
            self._size = 0


def _encode_str(text: str, out: _Pieces) -> None:
    if len(text) <= _PIECE:
        out.append(json.dumps(text))
        return
    # An embedded image's text: one json.dumps would hold the
    # interpreter lock for all of it.
    out.append('"')
    for start in range(0, len(text), _PIECE):
        out.append(json.dumps(text[start : start + _PIECE])[1:-1])
    out.append('"')


def _encode_value(value: Any, out: _Pieces) -> None:
    """A pickled value, unpickled: as json.dumps, long strs in pieces."""
    if isinstance(value, str):
        _encode_str(value, out)
    elif isinstance(value, list | tuple):
        out.append("[")
        for i, item in enumerate(value):
            if i:
                out.append(", ")
            _encode_value(item, out)
        out.append("]")
    elif isinstance(value, dict) and all(type(k) is str for k in value):
        out.append("{")
        for i, (key, item) in enumerate(value.items()):
            if i:
                out.append(", ")
            out.append(json.dumps(key))
            out.append(": ")
            _encode_value(item, out)
        out.append("}")
    else:
        out.append(json.dumps(value))


def _encode_base64(data: bytes, out: _Pieces) -> None:
    view = memoryview(data)
    out.append('"')
    for start in range(0, len(view), _B64_PIECE):
        piece = view[start : start + _B64_PIECE]
        out.append(base64.b64encode(piece).decode("ascii"))
    out.append('"')


def _encode_into(node: Any, out: _Pieces) -> None:
    if isinstance(node, str):
        _encode_str(node, out)
    elif type(node) is _Base64:
        _encode_base64(node.data, out)
    elif isinstance(node, bytes):
        if len(node) <= _PIECE:  # so it holds no long str
            out.append(json.dumps(pickle.loads(node)))
        else:
            _encode_value(pickle.loads(node), out)
    elif type(node) in _PLAIN:
        out.append(json.dumps(node))
    elif isinstance(node, list):
        out.append("[")
        for i, item in enumerate(node):
            if i:
                out.append(", ")
            _encode_into(item, out)
        out.append("]")
    else:
        out.append("{")
        for i, (key, item) in enumerate(node.items()):
            if i:
                out.append(", ")
            out.append(json.dumps(key))
            out.append(": ")
            _encode_into(item, out)
        out.append("}")


def encode(frozen: Any) -> str:
    """
    The JSON text of a frozen document, the same data as project_json
    (without its indentation). One item at a time: a single json.dumps
    of the whole document holds the interpreter lock, and so stalls the
    main thread, for about 35 ms at 3000 shapes.
    """
    out: list[str] = []
    _encode_into(frozen, out)
    return "".join(out)


def _post_order(item: Any) -> Iterator[Any]:
    """item's descendants, each after its own (children first)."""
    for child in item.children:
        yield from _post_order(child)
        yield child


class SlicedCapture:
    """
    The main-thread step, a slice at a time: every asset's and item's
    dict frozen bottom up (a group or layer takes its children's from
    the memo, through core.item.reused_dicts), the document's last, so
    no slice grows with the number of items. A slice stops once
    ``budget_s`` is spent, with the collector off; it ends after the
    unit in hand, and one item's own dict is one unit: a group of 3000
    about a ms, but one workpiece of 300000 points 50 ms (its
    geometry's to_dict, a single call, takes most of it).

    Any change to the document between two slices (the document's own
    and bubbled signals, its item groups, its history, the editor's
    changes outside the history) starts it over;
    after ``max_restarts`` it gives up, and the caller tries again
    later. ``result`` is the frozen document and what the offer shows.
    """

    def __init__(
        self,
        editor: DocEditor,
        budget_s: float | None = None,
        max_restarts: int | None = None,
        clock: Callable[[], float] = time.perf_counter,
    ):
        self._editor = editor
        self._doc: Doc | None = editor.doc
        doc = editor.doc
        self._budget = SLICE_S if budget_s is None else budget_s
        self._max_restarts = (
            MAX_RESTARTS if max_restarts is None else max_restarts
        )
        self._clock = clock
        #: The frozen document and its meta, until the caller takes it.
        self.result: tuple[Any, dict[str, Any]] | None = None
        self.complete = False
        self.abandoned = False
        self.restarts = 0
        self.slices = 0
        self.longest_slice_s = 0.0
        #: Main-thread CPU time of the longest slice (less than its
        #: wall time: the thread was kept waiting).
        self.longest_slice_cpu_s = 0.0
        self._signals = [
            doc.updated,
            doc.transform_changed,
            doc.descendant_added,
            doc.descendant_removed,
            doc.descendant_updated,
            doc.descendant_transform_changed,
            doc.active_layer_changed,
            doc.item_groups.changed,
            doc.history_manager.changed,
            editor.changed_outside_history,
        ]
        for signal in self._signals:
            signal.connect(self._on_change)
        self._start()

    @property
    def done(self) -> bool:
        return self.complete or self.abandoned

    def _on_change(self, sender=None, **kwargs) -> None:
        self._stale = True

    def _start(self) -> None:
        self._memo: dict[int, tuple[Any, Any]] = {}
        self._frozen: Any = None
        self._units = self._work()
        self._stale = False

    def _work(self) -> Iterator[None]:
        """One unit of the walk per next(); the document's last."""
        memo = self._memo
        doc = self._doc
        assert doc is not None
        for asset in doc.get_all_assets():
            memo[id(asset)] = (asset, _freeze_asset(asset))
            yield
        for item in _post_order(doc):
            memo[id(item)] = (item, freeze(item.to_dict()))
            yield
        self._frozen = freeze(doc.to_dict())

    def step(self) -> bool:
        """One slice; True once done (``result`` set) or given up."""
        if self.done:
            return True
        start = self._clock()
        cpu_start = time.thread_time()
        deadline = start + self._budget
        enabled = gc.isenabled()
        gc.disable()
        try:
            if self._stale:
                # What was frozen before the change goes, in this slice.
                self.restarts += 1
                if self.restarts > self._max_restarts:
                    self.abandoned = True
                    self.close()
                    return True
                self._start()
            with reused_dicts(self._memo):
                for _unit in self._units:
                    if self._clock() >= deadline:
                        return False
            self.result = (self._frozen, self._meta())
            self.complete = True
            self.close()
            return True
        finally:
            if enabled:
                gc.enable()
            self.slices += 1
            elapsed = self._clock() - start
            if elapsed > self.longest_slice_s:
                self.longest_slice_s = elapsed
                self.longest_slice_cpu_s = time.thread_time() - cpu_start

    def _meta(self) -> dict[str, Any]:
        path = self._editor.file_path
        stamp = self._editor.file_stamp
        return {
            "file_path": str(Path(path).absolute()) if path else None,
            # The file as the document was opened or saved from.
            "file_stamp": list(stamp) if path and stamp else None,
            "saved_at": time.time(),
            "version": __version__,
        }

    def close(self) -> None:
        """No more slices: lets go of the document and the memo."""
        for signal in self._signals:
            signal.disconnect(self._on_change)
        self._signals = []
        self._memo = {}
        self._units = iter(())
        self._frozen = None
        self._doc = None


def capture(editor: DocEditor) -> tuple[Any, dict[str, Any]]:
    """The whole main-thread step at once (SlicedCapture, no budget)."""
    sliced = SlicedCapture(editor, budget_s=math.inf)
    try:
        sliced.step()
    finally:
        sliced.close()
    assert sliced.result is not None
    return sliced.result


def _fsync_path(path: Path, directory: bool = False) -> None:
    if directory and sys.platform == "win32":
        return
    fd = os.open(path, os.O_RDONLY if directory else os.O_RDWR)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@dataclass
class Candidate:
    """A dead session's snapshot, claimed (its lock held) by this one."""

    session: str
    snapshot: Path
    fd: int
    file_path: str | None = None
    file_stamp: tuple[int, int] | None = None
    saved_at: float | None = None
    damaged: bool = False


def _read_meta(candidate: Candidate) -> None:
    """Fills in what the offer shows; a file it cannot read is damaged."""
    try:
        with zipfile.ZipFile(candidate.snapshot) as zf:
            if zf.testzip() is not None:
                raise zipfile.BadZipFile("CRC mismatch")
            zf.getinfo("project.json")
            meta = json.loads(zf.read(META_NAME))
        file_path = meta["file_path"]
        if file_path is not None and not isinstance(file_path, str):
            raise TypeError("file_path")
        saved_at = float(meta["saved_at"])
        if not math.isfinite(saved_at):
            raise ValueError(f"saved_at {saved_at}")
        # The offer shows it so: a time it cannot show is damage.
        datetime.fromtimestamp(saved_at, timezone.utc).astimezone()
        candidate.file_path = file_path
        candidate.saved_at = saved_at
        # Older snapshots have none: restored without a path.
        stamp = meta.get("file_stamp")
        if (
            isinstance(stamp, list)
            and len(stamp) == 2
            and all(type(v) is int for v in stamp)
        ):
            candidate.file_stamp = (stamp[0], stamp[1])
    except Exception as e:  # noqa: BLE001 - any damage is reported
        logger.warning(
            "Recovery snapshot %s is unreadable: %s", candidate.snapshot, e
        )
        candidate.damaged = True


class RecoveryStore:
    """This session's recovery files, and the claim on a dead one's."""

    def __init__(self, directory: Path):
        self.directory = directory
        self.session = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self.snapshot_path = directory / f"{self.session}.ryp"
        self._lock_path = directory / f"{self.session}.lock"
        self._lock = threading.Lock()
        self._epoch = 0
        self._closed = False
        self._claimed: list[Candidate] = []
        directory.mkdir(parents=True, exist_ok=True)
        with _mutex(directory):
            fd = os.open(
                self._lock_path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600
            )
            try:
                if not _try_lock(fd):
                    raise OSError(f"Could not lock {self._lock_path}")
                started = {"pid": os.getpid(), "started": time.time()}
                os.write(fd, json.dumps(started).encode())
            except BaseException:
                self._drop_lock(self.session, fd)
                raise
        self._fd = fd

    @property
    def epoch(self) -> int:
        """Changes when the snapshot is removed; older writes are dropped."""
        return self._epoch

    def claim_orphan(self) -> Candidate | None:
        """
        The newest snapshot of a session that has died, claimed for this
        one until it is restored, declined or set aside. Dead sessions
        without a snapshot are cleaned up; other dead sessions' snapshots
        wait for a later start.
        """
        found: list[tuple[float, Candidate]] = []
        with _mutex(self.directory):
            for lock_path in sorted(self.directory.glob("*.lock")):
                session = lock_path.stem
                if session == self.session:
                    continue
                try:
                    fd = os.open(lock_path, os.O_RDWR)
                except OSError:
                    continue
                if not _try_lock(fd):
                    os.close(fd)
                    continue
                self._remove_temps(session)
                snapshot = self.directory / f"{session}.ryp"
                try:
                    mtime = snapshot.stat().st_mtime
                except FileNotFoundError:
                    self._drop_lock(session, fd)
                    continue
                except OSError:
                    os.close(fd)  # for a later start
                    continue
                found.append((mtime, Candidate(session, snapshot, fd)))
            self._remove_stray_temps()
        if not found:
            return None
        found.sort(key=lambda item: item[0])
        newest = found.pop()[1]
        for _mtime, other in found:
            os.close(other.fd)
        _read_meta(newest)
        self._claimed.append(newest)
        return newest

    # If one of these three cannot move the snapshot, the claim stays
    # and is let go at exit: the next start finds the snapshot again.

    def adopt(self, candidate: Candidate) -> None:
        """A restored snapshot becomes this session's, until the next."""
        with self._lock:
            self._epoch += 1
            os.replace(candidate.snapshot, self.snapshot_path)
        self._release(candidate)

    def decline(self, candidate: Candidate) -> None:
        """Not offered again; the last declined snapshot is kept aside."""
        os.replace(candidate.snapshot, self.directory / DECLINED_NAME)
        self._release(candidate)

    def set_aside(self, candidate: Candidate) -> Path:
        """A snapshot that cannot be read is kept as .corrupt."""
        kept = candidate.snapshot.with_name(
            candidate.snapshot.name + ".corrupt"
        )
        os.replace(candidate.snapshot, kept)
        self._release(candidate)
        return kept

    def write(self, frozen: Any, meta: dict[str, Any], epoch: int) -> bool:
        """
        Writes a snapshot atomically (worker thread). Returns False when
        the snapshot was removed since ``epoch`` was read: the document
        was saved, so this write is obsolete.
        """
        if self._closed:
            return False
        tmp = (
            self.directory
            / f"{self.snapshot_path.name}.{uuid.uuid4().hex[:8]}.tmp"
        )
        os.close(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        try:
            # A .ryp as file_cmd.write_project writes it, but the
            # project's text goes in a piece at a time (zip64, as its
            # size is not known before).
            with zipfile.ZipFile(
                tmp, "w", compression=zipfile.ZIP_DEFLATED
            ) as zf:
                with zf.open(PROJECT_NAME, "w", force_zip64=True) as f:
                    into = _Into(f)
                    _encode_into(frozen, into)
                    into.flush()
                zf.writestr(META_NAME, json.dumps(meta))
            _fsync_path(tmp)
            with self._lock:
                if epoch != self._epoch or self._closed:
                    tmp.unlink()
                    return False
                os.replace(tmp, self.snapshot_path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        try:
            _fsync_path(self.directory, directory=True)
        except OSError:
            pass
        return True

    def invalidate(self) -> None:
        """A write started before this is dropped."""
        with self._lock:
            self._epoch += 1

    def discard(self) -> None:
        """The document was saved: the snapshot is obsolete."""
        with self._lock:
            self._epoch += 1
            self.snapshot_path.unlink(missing_ok=True)

    def finish(self) -> None:
        """A clean exit: this session's files go; a claim is let go."""
        try:
            with self._lock:
                self._closed = True
                self._epoch += 1
                self.snapshot_path.unlink(missing_ok=True)
        finally:
            self._remove_temps(self.session)
            for candidate in self._claimed:
                os.close(candidate.fd)
            self._claimed.clear()
            self._drop_lock(self.session, self._fd)

    def _release(self, candidate: Candidate) -> None:
        if candidate in self._claimed:
            self._claimed.remove(candidate)
            self._drop_lock(candidate.session, candidate.fd)

    def _drop_lock(self, session: str, fd: int) -> None:
        os.close(fd)
        try:
            (self.directory / f"{session}.lock").unlink()
        except OSError:
            pass

    def _remove_temps(self, session: str) -> None:
        for tmp in self.directory.glob(f"{session}.ryp.*.tmp"):
            try:
                tmp.unlink()
            except OSError:
                pass

    def _remove_stray_temps(self) -> None:
        """Temp files of sessions that are gone (a writer cut off at exit)."""
        for tmp in self.directory.glob("*.ryp.*.tmp"):
            session = tmp.name.split(".ryp.", 1)[0]
            if not (self.directory / f"{session}.lock").exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass


class Autosaver:
    """
    Snapshots the editor's document while it has unsaved changes: the
    first ``interval`` seconds after a change that is in no snapshot
    yet, checked whenever ``tick`` is called (a GLib timer, every
    ``TICK_S``). The capture runs a slice per call of what ``schedule``
    is given (the app: GLib.idle_add; without one, all at once), the
    write on a thread of its own; one snapshot at a time, a tick
    meanwhile waits for the next one.
    """

    def __init__(
        self,
        editor: DocEditor,
        store: RecoveryStore,
        clock: Callable[[], float] = time.monotonic,
        interval: float = INTERVAL_S,
        schedule: Callable[[Callable[[], bool]], Any] | None = None,
    ):
        self._editor = editor
        self._store = store
        self._clock = clock
        self._interval = interval
        self._schedule = schedule
        self._capture: SlicedCapture | None = None
        #: The last capture that ran to its end (or gave up).
        self.last_capture: SlicedCapture | None = None
        self._pending_since: float | None = None
        self._jobs: queue.SimpleQueue = queue.SimpleQueue()
        self._idle = threading.Event()
        self._idle.set()
        self._failed = False
        self._discard_failed = False
        self._worker: threading.Thread | None = None
        self._history = editor.history_manager
        self._history.changed.connect(self._on_change)
        editor.saved_state_changed.connect(self._on_saved_state)
        editor.document_changed.connect(self._on_document_changed)
        editor.changed_outside_history.connect(self._on_change)
        self._on_change()

    def _on_change(self, sender=None, **kwargs) -> None:
        if not self._editor.is_saved and self._pending_since is None:
            self._pending_since = self._clock()

    def _on_saved_state(self, sender) -> None:
        if self._editor.is_saved:
            self._pending_since = None
            self._drop_capture()
            self._discard()
        else:
            self._on_change()

    def _drop_capture(self) -> None:
        if self._capture is not None:
            self._capture.close()
            self._capture = None

    def _discard(self) -> None:
        # Called from the save: a file that cannot go must not fail it.
        try:
            self._store.discard()
            self._discard_failed = False
        except OSError as e:
            self._discard_failed = True
            logger.warning(f"Could not remove the recovery snapshot: {e}")

    def _on_document_changed(self, sender) -> None:
        self._drop_capture()
        self._store.invalidate()
        self._history.changed.disconnect(self._on_change)
        self._history = self._editor.history_manager
        self._history.changed.connect(self._on_change)
        self._on_change()

    def tick(self) -> bool:
        """
        Takes a snapshot if one is due; True if it did. Raises nothing
        (it runs in a GLib timer, which an exception would remove).
        """
        if self._discard_failed and self._editor.is_saved:
            self._discard()
        if self._failed and self._idle.is_set():
            self._failed = False
            self._on_change()
        if self._pending_since is None or self._editor.is_saved:
            return False
        if self._clock() - self._pending_since < self._interval:
            return False
        return self.begin_snapshot() is not None

    def begin_snapshot(self) -> SlicedCapture | None:
        """
        Starts a snapshot now, its capture a slice at a time; None if
        one is under way (or the capture failed at once).
        """
        if self._capture is not None or not self._idle.is_set():
            return None
        try:
            capture = self._capture = SlicedCapture(self._editor)
        except Exception:
            logger.exception("Could not take the recovery snapshot")
            self._pending_since = self._clock()
            return None

        def next_slice() -> bool:
            return self._slice(capture)

        if self._schedule is None:
            while next_slice():
                pass
            if self.last_capture is not capture:
                return None  # it failed
        else:
            self._schedule(next_slice)
        return capture

    def _slice(self, capture: SlicedCapture) -> bool:
        """One slice of the capture; True while there is more to do."""
        if capture is not self._capture:
            return False  # dropped (a save, another document, stop)
        try:
            done = capture.step()
        except Exception:
            logger.exception("Could not take the recovery snapshot")
            self._drop_capture()
            self._pending_since = self._clock()
            return False
        if not done:
            return True
        self._capture = None
        self.last_capture = capture
        if capture.complete:
            # No change since the capture (re)started: it has them all.
            # The writer holds the frozen copy from here, alone.
            result, capture.result = capture.result, None
            assert result is not None
            self._pending_since = None
            self._write(*result)
        # Given up (the document kept changing): still due, the next
        # tick tries again.
        return False

    def snapshot_now(self) -> None:
        """Freezes the document here and writes it on the worker thread."""
        frozen, meta = capture(self._editor)
        self._pending_since = None
        self._write(frozen, meta)

    def _write(self, frozen: Any, meta: dict[str, Any]) -> None:
        self._idle.clear()
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(
                target=self._run, name="recovery-snapshot", daemon=True
            )
            self._worker.start()
        self._jobs.put((frozen, meta, self._store.epoch))

    def _run(self) -> None:
        while True:
            job = self._jobs.get()
            if job is None:
                return
            time.sleep(WRITER_DELAY_S)
            try:
                self._store.write(*job)
            except OSError as e:
                self._failed = True
                logger.warning(f"Could not write the recovery snapshot: {e}")
            except Exception:
                self._failed = True
                logger.exception("Recovery snapshot failed")
            finally:
                del job
                self._idle.set()

    def wait(self, timeout: float = 10.0) -> None:
        """Waits for a write in progress."""
        self._idle.wait(timeout)

    def stop(self) -> None:
        """No more snapshots; a write in progress is waited for."""
        self._drop_capture()
        self._history.changed.disconnect(self._on_change)
        self._editor.saved_state_changed.disconnect(self._on_saved_state)
        self._editor.document_changed.disconnect(self._on_document_changed)
        self._editor.changed_outside_history.disconnect(self._on_change)
        self.wait()
        if self._worker is not None:
            self._jobs.put(None)
            self._worker.join(10.0)
            self._worker = None


def restore(editor: DocEditor, store: RecoveryStore, cand: Candidate) -> bool:
    """
    Opens a claimed snapshot as the document: unsaved, under its
    original file path if that file is still as the document was opened
    or saved from, else untitled and named as recovered (a save must
    not write over a newer project); never under the snapshot's path.
    The snapshot becomes this session's until the next one.
    """
    if not editor.file.load_project_from_path(cand.snapshot, untitled=True):
        return False
    path = Path(cand.file_path) if cand.file_path else None
    if path is not None and (
        cand.file_stamp is None or file_stamp(path) != cand.file_stamp
    ):
        editor.set_file_path(None, recovered_name=path.name)
    else:
        editor.set_file_path(path)
        editor.file_stamp = cand.file_stamp  # the one compared
    editor.mark_as_unsaved()
    store.adopt(cand)
    return True
