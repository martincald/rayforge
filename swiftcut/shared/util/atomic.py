"""Atomic file persistence helpers.

Writes payloads to disk without ever leaving a truncated or half-written
file behind. The previous content of a YAML file is kept as a ``.bak``
sidecar so a file damaged by an external event (power loss, disk
full) can still be recovered.

One process writes these files (the app). Two processes saving the same
file at once are not coordinated.
"""

import errno
import logging
import os
import shutil
import stat
import threading
import uuid
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)

# Saves of one file can overlap (autosave on a worker thread while a
# change is saved from another), and a load that recovers must not
# interleave with a save. One lock orders every write and recovery.
_write_lock = threading.RLock()


def _read_umask() -> int:
    mask = os.umask(0)
    os.umask(mask)
    return mask


# Read once, at import (single threaded): os.umask cannot be read
# without setting it, which is not safe while other threads create files.
_UMASK = _read_umask()


def _new_file_mode() -> int:
    return 0o666 & ~_UMASK


def _temp_path(path: Path) -> Path:
    """
    A new empty private temp file of its own, in the same directory as
    ``path``. It is private until its content is complete; the caller
    then gives it the file's real permissions.
    """
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    return tmp


def _mode_for(path: Path) -> int:
    """An existing file keeps its permissions; a new one follows the umask."""
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return _new_file_mode()


def _copy_atomically(source: Path, dest: Path, mode: int) -> None:
    """Copy ``source`` over ``dest`` through a temp file, never in place."""
    tmp = _temp_path(dest)
    try:
        shutil.copyfile(source, tmp)
        os.chmod(tmp, mode)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def atomic_write_yaml(
    path: Path,
    data: Any,
    keep_backup: bool = True,
    sort_keys: bool = True,
) -> None:
    """Serializes ``data`` to YAML and atomically replaces ``path``.

    The payload is rendered in memory (the default ``sort_keys``
    matches ``yaml.safe_dump``, so the file format is unchanged),
    written to a temp file in the same directory, flushed and fsynced,
    and moved into place with :func:`os.replace`. Either the old or the
    new version exists afterwards, never a truncated mix. When
    ``keep_backup`` is set the previous version stays next to the file
    with a ``.bak`` suffix. Saves are serialized by a lock. The callers
    pass a snapshot taken before the call, so of two overlapping saves
    the one that gets the lock last wins, even if its snapshot is older.

    Raises whatever serialization or the filesystem raise; the
    original file is left untouched and no temp file remains.
    """
    backup_path = path.with_name(path.name + ".bak")
    with _write_lock:
        content = yaml.safe_dump(data, sort_keys=sort_keys)
        tmp_path = _temp_path(path)
        try:
            with open(tmp_path, "w") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            mode = _mode_for(path)
            os.chmod(tmp_path, mode)
            if keep_backup and path.exists():
                try:
                    _copy_atomically(path, backup_path, mode)
                except OSError as e:
                    logger.warning(
                        "Could not update backup copy of %s: %s", path, e
                    )
            os.replace(tmp_path, path)
        except BaseException:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise


def atomic_write_bytes(path: Path, content: bytes) -> None:
    """Replaces ``path`` with ``content``, without a backup.

    The file that was there stays as it is until the new one is written
    and fsynced beside it. Raises whatever the filesystem raises, and
    PermissionError for a read-only file, which could be replaced.

    Where that cannot be done, the file is written in place: in a folder
    that takes no new files, and for a file with a second name (a hard
    link), which would go on naming the old one.
    """
    exists = path.exists()
    if exists and not os.access(path, os.W_OK):
        raise PermissionError(
            errno.EACCES, os.strerror(errno.EACCES), str(path)
        )
    if exists and path.stat().st_nlink > 1:
        _write_in_place(path, content)
        return
    try:
        _replace_with(path, content)
    except PermissionError:
        if not exists:
            raise
        _write_in_place(path, content)


def _write_in_place(path: Path, content: bytes) -> None:
    """
    Writes over a file. When that fails, what it held is put back, which
    takes no more room than it had.
    """
    old = path.read_bytes()
    try:
        _overwrite(path, content)
    except BaseException:
        _overwrite(path, old)
        raise


def _overwrite(path: Path, content: bytes) -> None:
    with open(path, "r+b") as f:
        f.write(content)
        f.truncate()
        f.flush()
        os.fsync(f.fileno())


def _replace_with(path: Path, content: bytes) -> None:
    # Named apart from the file, whose name may be as long as names get.
    tmp_path = _temp_path(path.with_name(".save"))
    try:
        with open(tmp_path, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp_path, _mode_for(path))
        except OSError as e:  # a stick that has no permissions
            logger.debug("Could not set the mode of %s: %s", path, e)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def load_yaml_with_backup(path: Path) -> tuple[Any | None, bool]:
    """Loads YAML from ``path``, falling back to its ``.bak`` sidecar.

    Returns ``(data, recovered)``. ``recovered`` is True when the main
    file could not be read (or was empty while a good backup exists)
    and the backup was used. In that case the damaged file is kept as
    ``.corrupt`` and the backup is restored as the main file, so the
    next save does not overwrite the good backup with the damaged
    content. Raises ``FileNotFoundError`` / the parse error of the main
    file when no readable backup exists.
    """
    try:
        data = _read_yaml(path)
        if data is not None:
            return data, False
        problem: Exception = ValueError("the file is empty")
    except (OSError, ValueError, yaml.YAMLError) as e:
        problem = e
    # Recovery and saves must not interleave: look again under the lock,
    # a save may have just replaced the damaged file.
    with _write_lock:
        try:
            data = _read_yaml(path)
            if data is not None:
                return data, False
        except (OSError, ValueError, yaml.YAMLError) as e:
            problem = e
        backup_path = path.with_name(path.name + ".bak")
        if not backup_path.exists():
            if isinstance(problem, ValueError) and not isinstance(
                problem, (UnicodeDecodeError, yaml.YAMLError)
            ):
                return None, False  # an empty file, nothing to recover
            raise problem
        logger.warning(
            "Could not read %s (%s); trying backup %s",
            path,
            problem,
            backup_path,
        )
        try:
            data = _read_yaml(backup_path)
        except (OSError, ValueError, yaml.YAMLError) as backup_error:
            logger.error(
                "Backup %s is also unreadable: %s", backup_path, backup_error
            )
            if isinstance(problem, ValueError) and not isinstance(
                problem, (UnicodeDecodeError, yaml.YAMLError)
            ):
                return None, False
            raise problem
        if data is None:
            return None, False
        logger.warning("Recovered %s from backup %s", path, backup_path)
        _restore_from_backup(path, backup_path)
        return data, True


def _restore_from_backup(path: Path, backup_path: Path) -> None:
    """Put the backup in place; the damaged file is kept as ``.corrupt``."""
    corrupt_path = path.with_name(path.name + ".corrupt")
    tmp_path: Path | None = None
    moved = False
    try:
        # Copy first: until the copy exists nothing has been moved.
        tmp_path = _temp_path(path)
        shutil.copyfile(backup_path, tmp_path)
        os.chmod(tmp_path, _mode_for(backup_path))
        if path.exists():
            os.replace(path, corrupt_path)
            moved = True
            logger.warning("Kept the unreadable file as %s", corrupt_path)
        os.replace(tmp_path, path)
    except OSError as e:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        if moved and not path.exists():
            try:  # leave a primary file behind, damaged as it was
                os.replace(corrupt_path, path)
            except OSError:
                pass
        logger.warning("Could not restore %s from backup: %s", path, e)


def _read_yaml(path: Path) -> Any:
    with open(path, "r") as f:
        return yaml.safe_load(f)
