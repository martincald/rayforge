"""SVG files that are still refused or read wrongly, as at 0.4.0."""

import pytest
from import_files import LINE, svg_f
from import_harness import import_file, letter_f, wrong

pytestmark = pytest.mark.asyncio

PX = 96 / 25.4
PAGE = 'width="120mm" height="80mm" viewBox="0 0 120 80"'
SVG = 'xmlns="http://www.w3.org/2000/svg"'


def bug(reason):
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=reason)


@bug("an SVG that names its namespaces in the DOCTYPE is refused")
async def test_an_older_illustrator_file_comes_in(doc_editor, tmp_path):
    """Illustrator writes it like this when it keeps its own data."""
    path = tmp_path / "f.svg"
    path.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
        '"http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd" [\n'
        '<!ENTITY ns_svg "http://www.w3.org/2000/svg">\n]>\n'
        f'<svg xmlns="&ns_svg;" {PAGE}>{svg_f(10, 10)}</svg>'
    )

    found = await import_file(doc_editor, path)

    assert wrong(found.strokes(), [letter_f(10, 20)]) is None


@bug("an SVG without a size and without a viewBox is refused")
async def test_a_drawing_without_a_page_comes_in(doc_editor, tmp_path):
    path = tmp_path / "f.svg"
    path.write_text(f"<svg {SVG}>{svg_f(9 * PX, 9 * PX, LINE, PX)}</svg>")

    found = await import_file(doc_editor, path)

    assert len(found.strokes()) == 1
