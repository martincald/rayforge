"""
A gzip-compressed SVG (.svgz, Inkscape's "Compressed SVG") imports
like the plain file. Corrupt or oversized data gives one clear message.
"""

import gzip
import zlib
from pathlib import Path

import pytest

from swiftcut.core.layer import Layer
from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.core.workpiece import WorkPiece
from swiftcut.image import importer_registry
from swiftcut.image.svg import svgutil
from swiftcut.image.svg.importer import SvgImporter
from swiftcut.image.svg.svgutil import SvgzError, unpack_svgz

DOCTYPE = (
    b'<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN"\n'
    b'  "http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">\n'
)
SVG = b"""<?xml version="1.0" encoding="UTF-8"?>
%s<svg width="100mm" height="50mm" viewBox="0 0 100 50"
     xmlns="http://www.w3.org/2000/svg"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape">
  <g inkscape:groupmode="layer" id="l1" inkscape:label="Cut">
    <rect x="10" y="5" width="20" height="10"/>
    <rect x="40" y="5" width="10" height="10"/>
  </g>
  <g inkscape:groupmode="layer" id="l2" inkscape:label="Score">
    <rect x="60" y="20" width="30" height="20"/>
  </g>
</svg>
"""
PLAIN = SVG % b""
WITH_DOCTYPE = SVG % DOCTYPE


def _facts(data: bytes):
    imp = SvgImporter(data, Path("a.svgz"))
    manifest = imp.scan()
    result = SvgImporter(data, Path("a.svgz")).get_doc_items(PassthroughSpec())
    assert result is not None and result.payload is not None
    assert result.errors == []

    def count(items):
        n = 0
        for i in items:
            if isinstance(i, WorkPiece):
                n += 1
            elif isinstance(i, Layer):
                n += count(i.children)
        return n

    return (
        manifest.natural_size_mm,
        [lay.name for lay in manifest.layers],
        count(result.payload.items),
    )


def test_registry_resolves_svgz_for_chooser_and_drop():
    assert importer_registry.get_by_extension(".svgz") is SvgImporter
    assert importer_registry.get_for_file(Path("x.SVGZ")) is SvgImporter
    filters = importer_registry.get_all_filters()
    assert any(".svgz" in f.extensions for f in filters)


@pytest.mark.parametrize("body", [PLAIN, WITH_DOCTYPE])
def test_svgz_imports_like_plain_svg(body):
    size, layers, paths = _facts(gzip.compress(body))
    psize, players, ppaths = _facts(PLAIN)
    assert size is not None and psize is not None
    assert size == pytest.approx(psize, abs=0.01)
    assert size == pytest.approx((100.0, 50.0), abs=0.01)
    assert layers == players and len(layers) == 2
    assert paths == ppaths and paths > 0


def test_unpacked_data_has_doctype_stripped():
    imp = SvgImporter(gzip.compress(WITH_DOCTYPE))
    assert b"<!DOCTYPE" not in imp.raw_data


def test_plain_svg_is_passed_through():
    assert SvgImporter(PLAIN).raw_data == PLAIN


def test_multi_member_gzip_is_joined():
    half = len(PLAIN) // 2
    data = gzip.compress(PLAIN[:half]) + gzip.compress(PLAIN[half:])
    assert unpack_svgz(data) == PLAIN


@pytest.mark.parametrize(
    "data",
    [
        b"\x1f\x8b" + b"not really gzip",
        gzip.compress(PLAIN)[:-12],  # truncated
    ],
)
def test_corrupt_gzip_gives_one_clear_message(data):
    imp = SvgImporter(data)
    manifest = imp.scan()
    assert len(manifest.errors) == 1
    assert "SVGZ" in manifest.errors[0]
    result = SvgImporter(data).get_doc_items()
    assert result is not None and result.payload is None
    assert result.errors == manifest.errors


def test_oversized_stream_is_refused(monkeypatch):
    monkeypatch.setattr(svgutil, "MAX_SVGZ_BYTES", 1024)
    bomb = gzip.compress(PLAIN + b" " * 100_000)
    assert len(bomb) < 1024
    with pytest.raises(SvgzError, match="too large"):
        unpack_svgz(bomb, limit=1024)
    manifest = SvgImporter(bomb).scan()
    assert len(manifest.errors) == 1


def test_default_limit_refuses_a_real_bomb():
    # 250 MB of spaces compresses to about 250 KB.
    co = zlib.compressobj(wbits=31)
    chunk = b" " * (1 << 20)
    bomb = b"".join(co.compress(chunk) for _ in range(250)) + co.flush()
    assert len(bomb) < 1 << 20
    with pytest.raises(SvgzError, match="200 MB"):
        unpack_svgz(bomb)
