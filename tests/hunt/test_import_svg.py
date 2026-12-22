"""SVG files with known geometry, imported with the dialog's defaults:
what ruida-pa reads in the job is what the SVG draws."""

import pytest
from import_files import INKSCAPE_NS, LINE, svg_f, write_svg
from import_harness import (
    box,
    import_file,
    length,
    letter_f,
    polygon,
    wrong,
)

pytestmark = pytest.mark.asyncio

PAGE = 'width="120mm" height="80mm" viewBox="0 0 120 80"'
PX = 96 / 25.4
MARK = svg_f(10, 10)
"""An F that imports whatever happens to the shape beside it."""


def bug(reason):
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=reason)


comma = bug("a viewBox with commas is not read")
percent = bug("width 100% is read as 100 px")
one_side = bug("an SVG with only a width or only a height is refused")
aspect = bug("the scale is the width's, preserveAspectRatio is not read")
quarter_mm = bug("the unit Q is read as px")


@pytest.mark.parametrize(
    ("attributes", "scale"),
    [
        (PAGE, 1),
        ('width="12cm" height="8cm" viewBox="0 0 120 80"', 1),
        ('width="4.7244094in" height="3.1496063in" viewBox="0 0 120 80"', 1),
        ('width="340.15748pt" height="226.77165pt" viewBox="0 0 120 80"', 1),
        ('width="28.346457pc" height="18.897638pc" viewBox="0 0 120 80"', 1),
        ('width="453.54331px" height="302.3622px" viewBox="0 0 120 80"', 1),
        ('width="120mm" height="80mm" viewBox="-9 -9 120 80"', 1),
        ('width="120mm" height="80mm"', PX),
        ('width="453.54331" height="302.3622"', PX),
        (f'viewBox="0 0 {120 * PX} {80 * PX}"', PX),
        pytest.param(
            'width="120mm" height="80mm" viewBox="0,0,120,80"', 1, marks=comma
        ),
        pytest.param(
            f'width="100%" height="100%" viewBox="0 0 {120 * PX} {80 * PX}"',
            PX,
            marks=percent,
        ),
        pytest.param('width="120mm" viewBox="0 0 120 80"', 1, marks=one_side),
        pytest.param('height="80mm" viewBox="0 0 120 80"', 1, marks=one_side),
        pytest.param(
            'width="240mm" height="80mm" viewBox="0 0 120 80"',
            1,
            marks=aspect,
        ),
        pytest.param(
            'width="480Q" height="320Q" viewBox="0 0 120 80"',
            1,
            marks=quarter_mm,
        ),
    ],
)
async def test_the_drawing_is_cut_at_its_size(
    doc_editor, tmp_path, attributes, scale
):
    """Every file draws the F 32 x 50 mm (a file without units at the
    96 dpi of CSS, as docs/importing.md says)."""
    path = write_svg(
        tmp_path / "f.svg",
        svg_f(9 * scale, 9 * scale, LINE, scale),
        attributes,
    )

    found = await import_file(doc_editor, path)

    assert not found.told
    assert wrong(found.strokes(), [letter_f()]) is None


units_in_shapes = bug("a length with a unit in a shape is read as 0")


@pytest.mark.parametrize(
    "shape",
    [
        '<rect x="50" y="20" width="40" height="30" {}/>',
        pytest.param(
            '<rect x="50" y="20" width="40px" height="30px" {}/>',
            marks=units_in_shapes,
        ),
        pytest.param(
            '<rect x="50px" y="20px" width="40" height="30" {}/>',
            marks=units_in_shapes,
        ),
        pytest.param(
            '<rect x="25%" y="20%" width="20%" height="30%" {}/>',
            marks=units_in_shapes,
        ),
    ],
)
async def test_a_shape_is_where_its_attributes_say(
    doc_editor, tmp_path, shape
):
    path = write_svg(tmp_path / "f.svg", MARK + shape.format(LINE))

    found = await import_file(doc_editor, path)

    expected = [letter_f(10, 40), box(50, 50, 40, 30)]
    assert wrong(found.strokes(), expected) is None


@units_in_shapes
async def test_shapes_in_mm_are_cut_in_mm(doc_editor, tmp_path):
    """As svgwrite and hand-written files have it: no viewBox, every
    length with its unit. The whole file comes in as a picture, three
    quarters of its size."""
    path = write_svg(
        tmp_path / "plate.svg",
        f'<rect x="10mm" y="10mm" width="50mm" height="30mm" {LINE}/>'
        f'<rect x="70mm" y="10mm" width="50mm" height="30mm" {LINE}/>',
        'width="200mm" height="100mm"',
    )

    found = await import_file(doc_editor, path)

    expected = [box(10, 10, 50, 30), box(70, 10, 50, 30)]
    assert wrong(found.strokes(), expected) is None


L_SHAPE = ((0, 0), (20, 0), (20, 30), (10, 30), (10, 10), (0, 10))
"""Y down, as in the file."""
L_PATH = f'<path d="M0 0H20V30H10V10H0Z" {LINE}/>'

nested = bug("x, y and viewBox of a nested <svg> are not applied")
symbol_box = bug("the viewBox of a <symbol> is not applied")
css = bug("a transform in a style attribute is not read")
origin = bug("transform-origin is not read")
switched = bug("every branch of a <switch> is imported")


def placed(x, y, scale=1.0):
    """The L with its corner at (x, y) of a 200 x 100 mm page."""
    return polygon(
        [(px * scale, -py * scale) for px, py in L_SHAPE], x, 100 - y
    )


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (f'<g transform="translate(70)scale(-1,1)">{L_PATH}</g>', None),
        (
            (
                f'<defs><g id="a">{L_PATH}</g></defs>'
                '<use xlink:href="#a" x="50" y="20"/>'
            ),
            placed(50, 20),
        ),
        (
            f'<symbol id="s">{L_PATH}</symbol><use href="#s" x="50" y="20"/>',
            placed(50, 20),
        ),
        pytest.param(
            f'<symbol id="s" viewBox="0 0 40 30">{L_PATH}</symbol>'
            '<use href="#s" x="50" y="20" width="80" height="60"/>',
            placed(50, 20, 2),
            marks=symbol_box,
        ),
        pytest.param(
            f'<svg x="50" y="20" width="40" height="40">{L_PATH}</svg>',
            placed(50, 20),
            marks=nested,
        ),
        pytest.param(
            '<svg x="50" y="20" width="40" height="60" viewBox="0 0 20 30">'
            f"{L_PATH}</svg>",
            placed(50, 20, 2),
            marks=nested,
        ),
        pytest.param(
            f'<g style="transform:translate(50px,20px)">{L_PATH}</g>',
            placed(50, 20),
            marks=css,
        ),
        pytest.param(
            f'<g transform="translate(50 20)"><g transform="scale(2)" '
            f'transform-origin="20 0">{L_PATH}</g></g>',
            placed(30, 20, 2),
            marks=origin,
        ),
        pytest.param(
            '<switch><g systemLanguage="xx"><rect x="90" y="40" width="9" '
            f'height="9" {LINE}/></g><g transform="translate(50 20)">'
            f"{L_PATH}</g></switch>",
            placed(50, 20),
            marks=switched,
        ),
    ],
)
async def test_a_shape_is_where_its_place_in_the_file_says(
    doc_editor, tmp_path, body, expected
):
    path = write_svg(tmp_path / "f.svg", MARK + body)

    found = await import_file(doc_editor, path)

    if expected is None:
        expected = polygon([(70 - x, 100 - y) for x, y in L_SHAPE])
    assert wrong(found.strokes(), [letter_f(10, 40), expected]) is None


twice = bug("a shape with a fill and a stroke colour is on two layers")


@pytest.mark.parametrize(
    "style",
    [
        LINE,
        'fill="#fff" stroke="none"',
        pytest.param('fill="#fff" stroke="#000"', marks=twice),
        pytest.param('style="fill:#0ff;stroke:#000"', marks=twice),
    ],
)
@pytest.mark.parametrize("program", ["plain", "Inkscape"])
async def test_a_shape_is_cut_once(doc_editor, tmp_path, style, program):
    """A new Inkscape drawing has one layer; its shapes have a fill and
    a stroke unless the student takes one of them off."""
    body = svg_f(10, 10, style)
    if program == "Inkscape":
        body = (
            f'<g {INKSCAPE_NS} inkscape:groupmode="layer" id="layer1" '
            f'inkscape:label="Layer 1">{body}</g>'
        )

    found = await import_file(doc_editor, write_svg(tmp_path / "f.svg", body))

    assert length(found.strokes()) == pytest.approx(196, abs=0.1)


by_rule = bug("only a class or a style attribute hides a shape")


@pytest.mark.parametrize(
    ("rule", "group"),
    [
        ("", 'style="display:none"'),
        ("", 'visibility="hidden"'),
        (".off{display:none}", 'class="off"'),
        pytest.param("#off{display:none}", 'id="off"', marks=by_rule),
        pytest.param("g.off path{display:none}", 'class="off"', marks=by_rule),
    ],
)
async def test_a_hidden_shape_is_not_cut(doc_editor, tmp_path, rule, group):
    path = write_svg(
        tmp_path / "f.svg",
        f"<style>{rule}</style>{MARK}<g {group}>{svg_f(60, 10)}</g>",
    )

    found = await import_file(doc_editor, path)

    assert wrong(found.strokes(), [letter_f()]) is None


@bug("a clip path on a drawn shape is not applied and not reported")
async def test_a_clipped_shape_is_cut_as_drawn_or_reported(
    doc_editor, tmp_path
):
    """The clip shows 10 mm of a 100 mm bar; the job cuts the bar."""
    path = write_svg(
        tmp_path / "f.svg",
        '<defs><clipPath id="c"><rect x="60" y="0" width="10" height="100"/>'
        f"</clipPath></defs>{MARK}"
        f'<rect x="60" y="20" width="100" height="5" {LINE} '
        'clip-path="url(#c)"/>',
    )

    found = await import_file(doc_editor, path)

    widest = max(line[:, 0].max() for line in found.strokes())
    assert found.told or widest < 62


@bug("two layers with one id each get the shapes of both")
async def test_two_layers_with_one_id_are_cut_once(doc_editor, tmp_path):
    path = write_svg(
        tmp_path / "f.svg",
        f'<g id="A">{svg_f(10, 10)}</g><g id="A">{svg_f(60, 10)}</g>',
    )

    found = await import_file(doc_editor, path)

    expected = [letter_f(0), letter_f(50)]
    assert wrong(found.strokes(), expected) is None


encodings = bug("an SVG that is not UTF-8 is refused as empty")


@pytest.mark.parametrize(
    ("declared", "codec"),
    [
        ("UTF-8", "utf-8"),
        ("UTF-8", "utf-8-sig"),
        pytest.param("UTF-16", "utf-16", marks=encodings),
        pytest.param("ISO-8859-1", "latin-1", marks=encodings),
    ],
)
async def test_the_declared_encoding_is_read(
    doc_editor, tmp_path, declared, codec
):
    path = write_svg(tmp_path / "Größe ñ.svg", f"<!-- Größe -->{MARK}")
    text = path.read_text(encoding="utf-8")
    path.write_bytes(
        f'<?xml version="1.0" encoding="{declared}"?>\r\n{text}'.encode(codec)
    )

    found = await import_file(doc_editor, path)

    assert (
        wrong(
            found.strokes() if found.doc.all_workpieces else [], [letter_f()]
        )
        is None
    ), found.told
