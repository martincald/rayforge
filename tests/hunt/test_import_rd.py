"""Ruida .rd files imported and sent again.

An imported .rd is cut as its mirror image: test_pipeline_orientation
has that bug, so the comparisons here mirror it back.
"""

from pathlib import Path

import pytest
from import_files import LINE, svg_f, write_svg
from import_harness import import_file, ruida_pa_strokes, wrong

pytestmark = pytest.mark.asyncio

RDWORKS = (
    Path(__file__).parents[1]
    / "machine/driver/ruida/fixtures/rdworks_reference.rd"
)


async def send_as_rd(doc_editor, tmp_path, body) -> Path:
    """The body of an SVG imported and exported, and a new document."""
    from swiftcut.core.doc import Doc

    found = await import_file(doc_editor, write_svg(tmp_path / "a.svg", body))
    path = tmp_path / "a.rd"
    path.write_bytes(found.blob())
    doc_editor.set_doc(Doc())
    return path


@pytest.mark.parametrize(
    "body",
    [
        "",
        svg_f(10, 10) + svg_f(60, 10),
        svg_f(10, 10) + f'<circle cx="100" cy="40" r="25" {LINE}/>',
        svg_f(10, 10) + f'<path d="M60 10H100V40" {LINE}/>',
    ],
    ids=["RDWorks", "two shapes", "circle", "open path"],
)
async def test_the_shapes_come_back(doc_editor, tmp_path, body):
    path = await send_as_rd(doc_editor, tmp_path, body) if body else RDWORKS

    found = await import_file(doc_editor, path)

    mirrored = [line * (1, -1) for line in found.strokes()]
    sent = ruida_pa_strokes(path.read_bytes())
    assert wrong(mirrored, sent, tolerance=0.05) is None


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="every layer of an .rd becomes one shape on one cut layer",
)
async def test_the_layers_come_back(doc_editor, tmp_path):
    """docs/importing.md: ".rd: Vector paths on layers (colors)". The
    engraving of this job comes back as one long zigzag, cut at the
    cut's power."""
    path = await send_as_rd(
        doc_editor,
        tmp_path,
        f'<g id="Cut">{svg_f(10, 10)}</g>'
        f'<g id="Engrave">{svg_f(60, 10, "")}</g>',
    )

    found = await import_file(doc_editor, path)

    filled = [la for la in found.doc.layers if la.all_workpieces]
    assert found.told or len(filled) == 2
