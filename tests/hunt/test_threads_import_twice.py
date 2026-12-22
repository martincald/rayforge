"""
Imports run in the background, several at once. The same file imported
again before the first is in (a second drop, two copies wanted) must
not take the first one's place without a word.
"""

import asyncio

import pytest

from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.doceditor.editor import DocEditor

SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="20mm" height="20mm" '
    'viewBox="0 0 20 20"><rect x="1" y="1" width="9" height="9" '
    'fill="none" stroke="black"/></svg>'
)


async def imported(editor, files):
    for file in files:
        editor.file.load_file_from_path(
            file, "image/svg+xml", PassthroughSpec()
        )
    for _ in range(100):
        await asyncio.sleep(0.05)
        if not editor.task_manager.has_tasks():
            break
    return len(editor.doc.all_workpieces)


@pytest.fixture
def editor(context_initializer, task_mgr):
    editor = DocEditor(task_manager=task_mgr, context=context_initializer)
    yield editor
    editor.cleanup()


@pytest.mark.asyncio
async def test_two_files_imported_at_once(editor, tmp_path):
    files = [tmp_path / "a.svg", tmp_path / "b.svg"]
    for file in files:
        file.write_text(SVG)
    assert await imported(editor, files) == 2


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="the second import cancels the first without a word",
)
@pytest.mark.asyncio
async def test_the_same_file_imported_twice_at_once(editor, tmp_path):
    file = tmp_path / "a.svg"
    file.write_text(SVG)
    assert await imported(editor, [file, file]) == 2
