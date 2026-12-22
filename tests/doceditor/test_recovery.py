"""
Crash recovery (doceditor/recovery.py): snapshots of the unsaved
document, offered once after SwiftCut did not close normally.

A dead instance is simulated two ways: in this process by closing the
session's lock file (the OS lock goes with it, as when a process dies),
and for real by a child process that ends with os._exit.
"""

import asyncio
import gc
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import tracemalloc
import weakref
import zipfile
from pathlib import Path

import pytest

from swiftcut.core.doc import Doc
from swiftcut.core.group import Group
from swiftcut.core.source_asset import SourceAsset
from swiftcut.core.undo.property_cmd import ChangePropertyCommand
from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor import recovery
from swiftcut.doceditor.file_cmd import project_json
from swiftcut.image.svg.renderer import SvgRenderer
from tests.doceditor.recovery_docs import rich_document

ROOT = Path(__file__).parents[2]
#: sha256 of project.json for rich_document(3000), as File > Save wrote
#: it before the recovery changes to core (2dbd05a34; see
#: recovery_docs.py). A deliberate change to the project format
#: updates it.
GOLDEN_3000 = (
    "90a39b3eae8342a5a966517433e077ffd293a34626c1e509e793ac0d9f962058"
)

CHILD = """
import os, sys, time
from pathlib import Path
from swiftcut.doceditor import recovery

directory, mode = Path(sys.argv[1]), sys.argv[2]
if mode == "slow_start":
    # Stops between creating its lock file and locking it.
    real_lock = recovery._try_lock

    def slow_lock(fd):
        if os.readlink(f"/proc/self/fd/{fd}").endswith(".lock"):
            print("opened", flush=True)
            time.sleep(1.5)
        return real_lock(fd)

    recovery._try_lock = slow_lock
store = recovery.RecoveryStore(directory)
if mode == "slow_start":
    print("ready", flush=True)
    sys.stdin.read()
    os._exit(1)
doc = {"uid": "u", "type": "doc", "children": [{"name": "v1"}]}
meta = {"file_path": "/lab/plan.ryp", "saved_at": 1.0, "version": "t"}
store.write(recovery.freeze(doc), meta, store.epoch)
if mode == "crash_mid_write":
    def crash(*args, **kwargs):
        os._exit(9)
    recovery._fsync_path = crash
    doc["children"][0]["name"] = "v2"
    store.write(recovery.freeze(doc), meta, store.epoch)
elif mode == "clean":
    store.finish()
    sys.exit(0)
elif mode == "live":
    print("ready", flush=True)
    sys.stdin.read()
os._exit(1)
"""


def _child(directory: Path, mode: str, tmp_path: Path, **kwargs):
    env = dict(os.environ, RAYFORGE_CONFIG_DIR=str(tmp_path / "child-cfg"))
    return subprocess.Popen(
        [sys.executable, "-c", CHILD, str(directory), mode],
        cwd=ROOT,
        env=env,
        text=True,
        **kwargs,
    )


def _run_child(directory: Path, mode: str, tmp_path: Path) -> int:
    proc = _child(directory, mode, tmp_path)
    return proc.wait(timeout=120)


def _project(snapshot: Path) -> dict:
    with zipfile.ZipFile(snapshot) as zf:
        return json.loads(zf.read("project.json"))


def _session_files(directory: Path) -> list[str]:
    """The files of sessions (the mutex belongs to none)."""
    return sorted(
        p.name for p in directory.iterdir() if p.name != recovery.MUTEX_NAME
    )


def _add(editor, name: str) -> WorkPiece:
    wp = WorkPiece(name=name)
    wp.set_size(10, 10)
    editor.edit.add_items([wp])
    return wp


def _names(editor) -> set[str]:
    return {wp.name for wp in editor.doc.all_workpieces}


def _crash(store: recovery.RecoveryStore, autosaver=None) -> None:
    """This session dies: its OS lock goes, its files stay."""
    if autosaver is not None:
        autosaver.stop()
    os.close(store._fd)
    store._fd = -1


def _finish(store: recovery.RecoveryStore) -> None:
    """A clean exit, unless the test already ended the session."""
    if store._fd >= 0 and not store._closed:
        store.finish()


@pytest.fixture
def directory(tmp_path):
    return tmp_path / "recovery"


@pytest.fixture
def clock():
    return [0.0]


@pytest.fixture
def saver(doc_editor, directory, clock):
    store = recovery.RecoveryStore(directory)
    autosaver = recovery.Autosaver(
        doc_editor, store, clock=lambda: clock[0], interval=60.0
    )
    yield store, autosaver
    autosaver.stop()
    _finish(store)


# --- when snapshots are written ------------------------------------------


@pytest.mark.asyncio
async def test_a_change_outside_the_history_gets_a_snapshot_too(
    doc_editor, saver, clock
):
    """A job starts on another machine with the work already unsaved:
    the document remembers the machine, no edit follows."""
    store, autosaver = saver
    _add(doc_editor, "a")
    clock[0] = 60.0
    assert autosaver.tick()
    autosaver.wait()

    doc_editor.doc.last_machine = "Other Laser"
    doc_editor.mark_as_unsaved()
    clock[0] = 120.0
    assert autosaver.tick()
    autosaver.wait()
    assert _project(store.snapshot_path)["last_machine"] == "Other Laser"


@pytest.mark.asyncio
async def test_snapshot_written_when_dirty_after_the_interval(
    doc_editor, saver, clock
):
    store, autosaver = saver
    _add(doc_editor, "first")
    clock[0] = 59.0
    assert not autosaver.tick()
    assert not store.snapshot_path.exists()

    clock[0] = 60.0
    assert autosaver.tick()
    autosaver.wait()
    assert store.snapshot_path.exists()
    assert _project(store.snapshot_path) == json.loads(
        project_json(doc_editor.doc)
    )

    # Nothing new since: no second write, whatever the time.
    clock[0] = 500.0
    assert not autosaver.tick()

    # At most every interval: a change at 501 waits until 561.
    clock[0] = 501.0
    _add(doc_editor, "second")
    assert not autosaver.tick()
    clock[0] = 560.9
    assert not autosaver.tick()
    clock[0] = 561.0
    assert autosaver.tick()
    autosaver.wait()
    names = {
        wp["name"]
        for layer in _project(store.snapshot_path)["children"]
        for wp in layer.get("children", [])
        if wp.get("type") == "workpiece"
    }
    assert {"first", "second"} <= names


@pytest.mark.asyncio
async def test_no_snapshot_while_the_document_is_saved(
    doc_editor, saver, clock, tmp_path
):
    store, autosaver = saver
    clock[0] = 1000.0
    assert not autosaver.tick()

    _add(doc_editor, "a")
    assert doc_editor.file.save_project_to_path(tmp_path / "plan.ryp")
    clock[0] = 5000.0
    assert not autosaver.tick()
    assert not store.snapshot_path.exists()


@pytest.mark.asyncio
async def test_a_failed_write_is_tried_again_after_the_interval(
    doc_editor, saver, clock, monkeypatch
):
    store, autosaver = saver
    real = store.write
    calls = []

    def fail_once(*args):
        calls.append(clock[0])
        if len(calls) == 1:
            raise OSError("disk full")
        return real(*args)

    monkeypatch.setattr(store, "write", fail_once)
    _add(doc_editor, "a")
    clock[0] = 60.0
    assert autosaver.tick()
    autosaver.wait()
    assert not store.snapshot_path.exists()

    clock[0] = 61.0
    assert not autosaver.tick()
    clock[0] = 121.0
    assert autosaver.tick()
    autosaver.wait()
    assert calls == [60.0, 121.0]
    assert store.snapshot_path.exists()


@pytest.mark.asyncio
async def test_a_failed_capture_does_not_stop_the_snapshots(
    doc_editor, saver, clock, monkeypatch
):
    """tick runs in a GLib timer: an exception would remove the timer."""
    store, autosaver = saver
    _add(doc_editor, "a")
    real = doc_editor.doc.to_dict
    calls = []

    def fail_once():
        calls.append(clock[0])
        if len(calls) == 1:
            raise RuntimeError("an addon's to_dict failed")
        return real()

    monkeypatch.setattr(doc_editor.doc, "to_dict", fail_once)
    clock[0] = 60.0
    assert not autosaver.tick()
    clock[0] = 121.0
    assert autosaver.tick()
    autosaver.wait()
    assert calls == [60.0, 121.0]
    assert store.snapshot_path.exists()


@pytest.mark.asyncio
async def test_a_snapshot_of_a_replaced_document_is_dropped(
    doc_editor, saver, monkeypatch
):
    store, autosaver = saver
    release = threading.Event()
    real = recovery._encode_into

    def slow(node, out):
        assert release.wait(30)
        real(node, out)

    monkeypatch.setattr(recovery, "_encode_into", slow)
    _add(doc_editor, "old")
    autosaver.snapshot_now()
    doc_editor.set_doc(Doc())  # another unsaved document
    release.set()
    autosaver.wait()
    assert not store.snapshot_path.exists()


@pytest.mark.asyncio
async def test_a_relative_file_path_is_kept_absolute(doc_editor, saver):
    doc_editor.set_file_path(Path("plan.ryp"))
    _frozen, meta = recovery.capture(doc_editor)
    assert meta["file_path"] == str(Path.cwd() / "plan.ryp")


# --- atomic writes ----------------------------------------------------------


def test_a_crash_mid_write_leaves_the_previous_snapshot(directory, tmp_path):
    """The child writes v1, then dies inside the write of v2."""
    assert _run_child(directory, "crash_mid_write", tmp_path) == 9
    snapshots = list(directory.glob("*.ryp"))
    assert len(snapshots) == 1
    assert _project(snapshots[0])["children"][0]["name"] == "v1"
    assert list(directory.glob("*.tmp")), "the crash left its temp file"

    store = recovery.RecoveryStore(directory)
    candidate = store.claim_orphan()
    assert candidate is not None and not candidate.damaged
    assert candidate.file_path == "/lab/plan.ryp"
    assert not list(directory.glob("*.tmp")), "the temp file is swept"
    store.finish()


def test_a_failed_write_keeps_the_previous_snapshot(directory, monkeypatch):
    store = recovery.RecoveryStore(directory)
    meta = {"file_path": None, "saved_at": 1.0, "version": "t"}
    doc = {"uid": "u", "type": "doc", "children": [{"name": "v1"}]}
    assert store.write(recovery.freeze(doc), meta, store.epoch)
    before = store.snapshot_path.read_bytes()

    def half_then_fail(node, out):
        out.append("x" * (1 << 20))  # a MiB goes into the file
        raise OSError("disk full")

    monkeypatch.setattr(recovery, "_encode_into", half_then_fail)
    doc["children"][0]["name"] = "v2"
    with pytest.raises(OSError):
        store.write(recovery.freeze(doc), meta, store.epoch)
    assert store.snapshot_path.read_bytes() == before
    assert not list(directory.glob("*.tmp"))
    store.finish()


# --- offered once, only after an unclean exit -----------------------------


def test_offered_once_after_an_unclean_exit(directory, tmp_path):
    assert _run_child(directory, "crash", tmp_path) == 1

    second = recovery.RecoveryStore(directory)
    candidate = second.claim_orphan()
    assert candidate is not None and not candidate.damaged
    assert candidate.saved_at == 1.0
    second.decline(candidate)
    second.finish()

    third = recovery.RecoveryStore(directory)
    assert third.claim_orphan() is None
    third.finish()
    assert _session_files(directory) == [recovery.DECLINED_NAME]


def test_not_offered_after_a_clean_exit(directory, tmp_path):
    assert _run_child(directory, "clean", tmp_path) == 0
    assert _session_files(directory) == []

    store = recovery.RecoveryStore(directory)
    assert store.claim_orphan() is None
    store.finish()


def test_a_live_instance_is_never_touched(directory, tmp_path):
    proc = _child(
        directory,
        "live",
        tmp_path,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    assert proc.stdout is not None and proc.stdin is not None
    try:
        assert proc.stdout.readline().strip() == "ready"
        files = _session_files(directory)
        second = recovery.RecoveryStore(directory)
        assert second.claim_orphan() is None
        second.finish()
        assert _session_files(directory) == files
    finally:
        proc.stdin.close()
        assert proc.wait(timeout=60) == 1

    # Dead now: offered to the next start.
    third = recovery.RecoveryStore(directory)
    assert third.claim_orphan() is not None
    third.finish()


def test_two_starts_do_not_both_claim_it(directory):
    first = recovery.RecoveryStore(directory)
    meta = {"file_path": None, "saved_at": 1.0, "version": "t"}
    first.write(recovery.freeze({"children": []}), meta, first.epoch)
    _crash(first)

    a = recovery.RecoveryStore(directory)
    b = recovery.RecoveryStore(directory)
    assert a.claim_orphan() is not None
    assert b.claim_orphan() is None
    a.finish()
    b.finish()


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")
def test_a_starting_instance_is_never_taken_for_a_dead_one(
    directory, tmp_path
):
    other = recovery.RecoveryStore(directory)
    proc = _child(
        directory,
        "slow_start",
        tmp_path,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    assert proc.stdout is not None and proc.stdin is not None
    try:
        assert proc.stdout.readline().strip() == "opened"
        assert other.claim_orphan() is None
        assert proc.stdout.readline().strip() == "ready"
        locks = [
            p.name
            for p in directory.glob("*.lock")
            if p.name != f"{other.session}.lock"
        ]
        assert len(locks) == 1, "the starting instance keeps its lock"
    finally:
        proc.stdin.close()
        proc.wait(timeout=60)
    other.finish()


def test_a_session_that_cannot_start_leaves_nothing(directory, monkeypatch):
    def no_space(fd, data):
        raise OSError("disk full")

    monkeypatch.setattr(recovery.os, "write", no_space)
    with pytest.raises(OSError):
        recovery.RecoveryStore(directory)
    assert not list(directory.glob("*.lock"))


@pytest.mark.parametrize("step", ["adopt", "decline", "set_aside"])
def test_a_claim_that_fails_to_move_stays_for_the_next_start(
    directory, monkeypatch, step
):
    first = recovery.RecoveryStore(directory)
    meta = {"file_path": None, "saved_at": 1.0, "version": "t"}
    first.write(recovery.freeze({"children": []}), meta, first.epoch)
    _crash(first)

    store = recovery.RecoveryStore(directory)
    candidate = store.claim_orphan()
    assert candidate is not None

    def busy(src, dst):
        raise PermissionError("in use")

    with monkeypatch.context() as m:
        m.setattr(recovery.os, "replace", busy)
        with pytest.raises(OSError):
            getattr(store, step)(candidate)
    store.finish()

    after = recovery.RecoveryStore(directory)
    again = after.claim_orphan()
    assert again is not None and again.snapshot == candidate.snapshot
    after.finish()


@pytest.mark.parametrize("saved_at", ["nan", "inf", 1e300, 1e12, "soon"])
def test_a_snapshot_with_a_bad_time_is_damaged(directory, saved_at):
    first = recovery.RecoveryStore(directory)
    meta = {"file_path": None, "saved_at": saved_at, "version": "t"}
    first.write(recovery.freeze({"children": []}), meta, first.epoch)
    _crash(first)

    store = recovery.RecoveryStore(directory)
    candidate = store.claim_orphan()
    assert candidate is not None and candidate.damaged
    store.finish()


def test_a_temp_file_of_a_session_that_is_gone_is_swept(directory):
    directory.mkdir(parents=True)
    stray = directory / "123-deadbeef.ryp.0a1b2c3d.tmp"
    stray.write_bytes(b"half")
    store = recovery.RecoveryStore(directory)
    store.claim_orphan()
    assert not stray.exists()
    store.finish()


# --- restore ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_restore_opens_the_snapshot_unsaved_under_its_path(
    doc_editor, saver, directory, tmp_path
):
    store, autosaver = saver
    plan = tmp_path / "plan.ryp"
    _add(doc_editor, "saved")
    assert doc_editor.file.save_project_to_path(plan)
    _add(doc_editor, "unsaved")
    autosaver.snapshot_now()
    autosaver.wait()
    _crash(store, autosaver)

    # The next start: the startup project is open, clean.
    assert doc_editor.file.load_project_from_path(plan)
    assert _names(doc_editor) == {"saved"}
    second = recovery.RecoveryStore(directory)
    autosaver2 = recovery.Autosaver(doc_editor, second)
    candidate = second.claim_orphan()
    assert candidate is not None and candidate.file_path == str(plan)

    assert recovery.restore(doc_editor, second, candidate)
    assert _names(doc_editor) == {"saved", "unsaved"}
    assert doc_editor.file_path == plan
    assert not doc_editor.is_saved
    # Kept as this session's snapshot until the next one.
    assert second.snapshot_path.exists()
    assert not candidate.snapshot.exists()
    autosaver2.stop()
    second.finish()
    assert _session_files(directory) == []


def _saved_elsewhere(plan: Path) -> None:
    """Another instance (or a sync service) saves a newer plan."""
    before = plan.stat()
    other = Doc()
    other.active_layer.add_child(WorkPiece(name="newer"))
    plan.write_bytes(b"")
    with zipfile.ZipFile(plan, "w") as zf:
        zf.writestr("project.json", project_json(other))
    os.utime(plan, ns=(before.st_atime_ns, before.st_mtime_ns + 10**9))


def _restore_after_crash(doc_editor, store, autosaver, directory):
    _crash(store, autosaver)
    doc_editor.set_doc(Doc())
    doc_editor.mark_as_saved()
    second = recovery.RecoveryStore(directory)
    candidate = second.claim_orphan()
    assert candidate is not None and not candidate.damaged
    assert recovery.restore(doc_editor, second, candidate)
    return second


@pytest.mark.asyncio
async def test_restore_of_a_project_changed_since_has_no_path(
    doc_editor, saver, directory, tmp_path
):
    """
    Codex finding 1: the project was saved by someone else after the
    snapshot. Restored under its path, a plain Save wrote over the
    newer project. It is restored without a path (Save asks where),
    named as recovered.
    """
    store, autosaver = saver
    plan = tmp_path / "plan.ryp"
    _add(doc_editor, "saved")
    assert doc_editor.file.save_project_to_path(plan)
    _add(doc_editor, "unsaved")
    autosaver.snapshot_now()
    autosaver.wait()
    _saved_elsewhere(plan)
    newer = plan.read_bytes()

    second = _restore_after_crash(doc_editor, store, autosaver, directory)
    assert _names(doc_editor) == {"saved", "unsaved"}
    assert doc_editor.file_path is None
    assert doc_editor.recovered_name == "plan.ryp"
    assert not doc_editor.is_saved
    assert plan.read_bytes() == newer
    second.finish()


@pytest.mark.asyncio
async def test_a_snapshot_after_the_project_changed_has_no_path_either(
    doc_editor, saver, directory, tmp_path, clock
):
    """
    The file is compared with the one this document was opened or
    saved as, not with the file when the snapshot was taken: a later
    snapshot, taken after the other save, must not vouch for it.
    """
    store, autosaver = saver
    plan = tmp_path / "plan.ryp"
    _add(doc_editor, "saved")
    assert doc_editor.file.save_project_to_path(plan)
    _add(doc_editor, "first")
    autosaver.snapshot_now()
    autosaver.wait()
    _saved_elsewhere(plan)
    _add(doc_editor, "second")
    autosaver.snapshot_now()
    autosaver.wait()

    second = _restore_after_crash(doc_editor, store, autosaver, directory)
    assert _names(doc_editor) == {"saved", "first", "second"}
    assert doc_editor.file_path is None
    second.finish()


@pytest.mark.asyncio
async def test_the_stamp_is_of_the_file_as_read(
    doc_editor, tmp_path, monkeypatch
):
    """
    A save elsewhere while the opened project's document builds (it
    builds in the background, seconds at 3000 shapes): the stamp must
    be the file read, not the newer one, or a restore would keep a path
    whose file is not the document's.
    """
    plan = tmp_path / "plan.ryp"
    _add(doc_editor, "saved")
    assert doc_editor.file.save_project_to_path(plan)
    read = recovery.file_stamp(plan)
    real = Doc.from_dict

    def built_while_saved_elsewhere(data):
        doc = real(data)
        _saved_elsewhere(plan)
        return doc

    monkeypatch.setattr(Doc, "from_dict", built_while_saved_elsewhere)
    assert doc_editor.file.load_project_from_path(plan)
    assert doc_editor.file_path == plan
    assert recovery.file_stamp(plan) != read
    assert doc_editor.file_stamp == read


def test_a_snapshot_without_a_file_stamp_is_restored_without_a_path(
    doc_editor, directory, tmp_path
):
    """One written before the stamp existed: readable, no path kept."""
    plan = tmp_path / "plan.ryp"
    plan.write_bytes(b"")
    store = recovery.RecoveryStore(directory)
    meta = {"file_path": str(plan), "saved_at": 1.0, "version": "t"}
    store.write(recovery.freeze(Doc().to_dict()), meta, store.epoch)
    _crash(store)
    second = recovery.RecoveryStore(directory)
    candidate = second.claim_orphan()
    assert candidate is not None and not candidate.damaged
    assert candidate.file_path == str(plan)
    assert recovery.restore(doc_editor, second, candidate)
    assert doc_editor.file_path is None
    second.finish()


@pytest.mark.asyncio
async def test_restore_of_an_untitled_document(doc_editor, saver, directory):
    store, autosaver = saver
    _add(doc_editor, "draft")
    autosaver.snapshot_now()
    autosaver.wait()
    _crash(store, autosaver)

    doc_editor.set_doc(Doc())
    doc_editor.mark_as_saved()
    second = recovery.RecoveryStore(directory)
    candidate = second.claim_orphan()
    assert candidate is not None and candidate.file_path is None
    assert recovery.restore(doc_editor, second, candidate)
    assert _names(doc_editor) == {"draft"}
    assert doc_editor.file_path is None
    assert not doc_editor.is_saved
    second.finish()


@pytest.mark.asyncio
async def test_undo_after_a_restore_does_not_mark_it_saved(
    doc_editor, saver, directory
):
    store, autosaver = saver
    _add(doc_editor, "draft")
    autosaver.snapshot_now()
    autosaver.wait()
    _crash(store, autosaver)

    second = recovery.RecoveryStore(directory)
    autosaver2 = recovery.Autosaver(doc_editor, second)
    candidate = second.claim_orphan()
    assert candidate is not None
    assert recovery.restore(doc_editor, second, candidate)
    _add(doc_editor, "after")
    doc_editor.history_manager.undo()
    assert _names(doc_editor) == {"draft"}
    assert not doc_editor.is_saved, "the restored work is still unsaved"
    assert second.snapshot_path.exists()

    # A job start records the machine (mark_as_unsaved), then an edit
    # and its undo: still unsaved.
    doc_editor.mark_as_unsaved()
    _add(doc_editor, "later")
    doc_editor.history_manager.undo()
    assert not doc_editor.is_saved
    assert second.snapshot_path.exists()
    autosaver2.stop()
    second.finish()


# --- normal save, clean exit ------------------------------------------------


def _saved(path: Path) -> tuple[list[str], bytes]:
    with zipfile.ZipFile(path) as zf:
        return zf.namelist(), zf.read("project.json")


@pytest.mark.asyncio
async def test_normal_save_is_unchanged(doc_editor, directory, tmp_path):
    _add(doc_editor, "a")
    _add(doc_editor, "b")
    assert doc_editor.file.save_project_to_path(tmp_path / "without.ryp")
    without = _saved(tmp_path / "without.ryp")

    store = recovery.RecoveryStore(directory)
    autosaver = recovery.Autosaver(doc_editor, store)
    doc_editor.mark_as_unsaved()
    autosaver.snapshot_now()
    autosaver.wait()
    assert store.snapshot_path.exists()
    with_path = tmp_path / "with.ryp"
    assert doc_editor.file.save_project_to_path(with_path)

    assert _saved(with_path) == without
    assert doc_editor.file_path == with_path
    assert doc_editor.is_saved
    assert not store.snapshot_path.exists(), "obsolete after the save"
    autosaver.stop()
    store.finish()


def _saved_sha(editor, path: Path) -> str:
    assert editor.file.save_project_to_path(path)
    with zipfile.ZipFile(path) as zf:
        return hashlib.sha256(zf.read("project.json")).hexdigest()


@pytest.mark.asyncio
async def test_a_normal_save_writes_the_same_bytes_as_before(
    doc_editor, tmp_path
):
    """Groups, nested groups, item groups, an image, the last machine."""
    doc = rich_document(3000)
    text = project_json(doc)
    assert hashlib.sha256(text.encode()).hexdigest() == GOLDEN_3000

    # In the editor (which fits the document to its machine), a save
    # writes project_json, and snapshots taken in between change
    # nothing in the next one.
    doc_editor.set_doc(doc)
    first = _saved_sha(doc_editor, tmp_path / "a.ryp")
    expected = project_json(doc_editor.doc).encode()
    assert first == hashlib.sha256(expected).hexdigest()
    recovery.capture(doc_editor)
    assert _saved_sha(doc_editor, tmp_path / "b.ryp") == first


@pytest.mark.asyncio
async def test_a_snapshot_that_cannot_be_removed_does_not_fail_the_save(
    doc_editor, saver, tmp_path
):
    store, autosaver = saver
    _add(doc_editor, "a")
    autosaver.snapshot_now()
    autosaver.wait()
    # Something holds the snapshot: removing it fails.
    store.snapshot_path.unlink()
    store.snapshot_path.mkdir()
    (store.snapshot_path / "held").write_bytes(b"")

    assert doc_editor.file.save_project_to_path(tmp_path / "plan.ryp")
    assert doc_editor.is_saved
    assert doc_editor.file_path == tmp_path / "plan.ryp"
    shutil.rmtree(store.snapshot_path)


@pytest.mark.asyncio
async def test_a_write_finishing_after_the_save_is_dropped(
    doc_editor, saver, tmp_path, monkeypatch
):
    store, autosaver = saver
    release = threading.Event()
    real = recovery._encode_into

    def slow(node, out):
        assert release.wait(30)
        real(node, out)

    monkeypatch.setattr(recovery, "_encode_into", slow)
    results = []
    real_write = store.write
    monkeypatch.setattr(
        store, "write", lambda *a: results.append(real_write(*a))
    )
    _add(doc_editor, "a")
    autosaver.snapshot_now()
    assert doc_editor.file.save_project_to_path(tmp_path / "plan.ryp")
    release.set()
    autosaver.wait()
    assert results == [False], "the write ran and was dropped"
    assert not store.snapshot_path.exists()
    assert not list(store.directory.glob("*.tmp"))


@pytest.mark.asyncio
async def test_removed_at_a_clean_exit(doc_editor, saver, directory):
    store, autosaver = saver
    _add(doc_editor, "a")
    autosaver.snapshot_now()
    autosaver.wait()
    assert store.snapshot_path.exists()
    autosaver.stop()
    store.finish()
    assert _session_files(directory) == []

    # Nothing to offer to the next start.
    after = recovery.RecoveryStore(directory)
    assert after.claim_orphan() is None
    after.finish()


# --- damaged snapshots ------------------------------------------------------


def _dead_session(directory: Path, name: str, content: bytes) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{name}.lock").write_bytes(b"")
    snapshot = directory / f"{name}.ryp"
    snapshot.write_bytes(content)
    return snapshot


@pytest.mark.parametrize(
    "content",
    [b"", b"not a zip at all", b"PK\x03\x04" + b"\x00" * 64],
    ids=["empty", "garbage", "bad-zip"],
)
def test_a_damaged_snapshot_is_kept_aside(directory, content):
    _dead_session(directory, "dead-1", content)
    store = recovery.RecoveryStore(directory)
    candidate = store.claim_orphan()
    assert candidate is not None and candidate.damaged
    kept = store.set_aside(candidate)
    assert kept.read_bytes() == content
    assert not (directory / "dead-1.lock").exists()
    store.finish()

    after = recovery.RecoveryStore(directory)
    assert after.claim_orphan() is None
    after.finish()


def test_a_truncated_snapshot_is_damaged(directory):
    first = recovery.RecoveryStore(directory)
    meta = {"file_path": None, "saved_at": 1.0, "version": "t"}
    items = [{"name": f"wp{i}", "data": "x" * 200} for i in range(200)]
    first.write(recovery.freeze({"children": items}), meta, first.epoch)
    _crash(first)
    data = first.snapshot_path.read_bytes()
    first.snapshot_path.write_bytes(data[: len(data) // 2])

    store = recovery.RecoveryStore(directory)
    candidate = store.claim_orphan()
    assert candidate is not None and candidate.damaged
    store.set_aside(candidate)
    store.finish()


def test_a_dead_session_without_snapshot_is_cleaned_up(directory):
    directory.mkdir(parents=True)
    (directory / "dead-2.lock").write_bytes(b"")
    store = recovery.RecoveryStore(directory)
    assert store.claim_orphan() is None
    assert not (directory / "dead-2.lock").exists()
    store.finish()


# --- the capture, a slice at a time ----------------------------------------


@pytest.mark.asyncio
async def test_a_sliced_capture_is_the_whole_document(doc_editor):
    """Layers, steps, nested groups, a 3000-member group, assets, item
    groups, the last machine."""
    doc = rich_document(3000)
    doc_editor.set_doc(doc)
    sliced = recovery.SlicedCapture(doc_editor, budget_s=0.0005)
    while not sliced.step():
        pass
    assert sliced.result is not None
    assert sliced.slices > 10 and sliced.restarts == 0
    frozen, _meta = sliced.result
    assert recovery.encode(frozen) == recovery.encode(
        recovery.freeze(doc.to_dict())
    )


@pytest.mark.asyncio
async def test_starting_over_counts_in_its_slice(doc_editor, monkeypatch):
    """Letting go of the parts frozen before a change takes main-thread
    time too: the slice that starts over includes it."""
    doc = rich_document(50)
    doc_editor.set_doc(doc)
    sliced = recovery.SlicedCapture(doc_editor, budget_s=0.0)
    assert not sliced.step()
    real = sliced._start

    def slow_start():
        time.sleep(0.03)
        real()

    monkeypatch.setattr(sliced, "_start", slow_start)
    _first_group(doc.layers[0]).children[0].name = "renamed"
    assert not sliced.step()
    assert sliced.restarts == 1
    assert sliced.longest_slice_s >= 0.03
    sliced.close()


def _first_group(layer) -> Group:
    return next(c for c in layer.children if isinstance(c, Group))


def _new_group(doc) -> None:
    """Two members of the big group become a group inside it."""
    big = _first_group(doc.layers[0])
    a, b = big.children[3:5]
    group = Group(name="New")
    big.remove_child(a)
    big.remove_child(b)
    group.add_child(a)
    group.add_child(b)
    big.add_child(group)


def _ungroup(doc) -> None:
    """The big group's members go to the layer, the group goes."""
    layer = doc.layers[0]
    big = _first_group(layer)
    for member in list(big.children):
        big.remove_child(member)
        layer.add_child(member)
    layer.remove_child(big)


#: The editor of the document the mutations run on (set by the test).
_editors: list = []


def _outside_history(doc) -> None:
    doc.last_machine = "Other Laser"
    _editors[-1].mark_as_unsaved()


def _rename_asset(doc) -> None:
    """As the app edits an asset: a command, the setter sends nothing."""
    asset = doc.get_all_assets()[0]
    doc.history_manager.execute(
        ChangePropertyCommand(
            target=asset, property_name="name", new_value="renamed"
        )
    )


def _add_asset(doc) -> None:
    doc.add_asset(
        SourceAsset(
            source_file=Path("more.png"),
            original_data=b"more" * 1000,
            renderer=SvgRenderer(),
        )
    )


#: Changes to what the first slices already froze (the first layer),
#: or to the document's own list (layer order, assets).
MUTATIONS = {
    "add": lambda doc: _first_group(doc.layers[0]).add_child(
        WorkPiece(name="added")
    ),
    "remove": lambda doc: _first_group(doc.layers[0]).remove_child(
        _first_group(doc.layers[0]).children[1]
    ),
    "transform": lambda doc: setattr(
        _first_group(doc.layers[0]).children[0], "pos", (500.0, 400.0)
    ),
    "property": lambda doc: setattr(
        _first_group(doc.layers[0]).children[0], "name", "renamed"
    ),
    "group": _new_group,
    "ungroup": _ungroup,
    "layer move": lambda doc: doc.set_children(
        [doc.children[1], doc.children[0], *doc.children[2:]]
    ),
    "asset add": _add_asset,
    "asset by a command": lambda doc: _rename_asset(doc),
    "outside the history": lambda doc: _outside_history(doc),
    "step change": lambda doc: (
        doc.layers[0].workflow.children[0].set_cut_speed(1234)
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(MUTATIONS))
async def test_a_change_between_two_slices_starts_the_capture_over(
    doc_editor, directory, monkeypatch, kind
):
    monkeypatch.setattr(recovery, "SLICE_S", 0.0)  # one unit per slice
    monkeypatch.setattr(sys.modules[__name__], "_editors", [doc_editor])
    doc = rich_document(200)
    doc_editor.set_doc(doc)
    store = recovery.RecoveryStore(directory)
    slices = []
    autosaver = recovery.Autosaver(doc_editor, store, schedule=slices.append)
    capture = autosaver.begin_snapshot()
    assert capture is not None and len(slices) == 1
    for _ in range(230):  # past the first layer (and the assets)
        assert slices[0]()

    MUTATIONS[kind](doc)
    while slices[0]():
        pass
    autosaver.wait()
    assert capture.restarts == 1 and capture.complete
    assert _project(store.snapshot_path) == json.loads(project_json(doc))
    autosaver.stop()
    store.finish()


@pytest.mark.asyncio
async def test_a_document_that_keeps_changing_is_tried_at_the_next_tick(
    doc_editor, directory, clock, monkeypatch
):
    monkeypatch.setattr(recovery, "SLICE_S", 0.0)
    doc = rich_document(50)
    doc_editor.set_doc(doc)
    store = recovery.RecoveryStore(directory)
    slices = []
    autosaver = recovery.Autosaver(
        doc_editor, store, clock=lambda: clock[0], schedule=slices.append
    )
    clock[0] = 60.0
    assert autosaver.tick()
    shape = _first_group(doc.layers[0]).children[0]
    n = 0
    while slices[0]():
        n += 1
        shape.name = f"edit {n}"  # an edit between every two slices
    capture = autosaver.last_capture
    assert capture is not None and capture.abandoned
    assert capture.restarts == recovery.MAX_RESTARTS + 1
    assert not store.snapshot_path.exists()

    # Still due: the next tick tries again, and with no edits, writes.
    assert autosaver.tick()
    while slices[-1]():
        pass
    autosaver.wait()
    assert _project(store.snapshot_path) == json.loads(project_json(doc))
    autosaver.stop()
    store.finish()


@pytest.mark.asyncio
async def test_a_save_during_the_capture_drops_it(
    doc_editor, directory, tmp_path, monkeypatch
):
    monkeypatch.setattr(recovery, "SLICE_S", 0.0)
    doc_editor.set_doc(rich_document(50))
    store = recovery.RecoveryStore(directory)
    slices = []
    autosaver = recovery.Autosaver(doc_editor, store, schedule=slices.append)
    assert autosaver.begin_snapshot() is not None
    assert slices[0]()
    assert doc_editor.file.save_project_to_path(tmp_path / "plan.ryp")
    assert not slices[0]()
    autosaver.wait()
    assert not store.snapshot_path.exists()
    autosaver.stop()
    store.finish()


@pytest.mark.asyncio
async def test_a_dropped_capture_leaves_the_next_one_alone(
    doc_editor, directory, tmp_path, monkeypatch
):
    """Its slices still scheduled do not run the next capture's too."""
    monkeypatch.setattr(recovery, "SLICE_S", 0.0)
    doc_editor.set_doc(rich_document(50))
    store = recovery.RecoveryStore(directory)
    slices = []
    autosaver = recovery.Autosaver(doc_editor, store, schedule=slices.append)
    first = autosaver.begin_snapshot()
    assert first is not None and slices[0]()
    assert doc_editor.file.save_project_to_path(tmp_path / "plan.ryp")
    _add(doc_editor, "after the save")
    second = autosaver.begin_snapshot()
    assert second is not None and second is not first
    assert not slices[0]()  # the first's: stops, the second untouched
    assert second.slices == 0
    while slices[1]():
        pass
    autosaver.wait()
    assert _project(store.snapshot_path) == json.loads(
        project_json(doc_editor.doc)
    )
    autosaver.stop()
    store.finish()


@pytest.mark.asyncio
async def test_a_written_snapshot_keeps_nothing_alive(
    doc_editor, directory, monkeypatch
):
    """
    Neither its frozen copy nor the document (which the editor's step
    commands keep alive anyway, for now: not recovery's to drop).
    """
    _add(doc_editor, "a")
    store = recovery.RecoveryStore(directory)
    written = []
    real_write = store.write

    def write(frozen, meta, epoch):
        written.append(weakref.ref(frozen))
        return real_write(frozen, meta, epoch)

    monkeypatch.setattr(store, "write", write)
    slices = []
    autosaver = recovery.Autosaver(doc_editor, store, schedule=slices.append)
    capture = autosaver.begin_snapshot()
    assert capture is not None
    while slices[0]():
        pass
    autosaver.wait()
    assert capture.complete and len(written) == 1
    old = doc_editor.doc
    doc_editor.set_doc(Doc())
    gc.collect()
    assert written[0]() is None
    assert autosaver.last_capture is capture
    assert not any(v is old for v in vars(capture).values())
    autosaver.stop()
    store.finish()


@pytest.mark.asyncio
async def test_the_write_makes_no_copy_the_size_of_the_document(
    doc_editor, directory
):
    """
    A 32 MiB image: the snapshot goes into the file a piece at a time,
    with no text or bytes of the whole document (a save makes both,
    each a copy of all of it under the interpreter lock: five times
    the image in all, 163 MiB).
    """
    doc = doc_editor.doc
    doc.add_asset(
        SourceAsset(
            source_file=Path("photo.png"),
            original_data=os.urandom(32 << 20),
            renderer=SvgRenderer(),
        )
    )
    store = recovery.RecoveryStore(directory)
    frozen, meta = recovery.capture(doc_editor)
    tracemalloc.start()
    try:
        assert store.write(frozen, meta, store.epoch)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    del frozen
    assert peak < 8 << 20, f"{peak / 2**20:.1f} MiB"
    assert _project(store.snapshot_path) == json.loads(project_json(doc))
    with zipfile.ZipFile(store.snapshot_path) as zf:
        assert zf.testzip() is None
    store.finish()


# --- the snapshot's JSON ----------------------------------------------------

ASSETS = sorted((ROOT / "tests" / "assets").glob("*.ryp"))


@pytest.mark.asyncio
@pytest.mark.parametrize("ryp", ASSETS, ids=[p.name for p in ASSETS])
async def test_the_snapshot_of_a_saved_project_is_the_same_project(
    doc_editor, ryp
):
    assert doc_editor.file.load_project_from_path(ryp)
    doc = doc_editor.doc
    frozen, _meta = recovery.capture(doc_editor)
    assert json.loads(recovery.encode(frozen)) == json.loads(project_json(doc))
    # The job of the opened project: seconds of tracing on a slow Mac,
    # twice if its machine's driver only comes up meanwhile.
    async with asyncio.timeout(60):
        while doc_editor.pipeline.is_busy:
            await asyncio.sleep(0.01)


def test_numpy_numbers_survive_the_snapshot():
    """The sketch solver leaves numpy floats in the document."""
    import numpy as np

    data = {
        "uid": "u",
        "children": [
            {"x": np.float64(1.5), "y": [np.float64(-2.0), 3]},
            {"params": {"p": [np.float64(0.25), 2]}, "children": []},
        ],
    }
    expected = json.loads(json.dumps(data))
    frozen = recovery.freeze(data)
    assert json.loads(recovery.encode(frozen)) == expected


@pytest.mark.asyncio
async def test_image_bytes_are_kept_as_they_are(doc_editor):
    """Not copied, nor turned into base64 text, on the main thread."""
    doc = rich_document(10)
    doc_editor.set_doc(doc)
    image = doc.get_asset_by_uid("asset-1")
    frozen, _meta = recovery.capture(doc_editor)
    [kept] = [a for a in frozen["assets"] if a.get("uid") == "asset-1"]
    for key in ("original_data", "base_render_data", "thumbnail_data"):
        assert kept[key].data is getattr(image, key)
    assert recovery.encode(frozen) == recovery.encode(
        recovery.freeze(doc.to_dict())
    )
    assert json.loads(recovery.encode(frozen)) == json.loads(project_json(doc))


def test_a_long_text_is_written_in_pieces():
    text = 'abc\u00e9"\\\n\U0001f600' * 300_000
    frozen = recovery.freeze({"children": [{"data": text}]})
    assert json.loads(recovery.encode(frozen))["children"][0]["data"] == text


@pytest.mark.asyncio
async def test_the_snapshot_is_the_project_and_shares_nothing(doc_editor):
    for i in range(5):
        _add(doc_editor, f"wp{i}")
    data = doc_editor.doc.to_dict()
    frozen = recovery.freeze(data)
    assert json.loads(recovery.encode(frozen)) == json.loads(
        project_json(doc_editor.doc)
    )

    def containers(value, found):
        if isinstance(value, dict | list):
            found.add(id(value))
            items = value.values() if isinstance(value, dict) else value
            for item in items:
                containers(item, found)
        return found

    live = containers(data, set())
    assert not containers(frozen, set()) & live
