# flake8: noqa: E402
"""
The import dialog's "Import as", above the layer list. A file with
structure (SVG, DXF): By layers and groups (the default, every
time), Pieces, Individual shapes or Single shape, with their options;
any other file: Single shape (the default, every time) or Individual
shapes. Individual shapes are selected once imported. Direct vector
imports only.
"""

import base64
import os
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

if sys.platform.startswith("linux"):
    os.environ.setdefault("PYOPENGL_PLATFORM", "egl")
    if not os.environ.get("DISPLAY"):
        pytest.skip(
            "DISPLAY not set on Linux, skipping UI tests. Run with xvfb-run.",
            allow_module_level=True,
        )

import ezdxf
import gi
import pyvips

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from swiftcut import config
from swiftcut.core.color_preset import ColorPreset
from swiftcut.core.recipe_manager import RecipeManager
from swiftcut.core.source_asset import SourceAsset
from swiftcut.core.vectorization_spec import (
    LayerImportMode,
    LayerSource,
    PassthroughSpec,
    TraceSpec,
)
from swiftcut.doceditor.editor import DocEditor
from swiftcut.doceditor.import_materializer import (
    ImportGrouping,
    ImportOptions,
    options_for,
)
from swiftcut.image.dxf.importer import DxfImporter
from swiftcut.image.dxf.renderer import DXF_RENDERER
from swiftcut.image.lightburn.importer import LightBurnImporter
from swiftcut.image.svg.importer import SvgImporter
from swiftcut.image.svg.renderer import SVG_RENDERER
from swiftcut.shared.tasker import task_mgr
from swiftcut.ui_gtk.doceditor import import_handler
from swiftcut.ui_gtk.doceditor.import_dialog import ImportDialog
from swiftcut.ui_gtk.mainwindow import MainWindow

pytestmark = pytest.mark.ui

TESTS_DIR = Path(__file__).parent.parent.parent
FIXTURES = TESTS_DIR / "fixtures" / "import"
ILLUSTRATOR = FIXTURES / "illustrator_two_layers.svg"
TRACED = FIXTURES / "illustrator_traced.dxf"
PLATES = FIXTURES / "cad_plate.dxf"
SWITCH_PLATE = (
    TESTS_DIR / "image" / "lightburn" / "assets" / "switch_plate.lbrn2"
)
FOUR_WAY = [
    "By layers and groups",
    "Pieces",
    "Individual shapes",
    "Single shape",
]
FALLBACK = "No layers or groups in this file; grouping by pieces"
NAMED = FIXTURES / "layer_names.svg"
MULTICOLOR = TESTS_DIR / "image" / "svg" / "multicolor.svg"
MDF_3_MM = "MDF (Medium-Density Fiberboard) 3.00 mm"
# Read at import, before the autouse no_builtin_recipe_sync fixture
# clears it for each test.
SHIPPED_DEFAULTS = config.BUILTIN_RECIPES_FILE


def _iterate(duration: float = 0.2):
    """Runs the main loop for a while."""
    context = GLib.main_context_default()
    end = time.monotonic() + duration
    while time.monotonic() < end:
        while context.pending():
            context.iteration(False)
        time.sleep(0.01)


def _iterate_until_idle(timeout: float = 30.0):
    """Runs the main loop until no task is left."""
    deadline = time.monotonic() + timeout
    while task_mgr.has_tasks():
        assert time.monotonic() < deadline, "tasks did not finish"
        _iterate(0.05)
    _iterate()


def _wait_for_preview(dialog, timeout: float = 30.0):
    """
    Runs the main loop until the dialog shows its last preview: no
    task is left and Import is sensitive. A preview shown can ask for
    another (By source falling back to Pieces gives the layer rows
    back), which turns Import off until that one is shown.
    """
    deadline = time.monotonic() + timeout
    while task_mgr.has_tasks() or not dialog.import_button.get_sensitive():
        assert time.monotonic() < deadline, "the preview did not settle"
        _iterate(0.05)


def _paths_dxf(path: Path) -> Path:
    """Two closed polylines and an open line, none touching."""
    doc = ezdxf.new()
    doc.header["$INSUNITS"] = 4  # mm
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (40, 0), (40, 30), (0, 30)], close=True)
    msp.add_lwpolyline([(60, 0), (90, 0), (90, 20)], close=True)
    msp.add_line((0, 50), (90, 50))
    doc.saveas(path)
    return path


def _two_layers_dxf(path: Path) -> Path:
    """A rect on layer Cut, a smaller one on layer Engrave."""
    doc = ezdxf.new()
    doc.header["$INSUNITS"] = 4  # mm
    msp = doc.modelspace()
    for name, size in (("Cut", 40), ("Engrave", 20)):
        doc.layers.add(name)
        msp.add_lwpolyline(
            [(0, 0), (size, 0), (size, size), (0, size)],
            close=True,
            dxfattribs={"layer": name},
        )
    doc.saveas(path)
    return path


def _two_rects_svg(path: Path) -> Path:
    path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="100mm" '
        'height="50mm" viewBox="0 0 100 50">'
        '<rect x="10" y="10" width="20" height="30" fill="none" '
        'stroke="black"/><rect x="60" y="5" width="30" height="20" '
        'fill="none" stroke="black"/></svg>'
    )
    return path


@pytest.fixture
def open_dialog(ui_context_initializer, ui_task_mgr):
    """Opens an ImportDialog on a file; returns it with the kwargs of
    every response it sends."""
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    dialogs = []

    def open_(path, importer, source_asset=None, initial_spec=None):
        dialog = ImportDialog(
            parent=Gtk.Window(),
            editor=editor,
            file_path=path,
            mime_type=importer.mime_types[0],
            features=importer.features,
            source_asset=source_asset,
            initial_spec=initial_spec,
        )
        responses = []
        dialog.response.connect(
            lambda sender, **kwargs: responses.append(kwargs), weak=False
        )
        dialogs.append(dialog)
        _iterate_until_idle()
        return dialog, responses

    yield open_

    for dialog in dialogs:
        dialog.force_close()
    _iterate_until_idle()
    editor.cleanup()


def _descendants(widget: Gtk.Widget) -> list[Gtk.Widget]:
    """The widget's descendants, depth first, in layout order."""
    found = []
    child = widget.get_first_child()
    while child is not None:
        found.append(child)
        found.extend(_descendants(child))
        child = child.get_next_sibling()
    return found


def _choices(row) -> list[str]:
    model = row.get_model()
    return [model.get_string(i) for i in range(model.get_n_items())]


def _choose(dialog, label):
    """Selects an "Import as" choice and waits for the preview."""
    dialog.import_as_row.set_selected(
        _choices(dialog.import_as_row).index(label)
    )
    _iterate_until_idle()


class TestTheDialog:
    @pytest.mark.parametrize(
        "make, importer",
        [
            (_two_layers_dxf, DxfImporter),
            (lambda path: _layer_svg(path, 2), SvgImporter),
        ],
        ids=["dxf", "svg"],
    )
    def test_by_source_by_default_above_the_layers(
        self, open_dialog, tmp_path, make, importer
    ):
        dialog, responses = open_dialog(
            make(tmp_path / f"file{importer.extensions[0]}"), importer
        )

        assert dialog.import_as_group.get_visible()
        assert dialog.import_as_row.get_title() == "Import as"
        assert _choices(dialog.import_as_row) == FOUR_WAY
        assert dialog.import_as_row.get_selected() == 0
        assert dialog.layers_group.get_visible()
        order = _descendants(dialog.get_child())
        assert order.index(dialog.import_as_group) < order.index(
            dialog.layers_group
        )

        dialog._on_import_clicked(None)

        (response,) = responses
        assert response["response_id"] == "import"
        assert response["split_paths"] is False
        assert response["options"] == ImportOptions(
            grouping=ImportGrouping.BY_SOURCE,
            interior_on_own_layer=False,
            keep_images=importer is SvgImporter,
            layer_per_source_layer=True,
        )

    def test_the_options_and_where_they_apply(self, open_dialog, tmp_path):
        dialog, _ = open_dialog(
            _layer_svg(tmp_path / "two.svg", 2), SvgImporter
        )
        rows = (
            dialog.interior_row,
            dialog.keep_images_row,
            dialog.layer_per_source_row,
        )
        assert [row.get_title() for row in rows] == [
            "Put interior details on their own layer (engrave)",
            "Keep images as rasters",
            "Create a SwiftCut layer per source layer",
        ]
        assert [row.get_active() for row in rows] == [False, True, True]
        sensitive = {
            "By layers and groups": [True, True, True],
            "Pieces": [True, True, False],
            "Individual shapes": [False, True, False],
            "Single shape": [False, True, False],
        }

        for label, expected in sensitive.items():
            _choose(dialog, label)

            assert [row.get_visible() for row in rows] == [True] * 3
            assert [row.get_sensitive() for row in rows] == expected, label

    def test_keep_images_is_hidden_for_a_dxf(self, open_dialog, tmp_path):
        dialog, _ = open_dialog(
            _paths_dxf(tmp_path / "paths.dxf"), DxfImporter
        )

        assert not dialog.keep_images_row.get_visible()
        assert dialog.interior_row.get_visible()
        assert dialog.layer_per_source_row.get_visible()

    @pytest.mark.parametrize(
        "label, grouping",
        [
            ("Pieces", ImportGrouping.PIECES),
            ("Individual shapes", ImportGrouping.INDIVIDUAL),
            ("Single shape", ImportGrouping.SINGLE),
        ],
    )
    def test_the_choice_and_its_options_are_sent(
        self, open_dialog, tmp_path, label, grouping
    ):
        dialog, responses = open_dialog(
            _two_rects_svg(tmp_path / "two.svg"), SvgImporter
        )
        _choose(dialog, label)
        dialog.keep_images_row.set_active(False)

        dialog._on_import_clicked(None)

        (response,) = responses
        assert response["split_paths"] is (
            grouping is ImportGrouping.INDIVIDUAL
        )
        assert response["options"].grouping is grouping
        assert response["options"].keep_images is False
        # The choice is not part of the spec, so it is not stored.
        assert not hasattr(response["spec"], "split_paths")

    def test_each_dialog_starts_on_by_source(self, open_dialog, tmp_path):
        path = _layer_svg(tmp_path / "two.svg", 2)
        first, _ = open_dialog(path, SvgImporter)
        _choose(first, "Pieces")
        first.interior_row.set_active(True)
        first.keep_images_row.set_active(False)
        first._on_import_clicked(None)

        second, responses = open_dialog(path, SvgImporter)

        assert second.import_as_row.get_selected() == 0
        assert not second.interior_row.get_active()
        assert second.keep_images_row.get_active()
        second._on_import_clicked(None)
        (response,) = responses
        assert response["options"] == ImportOptions(
            grouping=ImportGrouping.BY_SOURCE
        )

    def test_a_file_without_structure_keeps_two_choices(self, open_dialog):
        """
        LightBurn files have no import tree: Single shape (every time)
        or Individual shapes, without options, imported as before.
        """
        dialog, responses = open_dialog(SWITCH_PLATE, LightBurnImporter)

        assert dialog.import_as_group.get_visible()
        assert _choices(dialog.import_as_row) == [
            "Single shape",
            "Individual shapes",
        ]
        assert dialog.import_as_row.get_selected() == 0
        for row in (
            dialog.interior_row,
            dialog.keep_images_row,
            dialog.layer_per_source_row,
        ):
            assert not row.get_visible()
        dialog._on_import_clicked(None)
        _choose(dialog, "Individual shapes")
        dialog._on_import_clicked(None)

        single, individual = responses
        assert single["split_paths"] is False
        assert single["options"] == options_for(None, split_paths=False)
        assert individual["split_paths"] is True
        assert individual["options"] == options_for(None, split_paths=True)

    def test_hidden_when_tracing(self, open_dialog, tmp_path):
        dialog, responses = open_dialog(
            _two_rects_svg(tmp_path / "two.svg"), SvgImporter
        )
        assert dialog.import_as_group.get_visible()
        _choose(dialog, "Individual shapes")

        dialog.use_vectors_switch.set_active(False)

        assert not dialog.import_as_group.get_visible()
        dialog._on_import_clicked(None)
        (response,) = responses
        assert isinstance(response["spec"], TraceSpec)
        assert response["split_paths"] is False
        assert response["options"] == options_for(None)

    def test_hidden_on_reimport(self, open_dialog, tmp_path):
        path = _paths_dxf(tmp_path / "paths.dxf")
        source = SourceAsset(
            source_file=path,
            original_data=path.read_bytes(),
            renderer=DXF_RENDERER,
        )

        dialog, responses = open_dialog(path, DxfImporter, source)

        assert not dialog.import_as_group.get_visible()
        assert dialog.layer_import_mode_row.get_sensitive()
        assert dialog.layer_import_mode_row.get_selected() == 0
        dialog._on_import_clicked(None)
        (response,) = responses
        assert response["split_paths"] is False
        assert response["options"] == options_for(None)


def _layer_svg(path: Path, layers: int) -> Path:
    """A red and a blue rect, grouped, in each of that many layers."""
    rects = (
        '<rect x="10" y="10" width="20" height="20" fill="none" '
        'stroke="#ff0000"/><rect x="50" y="10" width="20" height="20" '
        'fill="none" stroke="#0000ff"/>'
    )
    body = "".join(f'<g id="L{i}"><g>{rects}</g></g>' for i in range(layers))
    path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="100mm" '
        f'height="50mm" viewBox="0 0 100 50">{body}</svg>'
    )
    return path


def _listed_layers(dialog) -> list[str]:
    return sorted(dialog._layer_widgets.values())


class TestBySourceReadsTheFilesLayers:
    def test_the_layer_rows_show_it_and_are_locked(
        self, open_dialog, tmp_path
    ):
        dialog, _ = open_dialog(
            _layer_svg(tmp_path / "two.svg", 2), SvgImporter
        )

        assert dialog.layer_source_row.get_selected() == 0  # SVG Layers
        assert dialog.layer_import_mode_row.get_selected() == 1  # New
        assert not dialog.layer_source_row.get_sensitive()
        assert not dialog.layer_import_mode_row.get_sensitive()
        # A locked row says why it is grey.
        assert "By layers and groups" in dialog.layer_import_mode_row.get_subtitle()
        assert "By layers and groups" in dialog.layer_source_row.get_subtitle()
        assert _listed_layers(dialog) == ["L0", "L1"]
        spec = dialog._get_current_spec()
        assert spec.layer_import_mode is LayerImportMode.NEW_LAYERS

        dialog.layer_per_source_row.set_active(False)
        _iterate_until_idle()

        assert dialog.layer_import_mode_row.get_selected() == 2  # Flatten
        spec = dialog._get_current_spec()
        assert spec.layer_import_mode is LayerImportMode.FLATTEN

    def test_listing_the_layers_again_keeps_the_mode_row_in_the_dialog(
        self, open_dialog, tmp_path, capfd
    ):
        """
        The mode row outlives the layer list's expander: it stayed the
        old expander's child, so the next list could not take it
        ("adw_expander_row_add_row: gtk_widget_get_parent (child) == NULL").
        """
        dialog, _ = open_dialog(
            _layer_svg(tmp_path / "two.svg", 2), SvgImporter
        )
        capfd.readouterr()

        dialog._populate_layers_ui()
        dialog._populate_layers_ui()
        _iterate_until_idle()

        assert "adw_expander_row_add_row" not in capfd.readouterr().err
        assert (
            dialog.layer_import_mode_row.get_ancestor(Adw.ExpanderRow)
            is dialog._layers_expander
        )

    def test_other_modes_get_the_rows_back(self, open_dialog, tmp_path):
        dialog, _ = open_dialog(
            _layer_svg(tmp_path / "two.svg", 2), SvgImporter
        )

        _choose(dialog, "Pieces")

        assert dialog.layer_source_row.get_sensitive()
        assert dialog.layer_import_mode_row.get_sensitive()
        assert dialog.layer_import_mode_row.get_selected() == 0  # Map
        assert "By source" not in dialog.layer_import_mode_row.get_subtitle()
        dialog.layer_import_mode_row.set_selected(2)
        _choose(dialog, "By layers and groups")
        assert dialog.layer_import_mode_row.get_selected() == 1
        _choose(dialog, "Single shape")
        assert dialog.layer_import_mode_row.get_selected() == 2

    def test_one_layer_lists_colors_in_other_modes_only(
        self, open_dialog, tmp_path
    ):
        """
        A file of one layer and two colors starts on Colors, as before,
        in every mode but By source, which lists the file's layer.
        """
        dialog, _ = open_dialog(
            _layer_svg(tmp_path / "one.svg", 1), SvgImporter
        )

        assert dialog.layer_source_row.get_selected() == 0
        assert _listed_layers(dialog) == ["L0"]

        _choose(dialog, "Pieces")

        assert dialog.layer_source_row.get_selected() == 1  # Colors
        assert _listed_layers(dialog) == ["#0000ff", "#ff0000"]
        assert isinstance(dialog._get_current_spec(), PassthroughSpec)


class TestBySourceWithNothingToGoBy:
    """
    By source of a file without layers or groups is Pieces, once the
    preview has read the file: the layer rows are Pieces' own, and the
    import is a Pieces import.
    """

    @pytest.mark.parametrize("make", [None, _two_rects_svg])
    def test_it_is_pieces(self, open_dialog, tmp_path, make):
        path = make(tmp_path / "two.svg") if make else PLATES
        importer = SvgImporter if make else DxfImporter
        dialog, responses = open_dialog(path, importer)

        assert dialog.import_as_row.get_selected() == 0
        assert dialog.import_as_row.get_subtitle() == FALLBACK
        assert dialog.layer_source_row.get_sensitive()
        assert dialog.layer_import_mode_row.get_sensitive()
        assert dialog.interior_row.get_sensitive()
        assert not dialog.layer_per_source_row.get_sensitive()
        by_source = dialog._get_current_spec()
        dialog._on_import_clicked(None)
        _choose(dialog, "Pieces")
        dialog._on_import_clicked(None)

        sent, pieces = responses
        assert sent["options"] == pieces["options"]
        assert sent["options"].grouping is ImportGrouping.PIECES
        assert sent["spec"] == pieces["spec"] == by_source

    def test_the_layer_rows_keep_their_values(self, open_dialog, tmp_path):
        """
        Two rects of one color, no layers: Colors and Map to Existing,
        as Pieces has them.
        """
        dialog, _ = open_dialog(
            _two_rects_svg(tmp_path / "two.svg"), SvgImporter
        )

        assert dialog.layer_source_row.get_selected() == 1  # Colors
        assert dialog.layer_import_mode_row.get_selected() == 0  # Map
        assert _listed_layers(dialog) == ["#000000"]


@pytest.fixture
def lab_recipes(ui_context_initializer, tmp_path, monkeypatch):
    """The shipped lab recipes, in a private directory."""
    mgr = RecipeManager(tmp_path / "recipes")
    mgr.sync_builtins(SHIPPED_DEFAULTS)
    monkeypatch.setattr(ui_context_initializer, "_recipe_mgr", mgr)
    return mgr


def _operations(dialog) -> dict[str, tuple[str, str, bool]]:
    """Each source layer's chosen operation, row subtitle and whether
    its dropdown shows, by layer id."""
    return {
        layer_id: (
            _choices(dropdown)[dropdown.get_selected()],
            row.get_subtitle(),
            dropdown.get_visible(),
        )
        for layer_id, (row, dropdown, _n, _s) in dialog._operation_rows.items()
    }


def _set_operation(dialog, layer_id, label):
    dropdown = dialog._operation_rows[layer_id][1]
    dropdown.set_selected(_choices(dropdown).index(label))
    _iterate_until_idle()


class TestLayerOperations:
    """
    Each source layer's row says what its name gives (the operation,
    and the material and recipe for it on the active machine) and
    offers No operation, Cut, Scan or Engrave instead, where the
    file's layers stay layers.
    """

    def test_every_operation_is_as_wide_as_the_widest(self, open_dialog):
        """So "Cut" and "No operation" start at one edge."""
        dialog, _responses = open_dialog(NAMED, SvgImporter)

        rows = dialog._operation_rows.values()
        assert len({_choices(d)[d.get_selected()] for _r, d, *_ in rows}) > 2
        widths = {
            dropdown.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
            for _row, dropdown, *_ in rows
        }
        assert len(widths) == 1

    def test_rows_show_what_each_name_gives(self, open_dialog, lab_recipes):
        dialog, responses = open_dialog(NAMED, SvgImporter)

        assert _operations(dialog) == {
            "cut": ("Cut", "Cut · step defaults", True),
            "scan_3mm_mdf": (
                "Scan",
                f"Scan · {MDF_3_MM} · MDF · Scan",
                True,
            ),
            "engrave": ("Engrave", "Engrave · step defaults", True),
            "Layer_1": ("No operation", "No operation", True),
        }
        assert _choices(dialog._operation_rows["cut"][1]) == [
            "No operation",
            "Cut",
            "Scan",
            "Engrave",
        ]
        dialog._on_import_clicked(None)
        assert responses[0]["options"].layer_operations == {}

    def test_a_change_goes_in_the_options(self, open_dialog, lab_recipes):
        dialog, responses = open_dialog(NAMED, SvgImporter)

        _set_operation(dialog, "cut", "Engrave")
        _set_operation(dialog, "Layer_1", "Cut")
        _set_operation(dialog, "scan_3mm_mdf", "Cut")

        operations = _operations(dialog)
        assert operations["cut"][:2] == ("Engrave", "Engrave · step defaults")
        assert operations["Layer_1"][:2] == ("Cut", "Cut · step defaults")
        assert operations["scan_3mm_mdf"][:2] == (
            "Cut",
            f"Cut · {MDF_3_MM} · MDF 3 mm · Cut",
        )
        dialog._on_import_clicked(None)
        assert responses[0]["options"].layer_operations == {
            "cut": "engrave",
            "Layer_1": "cut",
            "scan_3mm_mdf": "cut",
        }

        _set_operation(dialog, "cut", "Cut")
        _set_operation(dialog, "scan_3mm_mdf", "Scan")
        _set_operation(dialog, "Layer_1", "No operation")

        assert dialog._get_import_options().layer_operations == {}

    def test_hidden_where_names_do_not_apply(self, open_dialog, lab_recipes):
        """
        One layer for all the source layers: no dropdowns, the rows
        as they were, nothing chosen goes in the options.
        """
        dialog, _ = open_dialog(NAMED, SvgImporter)
        _set_operation(dialog, "cut", "Engrave")

        dialog.layer_per_source_row.set_active(False)
        _iterate_until_idle()

        operations = _operations(dialog)
        assert [visible for _o, _s, visible in operations.values()] == [
            False
        ] * 4
        assert operations["cut"][1] == "Layer with 1 vectors"
        assert dialog._get_import_options().layer_operations == {}

        dialog.layer_per_source_row.set_active(True)
        _iterate_until_idle()

        assert _operations(dialog)["cut"] == (
            "Engrave",
            "Engrave · step defaults",
            True,
        )


class TestNotices:
    def test_by_source_without_layers_or_groups_says_pieces(self, open_dialog):
        dialog, _ = open_dialog(PLATES, DxfImporter)

        assert dialog.import_as_row.get_subtitle() == FALLBACK

        _choose(dialog, "Pieces")

        assert dialog.import_as_row.get_subtitle() == ""

    def test_a_file_with_layers_says_nothing(self, open_dialog):
        dialog, _ = open_dialog(ILLUSTRATOR, SvgImporter)

        assert dialog.import_as_row.get_subtitle() == ""

    def test_what_will_not_be_imported_is_shown(self, open_dialog, tmp_path):
        path = tmp_path / "text.svg"
        path.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="100mm" '
            'height="50mm" viewBox="0 0 100 50"><rect x="10" y="10" '
            'width="20" height="20" fill="none" stroke="#000"/>'
            '<text x="40" y="20">Hello &amp; bye</text></svg>'
        )

        dialog, _ = open_dialog(path, SvgImporter)

        banner = dialog.import_warning_banner
        assert banner.get_revealed()
        assert banner.get_title() == (
            'Text "Hello & bye" is not outlined and was not imported. In '
            "Illustrator: Type > Create Outlines."
        )

    @pytest.mark.parametrize(
        "path, importer, hinted",
        [
            (ILLUSTRATOR, SvgImporter, False),
            (TRACED, DxfImporter, True),
            (PLATES, DxfImporter, False),
        ],
        ids=lambda v: v.name if isinstance(v, Path) else None,
    )
    def test_traced_artwork_is_hinted(
        self, open_dialog, path, importer, hinted
    ):
        dialog, _ = open_dialog(path, importer)

        assert dialog.traced_banner.get_revealed() is hinted
        assert not dialog.import_warning_banner.get_revealed()
        assert dialog.traced_banner.get_title() == (
            "This looks like traced artwork. Exporting SVG from "
            "Illustrator keeps images as images and engraves better."
        )

    def test_the_hint_is_dismissed_and_blocks_nothing(self, open_dialog):
        dialog, responses = open_dialog(TRACED, DxfImporter)
        assert dialog.import_button.get_sensitive()

        dialog.traced_banner.emit("button-clicked")

        assert not dialog.traced_banner.get_revealed()
        _choose(dialog, "Pieces")
        assert not dialog.traced_banner.get_revealed()
        dialog._on_import_clicked(None)
        assert len(responses) == 1


@pytest.fixture
def import_from_dialog(ui_context_initializer, ui_task_mgr):
    """
    Imports a file through the import handler's dialog: opens it,
    lets a choice be made, clicks Import and waits for the import.
    Returns the editor and the dialog.
    """
    ui_context_initializer.machine.set_axis_extents(1400, 900)
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    parent = Adw.Window()
    parent.present()
    parent.item_revealer = MagicMock()
    dialogs = []
    make_dialog = import_handler.ImportDialog

    def open_dialog(**kwargs):
        dialogs.append(make_dialog(**kwargs))
        return dialogs[-1]

    def import_(path, importer, choose=None):
        with patch.object(
            import_handler, "ImportDialog", side_effect=open_dialog
        ):
            import_handler._start_interactive_import(
                parent, editor, path, importer.mime_types[0]
            )
        dialog = dialogs[-1]
        _wait_for_preview(dialog)
        if choose is not None:
            choose(dialog)
            _wait_for_preview(dialog)
        dialog.import_button.emit("clicked")
        _iterate_until_idle()
        return dialog

    yield editor, import_

    for dialog in dialogs:
        dialog.force_close()
    parent.destroy()
    _iterate_until_idle()
    editor.cleanup()


def _vectors_and_images(workpieces):
    """The workpieces split into vector ones and image ones."""
    images = [
        wp
        for wp in workpieces
        if isinstance(wp.source_segment.vectorization_spec, TraceSpec)
    ]
    return [wp for wp in workpieces if wp not in images], images


def _contours(wp) -> int:
    return len(wp.boundaries.split_into_contours())


class TestImportedFromTheDialog:
    def test_by_source_is_one_undo_step(self, import_from_dialog):
        """
        The Illustrator file by default: its layers Cut and Engrave as
        SwiftCut layers, Engrave first, in the place of the blank Layer
        1; Engrave's groups one piece each, its PNG an image workpiece;
        everything in one undo step.
        """
        editor, import_ = import_from_dialog
        doc = editor.doc
        layers = list(doc.layers)
        history = editor.history_manager
        entries = len(history.undo_stack)

        import_(ILLUSTRATOR, SvgImporter)

        new_layers = doc.layers
        assert [layer.name for layer in new_layers] == ["Engrave", "Cut"]
        engrave, cut = new_layers
        (outline,) = cut.all_workpieces
        groups, (image,) = _vectors_and_images(engrave.all_workpieces)
        assert _contours(outline) == 1
        assert sorted(_contours(wp) for wp in groups) == [3, 3]
        assert image.source_layer == "Engrave"
        assert len(history.undo_stack) == entries + 1

        history.undo()

        assert doc.layers == layers
        assert doc.all_workpieces == []

    def test_a_flat_cad_file_comes_in_as_pieces(self, import_from_dialog):
        """
        cad_plate.dxf: two plates, each outline with its holes, on the
        current layer as Pieces puts them; no layer "0".
        """
        editor, import_ = import_from_dialog
        layers = list(editor.doc.layers)
        before = set(editor.doc.all_workpieces)

        dialog = import_(PLATES, DxfImporter)

        added = [wp for wp in editor.doc.all_workpieces if wp not in before]
        assert dialog.import_as_row.get_subtitle() == FALLBACK
        assert editor.doc.layers == layers
        assert {wp.layer for wp in added} == {editor.doc.active_layer}
        assert sorted(_contours(wp) for wp in added) == [4, 5]
        assert sorted(wp.size for wp in added) == [
            pytest.approx((80, 50)),
            pytest.approx((100, 60)),
        ]

    def test_single_is_one_shape_per_layer(self, import_from_dialog):
        """As before, plus the kept image."""
        editor, import_ = import_from_dialog

        import_(
            ILLUSTRATOR,
            SvgImporter,
            lambda dialog: _choose(dialog, "Single shape"),
        )

        vectors, images = _vectors_and_images(editor.doc.all_workpieces)
        assert sorted(wp.source_segment.layer_id for wp in vectors) == [
            "Cut",
            "Engrave",
        ]
        assert sorted(_contours(wp) for wp in vectors) == [1, 6]
        assert len(images) == 1

    def test_individual_is_one_shape_per_path(self, import_from_dialog):
        editor, import_ = import_from_dialog

        import_(
            ILLUSTRATOR,
            SvgImporter,
            lambda dialog: _choose(dialog, "Individual shapes"),
        )

        vectors, images = _vectors_and_images(editor.doc.all_workpieces)
        assert len(vectors) == 7
        assert len(images) == 1

    def test_interior_details_go_to_an_engrave_layer(self, import_from_dialog):
        """The traced DXF as Pieces: the dots on an engrave layer."""
        editor, import_ = import_from_dialog
        layers = list(editor.doc.layers)

        def choose(dialog):
            _choose(dialog, "Pieces")
            dialog.interior_row.set_active(True)

        import_(TRACED, DxfImporter, choose)

        (engrave,) = editor.doc.layers[len(layers) :]
        assert engrave.name == "illustrator_traced engrave"
        (dots,) = engrave.all_workpieces
        assert _contours(dots) == 120
        (step,) = engrave.workflow.steps
        assert type(step).__name__ == "EngraveStep"


@pytest.fixture
def win(ui_context_initializer, request):
    """The main window."""

    class TestApp(Adw.Application):
        def do_activate(self):
            self.win = MainWindow(application=self)
            self.win.set_default_size(1280, 800)

    test_name = request.node.name.replace("_", "-")
    app = TestApp(application_id=f"org.swiftcut.swiftcut.test.{test_name}")
    app.register(None)
    app.activate()
    window = app.win
    window.present()
    _iterate(0.5)

    yield window

    window.doc_editor.cleanup()
    # The document has unsaved changes: closing would leave an Unsaved
    # Changes dialog open for the tests after this one.
    window.destroy()
    app.quit()
    _iterate()


def _import(win, path, split_paths):
    """Imports onto the current layer; returns the added workpieces."""
    doc = win.doc_editor.doc
    before = {wp.uid for wp in doc.all_workpieces}
    win.doc_editor.file.load_file_from_path(
        path,
        None,
        PassthroughSpec(layer_import_mode=LayerImportMode.FLATTEN),
        split_paths=split_paths,
    )
    _iterate_until_idle()
    return [wp for wp in doc.all_workpieces if wp.uid not in before]


class TestSelectedOnceImported:
    def test_individual_shapes_are_selected(self, win, tmp_path):
        pieces = _import(win, _paths_dxf(tmp_path / "paths.dxf"), True)

        assert len(pieces) == 3
        assert set(win.surface.get_selected_items()) == set(pieces)

    def test_a_single_shape_import_leaves_the_selection(self, win, tmp_path):
        path = _paths_dxf(tmp_path / "paths.dxf")
        (first,) = _import(win, path, False)
        win.surface.select_items([first])
        _iterate()

        assert len(_import(win, path, False)) == 1

        assert list(win.surface.get_selected_items()) == [first]

    def test_nothing_is_selected_on_a_hidden_layer(self, win, tmp_path):
        win.doc_editor.doc.active_layer.set_visible(False)
        _iterate()

        pieces = _import(win, _paths_dxf(tmp_path / "paths.dxf"), True)

        assert len(pieces) == 3
        assert list(win.surface.get_selected_items()) == []


def _image_svg(path: Path, transform: str) -> Path:
    """A frame, and a PNG placed in it under a transform."""
    grey = (pyvips.Image.black(40, 20) + 128).cast("uchar")
    png = base64.b64encode(grey.pngsave_buffer()).decode()
    path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="100mm" '
        'height="100mm" viewBox="0 0 100 100"><g id="L">'
        '<rect x="0" y="0" width="100" height="100" fill="none" '
        'stroke="#000"/><image id="Photo" x="20" y="30" width="60" '
        f'height="30" transform="{transform}" '
        f'href="data:image/png;base64,{png}"/></g></svg>'
    )
    return path


@pytest.mark.parametrize(
    "transform, warned",
    [
        ("rotate(30 50 45)", True),
        ("scale(-1 1) translate(-100 0)", True),
        ("translate(5 5)", False),
    ],
)
def test_an_image_that_will_be_skipped_is_said(
    open_dialog, tmp_path, transform, warned
):
    dialog, _ = open_dialog(
        _image_svg(tmp_path / "photo.svg", transform), SvgImporter
    )

    banner = dialog.import_warning_banner
    assert banner.get_revealed() is warned
    if warned:
        assert banner.get_title() == (
            'Image "Photo" is rotated, skewed or flipped and was not imported.'
        )


RESPONSIVE = FIXTURES / "illustrator_responsive.svg"
ARTBOARD = FIXTURES / "illustrator_artboard.svg"
PLAIN_PX = FIXTURES / "plain_px.svg"
INKSCAPE_MM = FIXTURES / "inkscape_mm.svg"
UNITS = ["Auto (72 per inch, Illustrator)", "72 per inch", "96 per inch"]


def _units(dialog, label):
    """Selects a source units choice and waits for the preview."""
    dialog.units_row.set_selected(_choices(dialog.units_row).index(label))
    _wait_for_preview(dialog)


class TestSourceUnits:
    """
    "Source units", for a file without physical units: Auto (what the
    file is read at, and why), 72 or 96 per inch, with the size of
    what will be imported. Every dialog starts on Auto.
    """

    def test_an_illustrator_file_is_auto_at_72(self, open_dialog):
        dialog, responses = open_dialog(RESPONSIVE, SvgImporter)
        _wait_for_preview(dialog)

        row = dialog.units_row
        assert row.get_visible() and dialog._mode_group.get_visible()
        assert row.get_title() == "Source units"
        assert _choices(row) == UNITS
        assert row.get_selected() == 0
        assert row.get_subtitle() == "100.0 × 50.0 mm"
        assert not any(
            isinstance(widget, Gtk.SpinButton)
            for widget in _descendants(dialog._mode_group)
        )
        dialog._on_import_clicked(None)
        (response,) = responses
        assert response["spec"].ppi is None

    def test_96_per_inch_changes_the_size_and_the_spec(self, open_dialog):
        dialog, responses = open_dialog(RESPONSIVE, SvgImporter)

        _units(dialog, "96 per inch")

        assert dialog.units_row.get_subtitle() == "75.0 × 37.5 mm"
        frame = dialog._preview_result.parse_result.world_frame_of_reference
        assert frame[2:] == pytest.approx((75, 37.5), abs=0.05)
        dialog._on_import_clicked(None)
        (response,) = responses
        assert response["spec"].ppi == 96.0
        dialog.use_vectors_switch.set_active(False)
        spec = dialog._get_current_spec()
        assert isinstance(spec, TraceSpec) and spec.ppi == 96.0

    def test_each_dialog_starts_on_auto(self, open_dialog):
        first, _ = open_dialog(RESPONSIVE, SvgImporter)
        _units(first, "96 per inch")

        second, _ = open_dialog(RESPONSIVE, SvgImporter)

        assert second.units_row.get_selected() == 0
        assert second._get_current_spec().ppi is None

    def test_the_size_is_what_is_imported_not_the_page(self, open_dialog):
        """An A4 artboard (210 x 297 mm) holding a 100 x 50 mm outline."""
        dialog, _ = open_dialog(ARTBOARD, SvgImporter)
        _wait_for_preview(dialog)

        row = dialog.units_row
        assert row.get_subtitle() == "100.0 × 50.0 mm"
        _units(dialog, "96 per inch")
        assert row.get_subtitle() == "75.0 × 37.5 mm"

    def test_a_plain_file_is_auto_at_96(self, open_dialog):
        dialog, _ = open_dialog(PLAIN_PX, SvgImporter)
        _wait_for_preview(dialog)

        row = dialog.units_row
        assert _choices(row)[0] == "Auto (96 per inch)"
        assert row.get_subtitle() == "100.0 × 50.0 mm"
        _units(dialog, "72 per inch")
        assert row.get_subtitle() == "133.3 × 66.7 mm"

    def test_a_file_in_millimetres_is_not_asked(self, open_dialog):
        dialog, _ = open_dialog(INKSCAPE_MM, SvgImporter)

        assert not dialog.units_row.get_visible()

    @pytest.mark.parametrize(
        "ppi, label",
        [
            (None, UNITS[0]),
            (72.0, "72 per inch"),
            (96.0, "96 per inch"),
            (150.0, "150 per inch"),
        ],
    )
    def test_a_reimport_keeps_its_units(self, open_dialog, ppi, label):
        source = SourceAsset(
            source_file=RESPONSIVE,
            original_data=RESPONSIVE.read_bytes(),
            renderer=SVG_RENDERER,
        )

        dialog, responses = open_dialog(
            RESPONSIVE, SvgImporter, source, PassthroughSpec(ppi=ppi)
        )

        row = dialog.units_row
        assert _choices(row)[row.get_selected()] == label
        dialog._on_import_clicked(None)
        (response,) = responses
        assert response["spec"].ppi == ppi

    @pytest.mark.parametrize(
        "vectors", [True, False], ids=["vectors", "traced"]
    )
    def test_an_illustrator_file_comes_in_at_its_size(
        self, import_from_dialog, vectors
    ):
        """
        By default (By source), and traced (Use Original Vectors off):
        the same 100 x 50 mm.
        """
        editor, import_ = import_from_dialog
        before = set(editor.doc.all_workpieces)

        def trace(dialog):
            dialog.use_vectors_switch.set_active(False)

        import_(RESPONSIVE, SvgImporter, None if vectors else trace)

        (wp,) = [w for w in editor.doc.all_workpieces if w not in before]
        assert wp.size == pytest.approx((100, 50), abs=0.05)


class TestThePreviewReadsTheDialogOnTheMainThread:
    def test_the_spec_is_read_from_the_widgets_on_the_main_thread(
        self, open_dialog, tmp_path
    ):
        """
        The preview runs as a task, but the switches and rows it is
        made from are GTK widgets: they are read before it is queued.
        """
        dialog, _responses = open_dialog(
            _two_rects_svg(tmp_path / "rects.svg"), SvgImporter
        )
        read_on = []
        read = dialog._get_current_spec

        def recording_read():
            read_on.append(threading.current_thread())
            return read()

        dialog._get_current_spec = recording_read
        dialog._schedule_preview_update()
        _wait_for_preview(dialog)

        assert read_on
        assert all(t is threading.main_thread() for t in read_on)


class TestTheLayerSourceIsRemembered:
    """The Layer Source starts from the last one picked by hand."""

    def test_a_first_import_goes_by_the_file(
        self, open_dialog, ui_context_initializer, tmp_path
    ):
        """Nothing picked yet: one layer, two colors starts on Colors."""
        ctx = ui_context_initializer
        assert ctx.config.import_layer_source is None
        dialog, _ = open_dialog(
            _layer_svg(tmp_path / "one.svg", 1), SvgImporter
        )

        _choose(dialog, "Pieces")

        assert dialog.layer_source_row.get_selected() == 1  # Colors
        assert ctx.config.import_layer_source is None  # not a pick

    def test_the_next_import_starts_from_the_pick(
        self, open_dialog, ui_context_initializer, tmp_path
    ):
        ctx = ui_context_initializer
        first, _ = open_dialog(
            _layer_svg(tmp_path / "two.svg", 2), SvgImporter
        )
        _choose(first, "Pieces")
        first.layer_source_row.set_selected(1)  # picked by hand
        _iterate_until_idle()
        assert ctx.config.import_layer_source is LayerSource.COLORS

        second, _ = open_dialog(
            _layer_svg(tmp_path / "again.svg", 2), SvgImporter
        )
        _choose(second, "Pieces")

        assert second.layer_source_row.get_selected() == 1  # Colors

    def test_a_remembered_choice_wins_over_the_color_default(
        self, open_dialog, ui_context_initializer, tmp_path
    ):
        """One layer, two colors would start on Colors: not now."""
        ctx = ui_context_initializer
        ctx.config.set_import_layer_source(LayerSource.SVG_LAYERS)
        dialog, _ = open_dialog(
            _layer_svg(tmp_path / "one.svg", 1), SvgImporter
        )

        _choose(dialog, "Pieces")

        assert dialog.layer_source_row.get_selected() == 0  # SVG Layers

    def test_the_pick_is_the_one_the_file_is_read_by(
        self, open_dialog, ui_context_initializer, tmp_path
    ):
        ctx = ui_context_initializer
        ctx.config.set_import_layer_source(LayerSource.COLORS)
        dialog, _ = open_dialog(
            _layer_svg(tmp_path / "two.svg", 2), SvgImporter
        )
        _choose(dialog, "Pieces")

        spec = dialog._get_current_spec()

        assert spec.layer_source is LayerSource.COLORS
        assert _listed_layers(dialog) == ["#0000ff", "#ff0000"]


class TestAColorRuleKeepsItsLayer:
    def test_the_spec_names_the_colors_of_the_file_with_a_rule(
        self, open_dialog, ui_context_initializer, tmp_path
    ):
        """A shape with a fill of such a color is on its layer too."""
        rules = ui_context_initializer.color_preset_mgr
        for color in ("#ff0000", "#123456"):
            rules.add_preset(ColorPreset(color, "EngraveStep"))
        try:
            dialog, _ = open_dialog(
                _layer_svg(tmp_path / "two.svg", 2), SvgImporter
            )
            _choose(dialog, "Pieces")

            spec = dialog._get_current_spec()
        finally:
            for color in ("#ff0000", "#123456"):
                rules.delete_preset(color)

        assert spec.layer_source is LayerSource.COLORS
        assert spec.fill_layers == ["#ff0000"]


class TestAFileThatCannotBeRead:
    """
    A damaged file ends in one calm message, the spinner stops, Import
    is off, and the parser's own text is only a tooltip.
    """

    @pytest.mark.parametrize(
        "name, content, importer",
        [
            (
                "broken.svg",
                b"<svg xmlns='http://www.w3.org/2000/svg'>\n<g",
                SvgImporter,
            ),
            ("empty.dxf", b"", DxfImporter),
        ],
        ids=["svg", "dxf"],
    )
    def test_calm_message_and_no_spinner(
        self, open_dialog, tmp_path, name, content, importer
    ):
        path = tmp_path / name
        path.write_bytes(content)
        dialog, _responses = open_dialog(path, importer)
        _iterate(0.5)
        assert not dialog.status_spinner.get_spinning()
        assert not dialog.import_button.get_sensitive()
        banner = dialog.error_banner
        assert banner.get_revealed()
        assert "could not be read" in banner.get_title()
        for technical in ("XML", "Parse", "DXFStructureError", "EOF"):
            assert technical not in banner.get_title()
        assert banner.get_tooltip_text()
        assert not dialog.warning_banner.get_revealed()


class TestTheOptionsThatApply:
    def test_trace_settings_are_hidden_while_importing_vectors(
        self, open_dialog, tmp_path
    ):
        dialog, _responses = open_dialog(
            _two_rects_svg(tmp_path / "two.svg"), SvgImporter
        )
        assert dialog.use_vectors_switch.get_active()
        assert not dialog.trace_group.get_visible()
        dialog.use_vectors_switch.set_active(False)
        assert dialog.trace_group.get_visible()


def _shown_choice(row: Adw.ComboRow) -> Gtk.Label:
    """The label beside the row's title that shows its choice."""
    text = row.get_selected_item().get_string()
    return next(
        widget
        for widget in _descendants(row)
        if isinstance(widget, Gtk.Label)
        and widget.get_label() == text
        and widget.get_ancestor(Gtk.Popover) is None
    )


class TestTheChoicesAreNotCut:
    def test_a_long_subtitle_does_not_cut_any_choice(self, win):
        """
        Beside a subtitle as long as the fallback's, every choice of
        the rows shows in full; the subtitle wraps instead. The
        playtest's file, from the main window as an import opens it:
        its color layers make the page scroll and the rows narrower.
        """
        dialog = ImportDialog(
            parent=win,
            editor=win.doc_editor,
            file_path=MULTICOLOR,
            mime_type=SvgImporter.mime_types[0],
            features=SvgImporter.features,
        )
        dialog.present(win)
        _wait_for_preview(dialog)
        assert dialog.import_as_row.get_subtitle() == FALLBACK

        cut = []
        for row in (
            dialog.layer_import_mode_row,
            dialog.layer_source_row,
            dialog.import_as_row,
        ):
            for index in range(row.get_model().get_n_items()):
                row.set_selected(index)
                _wait_for_preview(dialog)
                _iterate()
                label = _shown_choice(row)
                assert label.get_mapped()
                if label.get_layout().is_ellipsized():
                    cut.append(label.get_label())
        dialog.force_close()
        _iterate_until_idle()

        assert cut == []
