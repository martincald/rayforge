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
(``freeze``: the document's dict with every item marshalled to bytes;
the dict alone is not a copy, it shares containers with the live
document). A worker thread turns it into JSON item by item, so it never
holds the interpreter lock for long, and writes it atomically: temp
file, fsync, rename. The snapshot is removed once the document is saved
(or replaced by a saved one) and at a clean exit.
"""

from __future__ import annotations

import gc
import json
import logging
import marshal
import os
import pickle
import queue
import sys
import threading
import time
import uuid
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import __version__
from .file_cmd import write_project

if TYPE_CHECKING:
    from .editor import DocEditor

logger = logging.getLogger(__name__)

#: Seconds of unsaved changes before a snapshot, and between two.
INTERVAL_S = 60.0
#: Seconds between two checks of whether a snapshot is due.
TICK_S = 5
#: The entry of the snapshot's zip that holds what the offer shows.
META_NAME = "recovery.json"
#: Where a declined snapshot is kept, replacing the last declined one.
DECLINED_NAME = "declined.ryp"
#: Seconds the writer waits before it starts, so the main loop runs
#: first (the writer competes with it for the interpreter lock).
WRITER_DELAY_S = 0.02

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


class _Pickled(bytes):
    """A frozen leaf marshal could not take (a type of its own)."""


def freeze(value: Any) -> Any:
    """
    A copy of a document dict that shares nothing with the document:
    the same lists and node dicts, every other value marshalled to
    bytes (pickled if marshal cannot). A document dict holds no bytes
    (JSON has none), so bytes mark a frozen leaf.
    """
    if isinstance(value, list):
        return [freeze(v) for v in value]
    if _is_branch(value):
        return {k: freeze(v) for k, v in value.items()}
    try:
        return marshal.dumps(value)
    except ValueError:
        return _Pickled(pickle.dumps(value, pickle.HIGHEST_PROTOCOL))


def _thaw(leaf: bytes) -> Any:
    if isinstance(leaf, _Pickled):
        return pickle.loads(leaf)
    return marshal.loads(leaf)


def _encode_into(node: Any, out: list[str]) -> None:
    if isinstance(node, bytes):
        out.append(json.dumps(_thaw(node)))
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


def capture(editor: DocEditor) -> tuple[Any, dict[str, Any]]:
    """
    The main-thread step: the frozen document and what the offer shows.

    The collector is off meanwhile and the document's dict is freed
    before it is on again: the dict is a few hundred thousand young
    objects at 3000 shapes, and a collection inside the step (15 ms
    measured in the app) or right after it, with the dict still alive,
    would stall the main thread on top of the step itself.
    """
    path = editor.file_path
    meta = {
        "file_path": str(path) if path else None,
        "saved_at": time.time(),
        "version": __version__,
    }
    enabled = gc.isenabled()
    gc.disable()
    try:
        data = editor.doc.to_dict()
        frozen = freeze(data)
        del data
    finally:
        if enabled:
            gc.enable()
    return frozen, meta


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
        candidate.file_path = file_path
        candidate.saved_at = float(meta["saved_at"])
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
        fd = os.open(
            self._lock_path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600
        )
        if not _try_lock(fd):
            os.close(fd)
            raise OSError(f"Could not lock {self._lock_path}")
        os.write(
            fd,
            json.dumps({"pid": os.getpid(), "started": time.time()}).encode(),
        )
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
        found: list[Candidate] = []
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
            if snapshot.exists():
                found.append(Candidate(session, snapshot, fd))
            else:
                self._drop_lock(session, fd)
        if not found:
            return None
        found.sort(key=lambda c: c.snapshot.stat().st_mtime)
        newest = found.pop()
        for other in found:
            os.close(other.fd)
        _read_meta(newest)
        self._claimed.append(newest)
        return newest

    def adopt(self, candidate: Candidate) -> None:
        """A restored snapshot becomes this session's, until the next."""
        try:
            with self._lock:
                self._epoch += 1
                os.replace(candidate.snapshot, self.snapshot_path)
        finally:
            self._release(candidate)

    def decline(self, candidate: Candidate) -> None:
        """Not offered again; the last declined snapshot is kept aside."""
        try:
            os.replace(candidate.snapshot, self.directory / DECLINED_NAME)
        finally:
            self._release(candidate)

    def set_aside(self, candidate: Candidate) -> Path:
        """A snapshot that cannot be read is kept as .corrupt."""
        kept = candidate.snapshot.with_name(
            candidate.snapshot.name + ".corrupt"
        )
        try:
            os.replace(candidate.snapshot, kept)
        finally:
            self._release(candidate)
        return kept

    def write(self, frozen: Any, meta: dict[str, Any], epoch: int) -> bool:
        """
        Writes a snapshot atomically (worker thread). Returns False when
        the snapshot was removed since ``epoch`` was read: the document
        was saved, so this write is obsolete.
        """
        text = encode(frozen)
        tmp = (
            self.directory
            / f"{self.snapshot_path.name}.{uuid.uuid4().hex[:8]}.tmp"
        )
        os.close(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        try:
            write_project(tmp, text)
            with zipfile.ZipFile(tmp, "a") as zf:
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

    def discard(self) -> None:
        """The document was saved: the snapshot is obsolete."""
        with self._lock:
            self._epoch += 1
            self.snapshot_path.unlink(missing_ok=True)

    def finish(self) -> None:
        """A clean exit: this session's files go; a claim is let go."""
        with self._lock:
            self._closed = True
            self._epoch += 1
            self.snapshot_path.unlink(missing_ok=True)
        self._remove_temps(self.session)
        for candidate in list(self._claimed):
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


class Autosaver:
    """
    Snapshots the editor's document while it has unsaved changes: the
    first ``interval`` seconds after a change that is in no snapshot
    yet, checked whenever ``tick`` is called (a GLib timer, every
    ``TICK_S``). One write at a time, on a thread of its own; a tick
    during a write waits for the next one.
    """

    def __init__(
        self,
        editor: DocEditor,
        store: RecoveryStore,
        clock: Callable[[], float] = time.monotonic,
        interval: float = INTERVAL_S,
    ):
        self._editor = editor
        self._store = store
        self._clock = clock
        self._interval = interval
        self._pending_since: float | None = None
        self._jobs: queue.SimpleQueue = queue.SimpleQueue()
        self._idle = threading.Event()
        self._idle.set()
        self._failed = False
        self._worker: threading.Thread | None = None
        self._history = editor.history_manager
        self._history.changed.connect(self._on_change)
        editor.saved_state_changed.connect(self._on_saved_state)
        editor.document_changed.connect(self._on_document_changed)
        self._on_change()

    def _on_change(self, sender=None, **kwargs) -> None:
        if not self._editor.is_saved and self._pending_since is None:
            self._pending_since = self._clock()

    def _on_saved_state(self, sender) -> None:
        if self._editor.is_saved:
            self._pending_since = None
            self._store.discard()
        else:
            self._on_change()

    def _on_document_changed(self, sender) -> None:
        self._history.changed.disconnect(self._on_change)
        self._history = self._editor.history_manager
        self._history.changed.connect(self._on_change)
        self._on_change()

    def tick(self) -> bool:
        """Takes a snapshot if one is due; True if it did."""
        if self._failed and self._idle.is_set():
            self._failed = False
            self._on_change()
        if self._pending_since is None or self._editor.is_saved:
            return False
        if self._clock() - self._pending_since < self._interval:
            return False
        if not self._idle.is_set():
            return False
        self.snapshot_now()
        return True

    def snapshot_now(self) -> None:
        """Freezes the document here and writes it on the worker thread."""
        frozen, meta = capture(self._editor)
        self._pending_since = None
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
        self._history.changed.disconnect(self._on_change)
        self._editor.saved_state_changed.disconnect(self._on_saved_state)
        self._editor.document_changed.disconnect(self._on_document_changed)
        self.wait()
        if self._worker is not None:
            self._jobs.put(None)
            self._worker.join(10.0)
            self._worker = None


def restore(editor: DocEditor, store: RecoveryStore, cand: Candidate) -> bool:
    """
    Opens a claimed snapshot as the document: unsaved, under its
    original file path (or untitled), never under the snapshot's path.
    The snapshot becomes this session's until the next one.
    """
    if not editor.file.load_project_from_path(cand.snapshot, untitled=True):
        return False
    editor.set_file_path(Path(cand.file_path) if cand.file_path else None)
    editor.mark_as_unsaved()
    store.adopt(cand)
    return True
