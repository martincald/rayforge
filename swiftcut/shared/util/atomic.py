"""Atomic file persistence helpers.

Writes YAML payloads to disk without ever leaving a truncated or
half-written file behind. The previous content is kept as a ``.bak``
sidecar so a file damaged by an external event (power loss, disk
full) can still be recovered.
"""

import logging
import os
import shutil
import threading
import uuid
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)

# Saves of one file can overlap (autosave on a worker thread while a
# change is saved from another). The lock keeps the backup copy and the
# replace of one save from interleaving with another's.
_write_lock = threading.RLock()


def _temp_path(path: Path) -> Path:
    """
    A new empty temp file of its own, in the same directory as ``path``.

    Created with the umask's default permissions (``mkstemp`` would make
    it private to the owner, and the saved file would inherit that).
    """
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    os.close(fd)
    return tmp


def atomic_write_yaml(
    path: Path,
    data: Any,
    keep_backup: bool = True,
    sort_keys: bool = True,
) -> None:
    """Serializes ``data`` to YAML and atomically replaces ``path``.

    The payload is rendered in memory first (the default ``sort_keys``
    matches ``yaml.safe_dump``, so the file format is unchanged), then
    written to a temp file in the same directory, flushed and fsynced,
    and moved into place with :func:`os.replace`. Either the old or the
    new version exists afterwards, never a truncated mix. When
    ``keep_backup`` is set the previous version stays next to the file
    with a ``.bak`` suffix.

    Raises whatever serialization or the filesystem raise; the
    original file is left untouched and no temp file remains.
    """
    content = yaml.safe_dump(data, sort_keys=sort_keys)
    backup_path = path.with_name(path.name + ".bak")
    with _write_lock:
        tmp_path = _temp_path(path)
        try:
            with open(tmp_path, "w") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            if path.exists():
                try:  # an existing file keeps its permissions
                    shutil.copymode(path, tmp_path)
                except OSError:
                    pass
            if keep_backup and path.exists():
                try:
                    shutil.copyfile(path, backup_path)
                except OSError as e:
                    logger.warning(
                        "Could not update backup copy of %s: %s", path, e
                    )
            os.replace(tmp_path, path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise


def load_yaml_with_backup(path: Path) -> tuple[Any | None, bool]:
    """Loads YAML from ``path``, falling back to its ``.bak`` sidecar.

    Returns ``(data, recovered)``. ``recovered`` is True when the main
    file could not be read and the backup was used. In that case the
    damaged file is kept as ``.corrupt`` and the backup is restored as
    the main file, so the next save does not overwrite the good backup
    with the damaged content. Raises ``FileNotFoundError`` / the parse
    error of the main file when no readable backup exists.
    """
    try:
        return _read_yaml(path), False
    except (OSError, yaml.YAMLError) as e:
        backup_path = path.with_name(path.name + ".bak")
        if not backup_path.exists():
            raise
        logger.warning(
            "Could not read %s (%s); trying backup %s", path, e, backup_path
        )
        try:
            data = _read_yaml(backup_path)
        except (OSError, yaml.YAMLError) as backup_error:
            logger.error(
                "Backup %s is also unreadable: %s", backup_path, backup_error
            )
            raise e
        logger.warning("Recovered %s from backup %s", path, backup_path)
        _restore_from_backup(path, backup_path)
        return data, True


def _restore_from_backup(path: Path, backup_path: Path) -> None:
    corrupt_path = path.with_name(path.name + ".corrupt")
    with _write_lock:
        tmp_path = _temp_path(path)
        try:
            if path.exists():
                os.replace(path, corrupt_path)
                logger.warning("Kept the unreadable file as %s", corrupt_path)
            shutil.copyfile(backup_path, tmp_path)
            os.replace(tmp_path, path)
        except OSError as e:
            tmp_path.unlink(missing_ok=True)
            logger.warning("Could not restore %s from backup: %s", path, e)


def _read_yaml(path: Path) -> Any:
    with open(path, "r") as f:
        return yaml.safe_load(f)
