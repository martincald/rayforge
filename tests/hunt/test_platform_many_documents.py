"""An afternoon of opening projects leaves nothing behind."""

import gc
import os
import tempfile
import threading
from pathlib import Path

import pytest
from files_harness import ASSETS, an_editor, names


def _open_files() -> set[str]:
    """What this process has open, sockets and pipes aside."""
    found = set()
    for entry in os.scandir("/proc/self/fd"):
        try:
            found.add(os.readlink(entry.path))
        except OSError:
            continue  # the listing's own handle
    return {path for path in found if path.startswith("/")}


@pytest.mark.skipif(not Path("/proc/self/fd").exists(), reason="needs /proc")
def test_opening_50_projects_leaves_no_file_thread_or_temp_file(
    context_initializer, task_mgr, tmp_path, monkeypatch
):
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    projects = [ASSETS / "contour.ryp", ASSETS / "textsketch.ryp"]
    with an_editor(task_mgr, context_initializer) as editor:
        for project in projects:  # what loads once, loads here
            assert editor.file.load_project_from_path(project)
        gc.collect()
        files, threads = _open_files(), threading.active_count()

        for n in range(50):
            assert editor.file.load_project_from_path(projects[n % 2])
        gc.collect()

        assert names(editor.doc)
        assert _open_files() - files == set()
        assert threading.active_count() <= threads
        assert list(scratch.iterdir()) == []
        assert not editor.history_manager.can_undo()
