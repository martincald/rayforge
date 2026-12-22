import io
from pathlib import Path

import ezdxf
import pytest
from ezdxf import bbox
from raygeo.geo import Geometry

from swiftcut.core.vectorization_spec import LayerImportMode, PassthroughSpec
from swiftcut.image.dxf.importer import DxfImporter
from swiftcut.image.import_tree import GroupNode, PathNode

TESTS_DIR = Path(__file__).parent.parent
FIXTURES = TESTS_DIR / "fixtures" / "import"
TRACED = FIXTURES / "illustrator_traced.dxf"
PLATES = FIXTURES / "cad_plate.dxf"
MANY = TESTS_DIR / "perf" / "many_shapes.dxf"


def _tree(path: Path):
    return DxfImporter(path.read_bytes(), path).build_tree()


def _dxf_bytes(doc) -> bytes:
    stream = io.StringIO()
    doc.write(stream)
    return stream.getvalue().encode()


def _rect(path: PathNode):
    x0, y0, x1, y1 = path.geometry.rect()
    return x0, y0, x1 - x0, y1 - y0


def test_a_traced_logo_is_its_outline_and_small_closed_paths():
    tree = _tree(TRACED)
    (layer,) = tree.layers()
    paths = list(layer.paths())

    assert (layer.name, layer.source_layer) == ("0", "0")
    assert (tree.unit_to_mm, tree.is_y_down) == (1.0, False)
    assert len(paths) == 121 and all(p.closed for p in paths)
    outline, *dots = paths
    assert (outline.color, _rect(outline)) == ("#ff0000", (0, 0, 120, 80))
    # ACI 7 (black on paper) and ACI 250.
    assert {p.color for p in dots} == {"#000000"}
    assert all(_rect(p)[2:] == pytest.approx((1.5, 1.5)) for p in dots)


def test_a_cad_outline_of_lines_and_arcs_is_one_closed_path():
    """
    Each plate's outline is four LINEs and four ARCs, written out of
    order, the arcs' ends a hair off the lines'; its holes are
    CIRCLEs.
    """
    tree = _tree(PLATES)
    paths = list(tree.root.paths())

    assert len(paths) == 9 and all(p.closed for p in paths)
    sizes = sorted(_rect(p)[2:] for p in paths)
    assert sizes[-2:] == [
        pytest.approx((80, 50)),
        pytest.approx((100, 60)),
    ]


@pytest.mark.parametrize("path", [TRACED, PLATES, MANY])
def test_the_paths_are_the_importers_geometry(path):
    tree = _tree(path)
    spec = PassthroughSpec(layer_import_mode=LayerImportMode.NEW_LAYERS)
    result = DxfImporter(path.read_bytes(), path).get_doc_items(spec)
    (layer_item,) = result.payload.items
    (wp,) = layer_item.all_workpieces
    union = Geometry()
    for node in tree.root.paths():
        union.extend(node.geometry)

    assert union.rect() == pytest.approx(
        wp.source_segment.pristine_geometry.rect(), abs=1e-6
    )
    assert tree.unit_to_mm == result.parse_result.native_unit_to_mm


def test_nested_inserts_are_nested_groups():
    """
    INNER (a BYBLOCK circle at the origin) inserted BYBLOCK at (10, 0)
    in OUTER, OUTER inserted at (100, 50) in red, on layer CUT (blue).
    """
    doc = ezdxf.new()
    doc.layers.add("CUT", color=5)
    inner = doc.blocks.new("INNER")
    inner.add_circle((0, 0), 2, dxfattribs={"color": 0})
    inner.add_line((5, 0), (6, 0), dxfattribs={"layer": "CUT"})
    outer = doc.blocks.new("OUTER")
    outer.add_blockref("INNER", (10, 0), dxfattribs={"color": 0})
    msp = doc.modelspace()
    msp.add_blockref(
        "OUTER", (100, 50), dxfattribs={"layer": "CUT", "color": 1}
    )
    msp.add_line((0, 0), (1, 0), dxfattribs={"layer": "CUT"})

    tree = DxfImporter(_dxf_bytes(doc)).build_tree()
    (cut,) = tree.layers()
    line, group = cut.children

    assert isinstance(line, PathNode) and line.color == "#0000ff"
    assert isinstance(group, GroupNode) and group.name == "OUTER"
    (nested,) = group.children
    assert nested.name == "INNER"
    assert nested.world_transform.transform_point((0, 0)) == (110, 50)
    circle, tick = nested.children
    assert (circle.source_layer, circle.color) == ("CUT", "#ff0000")
    assert _rect(circle) == pytest.approx((108, 48, 4, 4))
    assert (tick.source_layer, tick.color) == ("CUT", "#0000ff")


def _layers(doc) -> set:
    """
    The layers that hold something, which must be the same for the
    dialog (scan), the import and the tree.
    """
    data = _dxf_bytes(doc)
    importer = DxfImporter(data)
    parsed = importer.parse()
    tree = importer.build_tree()
    assert parsed is not None and tree is not None
    imported = {layer.layer_id for layer in parsed.layers}
    listed = DxfImporter(data).scan().layers
    assert {la.id for la in listed if la.feature_count} == imported
    assert {path.source_layer for path in tree.root.paths()} == imported
    return imported


def test_a_layer_drawn_on_only_in_blocks_is_not_empty():
    """
    INNER draws on PARTS, OUTER (which inserts INNER on CUT) on
    ENGRAVE; OUTER is inserted on CUT and on layer 0.
    """
    doc = ezdxf.new()
    for name in ("CUT", "ENGRAVE", "PARTS"):
        doc.layers.add(name)
    inner = doc.blocks.new("INNER")
    inner.add_line((0, 0), (1, 0), dxfattribs={"layer": "PARTS"})
    outer = doc.blocks.new("OUTER")
    outer.add_blockref("INNER", (5, 0), dxfattribs={"layer": "CUT"})
    outer.add_line((0, 0), (0, 1), dxfattribs={"layer": "ENGRAVE"})
    doc.modelspace().add_blockref("OUTER", (0, 0), {"layer": "CUT"})
    doc.modelspace().add_blockref("OUTER", (20, 0))

    assert _layers(doc) == {"ENGRAVE", "PARTS"}


def test_a_layer_the_table_lacks_is_a_layer():
    """
    LOOSE and DEEP (in a block) are in no table; "cut" is the table's
    "Cut": case does not count in a DXF.
    """
    doc = ezdxf.new()
    doc.layers.add("Cut", color=5)
    msp = doc.modelspace()
    msp.add_line((0, 0), (1, 0), dxfattribs={"layer": "cut"})
    msp.add_line((0, 5), (1, 5), dxfattribs={"layer": "LOOSE"})
    block = doc.blocks.new("PART")
    block.add_line((0, 9), (1, 9), dxfattribs={"layer": "DEEP"})
    msp.add_blockref("PART", (0, 0), {"layer": "LOOSE"})

    assert _layers(doc) == {"Cut", "LOOSE", "DEEP"}
    cut, loose = DxfImporter(_dxf_bytes(doc)).build_tree().layers()
    assert (cut.name, cut.children[0].color) == ("Cut", "#0000ff")
    assert [type(c) for c in loose.children] == [PathNode, GroupNode]


def test_what_a_block_draws_on_layer_0_is_on_its_inserts_layer():
    """
    PART draws on layer 0. OUTER inserts it on layer 0 and on MARK;
    OUTER is inserted on CUT, PART itself on ENGRAVE and on layer 0.
    """
    doc = ezdxf.new()
    for name in ("CUT", "ENGRAVE", "MARK"):
        doc.layers.add(name)
    doc.blocks.new("PART").add_line((0, 0), (1, 0))
    outer = doc.blocks.new("OUTER")
    outer.add_blockref("PART", (0, 0))
    outer.add_blockref("PART", (0, 5), {"layer": "MARK"})
    msp = doc.modelspace()
    msp.add_blockref("OUTER", (0, 0), {"layer": "CUT"})
    msp.add_blockref("PART", (0, 10), {"layer": "ENGRAVE"})

    assert _layers(doc) == {"CUT", "MARK", "ENGRAVE"}
    msp.add_blockref("PART", (0, 20))
    assert _layers(doc) == {"0", "CUT", "MARK", "ENGRAVE"}


def test_each_copy_of_a_block_array_is_a_group():
    """
    A 10 x 2 rectangle in 2 rows 20 apart and 3 columns 30 apart, the
    array turned 90 degrees and mirrored: turned with its grid, which
    ezdxf's exact extents show too.
    """
    doc = ezdxf.new()
    part = doc.blocks.new("PART")
    part.add_lwpolyline([(0, 0), (10, 0), (10, 2), (0, 2)], close=True)
    msp = doc.modelspace()
    array = msp.add_blockref("PART", (100, 50), {"rotation": 90, "yscale": -1})
    array.grid(size=(2, 3), spacing=(20, 30))
    extents = bbox.extents(msp, fast=False)
    expected = (*extents.extmin.vec2, *extents.extmax.vec2)

    assert _layers(doc) == {"0"}
    importer = DxfImporter(_dxf_bytes(doc))
    assert importer.scan().layers[0].feature_count == 6
    importer.parse()
    (layer,) = importer.build_tree().layers()
    assert [type(c) for c in layer.children] == [GroupNode] * 6
    union = Geometry()
    for path in layer.paths():
        union.extend(path.geometry)
    drawn = importer._geometries_by_layer["0"]
    assert union.rect() == pytest.approx(expected, abs=1e-6)
    assert drawn.rect() == pytest.approx(expected, abs=1e-6)


@pytest.mark.parametrize(
    ("code", "mm"),
    [(4, 1), (1, 25.4), (2, 304.8), (6, 1e3), (7, 1e6), (13, 1e-3)],
)
def test_ends_meet_at_the_same_distance_in_every_unit(code, mm):
    """
    A 20 mm square of four LINEs out of order, a mark that starts 0.4
    mm off its corner, and two cuts that end 0.05 mm apart.
    """
    doc = ezdxf.new()
    doc.header["$INSUNITS"] = code
    for x0, y0, x1, y1 in (
        (20, 20, 0, 20),
        (0.4, 20.4, 3, 23),
        (0, 0, 20, 0),
        (0, 20, 0, 0),
        (20, 0, 20, 20),
        (30, 0, 40, 0),
        (40.05, 0, 50, 1),
    ):
        doc.modelspace().add_line((x0 / mm, y0 / mm), (x1 / mm, y1 / mm))
    importer = DxfImporter(_dxf_bytes(doc))
    importer.parse()

    contours = importer._geometries_by_layer["0"].split_into_contours()
    paths = list(importer.build_tree().root.paths())

    assert sorted(c.is_closed() for c in contours) == [False] * 3 + [True]
    assert sorted(p.closed for p in paths) == [False] * 3 + [True]


def test_an_attribute_is_a_text_beside_its_block():
    """
    TAG, whose insert in OUTER has the attribute "AB" at (20, 5),
    OUTER inserted turned: the letters lie where a TEXT at (20, 5) in
    OUTER would, in TAG's group. The hidden attribute stays hidden.
    """

    def drawing(add_label):
        doc = ezdxf.new()
        doc.layers.add("LABEL")
        tag = doc.blocks.new("TAG")
        tag.add_line((0, 0), (1, 0))
        outer = doc.blocks.new("OUTER")
        add_label(outer, outer.add_blockref("TAG", (20, 0)))
        doc.modelspace().add_blockref("OUTER", (100, 50), {"rotation": 30})
        return doc

    style = {"height": 5, "layer": "LABEL"}

    def attribute(outer, insert):
        insert.add_attrib("NAME", "AB", (20, 5), style)
        insert.add_attrib("PRICE", "XYZ", (20, 9), style).is_invisible = True

    def text(outer, insert):
        outer.add_text("AB", dxfattribs=style).set_placement((20, 5))

    drawn = []
    for add_label in (attribute, text):
        doc = drawing(add_label)
        assert _layers(doc) == {"0", "LABEL"}
        importer = DxfImporter(_dxf_bytes(doc))
        importer.parse()
        drawn.append(importer._geometries_by_layer["LABEL"].rect())
        tree = importer.build_tree()
        if add_label is attribute:
            (outer,) = tree.layers()[0].children
            (tag,) = outer.children
            letters = [p for p in tag.children if p.source_layer == "LABEL"]
            # An A is two contours, a B three.
            assert len(letters) == 5 and all(p.closed for p in letters)

    assert drawn[0] == pytest.approx(drawn[1], abs=1e-6)


def test_an_mtext_is_its_letters_without_the_background():
    """
    "HI" over "HI", 5 mm high, on a filled background, in a style the
    file does not hold: four outlines and no box around them.
    """
    doc = ezdxf.new()
    doc.layers.add("NOTE")
    note = doc.modelspace().add_mtext(
        "HI\\PHI",
        {
            "char_height": 5,
            "insert": (10, 40),
            "layer": "NOTE",
            "style": "NOWHERE",
        },
    )
    note.set_bg_color(2)

    assert _layers(doc) == {"NOTE"}
    paths = list(DxfImporter(_dxf_bytes(doc)).build_tree().root.paths())
    assert len(paths) == 4 and all(p.closed for p in paths)
    boxes = [_rect(p) for p in paths]
    assert all(h == pytest.approx(5, abs=0.3) for _x, _y, _w, h in boxes)
    assert all(10 <= x < 25 and 20 < y < 40 for x, y, _w, _h in boxes)


def test_a_turned_insert_in_a_turned_insert_lands_where_cad_draws_it():
    """
    INNER (a 10 x 2 rectangle) inserted turned 90 degrees at (20, 0)
    in OUTER, OUTER inserted turned 30 degrees at (100, 50): the tree
    and the importer's workpiece cover what ezdxf's exact extents say.
    """
    doc = ezdxf.new()
    doc.header["$INSUNITS"] = 4  # mm
    inner = doc.blocks.new("INNER")
    inner.add_lwpolyline([(0, 0), (10, 0), (10, 2), (0, 2)], close=True)
    outer = doc.blocks.new("OUTER")
    outer.add_blockref("INNER", (20, 0), dxfattribs={"rotation": 90})
    msp = doc.modelspace()
    msp.add_blockref("OUTER", (100, 50), dxfattribs={"rotation": 30})
    extents = bbox.extents(msp, fast=False)
    expected = (*extents.extmin.vec2, *extents.extmax.vec2)
    data = _dxf_bytes(doc)

    tree = DxfImporter(data).build_tree()
    result = DxfImporter(data).get_doc_items(PassthroughSpec())

    (path,) = tree.root.paths()
    assert path.geometry.rect() == pytest.approx(expected, abs=1e-6)
    (wp,) = result.payload.items[0].all_workpieces
    assert wp.source_segment.pristine_geometry.rect() == pytest.approx(
        expected, abs=1e-6
    )
