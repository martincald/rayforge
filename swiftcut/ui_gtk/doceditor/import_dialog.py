import logging
from gettext import gettext as _
from pathlib import Path
from typing import TYPE_CHECKING

import cairo
from blinker import Signal
from gi.repository import Adw, Gdk, GdkPixbuf, GLib, Gtk
from raygeo.geo import Matrix

from ...context import get_context
from ...core.item import DocItem
from ...core.layer import Layer
from ...core.layer_name import CUT, ENGRAVE, SCAN, parse_layer_name
from ...core.source_asset import SourceAsset
from ...core.vectorization_spec import (
    LayerImportMode,
    LayerSource,
    PassthroughSpec,
    TraceSpec,
    VectorizationSpec,
)
from ...core.workpiece import WorkPiece
from ...doceditor.file_cmd import PreviewResult
from ...doceditor.import_materializer import (
    ImportGrouping,
    ImportOptions,
    name_recipe,
    names_apply,
)
from ...image.base_importer import Importer, ImporterFeature
from ...image.geo_renderer import geometry_to_cairo
from ...image.lightburn.importer import LightBurnImporter
from ...image.structures import ImportManifest
from ...image.svg.importer import SvgImporter
from ...image.svg.svgutil import ILLUSTRATOR_PPI, PPI, units_per_inch
from ...shared.units.formatter import format_value
from ..layout import SPACE_CONTROL, SPACE_GROUP
from ..shared.keyboard import is_primary_modifier
from ..shared.slider import create_slider

if TYPE_CHECKING:
    from ...doceditor.editor import DocEditor

logger = logging.getLogger(__name__)

# A fixed, reasonable resolution for generating preview bitmaps.
PREVIEW_RENDER_SIZE_PX = 1024

# The operations a source layer can be given, in the order its
# dropdown lists them.
_OPERATIONS = [None, CUT, SCAN, ENGRAVE]
_OPERATION_LABELS = {
    None: _("No operation"),
    CUT: _("Cut"),
    SCAN: _("Scan"),
    ENGRAVE: _("Engrave"),
}


def _show_choice_in_full(row: Adw.ComboRow):
    """
    The row shows its choice whole: its title and subtitle wrap beside
    it, where the row's own label cut it ("By layers and g..."). The
    popup keeps the row's own items.
    """
    row.set_list_factory(row.get_factory())
    factory = Gtk.SignalListItemFactory()
    factory.connect("setup", _on_choice_setup)
    factory.connect("bind", _on_choice_bind)
    row.set_factory(factory)


def _on_choice_setup(factory, list_item: Gtk.ListItem):
    list_item.set_child(Gtk.Label(xalign=0, valign=Gtk.Align.CENTER))


def _on_choice_bind(factory, list_item: Gtk.ListItem):
    list_item.get_child().set_label(list_item.get_item().get_string())


def _release_when_closed(dialog: "ImportDialog") -> None:
    """The closed dialog lets go of itself, once its handlers ran."""
    dialog._closed = True
    GLib.idle_add(dialog._release)


class ImportDialog(Adw.Dialog):
    """
    A dialog for importing images with live preview of vectorization.

    An Adw.Dialog, presented inside the main window with
    ``present(window)``: it is not a toplevel of its own, so it follows
    the window into and out of full screen, and it is sized to fit
    inside it.
    """

    def __init__(
        self,
        parent: Gtk.Widget,
        editor: "DocEditor",
        file_path: Path,
        mime_type: str,
        features: set[ImporterFeature],
        source_asset: SourceAsset | None = None,
        initial_spec: VectorizationSpec | None = None,
    ):
        super().__init__()
        self.editor = editor
        self.file_path = file_path
        self.mime_type = mime_type
        self.features = features
        self.source_asset = source_asset
        self.response = Signal()

        # Internal state
        self._file_bytes: bytes | None = None
        self._manifest: ImportManifest | None = None
        self._preview_result: PreviewResult | None = None
        self._background_pixbuf: GdkPixbuf.Pixbuf | None = None
        self._in_update = False  # Prevent signal recursion
        self._layer_widgets: dict[Gtk.Switch, str] = {}
        # Each source layer's row, operation dropdown, name and plain
        # subtitle, by layer id.
        self._operation_rows: dict[
            str, tuple[Adw.ActionRow, Gtk.DropDown, str, str]
        ] = {}
        self._layers_expander: Adw.ExpanderRow | None = None
        # What the layer rows held before By source took them over.
        self._saved_layer_rows: tuple[int, int] | None = None
        # What By source is for the file, once a preview has read it.
        self._by_source_grouping: ImportGrouping | None = None
        self._traced_dismissed = False

        self._layer_import_model = Gtk.StringList.new(
            [
                _("Map to Existing"),
                _("New Layers"),
                _("Flatten"),
            ]
        )
        self.layer_import_mode_row = Adw.ComboRow(
            title=_("Layer Import Mode"),
            subtitle=_("How imported layers are mapped to document layers"),
            model=self._layer_import_model,
            selected=0,
        )
        _show_choice_in_full(self.layer_import_mode_row)
        self.layer_import_mode_row.connect(
            "notify::selected", self._schedule_preview_update
        )
        self.layer_import_mode_row.connect(
            "notify::selected", self._update_operation_rows
        )

        remembered = get_context().config.import_layer_source
        self._layer_source_model = Gtk.StringList.new(
            [
                _("SVG Layers"),
                _("Colors"),
            ]
        )
        self.layer_source_row = Adw.ComboRow(
            title=_("Layer Source"),
            subtitle=_("Group imported geometry by SVG layer or by color"),
            model=self._layer_source_model,
            selected=1 if remembered == LayerSource.COLORS else 0,
        )
        _show_choice_in_full(self.layer_source_row)
        self.layer_source_row.connect(
            "notify::selected", self._on_layer_source_changed
        )

        self.set_title(_("Import Image"))
        self.set_content_width(1100)
        self.set_content_height(800)
        self.set_follows_content_size(False)

        key_controller = Gtk.EventControllerKey()
        key_controller.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_controller)

        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_child(main_box)

        # Cancel and Import are the dialog's buttons; no window buttons.
        header_bar = Adw.HeaderBar(
            show_start_title_buttons=False, show_end_title_buttons=False
        )
        main_box.append(header_bar)

        # Banner for errors (e.g. SVG parse errors)
        self.error_banner = Adw.Banner(title="")
        self.error_banner.set_revealed(False)
        main_box.append(self.error_banner)

        # Banner for warnings (e.g. SVG empty content)
        self.warning_banner = Adw.Banner(
            title=_(
                "The file produced no output in direct vector mode. "
                "Files containing text or other non-path elements "
                "should be converted to paths before importing "
                "(e.g., in Inkscape: Path > Object to Path)."
            ),
            button_label=_("Switch to Trace Mode"),
        )
        self.warning_banner.connect(
            "button-clicked", self._on_switch_to_trace_clicked
        )
        self.warning_banner.set_revealed(False)
        main_box.append(self.warning_banner)

        # Banner for what the file has that will not be imported
        # (e.g. text not outlined)
        self.import_warning_banner = Adw.Banner(title="", use_markup=False)
        self.import_warning_banner.set_revealed(False)
        main_box.append(self.import_warning_banner)

        # Banner for a DXF that looks like traced artwork
        self.traced_banner = Adw.Banner(
            title=_(
                "This looks like traced artwork. Exporting SVG from "
                "Illustrator keeps images as images and engraves better."
            ),
            button_label=_("Dismiss"),
        )
        self.traced_banner.connect("button-clicked", self._on_traced_dismissed)
        self.traced_banner.set_revealed(False)
        main_box.append(self.traced_banner)

        content_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, vexpand=True, hexpand=True
        )
        main_box.append(content_box)

        # Header Bar Buttons
        if source_asset:
            self.import_button = Gtk.Button(
                label=_("Re-Import"), css_classes=["suggested-action"]
            )
        else:
            self.import_button = Gtk.Button(
                label=_("Import"), css_classes=["suggested-action"]
            )
        self.import_button.connect("clicked", self._on_import_clicked)
        header_bar.pack_end(self.import_button)

        cancel_button = Gtk.Button(label=_("Cancel"))
        cancel_button.connect("clicked", self._on_cancel_clicked)
        header_bar.pack_start(cancel_button)

        self.status_spinner = Gtk.Spinner(spinning=True)
        header_bar.pack_start(self.status_spinner)

        # Sidebar for Controls
        sidebar = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            width_request=500,
            hexpand=False,
            margin_top=SPACE_GROUP,
            margin_bottom=SPACE_GROUP,
            margin_start=SPACE_GROUP,
            margin_end=SPACE_CONTROL,
        )
        content_box.append(sidebar)

        preferences_page = Adw.PreferencesPage()
        sidebar.append(preferences_page)

        # Import Mode Group (for files with multiple import options)
        mode_group = Adw.PreferencesGroup(title=_("Import Mode"))
        preferences_page.add(mode_group)

        self.use_vectors_switch = Adw.SwitchRow(
            title=_("Use Original Vectors"),
            subtitle=_("Import vector data directly"),
            active=True,
        )
        self.use_vectors_switch.connect(
            "notify::active", self._on_import_mode_toggled
        )
        mode_group.add(self.use_vectors_switch)

        # The units per inch each item of the row stands for, which size
        # a file without physical units; None is Auto, the file's own
        # (units_per_inch).
        self._units_choices: list[float | None] = [None, ILLUSTRATOR_PPI, PPI]
        self.units_row = Adw.ComboRow(
            title=_("Source units"), model=Gtk.StringList.new([])
        )
        _show_choice_in_full(self.units_row)
        self.units_row.connect("notify::selected", self._on_units_changed)
        self.units_row.set_visible(False)
        mode_group.add(self.units_row)

        # Show this group if the importer supports both vector and trace,
        # or if the source units are relevant (detected later from
        # manifest)
        can_trace = ImporterFeature.BITMAP_TRACING in self.features
        can_vector = ImporterFeature.DIRECT_VECTOR in self.features
        self._mode_group = mode_group
        self._mode_visible = can_trace and can_vector
        mode_group.set_visible(self._mode_visible)

        # How the content becomes workpieces: direct vector imports
        # only. A file with structure (layers, groups) offers four
        # groupings, By source every time; any other file Single shape
        # or Individual shapes, Single every time.
        importer_cls = editor.file.get_importer_info(file_path, mime_type)[0]
        structured = (
            importer_cls is not None
            and importer_cls.build_tree is not Importer.build_tree
        )
        # A LightBurn layer brings its own settings, not its name's.
        self._layers_carry_settings = importer_cls is not None and (
            issubclass(importer_cls, LightBurnImporter)
        )
        if structured:
            self._groupings = [
                ImportGrouping.BY_SOURCE,
                ImportGrouping.PIECES,
                ImportGrouping.INDIVIDUAL,
                ImportGrouping.SINGLE,
            ]
        else:
            self._groupings = [
                ImportGrouping.SINGLE,
                ImportGrouping.INDIVIDUAL,
            ]
        labels = {
            ImportGrouping.BY_SOURCE: _("By layers and groups"),
            ImportGrouping.PIECES: _("Pieces"),
            ImportGrouping.INDIVIDUAL: _("Individual shapes"),
            ImportGrouping.SINGLE: _("Single shape"),
        }
        self.import_as_group = Adw.PreferencesGroup()
        preferences_page.add(self.import_as_group)
        self.import_as_row = Adw.ComboRow(
            title=_("Import as"),
            model=Gtk.StringList.new([labels[g] for g in self._groupings]),
            selected=0,
        )
        _show_choice_in_full(self.import_as_row)
        self.import_as_row.connect(
            "notify::selected", self._on_import_as_changed
        )
        self.import_as_group.add(self.import_as_row)

        self.interior_row = Adw.SwitchRow(
            title=_("Put interior details on their own layer (engrave)"),
            active=False,
            visible=structured,
        )
        self.import_as_group.add(self.interior_row)
        self.keep_images_row = Adw.SwitchRow(
            title=_("Keep images as rasters"),
            active=True,
            visible=structured
            and importer_cls is not None
            and issubclass(importer_cls, SvgImporter),
        )
        self.import_as_group.add(self.keep_images_row)
        self.layer_per_source_row = Adw.SwitchRow(
            title=_("Create a SwiftCut layer per source layer"),
            active=True,
            visible=structured,
        )
        self.layer_per_source_row.connect(
            "notify::active", self._on_layer_per_source_toggled
        )
        self.import_as_group.add(self.layer_per_source_row)

        # Layers Group (Dynamic)
        self.layers_group = Adw.PreferencesGroup(title=_("Layers"))
        self.layers_group.set_visible(False)
        preferences_page.add(self.layers_group)
        self.layers_group.add(self.layer_source_row)

        # Trace Settings Group
        self.trace_group = Adw.PreferencesGroup(title=_("Trace Settings"))
        preferences_page.add(self.trace_group)
        self.trace_group.set_visible(can_trace)

        # Import Whole Image
        self.import_whole_image_switch = Adw.SwitchRow(
            title=_("Import Whole Image"),
            subtitle=_("Import the entire image without tracing"),
            active=True,
        )
        self.import_whole_image_switch.connect(
            "notify::active", self._on_import_whole_image_toggled
        )
        self.trace_group.add(self.import_whole_image_switch)

        # Auto Threshold
        self.auto_threshold_switch = Adw.SwitchRow(
            title=_("Auto Threshold"),
            subtitle=_("Automatically determine the trace threshold"),
            active=True,
        )
        self.auto_threshold_switch.connect(
            "notify::active", self._on_auto_threshold_toggled
        )
        self.trace_group.add(self.auto_threshold_switch)

        # Manual Threshold Slider
        self.threshold_adjustment = Gtk.Adjustment.new(
            0.5, 0.0, 1.0, 0.01, 0.1, 0
        )
        self.threshold_scale = create_slider(
            adjustment=self.threshold_adjustment,
            digits=2,
            on_value_changed=self._schedule_preview_update,
        )
        self.threshold_row = Adw.ActionRow(
            title=_("Threshold"),
            subtitle=_("Trace objects darker than this value"),
        )
        self.threshold_row.add_suffix(self.threshold_scale)
        self.threshold_row.set_sensitive(False)
        self.trace_group.add(self.threshold_row)

        # Invert
        self.invert_switch = Adw.SwitchRow(
            title=_("Invert"),
            subtitle=_("Trace light objects on a dark background"),
        )
        self.invert_switch.connect(
            "notify::active", self._schedule_preview_update
        )
        self.trace_group.add(self.invert_switch)

        # Preview Area
        preview_frame = Gtk.Frame(
            vexpand=True,
            hexpand=True,
            margin_top=SPACE_GROUP,
            margin_bottom=SPACE_GROUP,
            margin_start=SPACE_CONTROL,
            margin_end=SPACE_GROUP,
        )
        preview_frame.add_css_class("card")
        content_box.append(preview_frame)

        self.preview_area = Gtk.DrawingArea(
            vexpand=True,
            hexpand=True,
            css_classes=["view"],
        )
        self.preview_area.set_draw_func(self._on_draw_preview)
        preview_frame.set_child(self.preview_area)

        # Once closed, the dialog lets go of itself (see _release). A
        # plain function, not a bound method: a handler on the dialog's
        # own signal holding the dialog would be one more cycle.
        self._closed = False
        self.connect("closed", _release_when_closed)

        # Initial Load & State
        self._scan_failed = False
        self._load_initial_data()
        if initial_spec:
            self._apply_spec_to_widgets(initial_spec)
        else:
            self._on_import_mode_toggled(self.use_vectors_switch)
            self._on_import_whole_image_toggled(
                self.import_whole_image_switch, None
            )

    def _on_import_mode_toggled(self, switch, *args):
        is_direct_import = (
            ImporterFeature.DIRECT_VECTOR in self.features
            and switch.get_active()
        )
        # Not shown at all while importing vectors: faded settings that
        # do nothing look like they can be set.
        self.trace_group.set_visible(
            ImporterFeature.BITMAP_TRACING in self.features
            and not is_direct_import
        )
        self.layers_group.set_sensitive(is_direct_import)
        self.import_as_group.set_visible(
            is_direct_import and self.source_asset is None
        )
        self._update_import_as_rows()
        self._sync_layer_rows()
        self._update_operation_rows()
        self.warning_banner.set_revealed(False)
        self._schedule_preview_update()

    def _chosen_grouping(self) -> ImportGrouping:
        return self._groupings[self.import_as_row.get_selected()]

    def _grouping(self) -> ImportGrouping:
        """
        The grouping the import gets: the chosen one, except that By
        source of a file without layers or groups is Pieces.
        """
        grouping = self._chosen_grouping()
        if grouping is ImportGrouping.BY_SOURCE and (
            self._by_source_grouping is ImportGrouping.PIECES
        ):
            return ImportGrouping.PIECES
        return grouping

    def _is_by_source(self) -> bool:
        return (
            self.import_as_group.get_visible()
            and self._grouping() is ImportGrouping.BY_SOURCE
        )

    def _on_import_as_changed(self, row, *args):
        self._update_import_as_rows()
        self._sync_layer_rows()
        self._schedule_preview_update()

    def _on_layer_per_source_toggled(self, switch, *args):
        self._sync_layer_rows()
        self._schedule_preview_update()

    def _update_import_as_rows(self):
        """
        Makes the options of "Import as" sensitive where they apply,
        and says when By source falls back to Pieces for the file.
        """
        grouping = self._grouping()
        self.interior_row.set_sensitive(
            grouping in (ImportGrouping.PIECES, ImportGrouping.BY_SOURCE)
        )
        self.layer_per_source_row.set_sensitive(
            grouping is ImportGrouping.BY_SOURCE
        )
        falls_back = grouping is not self._chosen_grouping()
        self.import_as_row.set_subtitle(
            _("No layers or groups in this file; grouping by pieces")
            if falls_back
            else ""
        )

    def _sync_layer_rows(self) -> bool:
        """
        By source reads the file's own layers, each onto a layer of its
        own or all onto the current one: the layer rows show that, and
        are locked. Leaving By source (or By source becoming Pieces)
        gives them back what they held. Returns whether they changed.
        """
        rows = (
            self.layer_source_row.get_selected(),
            self.layer_import_mode_row.get_selected(),
        )
        by_source = self._is_by_source()
        if by_source and self._saved_layer_rows is None:
            self._saved_layer_rows = (
                self.layer_source_row.get_selected(),
                self.layer_import_mode_row.get_selected(),
            )
        elif not by_source and self._saved_layer_rows is not None:
            source, mode = self._saved_layer_rows
            self._saved_layer_rows = None
            self._set_layer_rows(source, mode)
        if by_source:
            per_layer = self.layer_per_source_row.get_active()
            self._set_layer_rows(0, 1 if per_layer else 2)
        self.layer_source_row.set_sensitive(not by_source)
        self.layer_import_mode_row.set_sensitive(not by_source)
        # A locked row says why, instead of only being grey.
        locked = _("Set by Import as: By layers and groups")
        self.layer_source_row.set_subtitle(
            locked
            if by_source
            else _("Group imported geometry by SVG layer or by color")
        )
        self.layer_import_mode_row.set_subtitle(
            locked
            if by_source
            else _("How imported layers are mapped to document layers")
        )
        return rows != (
            self.layer_source_row.get_selected(),
            self.layer_import_mode_row.get_selected(),
        )

    def _set_layer_rows(self, source: int, mode: int):
        """Selects a layer source and a layer import mode."""
        in_update, self._in_update = self._in_update, True
        try:
            self.layer_source_row.set_selected(source)
            self.layer_import_mode_row.set_selected(mode)
        finally:
            self._in_update = in_update

    def _on_traced_dismissed(self, banner):
        self._traced_dismissed = True
        banner.set_revealed(False)

    def _on_switch_to_trace_clicked(self, banner):
        self.use_vectors_switch.set_active(False)

    def _on_auto_threshold_toggled(self, switch, _pspec):
        is_auto = switch.get_active()
        self.threshold_row.set_sensitive(not is_auto)
        self._schedule_preview_update()

    def _on_import_whole_image_toggled(self, switch, _pspec):
        is_whole_image = switch.get_active()
        self.auto_threshold_switch.set_sensitive(not is_whole_image)
        self.threshold_row.set_sensitive(
            not is_whole_image and not self.auto_threshold_switch.get_active()
        )
        self.invert_switch.set_sensitive(not is_whole_image)
        self._schedule_preview_update()

    def _on_units_changed(self, row, *args):
        self._schedule_preview_update()

    def _fill_units_row(self):
        """
        The "Source units" choices: Auto, naming what it reads in the
        file, then each fixed number of units per inch.
        """
        auto = units_per_inch(self._file_bytes or b"")
        if auto == ILLUSTRATOR_PPI:
            auto_label = _("Auto ({ppi:g} per inch, Illustrator)")
        else:
            auto_label = _("Auto ({ppi:g} per inch)")
        labels = [auto_label.format(ppi=auto)] + [
            _("{ppi:g} per inch").format(ppi=ppi)
            for ppi in self._units_choices[1:]
        ]
        in_update, self._in_update = self._in_update, True
        try:
            self.units_row.set_model(Gtk.StringList.new(labels))
            self.units_row.set_selected(0)
        finally:
            self._in_update = in_update

    def _chosen_ppi(self) -> float | None:
        """The chosen source units per inch; None is Auto."""
        index = self.units_row.get_selected()
        if index < len(self._units_choices):
            return self._units_choices[index]
        return None

    def _update_units_subtitle(self):
        """
        Shows the size in mm of what the preview says will be imported,
        at the chosen source units.
        """
        result = self._preview_result
        size = result.size_mm if result else None
        self.units_row.set_subtitle(
            _("{width:.1f} × {height:.1f} mm").format(
                width=size[0], height=size[1]
            )
            if size
            else ""
        )

    def _load_initial_data(self):
        try:
            if self.source_asset:
                self._file_bytes = self.source_asset.original_data
            else:
                self._file_bytes = self.file_path.read_bytes()
            # Use the new generic scan method
            self._manifest = self.editor.file.scan_import_file(
                self._file_bytes, self.file_path, self.mime_type
            )
            # Log any warnings from the scan
            if self._manifest and self._manifest.warnings:
                for warning in self._manifest.warnings:
                    logger.warning(
                        f"Scan warning for {self.file_path.name}: {warning}"
                    )
            # Display any errors from the scan
            if self._manifest and self._manifest.errors:
                # One calm message; the parser's own text is a tooltip
                # and in the log.
                self._scan_failed = True
                self.error_banner.set_title(
                    _(
                        "This file could not be read. It may be damaged or "
                        "not a valid {kind} file. Close this window and "
                        "choose another file."
                    ).format(
                        kind=self.file_path.suffix.lstrip(".").upper()
                        or _("image")
                    )
                )
                self.error_banner.set_tooltip_text(
                    "\n".join(self._manifest.errors)
                )
                self.error_banner.set_revealed(True)
                self.status_spinner.stop()
                self.import_button.set_sensitive(False)
                for error in self._manifest.errors:
                    logger.error(
                        f"Scan error for {self.file_path.name}: {error}"
                    )
            self._populate_layers_ui()
            # Default to color grouping when the file has distinct colors
            # but no useful layer structure (no layers, or a single generic
            # layer wrapping everything). Also default to it when the user
            # has defined color rules, since those only take effect with a
            # color source. Only until a source has been picked by hand:
            # a remembered choice always wins.
            if (
                self._manifest
                and self._manifest.color_layers
                and get_context().config.import_layer_source is None
                and self.layer_source_row.get_selected() == 0
                and (
                    len(self._manifest.layers) <= 1
                    or self._color_rules_exist()
                )
            ):
                self._in_update = True
                try:
                    self.layer_source_row.set_selected(1)
                finally:
                    self._in_update = False
                self._populate_layers_ui()
            self._fill_units_row()
            if self._manifest and self._manifest.is_unitless:
                self.units_row.set_visible(True)
                if not self._mode_visible:
                    self._mode_visible = True
                    self._mode_group.set_visible(True)
        except (AttributeError, KeyError, TypeError):
            logger.exception(f"Failed to read import file {self.file_path}")
            self.close()

    def _on_layer_source_changed(self, combo, *args):
        self._populate_layers_ui()
        self._schedule_preview_update()
        if not self._in_update:
            get_context().config.set_import_layer_source(
                self._get_layer_source()
            )

    @staticmethod
    def _color_rules_exist() -> bool:
        """Returns True if the user has defined any color rules."""
        try:
            return bool(get_context().color_preset_mgr.all_presets())
        except OSError:
            return False

    def _colors_with_a_rule(self) -> list[str]:
        """The file's colors that a color rule gives an operation."""
        if not self._manifest or not self._color_rules_exist():
            return []
        rules = get_context().color_preset_mgr
        return [
            layer.id
            for layer in self._manifest.color_layers
            if rules.get_preset(layer.id) is not None
        ]

    def _get_layer_source(self) -> LayerSource:
        idx = self.layer_source_row.get_selected()
        return LayerSource.COLORS if idx == 1 else LayerSource.SVG_LAYERS

    @staticmethod
    def _draw_color_swatch(
        area: Gtk.DrawingArea,
        ctx: cairo.Context,
        width: int,
        height: int,
        rgb: tuple[float, float, float] | None,
    ):
        if rgb is None:
            return
        ctx.set_source_rgb(*rgb)
        ctx.rectangle(0, 0, width, height)
        ctx.fill()

    def _make_color_swatch(
        self, rgb: tuple[float, float, float] | None
    ) -> Gtk.DrawingArea:
        area = Gtk.DrawingArea()
        area.set_content_width(18)
        area.set_content_height(18)
        area.set_valign(Gtk.Align.CENTER)
        area.add_css_class("sc-swatch")
        area.set_draw_func(self._draw_color_swatch, rgb)
        return area

    def _populate_layers_ui(self):
        if not self._manifest:
            return

        if self._layers_expander is not None:
            # The mode row outlives the expander: it must be free to join
            # the next one (a row with a parent cannot be added again).
            if self.layer_import_mode_row.get_parent() is not None:
                self._layers_expander.remove(self.layer_import_mode_row)
            self.layers_group.remove(self._layers_expander)
            self._layers_expander = None

        self._layer_widgets.clear()
        self._operation_rows.clear()
        if not (self._manifest.layers or self._manifest.color_layers):
            self.layers_group.set_visible(False)
            return

        self.layers_group.set_visible(True)
        # Color layer grouping is an importer capability, not a file type.
        show_color_controls = ImporterFeature.COLOR_LAYERS in self.features
        self.layer_source_row.set_visible(show_color_controls)
        is_color_source = self._get_layer_source() == LayerSource.COLORS
        layer_infos = (
            self._manifest.color_layers
            if is_color_source
            else self._manifest.layers
        )
        if not layer_infos:
            return

        expander = Adw.ExpanderRow(title=_("Select Layers"), expanded=True)
        self.layers_group.add(expander)
        self._layers_expander = expander
        # One width for the operations, whatever each one's name.
        self._operation_column = Gtk.SizeGroup(
            mode=Gtk.SizeGroupMode.HORIZONTAL
        )

        for layer_info in layer_infos:
            row = Adw.ActionRow(title=layer_info.name)

            count = layer_info.feature_count
            is_empty = count is not None and count == 0

            # Configure row subtitle based on content
            if is_empty:
                row.set_subtitle(_("Layer is empty"))
                row.set_sensitive(False)
            elif count is not None:
                row.set_subtitle(_("Layer with {n} vectors").format(n=count))

            if is_color_source:
                row.add_prefix(self._make_color_swatch(layer_info.color))
            elif not is_empty:
                dropdown = self._make_operation_dropdown(layer_info.name)
                row.add_suffix(dropdown)
                self._operation_column.add_widget(dropdown)
                self._operation_rows[layer_info.id] = (
                    row,
                    dropdown,
                    layer_info.name,
                    row.get_subtitle() or "",
                )

            switch = Gtk.Switch(
                active=not is_empty,
                valign=Gtk.Align.CENTER,
            )
            switch.set_sensitive(not is_empty)
            switch.connect("notify::active", self._schedule_preview_update)

            row.add_suffix(switch)
            row.set_activatable_widget(switch)
            expander.add_row(row)

            self._layer_widgets[switch] = layer_info.id

        expander.add_row(self.layer_import_mode_row)
        self._update_operation_rows()

    def _make_operation_dropdown(self, name: str) -> Gtk.DropDown:
        """
        A source layer's operation: No operation, Cut, Scan or Engrave,
        the one its name gives selected.
        """
        dropdown = Gtk.DropDown.new_from_strings(
            [_OPERATION_LABELS[operation] for operation in _OPERATIONS]
        )
        dropdown.set_valign(Gtk.Align.CENTER)
        dropdown.set_selected(_OPERATIONS.index(parse_layer_name(name)[0]))
        dropdown.connect("notify::selected", self._update_operation_rows)
        return dropdown

    def _names_apply(self) -> bool:
        """
        Whether the source layers' names choose their steps on import:
        a direct vector import (not a re-import) that keeps the file's
        layers as layers, of an importer whose layers carry no settings
        of their own.
        """
        return (
            self.import_as_group.get_visible()
            and not self._layers_carry_settings
            and names_apply(self._get_current_spec())
        )

    def _update_operation_rows(self, *args):
        """
        Shows each source layer's operation dropdown, and what it will
        get in its row's subtitle, where names apply; elsewhere the
        rows are as they were.
        """
        if not self._operation_rows:
            return
        apply = self._names_apply()
        for row, dropdown, name, plain in self._operation_rows.values():
            dropdown.set_visible(apply)
            operation = _OPERATIONS[dropdown.get_selected()]
            row.set_subtitle(
                self._operation_subtitle(name, operation) if apply else plain
            )

    def _operation_subtitle(self, name: str, operation: str | None) -> str:
        """
        What a source layer gets: its operation, and the material and
        recipe its name gives for it on the active machine, else the
        step's defaults.
        """
        if operation is None:
            return _OPERATION_LABELS[None]
        label = _OPERATION_LABELS[operation]
        context = self.editor.context
        found = name_recipe(name, operation, context)
        if found is None:
            return _("{operation} · step defaults").format(operation=label)
        (uid, thickness), recipe = found
        material = context.material_mgr.get_material(uid)
        return _("{operation} · {material} {thickness} · {recipe}").format(
            operation=label,
            material=material.name if material else uid,
            thickness=format_value(thickness, "length"),
            recipe=recipe.name,
        )

    def _layer_operation_overrides(self) -> dict[str, str | None]:
        """
        The operations chosen for source layers that are not the ones
        their names give, by layer id; none where names do not apply.
        """
        if not self._names_apply():
            return {}
        chosen = {}
        for layer_id, entry in self._operation_rows.items():
            _row, dropdown, name, _plain = entry
            operation = _OPERATIONS[dropdown.get_selected()]
            if operation != parse_layer_name(name)[0]:
                chosen[layer_id] = operation
        return chosen

    def _get_active_layer_ids(self) -> list[str] | None:
        if not self._layer_widgets:
            return None
        return [
            lid for w, lid in self._layer_widgets.items() if w.get_active()
        ]

    def _get_layer_import_mode(self) -> LayerImportMode:
        idx = self.layer_import_mode_row.get_selected()
        modes = [
            LayerImportMode.MAP_TO_EXISTING,
            LayerImportMode.NEW_LAYERS,
            LayerImportMode.FLATTEN,
        ]
        return (
            modes[idx] if idx < len(modes) else LayerImportMode.MAP_TO_EXISTING
        )

    def _get_current_spec(self) -> VectorizationSpec:
        """
        Constructs a VectorizationSpec from the current UI control values.
        """
        ppi = self._chosen_ppi()
        if (
            ImporterFeature.DIRECT_VECTOR in self.features
            and self.use_vectors_switch.get_active()
        ):
            return PassthroughSpec(
                active_layer_ids=self._get_active_layer_ids(),
                layer_import_mode=self._get_layer_import_mode(),
                layer_source=self._get_layer_source(),
                fill_layers=self._colors_with_a_rule(),
                ppi=ppi,
            )
        else:
            if self.import_whole_image_switch.get_active():
                return TraceSpec(
                    threshold=1.0,
                    auto_threshold=False,
                    invert=False,
                    ppi=ppi,
                )
            return TraceSpec(
                threshold=self.threshold_adjustment.get_value(),
                auto_threshold=self.auto_threshold_switch.get_active(),
                invert=self.invert_switch.get_active(),
                ppi=ppi,
            )

    def _apply_spec_to_widgets(self, spec: VectorizationSpec):
        self._in_update = True
        try:
            can_vector = ImporterFeature.DIRECT_VECTOR in self.features

            if isinstance(spec, PassthroughSpec):
                if can_vector:
                    self.use_vectors_switch.set_active(True)
                if spec.layer_source == LayerSource.COLORS:
                    self.layer_source_row.set_selected(1)
                else:
                    self.layer_source_row.set_selected(0)
                if spec.active_layer_ids:
                    for w, lid in self._layer_widgets.items():
                        w.set_active(lid in spec.active_layer_ids)
                mode_map = {
                    LayerImportMode.MAP_TO_EXISTING: 0,
                    LayerImportMode.NEW_LAYERS: 1,
                    LayerImportMode.FLATTEN: 2,
                }
                idx = mode_map.get(spec.layer_import_mode, 0)
                self.layer_import_mode_row.set_selected(idx)
            elif isinstance(spec, TraceSpec):
                if can_vector:
                    self.use_vectors_switch.set_active(False)
                if spec.threshold >= 1.0 and not spec.auto_threshold:
                    self.import_whole_image_switch.set_active(True)
                else:
                    self.import_whole_image_switch.set_active(False)
                    self.auto_threshold_switch.set_active(spec.auto_threshold)
                    self.threshold_adjustment.set_value(spec.threshold)
                self.invert_switch.set_active(spec.invert)

            self._select_units(spec.ppi)
        finally:
            self._in_update = False

        self._on_import_mode_toggled(self.use_vectors_switch)
        self._on_import_whole_image_toggled(
            self.import_whole_image_switch, None
        )
        self._schedule_preview_update()

    def _select_units(self, ppi: float | None):
        """
        Selects the source units a spec was made with. Units per inch
        that are not a choice (a spec from before the choices) become
        one, so the file keeps its size.
        """
        if ppi not in self._units_choices:
            self._units_choices.append(ppi)
            model = self.units_row.get_model()
            model.append(_("{ppi:g} per inch").format(ppi=ppi))
        self.units_row.set_selected(self._units_choices.index(ppi))

    def _schedule_preview_update(self, *args):
        if self._in_update or self._scan_failed:
            return
        logger.debug("Scheduling preview update")
        self.status_spinner.start()
        self.import_button.set_sensitive(False)

        # Dispatch task to TaskManager using FileCmd. The spec is read
        # here: the task runs on the task thread, and the widgets it
        # comes from may only be read on this one.
        self.editor.task_manager.add_coroutine(
            self._update_preview_task,
            self._get_current_spec(),
            key="import-preview",
        )

    async def _update_preview_task(self, ctx, spec: VectorizationSpec):
        """
        Async task that calls the backend to generate the preview.
        """
        if self._closed or not self._file_bytes:
            return

        ctx.set_message(_("Generating preview..."))

        result = await self.editor.file.generate_preview(
            self._file_bytes,
            self.file_path.name,
            self.mime_type,
            spec,
            PREVIEW_RENDER_SIZE_PX,
        )

        self.editor.task_manager.schedule_on_main_thread(
            self._update_ui_with_preview, result
        )

    def _update_ui_with_preview(self, result: PreviewResult | None):
        """Updates the UI with the result of the preview task."""
        if self._closed:
            return
        self._preview_result = result
        self._background_pixbuf = None

        if result and result.image_bytes:
            try:
                loader = GdkPixbuf.PixbufLoader.new()
                loader.write(result.image_bytes)
                loader.close()
                self._background_pixbuf = loader.get_pixbuf()
            except GLib.Error:
                logger.error("Failed to create pixbuf from preview bytes.")

        self.preview_area.queue_draw()
        self.status_spinner.stop()
        self.import_button.set_sensitive(self._preview_result is not None)
        self._update_units_subtitle()

        # Handle warnings/errors
        is_direct_vector = (
            ImporterFeature.DIRECT_VECTOR in self.features
            and self.use_vectors_switch.get_active()
        )
        failed_generation = (
            self._preview_result is None
            or self._preview_result.payload is None
            or not self._preview_result.payload.items
        )
        can_trace = ImporterFeature.BITMAP_TRACING in self.features
        # Only show warning if switching to trace mode is possible
        self.warning_banner.set_revealed(
            is_direct_vector and failed_generation and can_trace
        )

        warnings = result.warnings if result else []
        self.import_warning_banner.set_title("\n".join(warnings))
        self.import_warning_banner.set_revealed(bool(warnings))
        self.traced_banner.set_revealed(
            result is not None
            and result.traced_artwork
            and not self._traced_dismissed
        )
        if result is not None and result.by_source_grouping is not None:
            self._by_source_grouping = result.by_source_grouping
        self._update_import_as_rows()
        # By source found to be Pieces gives the layer rows back: the
        # preview follows them.
        if self._sync_layer_rows():
            self._schedule_preview_update()

    def _draw_checkerboard_background(
        self, ctx: cairo.Context, width: int, height: int
    ):
        """Fills the given context with a light gray checkerboard pattern."""
        CHECKER_SIZE = 10
        # Create a small surface to hold one tile of the pattern (2x2 checkers)
        tile_surface = cairo.ImageSurface(
            cairo.FORMAT_RGB24, CHECKER_SIZE * 2, CHECKER_SIZE * 2
        )
        tile_ctx = cairo.Context(tile_surface)

        # Color 1 (e.g., light gray)
        tile_ctx.set_source_rgb(0.85, 0.85, 0.85)
        tile_ctx.rectangle(0, 0, CHECKER_SIZE, CHECKER_SIZE)
        tile_ctx.fill()
        tile_ctx.rectangle(
            CHECKER_SIZE, CHECKER_SIZE, CHECKER_SIZE, CHECKER_SIZE
        )
        tile_ctx.fill()

        # Color 2 (e.g., slightly darker gray)
        tile_ctx.set_source_rgb(0.78, 0.78, 0.78)
        tile_ctx.rectangle(CHECKER_SIZE, 0, CHECKER_SIZE, CHECKER_SIZE)
        tile_ctx.fill()
        tile_ctx.rectangle(0, CHECKER_SIZE, CHECKER_SIZE, CHECKER_SIZE)
        tile_ctx.fill()

        pattern = cairo.SurfacePattern(tile_surface)
        pattern.set_extend(cairo.EXTEND_REPEAT)
        ctx.set_source(pattern)
        ctx.paint()

    def _on_draw_preview(
        self, area: Gtk.DrawingArea, ctx: cairo.Context, w: int, h: int
    ):
        """
        Draws the preview using the authoritative frame of reference and
        pre-calculated transforms provided by the backend. This method
        contains no format-specific logic.
        """
        self._draw_checkerboard_background(ctx, w, h)

        if (
            not self._preview_result
            or not self._background_pixbuf
            or not self._preview_result.parse_result
            or not self._preview_result.payload
        ):
            return

        parse_result = self._preview_result.parse_result
        payload = self._preview_result.payload

        # The backend MUST provide the frame and background transform.
        assert parse_result.world_frame_of_reference is not None
        assert parse_result.background_world_transform is not None

        # --- 1. Establish the World-to-Canvas Transform ---
        frame_x, frame_y, frame_w, frame_h = (
            parse_result.world_frame_of_reference
        )
        if frame_w <= 1e-9 or frame_h <= 1e-9:
            return

        margin = 20
        view_w, view_h = w - 2 * margin, h - 2 * margin
        if view_w <= 0 or view_h <= 0:
            return

        scale = min(view_w / frame_w, view_h / frame_h)

        # This matrix maps the Y-Up world space to the Y-Down canvas space,
        # centering the world frame in the drawing area.
        world_to_canvas = (
            Matrix.translation(w / 2, h / 2)
            @ Matrix.scale(scale, -scale)
            @ Matrix.translation(
                -(frame_x + frame_w / 2), -(frame_y + frame_h / 2)
            )
        )

        # --- 2. Draw the Background Image ---
        ctx.save()

        # The background's transform maps a 1x1 unit square to its place
        # in the Y-Up world. We compose it with the master transform to get
        # its final position on the Y-Down canvas.
        final_bg_transform = (
            world_to_canvas @ parse_result.background_world_transform
        )

        # The transform positions a 1x1 unit square. We need to find the
        # top-left corner and the size on the canvas.
        top_left = final_bg_transform.transform_point((0, 1))
        top_right = final_bg_transform.transform_point((1, 1))
        bottom_left = final_bg_transform.transform_point((0, 0))

        canvas_w = top_right[0] - top_left[0]
        canvas_h = bottom_left[1] - top_left[1]

        # Draw the pixbuf directly into its calculated canvas rectangle.
        ctx.translate(top_left[0], top_left[1])
        ctx.scale(
            canvas_w / self._background_pixbuf.get_width(),
            canvas_h / self._background_pixbuf.get_height(),
        )
        Gdk.cairo_set_source_pixbuf(ctx, self._background_pixbuf, 0, 0)
        ctx.paint()
        ctx.restore()

        # --- 3. Draw Vector Overlays ---
        ctx.save()
        # Set the master transform for all vector drawing.
        ctx.transform(cairo.Matrix(*world_to_canvas.for_cairo()))

        # Compute constant pixel line width using the uniform
        # world_to_canvas transform only, before any per-item
        # transforms that may be non-uniform.
        px, _ = ctx.device_to_user_distance(1.5, 0)
        constant_line_width = abs(px)

        def draw_item(
            item: DocItem, color: tuple[float, float, float] | None = None
        ):
            if isinstance(item, WorkPiece) and item.boundaries:
                ctx.save()
                # Transform boundaries into world space manually so
                # we avoid putting the item's potentially non-uniform
                # transform on the context, which would distort the
                # stroke width.
                world_geo = item.boundaries.copy()
                world_geo.transform(item.get_world_transform())
                ctx.set_line_width(constant_line_width)
                if color is not None:
                    ctx.set_source_rgb(*color)
                else:
                    # Blue for layers without a color (or merged items)
                    ctx.set_source_rgb(0.1, 0.5, 1.0)
                ctx.new_path()
                geometry_to_cairo(world_geo, ctx)
                ctx.stroke()
                ctx.restore()
            elif isinstance(item, Layer):
                layer_color = self._hex_to_rgb(item.color)
                for child in item.children:
                    draw_item(child, layer_color or color)

        for item in payload.items:
            draw_item(item)
        ctx.restore()

    @staticmethod
    def _hex_to_rgb(
        color: str | None,
    ) -> tuple[float, float, float] | None:
        """Converts a '#rrggbb' hex string to an RGB 0-1 tuple."""
        if not color:
            return None
        try:
            value = color.lstrip("#")
            r = int(value[0:2], 16) / 255.0
            g = int(value[2:4], 16) / 255.0
            b = int(value[4:6], 16) / 255.0
            return r, g, b
        except (ValueError, IndexError):
            return None

    def _get_import_options(self) -> ImportOptions:
        """
        The "Import as" choices; without them (tracing, re-import), a
        single shape and no placed images, as before there were any.
        """
        if not self.import_as_group.get_visible():
            return ImportOptions(keep_images=False)
        return ImportOptions(
            grouping=self._grouping(),
            interior_on_own_layer=self.interior_row.get_active(),
            keep_images=self.keep_images_row.get_visible()
            and self.keep_images_row.get_active(),
            layer_per_source_layer=self.layer_per_source_row.get_active(),
            layer_operations=self._layer_operation_overrides(),
        )

    def _on_key_pressed(self, controller, keyval, keycode, state):
        if is_primary_modifier(state) and keyval == Gdk.KEY_w:
            self.close()
            return True
        return False

    def _on_cancel_clicked(self, button):
        self.close()

    def _release(self) -> bool:
        """
        After the dialog closed: its handlers are disconnected and its
        widgets disposed of. The handlers are this dialog's bound
        methods, held by GTK, and its attributes hold the widgets: a
        cycle through C the collector cannot see, which kept every
        closed import dialog alive with its file's bytes and its
        preview. A preview still running holds the dialog until it
        ends, then finds _closed and returns.
        """
        handlers = [
            getattr(self, name)
            for name in dir(type(self))
            if name.startswith(("_on_", "_schedule_", "_update_operation"))
        ]
        stack: list[Gtk.Widget] = [self]
        while stack:
            widget = stack.pop()
            for obj in (widget, *widget.observe_controllers()):
                for handler in handlers:
                    try:
                        obj.disconnect_by_func(handler)
                    except TypeError:  # not connected to this one
                        pass
            child = widget.get_first_child()
            while child is not None:
                stack.append(child)
                child = child.get_next_sibling()
        self.preview_area.set_draw_func(None)
        self.run_dispose()
        return False

    def _on_import_clicked(self, button):
        final_spec = self._get_current_spec()
        options = self._get_import_options()
        split_paths = options.grouping is ImportGrouping.INDIVIDUAL
        logger.debug(f"_on_import_clicked: {final_spec} {options}")
        self.response.send(
            self,
            response_id="import",
            spec=final_spec,
            split_paths=split_paths,
            options=options,
        )
        self.close()
