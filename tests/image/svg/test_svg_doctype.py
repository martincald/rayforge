"""
An SVG with a plain DOCTYPE (Illustrator, Affinity) imports like the
same file without it. One with an internal subset is not touched.
"""

import pytest

from swiftcut.core.layer import Layer
from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.core.workpiece import WorkPiece
from swiftcut.image.svg.importer import SvgImporter
from swiftcut.image.svg.svg_plain import plain_svg
from swiftcut.image.svg.svg_tree import build_svg_tree, visible_svg
from swiftcut.image.svg.svg_vector import SvgVectorImporter

BODY = b"""<svg xmlns="http://www.w3.org/2000/svg" width="100mm"
     height="50mm" viewBox="0 0 100 50">
  <g id="a"><rect x="10" y="5" width="20" height="10"/>
  <g id="inner"><rect x="40" y="5" width="10" height="10"/></g></g>
  <g id="b"><rect x="60" y="20" width="30" height="20"/></g>
</svg>
"""
XML = b'<?xml version="1.0" encoding="UTF-8"?>\n'
PUBLIC = (
    b'<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN"\n'
    b'  "http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">\n'
)
PLAIN = XML + BODY
WITH_DOCTYPE = XML + PUBLIC + BODY
WITH_SUBSET = XML + b'<!DOCTYPE svg [ <!ENTITY ns "x"> ]>\n' + BODY


def _shape(data):
    result = SvgImporter(data).get_doc_items(PassthroughSpec())
    assert result and result.payload, getattr(result, "errors", None)
    layers, sizes = [], []

    def walk(items):
        for item in items:
            if isinstance(item, Layer):
                layers.append(item.name)
                walk(item.children)
            elif isinstance(item, WorkPiece):
                sizes.append(tuple(round(v, 2) for v in item.size))

    walk(result.payload.items)
    return result, (layers, sorted(sizes))


def test_doctype_file_imports_like_the_same_file_without_it():
    _, plain = _shape(PLAIN)
    _, doc = _shape(WITH_DOCTYPE)
    assert doc == plain
    assert doc[1]  # not empty


def test_doctype_file_size_in_mm():
    for data in (PLAIN, WITH_DOCTYPE):
        manifest = SvgImporter(data).scan()
        assert manifest.natural_size_mm == pytest.approx((100, 50), abs=0.01)


def test_doctype_vector_importer_directly():
    manifest = SvgVectorImporter(WITH_DOCTYPE).scan()
    assert manifest.natural_size_mm == pytest.approx((100, 50), abs=0.01)
    ids = [layer.id for layer in manifest.layers]
    plain = [layer.id for layer in SvgVectorImporter(PLAIN).scan().layers]
    assert ids == plain and ids


def test_doctype_tree_builder_directly():
    plain = build_svg_tree(PLAIN)
    doc = build_svg_tree(WITH_DOCTYPE)
    assert len(list(doc.root.paths())) == len(list(plain.root.paths())) == 3
    assert doc.unit_to_mm == pytest.approx(plain.unit_to_mm)
    assert [c.name for c in doc.root.children] == [
        c.name for c in plain.root.children
    ]


def test_doctype_with_internal_subset_keeps_current_behaviour():
    # Left alone, entities not expanded: raygeo 1.38 still rejects it,
    # exactly as before the change.
    from swiftcut.image.svg.svgutil import strip_doctype

    assert strip_doctype(WITH_SUBSET) == WITH_SUBSET
    assert b"DOCTYPE" not in strip_doctype(WITH_DOCTYPE)
    with pytest.raises(ValueError, match="DTD"):
        build_svg_tree(WITH_SUBSET)
    result = SvgImporter(WITH_SUBSET).get_doc_items(PassthroughSpec())
    assert not (result and result.payload and result.payload.items)


@pytest.mark.parametrize(
    "entity", [b'"aaaaaaaaaa"', b'SYSTEM "file:///etc/hostname"']
)
def test_no_entity_is_expanded_by_what_rewrites_the_file(entity):
    """Without a viewBox plain_svg would write the file again, and with
    it the text of its entities."""
    data = (
        XML + b"<!DOCTYPE svg [<!ENTITY a " + entity + b">]>"
        b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
        b"<text>&a;</text></svg>"
    )

    assert plain_svg(data, 96) is data
    assert visible_svg(data) is data
    result = SvgImporter(data).get_doc_items(PassthroughSpec())
    assert not (result and result.payload and result.payload.items)
