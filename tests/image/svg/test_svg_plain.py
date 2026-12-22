"""What plain_svg writes, and that the canvas, the engraving and the
cut read it alike."""

from xml.etree import ElementTree as ET

import pytest

from swiftcut.image.svg.importer import SvgImporter
from swiftcut.image.svg.svg_plain import plain_svg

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
