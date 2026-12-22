"""What plain_svg writes, and that the canvas, the engraving and the
cut read it alike."""

from xml.etree import ElementTree as ET

import pytest
import pyvips

from swiftcut.core.layer import Layer
from swiftcut.core.vectorization_spec import LayerImportMode, PassthroughSpec
from swiftcut.image.svg.importer import SvgImporter
from swiftcut.image.svg.svg_plain import plain_svg
from swiftcut.image.svg.svg_tree import visible_svg

NS = 'xmlns="http://www.w3.org/2000/svg"'
PAGE = 'width="200mm" height="100mm" viewBox="0 0 200 100"'


def _svg(body: str, attributes: str = PAGE) -> bytes:
    return f"<svg {NS} {attributes}>{body}</svg>".encode()


def _paths(data: bytes, ppi: float | None = None):
    """The box of every path of the file's tree, in mm, y down."""
    tree = SvgImporter(data).build_tree(ppi)
    assert tree is not None
    return [
        [round(v * tree.unit_to_mm, 6) for v in path.geometry.rect()]
        for path in tree.root.paths()
    ]


def _drawn(data: bytes) -> list[float]:
    """The box of what is rendered of a PAGE of black, in mm."""
    shown = visible_svg(plain_svg(data, 96))
    image = pyvips.Image.new_from_buffer(shown, "", dpi=96)
    left, top, width, height = image[3].find_trim(background=0, threshold=127)
    scale = 200 / image.width
    return [v * scale for v in (left, top, left + width, top + height)]


def _on_the_page(boxes):
    """The box round boxes, cut to the PAGE."""
    left, top, right, bottom = zip(*boxes, strict=True)
    return pytest.approx(
        [
            max(0, min(left)),
            max(0, min(top)),
            min(200, max(right)),
            min(100, max(bottom)),
        ],
        abs=0.5,
    )


def test_an_ordinary_file_is_left_as_it_is():
    data = _svg(
        '<!-- Generator: Adobe Illustrator --><g id="Cut"><rect x="-1.5e1"'
        ' y=".5" width="40" height="3" rx="1"/><path d="M0 0h9v9z"/></g>'
    )

    assert plain_svg(data, 96) is data


def test_a_circle_in_mm_and_cm():
    data = _svg(
        '<circle cx="2cm" cy="20mm" r="10mm"/>',
        'width="200mm" height="100mm"',
    )

    assert _paths(data) == [[10, 10, 30, 30]]


def test_the_source_units_scale_the_whole_drawing():
    """96 units an inch in the file whatever the page's units per inch:
    the shape in mm keeps its place beside the one in px."""
    data = _svg(
        '<rect x="1in" width="1in" height="9"/>'
        '<rect x="96" width="96" height="9"/>',
        'width="800" height="600"',
    )

    for ppi in (72, 96):
        first, second = _paths(data, ppi)
        assert first == second


def test_the_lengths_of_use_and_images_are_read():
    data = _svg(
        '<defs><rect id="a" width="10" height="10"/></defs>'
        '<use href="#a" x="50px" y="10%"/><image x="1in" width="50%"/>'
    )

    root = ET.fromstring(plain_svg(data, 96))

    assert _paths(data) == [[50, 10, 60, 20]]
    image = root.find("{*}image")
    assert image is not None
    assert (image.get("x"), image.get("width")) == ("96.0", "100.0")


def test_the_paper_under_a_drawing_is_no_part():
    """A QR code from the web lies on a white rect of 100 % by 100 %."""
    paper = '<rect width="100%" height="100%" {}/>'
    part = '<rect x="10" y="10" width="20" height="20"/>'

    white = _paths(_svg(paper.format('fill="#fff"') + part))
    frame = _paths(_svg(paper.format('fill="none" stroke="#000"') + part))

    assert white == [[10, 10, 30, 30]]
    assert frame == [[0, 0, 200, 100], [10, 10, 30, 30]]


@pytest.mark.parametrize(
    ("attributes", "size"),
    [
        # The size hangs on the units per inch: the dialog asks for them.
        ('width="100%" height="100%" viewBox="0,0 96 48"', (25.4, 12.7)),
        ('width="auto" height="auto" viewBox="0 0 96 48"', (25.4, 12.7)),
        # Without a viewBox a percentage says nothing: as it was.
        ('width="100%" height="50%"', (26.4583, 13.2292)),
    ],
)
def test_a_page_in_percent(attributes, size):
    importer = SvgImporter(_svg('<path d="M9 9h9v9z"/>', attributes))

    manifest = importer.scan()

    assert manifest.natural_size_mm == pytest.approx(size, abs=1e-4)
    assert manifest.is_unitless is ("viewBox" in attributes)
    assert importer.get_doc_items().payload.items


@pytest.mark.parametrize(
    ("fit", "expected"),
    [
        ("", [70, 10, 90, 30]),  # in the middle of the page
        ("xMinYMid meet", [10, 10, 30, 30]),
        ("xMaxYMid", [130, 10, 150, 30]),
        ("xMidYMin slice", [20, 20, 60, 60]),
        ("none", [20, 10, 60, 30]),
    ],
)
def test_a_page_of_other_proportions_than_its_viewbox(fit, expected):
    """120 x 80 units on 240 x 80 mm, as a browser fits them."""
    at = f'preserveAspectRatio="{fit}"' if fit else ""
    data = _svg(
        '<g id="Cut"><rect x="10" y="10" width="20" height="20"/></g>',
        f'width="240mm" height="80mm" viewBox="0 0 120 80" {at}',
    )
    importer = SvgImporter(data)

    result = importer.get_doc_items(PassthroughSpec(trim_padding=0.0))

    left, top, right, bottom = expected
    (wp,) = result.payload.items
    assert wp.size == pytest.approx((right - left, bottom - top))
    # The importer keeps the x of the viewBox as the page's left edge.
    box = ET.fromstring(plain_svg(data, 96)).get("viewBox").split()
    edge = float(box[0]) * 240 / float(box[2])
    x, y = wp.matrix.transform_point((0, 0))
    assert (x - edge, y) == pytest.approx((left, 80 - bottom))
    assert importer.scan().natural_size_mm == (240, 80)
    assert [layer.name for layer in importer.scan().layers] == ["Cut"]


def test_a_clone_on_a_stretched_page():
    """Of a shape that draws, as Inkscape's, each is stretched once."""
    data = _svg(
        '<rect id="part" x="10" y="10" width="20" height="10"/>'
        '<use href="#part" x="40"/>'
        '<g transform="translate(0 20)"><use href="#part" y="5"/></g>'
        '<use id="u" href="#part" x="80"/><use href="#u" y="30"/>',
        'width="200" height="200" viewBox="0 0 200 100" '
        'preserveAspectRatio="none"',
    )

    boxes = [
        [round(v * 96 / 25.4, 3) for v in box] for box in _paths(data, 96)
    ]

    assert boxes == [
        [10, 20, 30, 40],
        [50, 20, 70, 40],
        [10, 70, 30, 90],
        [90, 20, 110, 40],
        [90, 80, 110, 100],
    ]


def test_rounded_proportions_are_the_same():
    """Inkscape's A4 at 90 dpi; a web tool's page in whole px."""
    for attributes in (
        'width="210mm" height="297mm" viewBox="0 0 744.09449 1052.3622"',
        'width="300" height="200" viewBox="0 0 300 200.1"',
    ):
        data = _svg('<path d="M0 0h9v9z"/>', attributes)
        assert plain_svg(data, 96) is data


def test_a_page_in_units_and_numbers_raygeo_does_not_read():
    for width in ("120MM", "1.2E2mm", "480q", "4.8e2Q"):
        data = _svg(
            '<rect width="40Q" height="10MM"/>',
            f'width="{width}" height="8cm" viewBox="0 0 120 80"',
        )

        size = SvgImporter(data).scan().natural_size_mm

        assert size == pytest.approx((120, 80)), width
        # Ten mm of 96 units an inch, in a drawing with a mm a unit.
        assert _paths(data) == [[0, 0, 37.795276, 37.795276]]


def test_a_page_in_px_by_mm_has_the_units_per_inch_for_both():
    """144 px at 72 an inch and 50.8 mm: a square, as its viewBox."""
    data = _svg("", 'width="144" height="50.8mm" viewBox="0 0 9 9"')

    assert plain_svg(data, 72) is data


@pytest.mark.parametrize("mode", list(LayerImportMode))
def test_layers_with_one_id_have_their_own_shapes_and_names(mode):
    rect = '<rect x="{}" width="9" height="9"/>'
    importer = SvgImporter(
        _svg(
            f'<g id="Cut">{rect.format(0)}</g>'
            f'<g id="Cut">{rect.format(20)}</g>'
            f'<g id="Cut" data-name="Score">{rect.format(40)}</g>'
            f'<g id="Cut-2">{rect.format(60)}</g>'
        )
    )
    layers = importer.scan().layers

    assert [(layer.id, layer.name) for layer in layers] == [
        ("Cut", "Cut"),
        ("Cut-3", "Cut"),
        ("Cut-4", "Score"),
        ("Cut-2", "Cut-2"),
    ]
    result = importer.get_doc_items(
        PassthroughSpec(
            active_layer_ids=[layer.id for layer in layers],
            layer_import_mode=mode,
        )
    )
    shapes = []
    for item in result.payload.items:
        for wp in item.all_workpieces if isinstance(item, Layer) else [item]:
            shapes += wp.source_segment.pristine_geometry.split_into_contours()
    assert sorted(round(s.rect()[0]) for s in shapes) == [0, 20, 40, 60]
    tree = importer.build_tree()
    assert [layer.source_layer for layer in tree.layers()] == [
        layer.id for layer in layers
    ]


BOX = '<rect width="10" height="10"/>'


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # Of a size a percentage of the page's, 200 x 100, and of its own.
        (
            (
                '<svg x="10%" y="10%" width="50%" height="50%">'
                '<rect x="50%" width="10%" height="20%"/></svg>'
            ),
            [[70, 10, 80, 20]],
        ),
        # Without a size: the page's; 20 x 20 units in the middle of it.
        (f'<svg viewBox="0 0 20 20">{BOX}</svg>', [[50, 0, 100, 50]]),
        (
            f'<svg viewBox="5 5 20 20" width="40" height="40">{BOX}</svg>',
            [[-10, -10, 10, 10]],
        ),
        (
            (
                '<svg viewBox="0 0 10 10" width="40" height="20" '
                f'preserveAspectRatio="none">{BOX}</svg>'
            ),
            [[0, 0, 40, 20]],
        ),
        (
            (
                '<svg viewBox="0 0 10 10" width="40" height="20" '
                f'preserveAspectRatio="xMidYMax slice">{BOX}</svg>'
            ),
            [[0, -20, 40, 20]],
        ),
        (
            (
                '<g transform="translate(100)"><svg x="10" '
                f'transform="scale(2)"><svg y="5">{BOX}</svg></svg></g>'
            ),
            [[120, 10, 140, 30]],
        ),
        # What was right stays: an <svg> that moves nothing.
        (f"<svg>{BOX}</svg>", [[0, 0, 10, 10]]),
    ],
)
def test_a_nested_svg_is_a_viewport(body, expected):
    data = _svg(body)

    assert _paths(data) == expected
    assert _drawn(data) == _on_the_page(expected)


def test_each_use_of_a_symbol_has_its_size():
    data = _svg(
        f'<defs><symbol id="s" viewBox="0 0 20 20">{BOX}</symbol></defs>'
        '<use href="#s" width="20" height="20"/>'
        '<use href="#s" x="50" width="40" height="40"/>'
        '<use href="#s" x="10" y="20" width="20" height="20" '
        'transform="scale(2)"/>'
        '<use href="#s" x="100"/>'  # 100 % of the page
    )

    boxes = [
        [0, 0, 10, 10],
        [50, 0, 70, 20],
        [20, 40, 40, 60],
        [150, 0, 200, 50],
    ]
    assert _paths(data) == boxes
    assert _drawn(data) == _on_the_page(boxes)


def test_a_viewport_without_a_size_draws_nothing():
    data = _svg(
        f'{BOX}<svg x="30" width="0" height="40" viewBox="0 0 9 9">{BOX}</svg>'
        f'<svg x="30" height="0">{BOX}</svg>'
        f'<defs><symbol id="s" viewBox="0 0 20 20">{BOX}</symbol></defs>'
        '<use href="#s" x="50" width="0" height="40"/>'
    )

    assert _paths(data) == [[0, 0, 10, 10]]


def test_a_rule_in_css_still_finds_its_elements():
    data = _svg(
        "<style>a{display:none}svg > svg > .off{display:none}"
        "switch > rect{display:none}</style>"
        f'<svg x="20">{BOX}<g class="off">{BOX}</g></svg>'
        f"<switch>{BOX}</switch><switch><g>{BOX}</g>{BOX}</switch>"
    )

    assert _paths(data) == [[20, 0, 30, 10], [0, 0, 10, 10]]


def test_a_nested_svg_is_no_layer():
    """It is a part of the drawing beside the groups, as it was."""
    for size in ("", 'x="5"'):
        importer = SvgImporter(
            _svg(f'<g id="Cut">{BOX}</g><svg id="part" {size}>{BOX}</svg>')
        )

        assert importer.scan().layers == []


@pytest.mark.parametrize(
    ("attributes", "expected"),
    [
        ('style="transform:translate(50px)"', [50, 0, 60, 10]),
        ('style="transform: translate(5%, 1in)"', [10, 96, 20, 106]),
        ('style="transform:translateX(9px)translateY(8px)"', [9, 8, 19, 18]),
        ('style="transform:scale(2)"', [0, 0, 20, 20]),
        ('style="transform:scale(200%, 3)"', [0, 0, 20, 30]),
        ('style="transform:translate(9px,9px)rotate(.5turn)"', [-1, -1, 9, 9]),
        ('style="transform:rotate(-100grad)translateX(-9px)"', [0, -1, 10, 9]),
        ('style="transform:skewX(45deg)"', [0, 0, 20, 10]),
        ('style="transform:matrix(1,0,0,1,5,6)"', [5, 6, 15, 16]),
        # The style is over the attribute, for "none" too.
        ('transform="scale(9)" style="transform:none"', [0, 0, 10, 10]),
        ('class="far" transform="scale(9)"', [70, 0, 80, 10]),
        ('transform="rotate(180)" transform-origin="5 5"', [0, 0, 10, 10]),
        (
            'transform="scale(-1 1)" style="transform-origin:center"',
            [190, 0, 200, 10],
        ),
        (
            'style="transform:scale(1,.2);transform-origin:bottom left"',
            [0, 80, 10, 82],
        ),
        ('transform="scale(.5)" transform-origin="top"', [50, 0, 55, 5]),
        # An origin alone does nothing; what is not known stays unread.
        ('style="transform-origin:center"', [0, 0, 10, 10]),
        ('style="transform:rotate3d(1,1,1,9deg)"', [0, 0, 10, 10]),
        ('style="transform:translate(1em)"', [0, 0, 10, 10]),
        (
            (
                'transform="scale(2)" '
                'style="transform-origin:center;transform-box:fill-box"'
            ),
            [0, 0, 20, 20],
        ),
    ],
)
def test_a_transform_in_css_and_its_origin(attributes, expected):
    data = _svg(
        "<style>.far{transform:translate(70px,0)}</style>"
        f'<rect width="10" height="10" {attributes}/>'
    )

    assert _paths(data) == [expected]
    if "rotate3d" not in attributes:
        assert _drawn(data) == _on_the_page([expected])


@pytest.mark.parametrize(
    ("language", "expected"),
    [("de_DE.UTF-8", 20), ("en_US.UTF-8", 40), ("fr_FR.UTF-8", 60)],
)
def test_a_switch_draws_one_child(monkeypatch, language, expected):
    """The one in the student's language, else the one without."""
    monkeypatch.setenv("LC_ALL", language)
    data = _svg(
        '<switch><foreignObject width="9" height="9"><p>web</p>'
        '</foreignObject><g requiredExtensions="x">'
        '<path d="M0 0h9v9"/></g>'
        '<rect systemLanguage="nl, de-AT" x="20" width="9" height="9"/>'
        '<g systemLanguage="en"><rect x="40" width="9" height="9"/></g>'
        '<rect x="60" width="9" height="9" style="display:inline"/>'
        '<rect x="80" width="9" height="9" style="display:inline"/>'
        "</switch>"
    )

    assert _paths(data) == [[expected, 0, expected + 9, 9]]
    assert _drawn(data) == _on_the_page(_paths(data))


def test_what_a_switch_does_not_draw_can_be_used():
    data = _svg(
        f'<switch><g/><g id="part">{BOX}</g></switch><use href="#part" x="9"/>'
    )

    assert _paths(data) == [[9, 0, 19, 10]]
