"""Round shapes that something in an SVG stretches or slants."""

from xml.etree import ElementTree as ET

import numpy as np
import pytest
from import_files import LINE, SVG_NS, write_svg
from import_harness import import_file, polygon, wrong

from swiftcut.image.svg.importer import SvgImporter
from swiftcut.image.svg.svg_plain import plain_svg
from swiftcut.image.svg.svg_tree import build_svg_tree

PAGE = 'width="120mm" height="80mm" viewBox="0 0 120 80"'


def oval(cx, cy, rx, ry):
    turn = np.linspace(0, 2 * np.pi, 181)[:-1]
    return polygon([(cx + rx * np.cos(a), cy + ry * np.sin(a)) for a in turn])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("page", "shape"),
    [
        pytest.param(
            PAGE,
            f'<g transform="scale(1 .5)"><circle cx="80" cy="60" r="20" {LINE}'
            "/></g>",
            id="group",
        ),
        pytest.param(
            PAGE,
            f'<defs><circle id="c" r="20" {LINE}/></defs>'
            '<use href="#c" transform="translate(80 30) scale(1 .5)"/>',
            id="clone",
        ),
        pytest.param(
            PAGE,
            '<path transform="translate(80 30) scale(1 .5)" '
            f'd="M-20 0a20 20 0 0140 0A20 20 0 0 1-20 0z" {LINE}/>',
            id="arcs",
        ),
        pytest.param(
            PAGE,
            '<rect transform="scale(1 .5)" x="60" y="40" width="40" '
            f'height="40" rx="20" {LINE}/>',
            id="round corners",
        ),
        pytest.param(
            PAGE,
            '<svg x="60" y="20" width="40" height="20" viewBox="0 0 40 40" '
            'preserveAspectRatio="none">'
            f'<circle cx="20" cy="20" r="20" {LINE}/></svg>',
            id="nested svg",
        ),
        pytest.param(
            PAGE,
            "<style>circle{fill:none;stroke:#000}</style><circle r='20' "
            "style='transform:translate(80px,30px) scale(1,.5)'/>",
            id="css",
        ),
        pytest.param(
            'width="120mm" height="80mm" viewBox="0 0 120 160" '
            'preserveAspectRatio="none"',
            f'<circle cx="80" cy="60" r="20" {LINE}/>',
            id="page",
        ),
    ],
)
async def test_a_stretched_circle_is_an_oval(
    doc_editor, tmp_path, page, shape
):
    """Every file draws an oval of 40 x 20 mm, and the canvas shows it."""
    path = write_svg(tmp_path / "f.svg", shape, page)

    found = await import_file(doc_editor, path)

    assert wrong(found.strokes(), [oval(0, 0, 20, 10)], 0.1) is None


def test_only_what_is_stretched_becomes_a_curve():
    """The other circles of the drawing stay as they are written."""
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" {PAGE}>'
        '<circle id="round" r="5"/><circle id="turned" r="5" '
        'transform="rotate(30) scale(2 -2)"/><circle id="cloned" r="5"/>'
        '<g transform="skewX(9)"><use href="#cloned"/></g></svg>'
    )

    root = ET.fromstring(plain_svg(svg.encode(), 96.0))

    tags = {e.get("id"): e.tag.rpartition("}")[2] for e in root.iter()}
    assert tags["round"] == tags["turned"] == "circle"
    assert tags["cloned"] == "path"


def test_a_stretched_circle_is_filled_where_it_is_cut():
    """The import tree, whose paths say what is filled, has the oval too."""
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" {PAGE}>'
        '<circle cx="80" cy="60" r="20" transform="scale(1 .5)"/></svg>'
    )

    tree = build_svg_tree(plain_svg(svg.encode(), 96.0))

    (path,) = tree.root.paths()
    assert path.filled
    assert path.geometry.rect() == pytest.approx((60, 20, 100, 40), abs=0.01)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("css", "look", "ovals"),
    [
        ("path{fill:black}", 'fill="none"', 0),
        ("path{display:inline}", 'display="none"', 0),
        (
            "circle{display:none!important}path{display:inline!important}",
            "",
            0,
        ),
        ("path{display:none}", LINE, 1),
        ("circle{fill:none;stroke:#000}path{stroke:none}", "", 1),
    ],
)
async def test_a_stretched_circle_keeps_its_own_look(
    doc_editor, tmp_path, css, look, ovals
):
    """What the file says of its paths is not about its circles."""
    body = (
        f"<style>{css}</style>"
        f'<rect x="5" y="5" width="10" height="10" {LINE}/>'
        f'<circle cx="40" cy="40" r="10" transform="scale(2 1)" {look}/>'
    )
    path = write_svg(tmp_path / "f.svg", body, PAGE)

    found = await import_file(doc_editor, path)

    expected = [polygon([(0, 0), (10, 0), (10, 10), (0, 10)])]
    if ovals:
        # The square's lower left corner is at (5, 65), y up.
        expected += [oval(80 - 5, 40 - 65, 20, 10)]
    assert wrong(found.strokes(), expected, 0.1) is None


@pytest.mark.parametrize("css", ["", ".unused{fill:blue}", ".a{fill:none}"])
def test_a_stretched_circle_keeps_its_color(css):
    """Its color chooses its operation."""
    body = (
        f"<style>{css}</style>"
        '<circle class="a" cx="40" cy="40" r="10" fill="none" '
        'stroke="#ff0000" transform="scale(2 1)"/>'
    )
    data = f"<svg {SVG_NS} {PAGE}>{body}</svg>".encode()

    layers = SvgImporter(data).scan().color_layers

    assert [layer.id for layer in layers] == ["#ff0000"]
