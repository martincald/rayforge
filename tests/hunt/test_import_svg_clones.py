"""Clones and symbols in an SVG: what a <use> draws is cut, no more."""

import pytest
from import_files import LINE, svg_f, write_svg
from import_harness import box, import_file, letter_f, wrong

pytestmark = pytest.mark.asyncio

PAGE = 'width="120mm" height="80mm" viewBox="0 0 120 80"'


async def test_a_layer_of_clones_is_no_empty_layer(doc_editor, tmp_path):
    """It was listed with 0 shapes, switched off and left out."""
    body = (
        f'<defs><rect id="r" width="20" height="10" {LINE}/></defs>'
        f'<g id="Cut">{svg_f(10, 10)}</g>'
        '<g id="Slots"><use href="#r" x="60" y="20"/></g>'
    )
    path = write_svg(tmp_path / "f.svg", body, PAGE)

    found = await import_file(doc_editor, path)

    expected = [letter_f(0, 0), box(50, 30, 20, 10)]
    assert wrong(found.strokes(), expected) is None
