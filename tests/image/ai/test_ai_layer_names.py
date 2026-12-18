"""
Illustrator layer names choose the step and the order of the layers an
import makes, as SVG layer names do (FileCmd's real import path), and
a file that cannot be opened says why in a notification.
"""

import asyncio
import importlib.util
import time
from pathlib import Path

import pytest

from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.doceditor.import_materializer import (
    ImportGrouping,
    ImportOptions,
    layer_operation,
)
from swiftcut.image import AiImporter

_SPEC = importlib.util.spec_from_file_location(
    "ai_make_fixtures_names", Path(__file__).with_name("make_fixtures.py")
)
assert _SPEC and _SPEC.loader
fixtures = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(fixtures)

BY_SOURCE = ImportOptions(grouping=ImportGrouping.BY_SOURCE)


async def _wait_for_import(editor, task_mgr, timeout=60.0):
    deadline = time.monotonic() + timeout
    while task_mgr.has_tasks():
        assert time.monotonic() < deadline, "import did not finish"
        await asyncio.sleep(0.01)
    await editor.wait_until_settled()


def _steps(layer):
    return [type(step).__name__ for step in layer.workflow.steps]


def test_names_give_the_operation():
    options = ImportOptions()
    assert layer_operation("Cut", "Cut", options) == "cut"
    assert layer_operation("Engrave", "Engrave", options) == "engrave"


@pytest.mark.asyncio
async def test_layers_are_ordered_and_get_their_step(
    doc_editor, task_mgr, tmp_path
):
    """
    The file has Cut then Engrave: they come in as engrave, then cut,
    each with the step its name asks for.
    """
    path = fixtures.named_layers(tmp_path / "named.ai")
    before = list(doc_editor.doc.layers)
    spec = PassthroughSpec(active_layer_ids=["Cut", "Engrave"])
    doc_editor.file.load_file_from_path(path, None, spec, options=BY_SOURCE)
    await _wait_for_import(doc_editor, task_mgr)
    added = [la for la in doc_editor.doc.layers if la not in before]

    assert [layer.name for layer in added] == ["Engrave", "Cut"]
    engrave, cut = added
    assert _steps(engrave) == ["EngraveStep"]
    assert _steps(cut) == ["ContourStep"]


@pytest.mark.asyncio
async def test_hidden_layer_makes_no_layer_in_the_document(
    doc_editor, task_mgr, tmp_path
):
    path = fixtures.hidden_layer(tmp_path / "hidden.ai")
    before = list(doc_editor.doc.layers)
    spec = PassthroughSpec(active_layer_ids=["Shown"])
    doc_editor.file.load_file_from_path(path, None, spec, options=BY_SOURCE)
    await _wait_for_import(doc_editor, task_mgr)
    added = [la for la in doc_editor.doc.layers if la not in before]
    assert [layer.name for layer in added] == ["Shown"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "builder, message",
    [
        (fixtures.legacy_postscript, AiImporter.message()),
        (fixtures.eps, None),
    ],
)
async def test_unopenable_file_notifies_with_the_one_message(
    doc_editor, task_mgr, tmp_path, builder, message
):
    """No traceback, no generic "no items": the message, once."""
    from swiftcut.image import EpsImporter

    name = "legacy.ai" if message else "drawing.eps"
    expected = message or EpsImporter.message()
    path = builder(tmp_path / name)
    seen: list[str] = []
    doc_editor.notification_requested.connect(
        lambda sender, message=None, **kw: seen.append(message), weak=False
    )
    before = list(doc_editor.doc.layers)

    doc_editor.file.load_file_from_path(path, None, PassthroughSpec())
    await _wait_for_import(doc_editor, task_mgr)

    assert seen == [expected]
    assert list(doc_editor.doc.layers) == before


@pytest.mark.asyncio
async def test_preview_has_the_tree_and_the_hidden_layer_line(
    doc_editor, tmp_path
):
    """What the import dialog shows: source layers, and one line."""
    path = fixtures.hidden_layer(tmp_path / "hidden.ai")
    result = await doc_editor.file.generate_preview(
        path.read_bytes(),
        str(path),
        "application/illustrator",
        PassthroughSpec(),
        256,
    )
    assert result is not None and result.tree is not None
    assert [layer.name for layer in result.tree.layers()] == ["Shown"]
    assert "Hidden layers are not imported: Secret." in result.warnings


@pytest.mark.asyncio
async def test_preview_says_live_text_must_be_outlined(doc_editor, tmp_path):
    path = fixtures.live_text(tmp_path / "text.ai")
    result = await doc_editor.file.generate_preview(
        path.read_bytes(),
        str(path),
        "application/illustrator",
        PassthroughSpec(),
        256,
    )
    assert result is not None
    assert any("Create Outlines" in w for w in result.warnings)


def test_dialog_scan_of_a_legacy_file_says_what_to_do(doc_editor, tmp_path):
    """The import dialog shows the scan's errors in its error banner."""
    path = fixtures.legacy_postscript(tmp_path / "old.ai")
    manifest = doc_editor.file.scan_import_file(
        path.read_bytes(), path, "application/illustrator"
    )
    text = "\n".join(manifest.errors)
    assert "Create PDF Compatible File" in text
    assert "SVG" in text
