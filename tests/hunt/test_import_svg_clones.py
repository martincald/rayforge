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


@pytest.mark.parametrize(
    "hidden",
    ['style="display:none"', 'class="off"', 'fill="none"', 'opacity="0"'],
)
@pytest.mark.parametrize("kind", ["clone", "symbol"])
async def test_what_a_cloned_group_hides_is_not_cut(
    doc_editor, tmp_path, kind, hidden
):
    """A group with a hidden object, and its clone; an Illustrator symbol
    with its invisible box."""
    held = (
        f'{svg_f(10, 10)}<rect x="8" y="8" width="40" height="60" {hidden}/>'
    )
    style = "<style>.off{display:none}</style>"
    if kind == "clone":
        body = f'<g id="part">{held}</g><use href="#part" x="55"/>'
        expected = [letter_f(0, 0), letter_f(55, 0)]
    else:
        body = f'<symbol id="part">{held}</symbol><use href="#part"/>'
        expected = [letter_f(0, 0)]
    path = write_svg(tmp_path / "f.svg", style + body, PAGE)

    found = await import_file(doc_editor, path)

    assert wrong(found.strokes(), expected) is None


BARE = '<rect x="10" y="10" width="30" height="20" fill="none"/>'
INK = 'stroke="#000"'


@pytest.mark.parametrize(
    ("body", "count"),
    [
        pytest.param(
            f'<defs><g id="p">{BARE}</g></defs><use href="#p" {INK}/>',
            1,
            id="by the clone",
        ),
        pytest.param(
            f'<defs><g id="p">{BARE}</g></defs><g {INK}><use href="#p"/></g>',
            1,
            id="by the clone's group",
        ),
        pytest.param(
            f'<symbol id="p">{BARE}</symbol>'
            '<defs><g id="q"><use href="#p"/></g></defs>'
            f'<use href="#q" {INK}/>',
            1,
            id="by a clone of a clone",
        ),
        pytest.param(
            f'<defs><g id="p">{BARE}</g></defs><use href="#p"/>'
            f'<use href="#p" x="50" {INK}/>',
            None,
            id="by one clone of two",
        ),
        pytest.param(
            f'<g {INK}><g id="p">{BARE}</g></g><use href="#p" x="50"/>',
            None,
            id="where it stands",
        ),
    ],
)
async def test_a_shape_that_gets_its_line_from_outside_is_cut(
    doc_editor, tmp_path, body, count
):
    """A shape with no line of its own, drawn with the one it is given."""
    path = write_svg(tmp_path / "f.svg", body, PAGE)

    found = await import_file(doc_editor, path)

    strokes = found.strokes()
    if count is None:
        # One of its two places draws it. The other is cut as well: raygeo
        # reads one shape for both.
        assert strokes
    else:
        assert wrong(strokes, [box(0, 0, 30, 20)]) is None


@pytest.mark.parametrize(
    "hidden", ['fill="none"', 'opacity="0"', 'style="display:none"']
)
async def test_a_layer_of_clones_of_nothing_cuts_nothing(
    doc_editor, tmp_path, hidden
):
    """Clones of a shape that does not show: 0.4.0 left the layer out."""
    body = (
        f'<defs><rect id="s" width="20" height="10" {hidden}/></defs>'
        f'<g id="Cut">{svg_f(10, 10)}</g>'
        '<g id="Slots"><use href="#s" x="60" y="20"/></g>'
    )
    path = write_svg(tmp_path / "f.svg", body, PAGE)

    found = await import_file(doc_editor, path)

    assert wrong(found.strokes(), [letter_f(0, 0)]) is None


@pytest.mark.parametrize(
    ("page", "body"),
    [
        pytest.param(
            f'{PAGE} fill="none" stroke="#000"',
            f'<defs><g id="p">{BARE}</g></defs><use href="#p"/>',
            id="by the page",
        ),
        pytest.param(
            PAGE,
            f'<defs><g id="p">{BARE}</g></defs><g display="none">'
            f'<use id="q" href="#p"/></g><use href="#q" {INK}/>',
            id="by a clone of a clone in a hidden group",
        ),
    ],
)
async def test_a_clone_that_gets_its_line_from_afar_is_cut(
    doc_editor, tmp_path, page, body
):
    path = write_svg(tmp_path / "f.svg", body, page)

    found = await import_file(doc_editor, path)

    assert wrong(found.strokes(), [box(0, 0, 30, 20)]) is None


@pytest.mark.parametrize(
    "css", ["use[href]{stroke:#000}", "rect[id]{stroke:#000}"]
)
async def test_a_clone_shown_by_a_rule_not_read_is_cut(
    doc_editor, tmp_path, css
):
    """What SwiftCut cannot read of a file's CSS takes nothing out."""
    body = (
        f"<style>{css}</style>"
        '<defs><rect id="s" width="20" height="10" fill="none"/></defs>'
        '<use href="#s" x="60" y="20"/>'
    )
    path = write_svg(tmp_path / "f.svg", body, PAGE)

    found = await import_file(doc_editor, path)

    assert wrong(found.strokes(), [box(0, 0, 20, 10)]) is None
