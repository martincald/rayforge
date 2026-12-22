"""An SVG is read in the encoding it is written in."""

import codecs
import gzip
from pathlib import Path

import pytest

from swiftcut.doceditor.import_materializer import (
    ImportGrouping,
    ImportOptions,
    prepare_import,
)
from swiftcut.image.svg.importer import SvgImporter
from swiftcut.image.svg.svgutil import units_per_inch, utf8_svg

PNG = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMB"
    "AQDJ/pLvAAAAAElFTkSuQmCC"
)
SVG = (
    '<?xml version="1.0" encoding="{}"?>\n'
    '<!-- Generator: Adobe Illustrator 27 -->\n<svg width="72" height="72" '
    'xmlns="http://www.w3.org/2000/svg" viewBox="0 0 72 72">'
    '<g id="Größe"><path stroke="red" d="M0 0h36v36"/>'
    f'<image width="9" height="9" href="data:image/png;base64,{PNG}"/>'
    "</g></svg>"
)


@pytest.mark.parametrize(
    ("declared", "codec", "mark"),
    [
        ("UTF-16", "utf-16-le", codecs.BOM_UTF16_LE),
        ("UTF-16", "utf-16-be", codecs.BOM_UTF16_BE),
        ("UTF-16LE", "utf-16-le", b""),
        ("UTF-16BE", "utf-16-be", b""),
        # A .NET program's: declared UTF-16, saved as UTF-8.
        ("utf-16", "utf-8", b""),
        ("iso-8859-1", "latin-1", b""),
        ("Windows-1252", "cp1252", b""),
    ],
)
def test_a_file_in_another_encoding(declared, codec, mark):
    data = mark + SVG.format(declared).encode(codec)

    importer = SvgImporter(data)
    result = importer.get_doc_items()

    assert importer.raw_data == SVG.format("UTF-8").encode()
    assert [layer.name for layer in importer.scan().layers] == ["Größe"]
    assert result.payload.items
    assert result.payload.source.original_data == importer.raw_data
    # The dialog names the units per inch by the file's own bytes.
    assert units_per_inch(data) == 72


@pytest.mark.parametrize(
    "data",
    [
        SVG.format("UTF-8").encode(),
        codecs.BOM_UTF8 + SVG.format("utf-8").encode(),
        SVG.format("no-such-code").encode(),
        SVG.format("hex").encode(),
        SVG.format("UTF-8").encode("latin-1"),
        b"\xff\xfe\x00",
        b"<svg/>",
        b"",
    ],
)
def test_other_data_is_left_as_it_is(data):
    assert utf8_svg(data) is data


@pytest.mark.parametrize(
    "data",
    [
        SVG.format("UTF-16").encode("utf-16"),
        gzip.compress(SVG.format("UTF-8").encode()),
    ],
    ids=["utf-16", "svgz"],
)
def test_the_images_of_a_single_shape_come_in(tmp_path: Path, data):
    path = tmp_path / "f.svg"
    path.write_bytes(data)
    result = SvgImporter(data, path).get_doc_items()

    prepared = prepare_import(
        result,
        SvgImporter,
        path,
        None,
        ImportOptions(grouping=ImportGrouping.SINGLE, keep_images=True),
    )

    assert prepared.tree is not None
    assert len(list(prepared.tree.root.images())) == 1
