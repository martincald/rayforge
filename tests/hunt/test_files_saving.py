"""Saving over a project: what is left when the save does not finish."""

import random
from contextlib import contextmanager
from pathlib import Path

import pytest
from files_harness import add_shape, an_editor, names

from swiftcut.core.source_asset import SourceAsset
from swiftcut.doceditor.file_cmd import write_project
from swiftcut.image import SVG_RENDERER

resource = pytest.importorskip("resource")


@contextmanager
def a_full_disk(left: int):
    """Every write past *left* bytes of a file fails, as on a full disk."""
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (left, limits[1]))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)


def _add_picture(doc, size: int) -> None:
    data = random.Random(1).randbytes(size)
    doc.add_asset(SourceAsset(Path("p.svg"), data, SVG_RENDERER))


@pytest.mark.asyncio
async def test_a_failed_save_keeps_the_project_that_was_there(
    context_initializer, task_mgr, tmp_path
):
    path = tmp_path / "robot.ryp"
    with an_editor(task_mgr, context_initializer) as editor:
        add_shape(editor.doc.active_layer, "yesterday")
        assert editor.file.save_project_to_path(path)

        add_shape(editor.doc.active_layer, "today")
        _add_picture(editor.doc, 200_000)
        with a_full_disk(50_000):
            assert not editor.file.save_project_to_path(path)

    with an_editor(task_mgr, context_initializer) as editor:
        opened = editor.file.load_project_from_path(path)
        assert (opened, names(editor.doc)) == (True, ["yesterday"]), (
            editor.said
        )


@pytest.mark.parametrize(
    "name", ["link.ryp", "Découpe 切割 'q' \U0001f525.ryp", "é" * 124 + ".ryp"]
)
@pytest.mark.asyncio
async def test_a_project_is_saved_where_the_name_points(
    context_initializer, task_mgr, tmp_path, name
):
    """A link stays a link: a team folder often holds links."""
    target = tmp_path / name
    if name == "link.ryp":
        (tmp_path / "shared").mkdir()
        target = tmp_path / "shared" / "robot.ryp"
        (tmp_path / name).symlink_to(target)
    with an_editor(task_mgr, context_initializer) as editor:
        for count in (1, 2):  # A new file, then over the old one.
            add_shape(editor.doc.active_layer, "part")
            assert editor.file.save_project_to_path(tmp_path / name)
            assert editor.file.load_project_from_path(target)
            assert names(editor.doc) == ["part"] * count
    assert (tmp_path / name).is_symlink() == (name == "link.ryp")


def test_a_read_only_project_is_not_replaced(tmp_path):
    """A teacher's template."""
    path = tmp_path / "template.ryp"
    write_project(path, "old")
    before = path.read_bytes()
    path.chmod(0o444)

    with pytest.raises(PermissionError):
        write_project(path, "new")

    assert path.read_bytes() == before
