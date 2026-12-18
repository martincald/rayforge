import logging
from unittest.mock import patch

import pytest
import yaml

from swiftcut.shared.util.atomic import (
    atomic_write_yaml,
    load_yaml_with_backup,
)


def _no_leftovers(directory):
    return not [p for p in directory.iterdir() if p.suffix == ".tmp"]


def test_round_trip_and_format(tmp_path):
    path = tmp_path / "d.yaml"
    data = {"b": 1, "a": [1, 2]}
    atomic_write_yaml(path, data)
    assert path.read_text() == yaml.safe_dump(data)
    assert load_yaml_with_backup(path) == (data, False)
    atomic_write_yaml(path, data, sort_keys=False)
    assert path.read_text() == yaml.safe_dump(data, sort_keys=False)
    assert _no_leftovers(tmp_path)


def test_keeps_backup_of_previous_version(tmp_path):
    path = tmp_path / "d.yaml"
    atomic_write_yaml(path, {"v": 1})
    atomic_write_yaml(path, {"v": 2})
    assert yaml.safe_load(path.read_text()) == {"v": 2}
    assert yaml.safe_load((tmp_path / "d.yaml.bak").read_text()) == {"v": 1}


def test_crash_during_replace_keeps_previous_file(tmp_path):
    path = tmp_path / "d.yaml"
    atomic_write_yaml(path, {"v": 1})
    with (
        patch("os.replace", side_effect=OSError("power cut")),
        pytest.raises(OSError),
    ):
        atomic_write_yaml(path, {"v": 2})
    assert yaml.safe_load(path.read_text()) == {"v": 1}
    assert _no_leftovers(tmp_path)


def test_crash_during_write_keeps_previous_file(tmp_path):
    path = tmp_path / "d.yaml"
    atomic_write_yaml(path, {"v": 1})
    with (
        patch("os.fsync", side_effect=OSError("disk full")),
        pytest.raises(OSError),
    ):
        atomic_write_yaml(path, {"v": 2})
    assert yaml.safe_load(path.read_text()) == {"v": 1}
    assert _no_leftovers(tmp_path)


def test_serialization_error_keeps_previous_file(tmp_path):
    path = tmp_path / "d.yaml"
    atomic_write_yaml(path, {"v": 1})
    with pytest.raises(yaml.YAMLError):
        atomic_write_yaml(path, {"bad": object()})
    assert yaml.safe_load(path.read_text()) == {"v": 1}
    assert _no_leftovers(tmp_path)


def test_corrupt_main_falls_back_to_backup_and_logs(tmp_path, caplog):
    path = tmp_path / "d.yaml"
    atomic_write_yaml(path, {"v": 1})
    atomic_write_yaml(path, {"v": 2})
    path.write_text("{not: yaml: [")
    with caplog.at_level(logging.WARNING):
        data, recovered = load_yaml_with_backup(path)
    assert (data, recovered) == ({"v": 1}, True)
    assert "backup" in caplog.text
    # Damaged file is kept aside and the good one restored, so the
    # next save does not overwrite the backup with garbage.
    assert (tmp_path / "d.yaml.corrupt").read_text() == "{not: yaml: ["
    assert yaml.safe_load(path.read_text()) == {"v": 1}
    atomic_write_yaml(path, {"v": 3})
    assert yaml.safe_load((tmp_path / "d.yaml.bak").read_text()) == {"v": 1}


def test_missing_main_uses_backup(tmp_path):
    path = tmp_path / "d.yaml"
    (tmp_path / "d.yaml.bak").write_text("v: 1\n")
    assert load_yaml_with_backup(path) == ({"v": 1}, True)


def test_corrupt_without_backup_raises(tmp_path):
    path = tmp_path / "d.yaml"
    path.write_text("{not: yaml: [")
    with pytest.raises(yaml.YAMLError):
        load_yaml_with_backup(path)
    with pytest.raises(FileNotFoundError):
        load_yaml_with_backup(tmp_path / "none.yaml")


def test_both_corrupt_raises_primary_error(tmp_path):
    path = tmp_path / "d.yaml"
    path.write_text("{not: yaml: [")
    (tmp_path / "d.yaml.bak").write_text("[also bad")
    with pytest.raises(yaml.YAMLError):
        load_yaml_with_backup(path)


def test_overlapping_saves_of_one_file_never_fail(tmp_path):
    """Autosave and a manual save can write the same file at once."""
    import threading

    target = tmp_path / "machine.yaml"
    atomic_write_yaml(target, {"n": 0})
    errors = []

    def writer(n):
        try:
            for i in range(40):
                atomic_write_yaml(target, {"n": n * 100 + i})
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert isinstance(yaml.safe_load(target.read_text())["n"], int)
    assert not list(tmp_path.glob("*.tmp"))


def test_permissions_are_kept_and_new_files_follow_the_umask(
    tmp_path, monkeypatch
):
    import os
    import stat

    target = tmp_path / "m.yaml"
    from swiftcut.shared.util import atomic

    monkeypatch.setattr(atomic, "_UMASK", 0o022)
    atomic_write_yaml(target, {"a": 1})
    assert stat.S_IMODE(target.stat().st_mode) == 0o644

    os.chmod(target, 0o664)
    atomic_write_yaml(target, {"a": 2})
    assert stat.S_IMODE(target.stat().st_mode) == 0o664


def _with_backup(tmp_path):
    target = tmp_path / "m.yaml"
    atomic_write_yaml(target, {"v": 1})
    atomic_write_yaml(target, {"v": 2})  # the backup now holds v: 1
    return target


def test_an_empty_main_file_recovers_from_the_backup(tmp_path):
    from swiftcut.shared.util.atomic import load_yaml_with_backup

    target = _with_backup(tmp_path)
    target.write_text("")
    data, recovered = load_yaml_with_backup(target)
    assert recovered and data == {"v": 1}
    assert yaml.safe_load(target.read_text()) == {"v": 1}


def test_an_empty_main_file_without_a_backup_is_still_empty(tmp_path):
    from swiftcut.shared.util.atomic import load_yaml_with_backup

    target = tmp_path / "m.yaml"
    target.write_text("")
    assert load_yaml_with_backup(target) == (None, False)


def test_a_main_file_with_bad_encoding_recovers(tmp_path):
    from swiftcut.shared.util.atomic import load_yaml_with_backup

    target = _with_backup(tmp_path)
    target.write_bytes(b"\xff\xfe\x00bad")
    data, recovered = load_yaml_with_backup(target)
    assert recovered and data == {"v": 1}


def test_a_failed_restore_never_leaves_the_main_file_missing(tmp_path):
    from swiftcut.shared.util.atomic import load_yaml_with_backup

    target = _with_backup(tmp_path)
    target.write_text("a: [unclosed")
    with patch(
        "swiftcut.shared.util.atomic.shutil.copyfile",
        side_effect=OSError("disk full"),
    ):
        data, recovered = load_yaml_with_backup(target)
    assert recovered and data == {"v": 1}
    assert target.exists()  # still there for the next load to try again


def test_a_restored_file_has_the_backups_permissions(tmp_path):
    import os
    import stat

    from swiftcut.shared.util.atomic import load_yaml_with_backup

    target = _with_backup(tmp_path)
    os.chmod(target.with_name(target.name + ".bak"), 0o640)
    target.write_text("a: [unclosed")
    load_yaml_with_backup(target)
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
