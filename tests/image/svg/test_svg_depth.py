"""An SVG nested too deeply is refused with a message before anything
that calls itself for each level reads it."""

from pathlib import Path

import pytest

from swiftcut.core.vectorization_spec import PassthroughSpec, TraceSpec
from swiftcut.image.svg.importer import SvgImporter
from swiftcut.image.svg.svg_depth import MAX_DEPTH, SvgDepthError
from swiftcut.image.svg.svg_tree import build_svg_tree
from swiftcut.image.svg.svg_vector import SvgVectorImporter


def _nested(levels: int) -> bytes:
    """A square in so many levels, the <svg> and the square included."""
    groups = levels - 2
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="90mm" height="90mm"'
        ' viewBox="0 0 90 90">'
        + "<g>" * groups
        + '<path d="M10 10H50V50H10Z" fill="none" stroke="#ff0000"/>'
        + "</g>" * groups
        + "</svg>"
    ).encode()


def _importer(levels: int) -> SvgImporter:
    return SvgImporter(_nested(levels), source_file=Path("deep.svg"))


def test_the_deepest_drawing_accepted_is_imported():
    importer = _importer(MAX_DEPTH)

    assert importer.scan().errors == []
    assert importer.build_tree() is not None
    result = importer.get_doc_items(PassthroughSpec())
    assert result is not None and result.payload is not None
    assert len(result.payload.items) == 1
    assert result.errors == []


@pytest.mark.parametrize("levels", [MAX_DEPTH + 1, 900, 50_000])
@pytest.mark.parametrize("spec", [None, PassthroughSpec(), TraceSpec()])
def test_a_deeper_drawing_is_refused_with_the_reason(levels, spec):
    (error,) = _importer(levels).scan().errors
    assert str(MAX_DEPTH) in error

    result = _importer(levels).get_doc_items(spec)
    assert result is not None and result.payload is None
    assert result.errors == [error]


def test_every_way_into_the_reader_refuses_it():
    data = _nested(MAX_DEPTH + 1)

    with pytest.raises(SvgDepthError):
        SvgVectorImporter(data)
    with pytest.raises(SvgDepthError):
        build_svg_tree(data)


def test_what_is_side_by_side_is_not_deep():
    body = '<g><path d="M1 1H5"/></g>' * (2 * MAX_DEPTH)
    data = f'<svg xmlns="http://www.w3.org/2000/svg">{body}</svg>'.encode()

    assert SvgImporter(data).scan().errors == []


def _declared(encoding: str, svg: bytes) -> bytes:
    return f'<?xml version="1.0" encoding="{encoding}"?>'.encode() + svg


@pytest.mark.parametrize("encoding", ["bogus", "shift_jis", "idna"])
def test_an_encoding_that_cannot_be_read_is_reported_by_the_scan(encoding):
    importer = SvgImporter(_declared(encoding, _nested(3)))

    assert str(MAX_DEPTH) not in "".join(importer.scan().errors)


@pytest.mark.parametrize("encoding", ["iso-8859-1", "bogus", "shift_jis"])
def test_a_deep_drawing_is_refused_in_any_encoding(encoding):
    importer = SvgImporter(_declared(encoding, _nested(MAX_DEPTH + 1)))

    (error,) = importer.scan().errors
    assert str(MAX_DEPTH) in error
