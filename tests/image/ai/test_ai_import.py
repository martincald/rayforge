"""
Illustrator (.ai) files that are PDFs inside: size, layers, strokes
and fills, hidden layers, and the one message for what cannot be
opened. Fixtures are built with pymupdf (make_fixtures.py).
"""

import importlib.util
from pathlib import Path

import pytest

from swiftcut.core.layer import Layer
from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.doceditor.file_cmd import FileCmd
from swiftcut.image import AiImporter, EpsImporter, importer_registry
from swiftcut.image.import_tree import GroupNode, LayerNode, PathNode
from swiftcut.image.pdf.importer import PdfImporter

_SPEC = importlib.util.spec_from_file_location(
    "ai_make_fixtures", Path(__file__).with_name("make_fixtures.py")
)
assert _SPEC and _SPEC.loader
fixtures = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(fixtures)

MM_TOL = 0.01
LEGACY_WORDS = ("Create PDF Compatible File", "SVG")


def _make(tmp_path, builder, name="art.ai") -> Path:
    return builder(tmp_path / name)


def _importer(path: Path, cls=AiImporter):
    return cls(path.read_bytes(), source_file=path)


def _tree(path: Path):
    tree = _importer(path).build_tree()
    assert tree is not None
    return tree


def _layer(tree, name) -> LayerNode:
    found = [layer for layer in tree.layers() if layer.name == name]
    assert len(found) == 1, [layer.name for layer in tree.layers()]
    return found[0]


class TestRegistry:
    def test_ai_extension_resolves_to_the_ai_importer(self):
        assert importer_registry.get_by_extension(".ai") is AiImporter
        assert issubclass(AiImporter, PdfImporter)

    @pytest.mark.parametrize("mime", ["application/illustrator", None])
    def test_import_and_drop_resolve_an_ai_file(self, tmp_path, mime):
        """
        File > Import and the canvas drop both ask get_importer_info.
        The extension wins over the MIME type, which Python (and some
        systems) report as application/postscript for .ai.
        """
        cls, features = FileCmd.get_importer_info(
            object.__new__(FileCmd), Path("drawing.AI"), mime
        )
        assert cls is AiImporter
        assert features == AiImporter.features
        postscript, _ = FileCmd.get_importer_info(
            object.__new__(FileCmd),
            Path("drawing.ai"),
            "application/postscript",
        )
        assert postscript is AiImporter

    def test_file_chooser_filter_lists_ai(self):
        filters = {f.label: f for f in importer_registry.get_all_filters()}
        ai = filters["Adobe Illustrator files"]
        assert ai.extensions == (".ai",)
        assert "application/illustrator" in ai.mime_types

    @pytest.mark.parametrize("ext", [".eps", ".epsf", ".ps"])
    def test_eps_is_registered_to_explain_itself(self, ext):
        assert importer_registry.get_by_extension(ext) is EpsImporter


class TestSize:
    def test_artboard_is_the_size_in_mm(self, tmp_path):
        path = _make(tmp_path, fixtures.named_layers)
        manifest = _importer(path).scan()
        assert manifest.errors == []
        assert manifest.natural_size_mm == pytest.approx((100, 50), abs=MM_TOL)

        result = _importer(path).get_doc_items(PassthroughSpec())
        assert result is not None and result.payload is not None
        assert result.payload.source.width_mm == pytest.approx(100, abs=MM_TOL)
        assert result.payload.source.height_mm == pytest.approx(50, abs=MM_TOL)
        # The cut layer's rectangle is the artboard: its piece is too.
        cut = next(i for i in result.payload.items if i.name == "Cut")
        wp = cut.all_workpieces[0]
        assert wp.size == pytest.approx((100, 50), abs=MM_TOL)

    def test_rotated_page_is_shown_size_with_the_drawing_turned(
        self, tmp_path
    ):
        path = _make(tmp_path, fixtures.rotated)
        manifest = _importer(path).scan()
        assert manifest.natural_size_mm == pytest.approx((100, 50), abs=MM_TOL)
        tree = _tree(path)
        assert tree.unit_to_mm == pytest.approx(25.4 / 72)
        (node,) = list(tree.root.paths())
        x0, y0, x1, y1 = node.geometry.rect()
        s = tree.unit_to_mm
        # Top left as shown: 0..10 mm across, 0..20 mm down.
        assert (x0 * s, y0 * s) == pytest.approx((0, 0), abs=MM_TOL)
        assert (x1 * s, y1 * s) == pytest.approx((20, 10), abs=MM_TOL)

    def test_crop_box_is_the_artboard(self, tmp_path):
        path = _make(tmp_path, fixtures.cropped)
        manifest = _importer(path).scan()
        assert manifest.natural_size_mm == pytest.approx((100, 50), abs=MM_TOL)
        result = _importer(path).get_doc_items(PassthroughSpec())
        assert result and result.payload
        wp = result.payload.items[0].all_workpieces[0]
        assert wp.size == pytest.approx((100, 50), abs=MM_TOL)


class TestLayers:
    def test_layer_names_are_in_the_tree_and_the_dialog(self, tmp_path):
        path = _make(tmp_path, fixtures.named_layers)
        tree = _tree(path)
        assert [layer.name for layer in tree.layers()] == ["Cut", "Engrave"]
        assert tree.is_y_down
        manifest = _importer(path).scan()
        assert [layer.name for layer in manifest.layers] == ["Cut", "Engrave"]

    def test_paths_per_layer_and_stroke_versus_fill(self, tmp_path):
        tree = _tree(_make(tmp_path, fixtures.named_layers))
        (cut_path,) = list(_layer(tree, "Cut").paths())
        (engrave_path,) = list(_layer(tree, "Engrave").paths())
        assert isinstance(cut_path, PathNode)
        # A stroked rectangle: a line, not filled; its color is the stroke.
        assert cut_path.filled is False
        assert cut_path.color == "#ff0000"
        assert cut_path.closed
        assert cut_path.source_layer == "Cut"
        # A filled circle: filled, its color is the fill.
        assert engrave_path.filled is True
        assert engrave_path.color == "#0000ff"
        assert engrave_path.fill_rule == "nonzero"

    def test_workpieces_know_which_paths_are_filled(self, tmp_path):
        path = _make(tmp_path, fixtures.named_layers)
        result = _importer(path).get_doc_items(PassthroughSpec())
        assert result and result.payload
        by_name = {
            item.name: item.all_workpieces[0]
            for item in result.payload.items
            if isinstance(item, Layer)
        }
        assert by_name["Cut"].source_segment.path_fills == [(1, None)]
        assert by_name["Engrave"].source_segment.path_fills == [(1, "nonzero")]

    def test_importing_makes_a_layer_per_ai_layer(self, tmp_path):
        path = _make(tmp_path, fixtures.named_layers)
        result = _importer(path).get_doc_items(PassthroughSpec())
        assert result and result.payload
        assert [i.name for i in result.payload.items] == ["Cut", "Engrave"]

    def test_hidden_layer_is_not_imported_and_the_dialog_says_so(
        self, tmp_path
    ):
        path = _make(tmp_path, fixtures.hidden_layer)
        tree = _tree(path)
        assert [layer.name for layer in tree.layers()] == ["Shown"]
        assert len(list(tree.root.paths())) == 1
        assert tree.warnings == ["Hidden layers are not imported: Secret."]
        manifest = _importer(path).scan()
        assert [layer.name for layer in manifest.layers] == ["Shown"]
        result = _importer(path).get_doc_items(PassthroughSpec())
        assert result and result.payload
        assert [i.name for i in result.payload.items] == ["Shown"]
        assert result.vectorization_result is not None
        assert list(result.vectorization_result.geometries_by_layer) == [
            "Shown"
        ]

    def test_sublayers_are_groups_in_their_layer(self, tmp_path):
        tree = _tree(_make(tmp_path, fixtures.nested_layers))
        assert [layer.name for layer in tree.layers()] == ["Artwork", "Cut"]
        artwork = _layer(tree, "Artwork")
        groups = [c for c in artwork.children if isinstance(c, GroupNode)]
        assert [g.name for g in groups] == ["Outline", "Details"]
        assert [len(list(g.paths())) for g in groups] == [1, 1]
        # Sublayer paths belong to the top-level layer: that is the
        # layer the import makes.
        assert {p.source_layer for p in artwork.paths()} == {"Artwork"}
        assert len(list(_layer(tree, "Cut").paths())) == 1
        manifest = _importer(_make(tmp_path, fixtures.nested_layers)).scan()
        assert [layer.name for layer in manifest.layers] == ["Artwork", "Cut"]

    def test_a_file_without_layers_has_none(self, tmp_path):
        import pymupdf

        doc = pymupdf.open()
        page = doc.new_page(width=100, height=100)
        page.draw_rect(pymupdf.Rect(10, 10, 50, 50), color=(0, 0, 0))
        path = tmp_path / "plain.ai"
        doc.save(str(path))
        tree = _tree(path)
        assert tree.layers() == []
        assert len(list(tree.root.paths())) == 1


class TestText:
    def test_outlined_text_is_just_paths(self, tmp_path):
        tree = _tree(_make(tmp_path, fixtures.outlined_text))
        assert len(list(tree.root.paths())) == 2
        assert all(p.filled for p in tree.root.paths())
        assert tree.warnings == []

    def test_live_text_is_named_in_a_warning(self, tmp_path):
        tree = _tree(_make(tmp_path, fixtures.live_text))
        assert len(list(tree.root.paths())) == 1
        (warning,) = tree.warnings
        assert "Hello laser" in warning
        assert "Type > Create Outlines" in warning


class TestFilesThatCannotBeOpened:
    def _assert_one_message(self, importer_cls, path, words):
        message = importer_cls.message()
        for word in words:
            assert word in message
        manifest = _importer(path, importer_cls).scan()
        assert manifest.errors == [message]
        result = _importer(path, importer_cls).get_doc_items(PassthroughSpec())
        assert result is not None
        assert result.payload is None
        assert result.errors == [message]
        assert _importer(path, importer_cls).build_tree() is None

    def test_legacy_postscript_ai(self, tmp_path):
        path = _make(tmp_path, fixtures.legacy_postscript)
        assert path.read_bytes().startswith(b"%!PS-Adobe")
        self._assert_one_message(AiImporter, path, LEGACY_WORDS)

    @pytest.mark.parametrize("name", ["a.eps", "a.ps"])
    def test_eps_and_ps(self, tmp_path, name):
        path = _make(tmp_path, fixtures.eps, name)
        self._assert_one_message(EpsImporter, path, ("EPS", "SVG", "PDF"))

    def test_pdf_header_that_pymupdf_cannot_open(self, tmp_path, caplog):
        path = _make(tmp_path, fixtures.pdf_header_but_broken)
        with caplog.at_level("WARNING"):
            self._assert_one_message(AiImporter, path, LEGACY_WORDS)
        # The real reason goes to the log, not the dialog.
        assert any(
            "art.ai" in r.getMessage() and r.levelname == "WARNING"
            for r in caplog.records
        )

    def test_junk_before_the_pdf_header_is_fine(self, tmp_path):
        path = _make(tmp_path, fixtures.leading_junk)
        assert not path.read_bytes().startswith(b"%PDF")
        manifest = _importer(path).scan()
        assert manifest.errors == []
        assert manifest.natural_size_mm == pytest.approx((100, 50), abs=MM_TOL)
