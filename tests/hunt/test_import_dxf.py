"""DXF files with known geometry, imported with the dialog's defaults:
what ruida-pa reads in the job is what the drawing holds."""

import numpy as np
import pytest
from import_files import add_f, dxf_drawing
from import_harness import (
    F_MM,
    box,
    import_file,
    length,
    letter_f,
    polygon,
    wrong,
)

pytestmark = pytest.mark.asyncio


def bug(reason):
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=reason)


unit_table = bug("an $INSUNITS code the table lacks counts as mm")


@pytest.mark.parametrize(
    ("code", "mm"),
    [
        (0, 1.0),
        (1, 25.4),
        (2, 304.8),
        (4, 1.0),
        (5, 10.0),
        (6, 1000.0),
        (9, 0.0254),
        pytest.param(13, 0.001, marks=unit_table),
        pytest.param(14, 100.0, marks=unit_table),
        pytest.param(21, 1200000 / 3937, marks=unit_table),
    ],
)
async def test_the_drawing_unit_is_read(doc_editor, tmp_path, code, mm):
    """The F drawn 32 x 50 mm in every unit of the DXF reference (0 has
    no unit: mm)."""
    drawing, space = dxf_drawing(code)
    space.add_lwpolyline([(x / mm, y / mm) for x, y in F_MM], close=True)
    drawing.saveas(tmp_path / "f.dxf")

    found = await import_file(doc_editor, tmp_path / "f.dxf")

    assert wrong(found.strokes(), [letter_f()]) is None


LINES = "".join(
    f"0\nLINE\n8\n0\n10\n{a[0]}\n20\n{a[1]}\n11\n{b[0]}\n21\n{b[1]}\n"
    for a, b in zip(F_MM, F_MM[1:] + F_MM[:1])
)
ENTITIES = f"0\nSECTION\n2\nENTITIES\n{LINES}0\nENDSEC\n0\nEOF\n"
HEADER = "0\nSECTION\n2\nHEADER\n9\n$ACADVER\n1\nAC1015\n0\nENDSEC\n"


@pytest.mark.parametrize(
    "header",
    [
        HEADER,
        pytest.param(
            "", marks=bug("a DXF without a HEADER section counts as metres")
        ),
    ],
    ids=["header", "no header"],
)
async def test_a_file_without_units_is_in_mm(doc_editor, tmp_path, header):
    """A DXF may hold its ENTITIES section only; scripts and small
    converters write that."""
    path = tmp_path / "f.dxf"
    path.write_text(header + ENTITIES)

    found = await import_file(doc_editor, path)

    assert wrong(found.strokes(), [letter_f()]) is None


def moved_f(*args, **kwargs):
    """The F under scale, turn (degrees), then shift."""

    def moved(shift, scale=(1, 1), turn=0.0):
        a = np.radians(turn)
        rotation = np.array([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]])
        return polygon(
            (np.array(F_MM) * scale) @ rotation.T, shift[0], shift[1]
        )

    return moved(*args, **kwargs)


@pytest.mark.parametrize(
    ("insert", "base", "expected"),
    [
        ({"insert": (60, 0)}, (0, 0), moved_f((60, 0))),
        ({"insert": (60, 0)}, (10, 20), moved_f((50, -20))),
        (
            {"insert": (120, 0), "xscale": -1},
            (0, 0),
            moved_f((120, 0), (-1, 1)),
        ),
        (
            {"insert": (90, 0), "xscale": 2, "yscale": 0.5, "rotation": 30},
            (0, 0),
            moved_f((90, 0), (2, 0.5), 30),
        ),
        (
            {"insert": (-120, 0), "extrusion": (0, 0, -1)},
            (0, 0),
            moved_f((120, 0), (-1, 1)),
        ),
    ],
    ids=["plain", "base point", "mirrored", "scaled and turned", "extrusion"],
)
async def test_a_block_is_cut_where_it_is_inserted(
    doc_editor, tmp_path, insert, base, expected
):
    drawing, space = dxf_drawing()
    add_f(space)
    add_f(drawing.blocks.new("PART", base_point=base))
    where = insert.pop("insert")
    space.add_blockref("PART", where, dxfattribs=insert)
    drawing.saveas(tmp_path / "f.dxf")

    found = await import_file(doc_editor, tmp_path / "f.dxf")

    assert wrong(found.strokes(), [letter_f(), expected]) is None


@bug("only the first copy of an insert with rows and columns is read")
async def test_an_array_of_blocks_is_cut_whole(doc_editor, tmp_path):
    drawing, space = dxf_drawing()
    add_f(drawing.blocks.new("PART"))
    space.add_blockref(
        "PART",
        (0, 0),
        dxfattribs={
            "row_count": 2,
            "column_count": 3,
            "row_spacing": 60,
            "column_spacing": 40,
        },
    )
    drawing.saveas(tmp_path / "f.dxf")

    found = await import_file(doc_editor, tmp_path / "f.dxf")

    expected = [
        letter_f(40 * column, 60 * row)
        for row in (0, 1)
        for column in range(3)
    ]
    assert wrong(found.strokes(), expected) is None


uncounted = bug("layers are counted without what is in blocks")


@pytest.mark.parametrize(
    ("in_block", "of_insert"),
    [
        ("0", "0"),
        pytest.param("0", "ENGRAVE", marks=uncounted),
        pytest.param("PARTS", "0", marks=uncounted),
        pytest.param("PARTS", "CUT", marks=uncounted),
    ],
)
async def test_a_block_is_cut_whatever_its_layers(
    doc_editor, tmp_path, in_block, of_insert
):
    """A plate drawn on layer CUT and a block beside it. A block drawn
    on layer 0 takes its insert's layer: that is how CAD users draw
    them."""
    drawing, space = dxf_drawing()
    for name in ("CUT", "ENGRAVE", "PARTS"):
        drawing.layers.add(name)
    add_f(space, layer="CUT" if of_insert != "0" else "0")
    add_f(drawing.blocks.new("PART"), layer=in_block)
    space.add_blockref("PART", (60, 0), dxfattribs={"layer": of_insert})
    drawing.saveas(tmp_path / "f.dxf")

    found = await import_file(doc_editor, tmp_path / "f.dxf")

    assert found.told or (
        wrong(found.strokes(), [letter_f(), letter_f(60)]) is None
    )


@bug("a layer the LAYER table does not list is left out")
async def test_a_layer_missing_from_the_table_is_cut(doc_editor, tmp_path):
    """The table is optional: an entity's layer need not be in it."""
    drawing, space = dxf_drawing()
    add_f(space)
    add_f(space, 60, layer="PARTS")
    drawing.saveas(tmp_path / "f.dxf")

    found = await import_file(doc_editor, tmp_path / "f.dxf")

    assert found.told or (
        wrong(found.strokes(), [letter_f(), letter_f(60)]) is None
    )


off = bug("the off and frozen flags of a layer are not read")


@pytest.mark.parametrize(
    "hidden",
    [
        pytest.param("off", marks=off),
        pytest.param("frozen", marks=off),
        pytest.param("invisible", marks=bug("an invisible entity is cut")),
    ],
)
async def test_what_the_drawing_hides_is_not_cut(doc_editor, tmp_path, hidden):
    """Construction lines on a layer that is off; docs/importing.md: a
    hidden layer of an SVG or .ai is not imported."""
    drawing, space = dxf_drawing()
    layer = drawing.layers.add("CONSTRUCTION")
    if hidden == "off":
        layer.off()
    elif hidden == "frozen":
        layer.freeze()
    add_f(space)
    if hidden == "invisible":
        add_f(space, 60, invisible=1)
    else:
        add_f(space, 60, layer="CONSTRUCTION")
    drawing.saveas(tmp_path / "f.dxf")

    found = await import_file(doc_editor, tmp_path / "f.dxf")

    assert wrong(found.strokes(), [letter_f()]) is None


@pytest.mark.parametrize(
    "kind",
    [
        "TEXT",
        pytest.param("MTEXT", marks=bug("MTEXT is dropped without a word")),
        pytest.param("ATTRIB", marks=bug("ATTRIB is dropped without a word")),
    ],
)
async def test_text_is_converted_to_paths_or_reported(
    doc_editor, tmp_path, kind
):
    """docs/importing.md, What a DXF keeps: "Text, converted to paths"."""
    drawing, space = dxf_drawing()
    add_f(space)
    if kind == "TEXT":
        space.add_text("Hi", height=20).set_placement((60, 0))
    elif kind == "MTEXT":
        space.add_mtext(
            "Hi", dxfattribs={"char_height": 20, "insert": (60, 30)}
        )
    else:
        tag = drawing.blocks.new("TAG")
        tag.add_attdef("NAME", (0, 0), height=20)
        space.add_blockref("TAG", (60, 0)).add_attrib(
            "NAME", "Hi", (60, 0)
        ).dxf.height = 20
    drawing.saveas(tmp_path / "f.dxf")

    found = await import_file(doc_editor, tmp_path / "f.dxf")

    assert found.told or length(found.strokes()) > 200


gap = bug("gaps are closed up to 0.01 drawing units, not 0.01 mm")


@pytest.mark.parametrize(
    ("code", "mm"),
    [
        (4, 1.0),
        pytest.param(1, 25.4, marks=gap),
        pytest.param(6, 1000.0, marks=gap),
    ],
    ids=["mm", "inches", "metres"],
)
async def test_the_shape_does_not_depend_on_the_unit(
    doc_editor, tmp_path, code, mm
):
    """A 300 x 200 mm plate, two cuts 0.2 mm apart in it (a slit for a
    0.5 mm sheet, less the kerf) and a hook with a 5 mm mouth."""
    drawing, space = dxf_drawing(code)

    def points(*coordinates):
        return [(x / mm, y / mm) for x, y in coordinates]

    space.add_lwpolyline(
        points((0, 0), (300, 0), (300, 200), (0, 200)), close=True
    )
    hook = ((200, 50), (205, 50), (205, 55), (200, 55))
    space.add_lwpolyline(points(*hook))
    space.add_line(*points((20, 20), (60, 20)))
    space.add_line(*points((60, 20.2), (20, 20.2)))
    drawing.saveas(tmp_path / "f.dxf")

    found = await import_file(doc_editor, tmp_path / "f.dxf")

    expected = [
        box(0, 0, 300, 200),
        np.array(hook),
        np.array([(20, 20), (60, 20)]),
        np.array([(60, 20.2), (20, 20.2)]),
    ]
    assert wrong(found.strokes(), expected) is None


@bug("what a block draws on layer 0 stays on layer 0")
async def test_a_block_on_layer_0_takes_the_layer_of_its_insert(
    doc_editor, tmp_path
):
    """The DXF rule, and how a logo block ends up on ENGRAVE. The layer
    names the step, so the logo is cut out instead of engraved."""
    drawing, space = dxf_drawing()
    drawing.layers.add("ENGRAVE")
    add_f(space)
    add_f(drawing.blocks.new("LOGO"))
    space.add_blockref("LOGO", (60, 0), dxfattribs={"layer": "ENGRAVE"})
    drawing.saveas(tmp_path / "f.dxf")

    found = await import_file(doc_editor, tmp_path / "f.dxf")

    shapes = {
        layer.name: len(layer.all_workpieces) for layer in found.doc.layers
    }
    assert shapes.get("ENGRAVE") == 1, shapes
