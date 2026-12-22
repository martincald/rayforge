import asyncio
import io
import json
import logging
import mimetypes
import threading
import warnings
import zipfile
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from enum import Enum, auto
from gettext import gettext as _
from gettext import ngettext
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Optional,
    cast,
)

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    import pyvips

from blinker import Signal
from raygeo.geo import Geometry, Matrix
from raygeo.geo.types import Point, Rect
from raygeo.ops.state import CoolantMode

from ..context import get_context
from ..core.bed_bounds import bed_rect, fits, items_outside
from ..core.item import DocItem
from ..core.item_group import AddItemGroupCommand
from ..core.layer import Layer
from ..core.layer_name import ENGRAVE, STEP_TYPES
from ..core.source_asset import SourceAsset
from ..core.step_registry import step_registry
from ..core.undo import ChangePropertyCommand, ListItemCommand
from ..core.undo.list_cmd import ReorderListCommand
from ..core.vectorization_spec import (
    LayerImportMode,
    PassthroughSpec,
    TraceSpec,
    VectorizationSpec,
)
from ..core.workpiece import WorkPiece
from ..image import (
    Importer,
    ImporterFeature,
    ImportManifest,
    exporter_registry,
    importer_registry,
)
from ..image.base_exporter import Exporter
from ..image.dxf.exporter import GeometryDxfExporter
from ..image.import_tree import ImportTree
from ..image.structures import ImportPayload, ImportResult, ParsingResult
from ..image.svg.exporter import GeometrySvgExporter
from ..image.svg.importer import SvgImporter
from ..machine.driver.ruida.ruida_encoder import export_rd
from ..pipeline.artifact import JobArtifact
from ..pipeline.artifact.handle import BaseArtifactHandle
from ..shared.placement import find_position
from ..shared.util.atomic import atomic_write_bytes
from .import_materializer import (
    ImportGrouping,
    ImportOptions,
    PreparedImport,
    effective_grouping,
    import_spec,
    layer_operations,
    looks_traced,
    materialize,
    name_recipe,
    options_for,
    order_new_layers,
    prepare_import,
    skipped_image_warnings,
)
from .layout.outline import OUTLINE_TOLERANCE_MM, item_world_polygons

if TYPE_CHECKING:
    from ..core.asset import IAsset
    from ..core.doc import Doc
    from ..doceditor.editor import DocEditor
    from ..machine.models.machine import Machine
    from ..shared.tasker.manager import TaskManager


logger = logging.getLogger(__name__)


_COOLANT_MODE_LABELS = {
    CoolantMode.FLOOD: _("Flood"),
    CoolantMode.MIST: _("Mist"),
}


def _unsupported_coolant_labels(
    doc: "Doc", machine: Optional["Machine"]
) -> list[str]:
    """Human-readable labels of coolant methods used by the doc's steps
    that the current machine does not support."""
    if machine is None:
        return []
    unsupported: set[CoolantMode] = set()
    for layer in doc.layers:
        if not layer.workflow:
            continue
        for step in layer.workflow.steps:
            unsupported.update(step.get_unsupported_coolant_methods(machine))
    ordered = sorted(unsupported, key=lambda m: m.value)
    return [_COOLANT_MODE_LABELS[m] for m in ordered]


def project_json(doc: "Doc") -> str:
    """A document as the project.json text of a .ryp project file."""
    return json.dumps(doc.to_dict(), indent=2)


def write_project(file_path: Path, text: str) -> None:
    """
    Writes a .ryp project file: a zip holding project.json.

    The one project writer, so a copy kept anywhere else (the job
    history keeps one per job) opens with File > Open like any project.
    It is written beside the file, which it replaces when complete: a
    save that fails leaves the project that was there.
    """
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("project.json", text.encode("utf-8"))
    atomic_write_bytes(file_path.resolve(), content.getvalue())


@dataclass
class PreviewResult:
    """
    Result of a preview generation operation.
    Contains the rendered image bytes, the document items to display, and the
    parsing context needed for correct rendering. A direct vector preview
    of a file with structure also holds its ImportTree, the grouping
    "By layers and groups" gets for it, whether it looks like
    traced artwork, and the tree's warnings (what will not be imported).
    size_mm is the size of what will be imported (the box around its
    content), in mm.
    """

    image_bytes: bytes
    payload: ImportPayload | None
    parse_result: ParsingResult | None  # Context for rendering
    aspect_ratio: float = 1.0
    warnings: list[str] = field(default_factory=list)
    content_bounds: Rect | None = None
    tree: ImportTree | None = None
    by_source_grouping: ImportGrouping | None = None
    traced_artwork: bool = False
    size_mm: tuple[float, float] | None = None


class ImportAction(Enum):
    """Determines the workflow required to import a specific file."""

    DIRECT_LOAD = auto()
    INTERACTIVE_CONFIG = auto()
    UNSUPPORTED = auto()


# Asks on the main thread whether imported content larger than the bed
# is scaled to fit: (file, content size mm, bed size mm, answer). It
# must not block; it calls answer(True) to scale to fit, answer(False)
# to cancel the import.
OversizePolicy = Callable[
    [Path, tuple[float, float], tuple[float, float], Callable[[bool], None]],
    None,
]


class FileCmd:
    """Handles file import and export operations."""

    def __init__(
        self,
        editor: "DocEditor",
        task_manager: "TaskManager",
    ):
        self._editor = editor
        self._task_manager = task_manager
        # Set by the UI. Without a policy (headless), oversized imports
        # are scaled to fit.
        self.oversize_policy: OversizePolicy | None = None
        # Sent once an import is in the document: items=the imported
        # content, individual=True when imported as individual shapes.
        self.items_imported = Signal()
        # The project load building in the background, if any (see
        # load_project_in_background), and set while there is none:
        # imports wait for it before they place and commit their items.
        self._load_token: object | None = None
        self._no_load = threading.Event()
        self._no_load.set()

    @property
    def loading(self) -> bool:
        """Whether a project's document is building in the background."""
        return self._load_token is not None

    def get_importer_info(
        self, file_path: Path, mime_type: str | None
    ) -> tuple[type[Importer] | None, set[ImporterFeature]]:
        """
        Finds the importer for a file and returns its class and feature set.

        A registered extension wins; the MIME type is only the fallback.
        Platforms report generic types (macOS gives .dxf and .lbrn2 as
        application/octet-stream), which would pick the wrong importer.
        """
        importer_cls = None
        if file_path.suffix:
            importer_cls = importer_registry.get_by_extension(
                file_path.suffix.lower()
            )

        if not importer_cls:
            if not mime_type:
                mime_type, _ = mimetypes.guess_type(file_path)
            # application/octet-stream says nothing about the file: a
            # suffix no importer knows must not reach the Ruida importer
            # through it (Linux reports it for any unknown suffix too).
            generic = mime_type == "application/octet-stream"
            if mime_type and not (generic and file_path.suffix):
                importer_cls = importer_registry.get_by_mime_type(mime_type)

        if importer_cls:
            return importer_cls, importer_cls.features
        return None, set()

    def analyze_import_target(
        self, file_path: Path, mime_type: str | None = None
    ) -> ImportAction:
        """
        Analyzes a file path (and optional mime type) to determine how it
        should be imported.
        """
        importer_cls, features = self.get_importer_info(file_path, mime_type)

        if not importer_cls:
            return ImportAction.UNSUPPORTED

        # Any format that can be traced OR has selectable layers needs an
        # interactive dialog.
        if (
            ImporterFeature.BITMAP_TRACING in features
            or ImporterFeature.LAYER_SELECTION in features
        ):
            return ImportAction.INTERACTIVE_CONFIG

        return ImportAction.DIRECT_LOAD

    def scan_import_file(
        self, file_bytes: bytes, file_path: Path, mime_type: str
    ) -> ImportManifest:
        """
        Lightweight scan of a file to extract metadata without full processing.
        """
        importer_cls, _ = self.get_importer_info(file_path, mime_type)

        if not importer_cls:
            logger.warning(
                f"No importer found for mime type '{mime_type}' or "
                f"extension '{file_path.suffix}' during scan."
            )
            return ImportManifest(
                title=file_path.name,
                warnings=[f"Unsupported file type: {file_path.suffix}"],
            )

        try:
            importer_instance = importer_cls(
                data=file_bytes, source_file=file_path
            )
            manifest = importer_instance.scan()
            return manifest
        except Exception:
            logger.exception(
                f"Error scanning file {file_path.name} with "
                f"{importer_cls.__name__}"
            )
            return ImportManifest(
                title=file_path.name,
                warnings=[
                    "An unexpected error occurred during file analysis."
                ],
            )

    async def generate_preview(
        self,
        file_bytes: bytes,
        filename: str,
        mime_type: str,
        spec: VectorizationSpec,
        preview_size_px: int,
    ) -> PreviewResult | None:
        """
        Generates a preview image and vector payload for the import dialog.
        Runs the heavy image processing in a background thread.
        """
        return await asyncio.to_thread(
            self._generate_preview_impl,
            file_bytes,
            filename,
            mime_type,
            spec,
            preview_size_px,
        )

    def _generate_preview_impl(
        self,
        file_bytes: bytes,
        filename: str,
        mime_type: str,
        spec: VectorizationSpec,
        preview_size_px: int,
    ) -> PreviewResult | None:
        """Blocking implementation of preview generation."""
        importer_cls, _ = self.get_importer_info(Path(filename), mime_type)
        if not importer_cls:
            return None

        try:
            importer = importer_cls(
                data=file_bytes, source_file=Path(filename)
            )
            import_result = importer.get_doc_items(spec)

            if not import_result:
                return None

            # Even if no items were created, we might still be able to show a
            # preview of the source asset (e.g., an empty DXF).
            if not import_result.payload or not import_result.payload.items:
                logger.warning(
                    f"Import of '{filename}' produced no document items, "
                    "but attempting to generate a preview."
                )

            result = self._generate_rich_preview_result(
                import_result, file_bytes, spec, preview_size_px
            )
            if result is not None:
                result.warnings.extend(import_result.warnings)
            if result is not None and isinstance(spec, PassthroughSpec):
                self._add_structure(result, importer, importer_cls, spec)
            return result

        except Exception:
            logger.exception("Failed to generate import preview")
            return None

    @staticmethod
    def _add_structure(
        result: PreviewResult,
        importer: Importer,
        importer_cls: type[Importer],
        spec: PassthroughSpec,
    ) -> None:
        """
        Adds the file's structure to a preview: its tree, built by the
        importer that made the preview, and what follows from it, with
        a warning for each placed image of an SVG that will be skipped
        (its images are kept in every mode). A tree that cannot be
        built leaves the preview as it is.
        """
        try:
            tree = importer.build_tree(spec.ppi)
        except Exception:
            logger.exception("Failed to read the structure of the import")
            return
        if tree is None:
            return
        if result.parse_result is not None:
            tree.unit_to_mm = result.parse_result.native_unit_to_mm
        result.tree = tree
        result.by_source_grouping = effective_grouping(
            tree, ImportGrouping.BY_SOURCE
        )
        result.traced_artwork = looks_traced(importer_cls, tree)
        result.warnings.extend(tree.warnings)
        if issubclass(importer_cls, SvgImporter):
            result.warnings.extend(skipped_image_warnings(tree))

    def _generate_rich_preview_result(
        self,
        import_result: ImportResult,
        original_file_bytes: bytes,
        spec: VectorizationSpec,
        preview_size_px: int,
    ) -> PreviewResult | None:
        """
        Generates the final PreviewResult from a rich ImportResult.
        This is the new central logic for creating preview bitmaps.
        """
        payload = import_result.payload
        parse_result = import_result.parse_result

        if not payload or not parse_result:
            return None

        renderer = payload.source.renderer
        if not renderer:
            return None

        # 1. Generate high-res base image for the background by delegating
        # to the source's specialized renderer.
        vips_image = None
        content_bounds = None
        target_dim = 2048  # Target for the longest edge of the hi-res preview

        _, _, w_native, h_native = parse_result.document_bounds
        if w_native <= 1e-9 or h_native <= 1e-9:
            # If there's no page size, we can't render a background.
            # This is not necessarily an error; a file might have vector
            # content but no defined canvas.
            pass
        else:
            aspect = w_native / h_native
            if aspect >= 1.0:
                render_width = target_dim
                render_height = max(1, int(target_dim / aspect))
            else:
                render_height = target_dim
                render_width = max(1, int(target_dim * aspect))

            vips_image = renderer.render_preview_image(
                import_result, render_width, render_height
            )

        # 2. Calculate content bounds for vector overlays from the
        # intermediate vectorization result.
        if import_result.vectorization_result:
            all_geos = Geometry()
            for geo in (
                import_result.vectorization_result.geometries_by_layer.values()
            ):
                if geo:
                    all_geos.extend(geo)

            if not all_geos.is_empty():
                min_x, min_y, max_x, max_y = all_geos.rect()
                content_bounds = (min_x, min_y, max_x, max_y)

        # 3. Create a thumbnail for the UI.
        if not vips_image:
            # If background rendering failed or was skipped, but we have
            # vectors, create a blank image to render the vectors on.
            if payload and payload.items:
                vips_image = pyvips.Image.black(
                    preview_size_px, preview_size_px
                )
            else:
                return None  # No background and no items, nothing to show.

        aspect_ratio = (
            vips_image.width / vips_image.height if vips_image.height else 1.0
        )
        preview_vips = vips_image.thumbnail_image(
            preview_size_px, height=preview_size_px, size="both"
        )

        if isinstance(spec, TraceSpec) and spec.invert:
            bands = preview_vips.bands
            if bands == 2:
                background = [255]
            elif bands == 4:
                background = [255, 255, 255]
            else:
                background = [255, 255, 255]
            preview_vips = preview_vips.flatten(background=background).invert()

        png_bytes = preview_vips.pngsave_buffer()
        bbox = self._calculate_items_bbox(
            self._get_positionable_content(payload.items)
        )

        return PreviewResult(
            image_bytes=png_bytes,
            payload=payload,
            parse_result=parse_result,
            aspect_ratio=aspect_ratio,
            content_bounds=content_bounds,
            size_mm=(bbox[2], bbox[3]) if bbox else None,
        )

    def _extract_first_workpiece(
        self, items: list[DocItem]
    ) -> WorkPiece | None:
        """Recursively extract the first WorkPiece from a list of items."""
        for item in items:
            if isinstance(item, WorkPiece):
                return item
            if hasattr(item, "children"):
                res = self._extract_first_workpiece(item.children)
                if res:
                    return res
        return None

    async def _load_file_async(
        self,
        filename: Path,
        mime_type: str | None,
        vectorization_spec: VectorizationSpec | None,
    ) -> ImportResult | None:
        """
        Runs the blocking import function in a background thread and returns
        the resulting rich ImportResult.
        """
        importer_cls, _ = self.get_importer_info(filename, mime_type)
        if not importer_cls:
            return None

        file_data = filename.read_bytes()
        importer = importer_cls(file_data, source_file=filename)
        return await asyncio.to_thread(
            importer.get_doc_items, vectorization_spec
        )

    def _get_positionable_content(self, items: list[DocItem]) -> list[DocItem]:
        """
        Extracts the actual content (WorkPieces, Groups) from a list of
        imported items, looking inside any top-level Layer containers.
        """
        content = []
        for item in items:
            if isinstance(item, Layer):
                content.extend(item.get_content_items())
            else:
                content.append(item)
        return content

    def _position_newly_imported_items(
        self,
        items: list[DocItem],
        position_mm: Point | None,
    ):
        """
        Applies transformations to newly imported items: content larger
        than the bed is scaled to fit, then placed at the free spot
        nearest to position_mm (the bed centre if None).
        This method modifies the items' matrices in-place.
        """
        logger.debug(
            f"_position_newly_imported_items: position_mm={position_mm}, "
            f"items={len(items)}"
        )

        # Get the actual content to be transformed, looking inside layers.
        content_to_transform = self._get_positionable_content(items)
        if not content_to_transform:
            return

        self._scale_to_fit_if_oversized(content_to_transform)
        self._place_at_nearest_free_spot(content_to_transform, position_mm)

    @staticmethod
    def _unwrap_item(item: DocItem) -> list[DocItem]:
        """Extract content items from a Layer, or return the item itself."""
        if isinstance(item, Layer):
            return item.get_content_items()
        return [item]

    def _resolve_destinations(
        self,
        items: list[DocItem],
        mode: LayerImportMode,
        target_layer: Layer | None = None,
        own_layers: Collection[str] = (),
    ) -> list[tuple[DocItem, DocItem]]:
        """
        Resolve each item to a (owner, item) pair based on the import mode.
        Returns a flat list of (destination_owner, item_to_add) tuples.
        A layer whose uid is in own_layers goes in as a layer of its
        own in MAP_TO_EXISTING too.
        """
        target_layer = cast(
            Layer,
            target_layer or self._editor.default_workpiece_layer,
        )
        doc = self._editor.doc
        pairs: list[tuple[DocItem, DocItem]] = []

        if mode == LayerImportMode.MAP_TO_EXISTING:
            existing = doc.layers
            for idx, item in enumerate(items):
                if idx < len(existing) and item.uid not in own_layers:
                    dest = existing[idx]
                    for child in self._unwrap_item(item):
                        pairs.append((dest, child))
                elif isinstance(item, Layer):
                    pairs.append((doc, item))
                else:
                    pairs.append((target_layer, item))
        elif mode == LayerImportMode.NEW_LAYERS:
            for item in items:
                if isinstance(item, Layer):
                    pairs.append((doc, item))
                else:
                    pairs.append((target_layer, item))
        else:
            for item in items:
                for child in self._unwrap_item(item):
                    pairs.append((target_layer, child))

        return pairs

    def _blank_first_layer(self) -> Layer | None:
        """
        The empty layer a new document starts with, with or without the
        window's default step, while nothing was done to it or anything
        else: an import that brings layers of its own takes its place.
        """
        layers = self._editor.doc.layers
        if (
            len(layers) != 1
            or self._editor.file_path is not None
            or not self._editor.is_saved
            or self._editor.history_manager.can_undo()
        ):
            return None
        (layer,) = layers
        if layer.material or self._get_positionable_content([layer]):
            return None
        return layer

    def _commit_items_to_document(
        self,
        items: list[DocItem],
        source: SourceAsset | None,
        filename: Path,
        assets: list["IAsset"] | None = None,
        vectorization_spec: VectorizationSpec | None = None,
        split_paths: bool = False,
        prepared: PreparedImport | None = None,
    ) -> tuple[list[Layer], list[DocItem]]:
        """
        Adds the imported items and their source to the document model using
        the history manager. Each workpiece goes in cut as prepared's
        grouping says (see import_materializer), where it would have
        gone; without prepared, as one workpiece per path with
        split_paths, else whole. prepared's groups (a piece's outline
        and interior) go in with them, in the same undo step.
        A source layer whose name (or the operation chosen for it)
        gives an operation goes in as a layer of its own with one step
        of that operation (see _add_operation_step). The layers the
        import adds go in engrave, scan, cut, then the others.

        Returns the list of destination layers that received items, and
        the content added (out of any layer wrapper).
        """
        if source:
            self._editor.doc.add_asset(source)

        if assets:
            for asset in assets:
                self._editor.doc.add_asset(asset)

        cmd_name = _("Import {filename}").format(filename=filename.name)

        mode = LayerImportMode.NEW_LAYERS
        if isinstance(vectorization_spec, PassthroughSpec):
            mode = vectorization_spec.layer_import_mode

        if prepared is None:
            options = options_for(None, split_paths)
            prepared = PreparedImport(options, options.grouping)
        operations = layer_operations(
            items, vectorization_spec, prepared.options
        )
        doc = self._editor.doc
        own_layers = {
            item.uid
            for item in items
            if isinstance(item, Layer)
            and item.workflow is not None
            and item.workflow.has_steps()
        }
        own_layers.update(operations)
        own_layers.update(self._layers_a_color_rule_keeps_apart(items))
        pairs = self._resolve_destinations(items, mode, own_layers=own_layers)
        pairs = materialize(pairs, source, prepared, doc)
        order = dict(operations)
        if prepared.interior_layer is not None:
            order[prepared.interior_layer.uid] = ENGRAVE
        pairs = order_new_layers(pairs, doc, order)
        content = self._get_positionable_content(
            [item for _owner, item in pairs]
        )
        blank = self._blank_first_layer()
        if any(owner is blank for owner, _item in pairs) or not any(
            isinstance(item, Layer) for _owner, item in pairs
        ):
            blank = None

        with self._editor.history_manager.transaction(cmd_name) as t:
            for owner, item in pairs:
                t.execute(
                    ListItemCommand(
                        owner_obj=owner,
                        item=item,
                        undo_command="remove_child",
                        redo_command="add_child",
                    )
                )
            for group in prepared.groups:
                t.execute(
                    AddItemGroupCommand(self._editor.doc.item_groups, group)
                )
            for _owner, item in pairs:
                if isinstance(item, Layer) and item.uid in operations:
                    self._add_operation_step(item, operations[item.uid], t)
            if prepared.interior_layer is not None:
                self._add_engrave_step(prepared.interior_layer)
            if blank is not None:
                t.execute(
                    ReorderListCommand(
                        target_obj=doc,
                        list_property_name="layers",
                        new_list=[la for la in doc.layers if la is not blank],
                        setter_method_name="set_layers",
                    )
                )

        dest_layers = []
        seen = set()
        for owner, _item in pairs:
            if isinstance(owner, Layer) and owner.uid not in seen:
                dest_layers.append(owner)
                seen.add(owner.uid)
            elif isinstance(_item, Layer) and _item.uid not in seen:
                dest_layers.append(_item)
                seen.add(_item.uid)
        return dest_layers, content

    def _layers_a_color_rule_keeps_apart(
        self, items: list[DocItem]
    ) -> list[str]:
        """
        The uids of an import's color layers that a color rule gives
        another operation than the layer of the document they would go
        to: what is there already decides, so the rule would be lost.
        """
        found = []
        for item, existing in zip(
            items, self._editor.doc.layers, strict=False
        ):
            workflow = existing.workflow
            if not isinstance(item, Layer) or workflow is None:
                continue
            rule = self._editor.step.color_rule(item)
            kinds = {type(step) for step in workflow.steps}
            if rule is not None and kinds and rule not in kinds:
                found.append(item.uid)
        return found

    def _add_operation_step(
        self, layer: Layer, operation: str, transaction: Any
    ) -> None:
        """
        Gives an imported layer one step of the operation its name (or
        the choice made for it) gives. When its name gives a material
        and thickness with a recipe for the operation on the active
        machine, the layer takes that material, filled for that
        machine, the step that recipe and the layer its color, in the
        import's transaction; otherwise the step is set as every new
        step is (the document's stock and the machine) and the layer
        has no material.
        """
        step_cls = step_registry.get(STEP_TYPES[operation])
        workflow = layer.workflow
        if step_cls is None or workflow is None:
            return
        context = self._editor.context
        machine = context.machine
        found = name_recipe(layer.name, operation, context)
        step = step_cls.create(context)
        if found is None:
            self._editor.step.apply_best_recipe_to_step(step)
        else:
            material, _recipe = found
            transaction.execute(
                ChangePropertyCommand(
                    target=layer,
                    property_name="material",
                    new_value=material,
                    setter_method_name="set_material",
                )
            )
            transaction.execute(
                ChangePropertyCommand(
                    target=layer,
                    property_name="material_machine",
                    new_value=machine.name if machine else None,
                )
            )
            self._editor.step.apply_best_recipe_to_step(step, layer)
        workflow.add_step(step)

    def _add_engrave_step(self, layer: Layer) -> None:
        """
        Gives an import's interior layer an Engrave step, set by the
        best recipe for the document's stock and the active machine (the
        step's own defaults when none matches). In the import's
        transaction, so the layer color the recipe sets is undone with
        the import.
        """
        engrave_cls = step_registry.get("EngraveStep")
        workflow = layer.workflow
        if engrave_cls is None or workflow is None:
            return
        step = engrave_cls.create(self._editor.context)
        self._editor.step.apply_best_recipe_to_step(step, layer)
        workflow.add_step(step)

    def _finalize_import_on_main_thread(
        self,
        payload: ImportPayload,
        filename: Path,
        position_mm: Point | None,
        vectorization_spec: VectorizationSpec | None = None,
        split_paths: bool = False,
    ):
        """
        Performs the final steps of an import on the main thread.
        This includes positioning items (which may send UI notifications) and
        committing them to the document (which fires signals that update UI).
        With split_paths, each path goes in as a workpiece of its own.
        """
        item_info = (
            f"{len(payload.items)} items"
            if payload and payload.items
            else "0 items"
        )
        logger.debug(f"Item_info: {item_info} position_mm: {position_mm}")
        self._position_newly_imported_items(payload.items, position_mm)
        self._commit_import(payload, filename, vectorization_spec, split_paths)

    def _commit_import_into(self, doc, *args) -> bool:
        """
        Commits an import (see _commit_import) placed among doc's
        shapes, if doc is still the document and no project is opening;
        else says to place it again.
        """
        if self._load_token is not None or self._editor.doc is not doc:
            return False
        self._commit_import(*args)
        return True

    def _commit_import(
        self,
        payload: ImportPayload,
        filename: Path,
        vectorization_spec: VectorizationSpec | None = None,
        split_paths: bool = False,
        prepared: PreparedImport | None = None,
    ):
        """
        Adds positioned imported items to the document, with the default
        steps of the layers they went to, and announces them. Main thread
        only: everything it changes is heard by the UI. prepared is the
        import's worker phase (see import_materializer.prepare_import);
        without it, split_paths says single shape or individual shapes.
        """
        dest_layers, content = self._commit_items_to_document(
            payload.items,
            payload.source,
            filename,
            payload.assets,
            vectorization_spec,
            split_paths,
            prepared,
        )

        if dest_layers:
            self._editor.step.add_default_steps_for_layers(dest_layers)

        individual = split_paths
        if prepared is not None:
            individual = prepared.grouping is not ImportGrouping.SINGLE
        self.items_imported.send(self, items=content, individual=individual)

    def load_file_from_path(
        self,
        filename: Path,
        mime_type: str | None,
        vectorization_spec: VectorizationSpec | None,
        position_mm: Point | None = None,
        split_paths: bool = False,
        options: ImportOptions | None = None,
        when_done: Callable[[], None] | None = None,
    ):
        """
        Public, synchronous method to launch a file import in the background.
        This is the clean entry point for the UI.

        Args:
            filename: Path to the file to import
            mime_type: MIME type of the file
            vectorization_spec: Configuration for vectorization
                (None for direct vector import)
            position_mm: Optional (x, y) tuple in world coordinates (mm)
                to center the imported item.
                        If None, items are centered on the workspace.
            split_paths: Import each path as a workpiece of its own
                (individual shapes), placed and put on layers as the
                single shape would be. Used without options only.
            options: How the content becomes workpieces ("Import as",
                see import_materializer). Without them, a single shape
                (individual shapes with split_paths) and no placed
                images, as before there were options.
            when_done: Called on the main thread once the import has
                ended, whatever came of it.
        """
        logger.debug(
            f"Loading file: {filename} "
            f"vectorization_spec: {vectorization_spec} "
            f"position_mm: {position_mm}"
        )
        options = options_for(options, split_paths)
        importer_cls = self.get_importer_info(filename, mime_type)[0]
        vectorization_spec = import_spec(
            vectorization_spec, options, importer_cls
        )

        # This wrapper adapts our clean async method to the TaskManager,
        # which expects a coroutine that accepts a 'ctx' argument.
        async def wrapper(ctx, fn, mt, vec_spec, pos_mm):
            try:
                # Update task message for UI feedback
                ctx.set_message(
                    _("Importing {filename}...").format(filename=filename.name)
                )

                # 1. Run blocking I/O and CPU work in a background thread.
                import_result = await self._load_file_async(fn, mt, vec_spec)

                # 2. Validate the result.
                if (
                    not import_result
                    or not import_result.payload
                    or not import_result.payload.items
                ):
                    if import_result and import_result.errors:
                        # The importer says why (an Illustrator file
                        # without PDF compatibility, an EPS).
                        msg = "\n".join(import_result.errors)
                    elif mt and mt.startswith("image/"):
                        msg = _(
                            "Failed to import {filename}. The image file "
                            "may be corrupted or in an unsupported format."
                        ).format(filename=fn.name)
                    else:
                        msg = _(
                            "Import failed: No items were created "
                            "from {filename}"
                        ).format(filename=fn.name)
                    logger.warning(
                        f"Importer created no items for '{fn.name}' "
                        f"(MIME: {mt})"
                    )
                    # Schedule the error notification on the main thread.
                    self._task_manager.schedule_on_main_thread(
                        self._editor.notification_requested.send,
                        self,
                        message=msg,
                    )
                    ctx.set_message(_("Import failed."))
                    return

                # 3. The worker phase of "Import as": the file's tree,
                #    each workpiece's pieces, its placed images (added
                #    to the payload, to be placed with the rest).
                prepared = await asyncio.to_thread(
                    prepare_import,
                    import_result,
                    importer_cls,
                    fn,
                    vec_spec,
                    options,
                )

                # 4. Content larger than the bed asks the oversize policy,
                #    on the main thread, which calls back with its answer
                #    later; the future holds whether to go on.
                payload = import_result.payload
                loop = asyncio.get_running_loop()
                main_thread_done = loop.create_future()

                def finalizer_and_callback(accepted: bool | None = None):
                    """
                    Asks the policy if needed and passes its answer to
                    the future. The oversize policy calls it again with
                    its answer.
                    """
                    if main_thread_done.done():
                        return  # Task replaced while the policy asked.
                    try:
                        if accepted is None and self.oversize_policy:
                            sizes = self._oversize(payload.items)
                            if sizes:
                                self.oversize_policy(
                                    fn, *sizes, finalizer_and_callback
                                )
                                return
                        if not main_thread_done.done():
                            loop.call_soon_threadsafe(
                                main_thread_done.set_result,
                                accepted is not False,
                            )
                    except Exception as e:
                        logger.exception(
                            "Failed import finalization on main thread."
                        )
                        if not main_thread_done.done():
                            loop.call_soon_threadsafe(
                                main_thread_done.set_exception, e
                            )

                self._task_manager.schedule_on_main_thread(
                    finalizer_and_callback
                )

                # Wait here until the main thread signals completion or error.
                if not await main_thread_done:
                    ctx.set_message(_("Import cancelled."))
                    return

                # 5. Scale to fit and the search for a free spot (outlines
                #    of the whole document) here, off the main thread; the
                #    items are not in the document yet. Then they go in,
                #    on the main thread, announced once (Doc.batch). A
                #    project opening meanwhile is waited for: the items go
                #    into it, not the document it replaces, placed among
                #    its shapes (again, if it opened while they were
                #    placed).
                while True:
                    while not self._no_load.is_set():
                        await asyncio.sleep(0.05)
                    doc = self._editor.doc
                    await asyncio.to_thread(
                        self._position_newly_imported_items,
                        payload.items,
                        pos_mm,
                    )
                    if await self._task_manager.run_on_main_thread(
                        self._commit_import_into,
                        doc,
                        payload,
                        fn,
                        vec_spec,
                        split_paths,
                        prepared,
                    ):
                        break
                ctx.set_message(_("Import complete!"))
            except Exception as e:
                # This will catch failures from the importer or the finalizer.
                ctx.set_message(_("Import failed."))
                logger.error(
                    f"Import task for {fn.name} failed in wrapper.",
                    exc_info=e,
                )
                # Say so: the file is damaged or of a kind the importer
                # cannot read, and the user is waiting for shapes.
                self._task_manager.schedule_on_main_thread(
                    self._editor.notification_requested.send,
                    self,
                    message=_(
                        "Could not import {filename}: the file may be "
                        "damaged or not in a supported format."
                    ).format(filename=fn.name),
                )
                # The user has been told: no second, generic message.
                e.user_notified = True  # type: ignore[attr-defined]
                # Re-raise to ensure the task manager marks the task as failed.
                raise

        self._task_manager.add_coroutine(
            wrapper,
            filename,
            mime_type,
            vectorization_spec,
            position_mm,
            key=f"import-{filename}",
            when_done=when_done and (lambda _task: when_done()),
        )

    def execute_batch_import(
        self,
        files: list[Path],
        spec: VectorizationSpec,
        pos: Point | None,
    ):
        """
        Imports multiple files using the same vectorization settings.
        This spawns individual import tasks for each file.
        """
        for file_path in files:
            # We assume files are valid if passed here, or guess mime type
            # individually
            mime_type, _ = mimetypes.guess_type(file_path)
            self.load_file_from_path(file_path, mime_type, spec, pos)

    def _calculate_items_bbox(
        self,
        items: list[DocItem],
    ) -> Rect | None:
        """
        Calculates the world-space bounding box that encloses a list of
        DocItems by taking the union of their individual bboxes.
        This is more robust than item.bbox for un-parented items.
        """
        if not items:
            return None

        all_rects = []
        for item in items:
            # FIX: Use the item's matrix directly. This is robust for
            # items not yet in the document tree, as their matrix IS their
            # world transform at this point.
            item_transform = item.matrix
            item_bbox_local = item.get_local_bbox()

            if item_bbox_local:
                # Transform the four corners of the local bounding box
                corners = [
                    (item_bbox_local[0], item_bbox_local[1]),
                    (
                        item_bbox_local[0] + item_bbox_local[2],
                        item_bbox_local[1],
                    ),
                    (
                        item_bbox_local[0] + item_bbox_local[2],
                        item_bbox_local[1] + item_bbox_local[3],
                    ),
                    (
                        item_bbox_local[0],
                        item_bbox_local[1] + item_bbox_local[3],
                    ),
                ]
                world_corners = [
                    item_transform.transform_point(p) for p in corners
                ]

                min_x = min(p[0] for p in world_corners)
                min_y = min(p[1] for p in world_corners)
                max_x = max(p[0] for p in world_corners)
                max_y = max(p[1] for p in world_corners)
                all_rects.append((min_x, min_y, max_x - min_x, max_y - min_y))

        if not all_rects:
            return None

        # Calculate the union of all collected rectangles
        min_x, min_y, w, h = all_rects[0]
        max_x = min_x + w
        max_y = min_y + h

        for x, y, w, h in all_rects[1:]:
            min_x = min(min_x, x)
            min_y = min(min_y, y)
            max_x = max(max_x, x + w)
            max_y = max(max_y, y + h)

        return min_x, min_y, max_x - min_x, max_y - min_y

    def _oversize(
        self, items: list[DocItem]
    ) -> tuple[tuple[float, float], tuple[float, float]] | None:
        """
        The content size and the bed size in mm when the content of
        newly imported items does not fit the bed, else None.
        """
        config = get_context().config
        if not config or not config.machine:
            return None
        bbox = self._calculate_items_bbox(
            self._get_positionable_content(items)
        )
        if not bbox:
            return None
        bed = bed_rect(config.machine)
        size = (bbox[2], bbox[3])
        if fits(size, bed):
            return None
        return size, (bed[2], bed[3])

    def _scale_to_fit_if_oversized(self, items: list[DocItem]) -> float:
        """
        Scales items to fit within the bed if they are too large,
        preserving aspect ratio.

        Returns the scale factor applied (1.0 if no scaling was needed).
        """
        config = get_context().config
        if not config or not config.machine:
            logger.warning(
                "Cannot fit/position imported items: "
                "machine dimensions unknown."
            )
            return 1.0

        # We must operate on the actual content (WorkPieces, Groups), not the
        # top-level containers (Layers).
        content_items = self._get_positionable_content(items)
        if not content_items:
            logger.warning("No positionable content found to fit/position.")
            return 1.0

        # Calculate the bounding box of the actual content.
        bbox = self._calculate_items_bbox(content_items)
        if not bbox:
            logger.warning(
                "Cannot fit/position imported items: no bounding box."
            )
            return 1.0

        bbox_x, bbox_y, bbox_w, bbox_h = bbox
        bed = bed_rect(config.machine)
        area_x, area_y, area_w, area_h = bed
        logger.debug(
            f"_scale_to_fit_if_oversized: bbox=({bbox_x:.2f}, "
            f"{bbox_y:.2f}, {bbox_w:.2f}, {bbox_h:.2f}), "
            f"bed="
            f"({area_x:.2f}, {area_y:.2f}, {area_w:.2f}, {area_h:.2f})"
        )

        # Scale to fit if necessary, preserving aspect ratio
        scale_factor = 1.0
        if not fits((bbox_w, bbox_h), bed):
            scale_w = area_w / bbox_w if bbox_w > 1e-9 else 1.0
            scale_h = area_h / bbox_h if bbox_h > 1e-9 else 1.0
            scale_factor = min(scale_w, scale_h)
            logger.info(
                f"Imported content scaled by {scale_factor:.4f} to fit "
                "the bed."
            )

        if scale_factor < 1.0:
            # The pivot for scaling should be the center of the bounding box
            bbox_center_x = bbox_x + bbox_w / 2
            bbox_center_y = bbox_y + bbox_h / 2

            # The transformation is: T(pivot) @ S(scale) @ T(-pivot)
            t_to_origin = Matrix.translation(-bbox_center_x, -bbox_center_y)
            s = Matrix.scale(scale_factor, scale_factor)
            t_back = Matrix.translation(bbox_center_x, bbox_center_y)
            transform_matrix = t_back @ s @ t_to_origin

            # Apply the group transform to each piece of content.
            for item in content_items:
                item.matrix = transform_matrix @ item.matrix

        return scale_factor

    def _place_at_nearest_free_spot(
        self, items: list[DocItem], position_mm: Point | None
    ):
        """
        Moves items, as one rigid piece, so their frame sits at the spot
        nearest to position_mm (the bed centre if None) where their
        outlines keep the import gap (Preferences, 1 mm by default) from
        every workpiece in the document and the frame stays inside the
        bed. Without such a spot they go to the
        position, overlapping, and a notice says so.

        The caller is responsible for calling _scale_to_fit_if_oversized()
        before this method.
        """
        config = get_context().config
        if not config or not config.machine:
            logger.warning(
                "Cannot fit/position imported items: "
                "machine dimensions unknown."
            )
            return

        frame = self._calculate_items_bbox(items)
        piece = [p for item in items for p in item_world_polygons(item)]
        if not frame or not piece:
            return
        fx, fy, fw, fh = frame
        bx, by, bw, bh = bed_rect(config.machine)
        tx, ty = position_mm or (bx + bw / 2, by + bh / 2)

        # The engine places the outlines; their margins inside the frame
        # move the target and the bed, so the frame is what is centred
        # and kept inside the bed.
        left = min(x for p in piece for x, _y in p) - fx
        right = fx + fw - max(x for p in piece for x, _y in p)
        bottom = min(y for p in piece for _x, y in p) - fy
        top = fy + fh - max(y for p in piece for _x, y in p)
        obstacles = [
            p
            for workpiece in self._editor.doc.all_workpieces
            for p in item_world_polygons(workpiece)
        ]
        placement = find_position(
            piece,
            obstacles,
            (bx + left, by + bottom, bw - left - right, bh - bottom - top),
            (tx + (left - right) / 2, ty + (bottom - top) / 2),
            # Both outlines may lie up to the tolerance inside the curves.
            clearance=config.import_gap_mm + 2 * OUTLINE_TOLERANCE_MM,
        )

        translation_matrix = Matrix.translation(placement.dx, placement.dy)
        for item in items:
            item.matrix = translation_matrix @ item.matrix
        logger.info(
            f"Placed {len(items)} imported item(s) at frame "
            f"({fx + placement.dx:.2f}, {fy + placement.dy:.2f}) mm, "
            f"fits={placement.fits}"
        )
        if not placement.fits:
            # This runs in the import's worker thread.
            self._task_manager.schedule_on_main_thread(
                self._editor.notification_requested.send,
                self,
                message=_(
                    "No free space on the bed: the import overlaps "
                    "other pieces."
                ),
            )

    def assemble_job_in_background(
        self,
        when_done: Callable[
            [BaseArtifactHandle | None, Exception | None], None
        ],
    ):
        """
        Asynchronously runs the full job assembly in a background process.
        This method is non-blocking and returns immediately.

        Args:
            when_done: A callback executed upon completion. It receives
                       an ArtifactHandle on success, or (None, error) on
                       failure.
        """
        self._editor.pipeline.generate_job_artifact(when_done=when_done)

    def export_rd_to_path(self, file_path: Path):
        """
        Asynchronously generates and exports a Ruida .rd job to a
        specific path. This is a non-blocking, fire-and-forget method
        for the UI. The written blob is byte-identical to what the
        Ruida driver would send to the machine.
        """
        artifact_store = self._editor.pipeline.artifact_store

        def _on_export_assembly_done(
            handle: BaseArtifactHandle | None,
            error: Exception | None,
        ):
            try:
                if error:
                    raise error

                with artifact_store.checkout_handle(handle) as artifact:
                    if not artifact:
                        raise ValueError(
                            "Assembly process returned no artifact."
                        )
                    if not isinstance(artifact, JobArtifact):
                        raise TypeError("Expected a JobArtifact for export.")

                    machine = get_context().config.machine
                    if machine is None:
                        raise ValueError("No machine is configured.")

                    export_rd(
                        artifact.ops,
                        machine,
                        self._editor.doc,
                        file_path,
                    )

                    logger.info(
                        f"Successfully exported Ruida job to {file_path}"
                    )
                    msg = _("Export successful: {name}").format(
                        name=file_path.name
                    )
                    self._editor.notification_requested.send(self, message=msg)

            except Exception as e:
                logger.error(
                    f"Ruida job export to {file_path} failed.", exc_info=e
                )
                self._editor.notification_requested.send(
                    self, message=_("Export failed: {error}").format(error=e)
                )

        self.assemble_job_in_background(when_done=_on_export_assembly_done)

    def export_object_to_path(self, file_path: Path, workpiece: WorkPiece):
        """
        Exports a workpiece to a file.

        Supports multiple formats based on file extension:
        - .rfs: SwiftCut Sketch (parametric, sketch-based only)
        - .svg: SVG format
        - .dxf: DXF format

        This is a synchronous method for the UI.
        """
        ext = file_path.suffix.lower()
        if ext == ".rfs":
            return self._export_sketch_to_rfs(file_path, workpiece)

        geo = workpiece.get_world_geometry()
        if geo is None or geo.is_empty():
            raise ValueError(
                "Cannot export: The selected item has no geometry."
            )

        if ext == ".svg":
            exporter = GeometrySvgExporter(geo)
        elif ext == ".dxf":
            exporter = GeometryDxfExporter(geo)
        else:
            raise ValueError(f"Unsupported export format: {ext}")

        return self._do_export(file_path, exporter)

    def _export_sketch_to_rfs(
        self, file_path: Path, workpiece: WorkPiece
    ) -> bool:
        """Export a sketch-based workpiece to RFS format."""
        exporter_cls = exporter_registry.get_by_extension(file_path.suffix)
        if not exporter_cls:
            raise ValueError(
                f"No exporter registered for extension {file_path.suffix}"
            )
        exporter = cast(type[Exporter], exporter_cls)(workpiece)
        return self._do_export(file_path, exporter)

    def _do_export(self, file_path: Path, exporter) -> bool:
        """Execute the export and handle notifications."""
        try:
            data = exporter.export()
            file_path.write_bytes(data)
            logger.info(f"Successfully exported object to {file_path}")
            msg = _("Object exported successfully.")
            self._editor.notification_requested.send(self, message=msg)
            return True
        except Exception as e:
            logger.error(f"Failed to export object to {file_path}", exc_info=e)
            self._editor.notification_requested.send(
                self,
                message=_("Failed to export object: {error}").format(
                    error=str(e)
                ),
            )
            return False

    def export_document_to_path(self, file_path: Path) -> bool:
        """
        Exports all workpieces in the document to a file.

        Supports multiple formats based on file extension:
        - .svg: SVG format
        - .dxf: DXF format

        This is a synchronous method for the UI.
        """
        geometries = []
        for wp in self._editor.doc.get_descendants(WorkPiece):
            geo = wp.get_world_geometry()
            if geo is not None and not geo.is_empty():
                geometries.append(geo)

        if not geometries:
            self._editor.notification_requested.send(
                self,
                message=_("Cannot export: Document has no geometry."),
            )
            return False

        ext = file_path.suffix.lower()
        if ext == ".svg":
            from ..image.svg.exporter import MultiGeometrySvgExporter

            exporter = MultiGeometrySvgExporter(geometries)
        elif ext == ".dxf":
            from ..image.dxf.exporter import MultiGeometryDxfExporter

            exporter = MultiGeometryDxfExporter(geometries)
        else:
            raise ValueError(f"Unsupported export format: {ext}")

        try:
            data = exporter.export()
            file_path.write_bytes(data)
            logger.info(f"Successfully exported document to {file_path}")
            msg = _("Document exported successfully.")
            self._editor.notification_requested.send(self, message=msg)
            return True
        except Exception as e:
            logger.error(
                f"Failed to export document to {file_path}", exc_info=e
            )
            self._editor.notification_requested.send(
                self,
                message=_("Failed to export document: {error}").format(
                    error=str(e)
                ),
            )
            return False

    def save_project_to_path(self, file_path: Path):
        """
        Saves the current document to a .ryp project file.
        This is a synchronous method for the UI.
        """
        try:
            write_project(file_path, project_json(self._editor.doc))
            self._editor.set_file_path(file_path)
            self._editor.mark_as_saved()
            logger.info(f"Successfully saved project to {file_path}")
            msg = _("Project saved: {name}").format(name=file_path.name)
            self._editor.notification_requested.send(self, message=msg)
            return True
        except Exception as e:
            logger.error(f"Failed to save project to {file_path}", exc_info=e)
            self._editor.notification_requested.send(
                self, message=_("Save failed: {error}").format(error=str(e))
            )
            return False

    @staticmethod
    def _read_project_content(file_path: Path) -> str:
        if zipfile.is_zipfile(file_path):
            with zipfile.ZipFile(file_path, "r") as zf:
                return zf.read("project.json").decode("utf-8")
        return file_path.read_text(encoding="utf-8")

    def load_project_from_path(self, file_path: Path, untitled=False):
        """
        Loads a .ryp project file and replaces the current document.
        This is a synchronous method for the UI.

        With untitled, the document opens as a copy: no file path, so
        a save asks where, and the file read is never written over.
        """
        return self._load_project(
            file_path, untitled, lambda: self._build_project_doc(file_path)
        )

    def load_project_in_background(
        self,
        file_path: Path,
        then: Callable[[bool], None],
        untitled=False,
    ):
        """
        Loads a .ryp project like load_project_from_path, without
        freezing the window: the file is read and its document built in
        a background task (reading and building 3000 shapes takes
        longer than a quarter second); the document replaces the
        current one on the main thread, and then(success) runs there
        (success False when the load was cancelled). A load asked for
        while one is building replaces it; then is not called for the
        replaced one. Imports wait for the load (see loading).
        """
        if not file_path.exists():
            then(self._load_project(file_path, untitled, None))
            return
        if self._load_token is None:
            # The editor is busy until the document is in (scripts and
            # --exit wait for it), however many loads replace this one.
            self._editor.notify_task_started()
        token = self._load_token = object()
        self._no_load.clear()

        def when_done(task):
            if token is not self._load_token:
                return  # Replaced by a later load.
            success = False
            try:
                if not (
                    task.is_cancelled() or task.get_status() == "canceled"
                ):
                    # task.result raises what reading and building
                    # raised.
                    success = self._load_project(
                        file_path, untitled, task.result
                    )
            finally:
                self._load_token = None
                self._no_load.set()
                try:
                    then(success)
                finally:
                    self._editor.notify_task_ended()

        try:
            self._task_manager.run_thread(
                self._build_project_doc,
                file_path,
                key="load-project",
                when_done=when_done,
            )
        except Exception:
            self._load_token = None
            self._no_load.set()
            self._editor.notify_task_ended()
            raise

    def _build_project_doc(self, file_path: Path):
        """
        Reads a .ryp project file and builds its document: (document,
        the file's stamp as read, None if it changed while read).
        """
        from ..core.doc import Doc
        from .recovery import file_stamp

        stamp = file_stamp(file_path)
        file_content = self._read_project_content(file_path)
        if file_stamp(file_path) != stamp:
            stamp = None
        doc_dict = json.loads(file_content)
        return Doc.from_dict(doc_dict), stamp

    def _load_project(self, file_path: Path, untitled, build):
        """
        Replaces the current document with the one build() gives (it
        may raise what reading and building the file raises), and
        reports what the load found.
        """
        try:
            if not file_path.exists():
                msg = _("File not found: {name}").format(name=file_path.name)
                self._editor.notification_requested.send(self, message=msg)
                return False

            new_doc, stamp = build()

            old_doc, was_saved = self._editor.doc, self._editor.is_saved
            try:
                self._editor.set_doc(new_doc)
            except Exception:
                self._editor.set_doc(old_doc)
                if was_saved:
                    self._editor.mark_as_saved()
                raise
            self._editor.set_file_path(None if untitled else file_path)
            if not untitled:
                # The file as read: a save elsewhere since is not it.
                self._editor.file_stamp = stamp
            self._editor.mark_as_saved()
            self._editor.doc.updated.send(self._editor.doc)

            try:
                self._report_opened(new_doc)
            except Exception:
                # The project is open by now, whatever became of these.
                logger.exception("Could not tell what the load found")

            logger.info(f"Successfully loaded project from {file_path}")
            return True
        except json.JSONDecodeError as e:
            logger.error(
                f"Failed to parse project file {file_path}: {e}",
                exc_info=e,
            )
            self._editor.notification_requested.send(
                self, message=_("Invalid project file format")
            )
            return False
        except Exception as e:
            logger.error(
                f"Failed to load project from {file_path}", exc_info=e
            )
            self._editor.notification_requested.send(
                self, message=_("Load failed: {error}").format(error=str(e))
            )
            return False

    def _report_opened(self, new_doc) -> None:
        """Says what the project just opened has that needs a look."""
        from ..core.asset import UnknownAsset

        if new_doc.converted_step_types:
            self._editor.notification_requested.send(
                self,
                message=_(
                    "Shrink Wrap and Wavefront steps are no longer "
                    "available; they were converted to Cut."
                ),
                persistent=True,
            )

        labels = _unsupported_coolant_labels(
            new_doc, self._editor.context.machine
        )
        if labels:
            self._editor.notification_requested.send(
                self,
                message=_(
                    "This project uses cooling methods not supported by "
                    "the current machine: {methods}"
                ).format(methods=", ".join(labels)),
                persistent=True,
            )

        unknown_assets = [
            asset
            for asset in new_doc.get_all_assets()
            if isinstance(asset, UnknownAsset)
        ]
        if unknown_assets:
            self._editor.notification_requested.send(
                self,
                message=_("{count} asset(s) require disabled addon(s)").format(
                    count=len(unknown_assets)
                ),
                persistent=True,
            )

        self.check_machine_fit()

    def off_bed_workpieces(self) -> list[WorkPiece]:
        """The workpieces that lie outside the active machine's bed."""
        machine = self._editor.context.machine
        if not machine:
            return []
        workpieces = self._editor.doc.all_workpieces
        return items_outside(workpieces, bed_rect(machine))

    def check_machine_fit(self) -> list[WorkPiece]:
        """
        Says, in persistent notices, when the document was last run on
        another machine and when workpieces lie outside the active
        machine's bed, and returns those workpieces. Nothing is moved
        or scaled.
        """
        machine = self._editor.context.machine
        if not machine:
            return []
        last_machine = self._editor.doc.last_machine
        if last_machine and last_machine != machine.name:
            self._editor.notification_requested.send(
                self,
                message=_("Last run on {last}; this is {machine}.").format(
                    last=last_machine, machine=machine.name
                ),
                persistent=True,
            )
        outside = self.off_bed_workpieces()
        if outside:
            width, height = machine.axis_extents
            self._editor.notification_requested.send(
                self,
                message=ngettext(
                    "{count} shape lies outside the {machine} bed "
                    "({width:g} x {height:g} mm).",
                    "{count} shapes lie outside the {machine} bed "
                    "({width:g} x {height:g} mm).",
                    len(outside),
                ).format(
                    count=len(outside),
                    machine=machine.name,
                    width=width,
                    height=height,
                ),
                persistent=True,
            )
        return outside

    def reimport_from_source_asset(
        self,
        source_asset: SourceAsset,
        vectorization_spec: VectorizationSpec,
        position_mm: Point | None = None,
        target_layer: Layer | None = None,
    ) -> ImportResult | None:
        """
        Re-run the import pipeline for an existing SourceAsset, producing
        fresh (or additional) workpieces from the original data.

        Unlike the normal import path, no new SourceAsset is added to the
        document -- the existing one is reused.
        """
        meta = source_asset.metadata
        importer_cls_name = meta.get("_importer_class")
        if not importer_cls_name:
            logger.warning(
                "Cannot reimport: SourceAsset has no _importer_class metadata"
            )
            return None
        importer_cls = importer_registry.get_by_name(importer_cls_name)
        if not importer_cls:
            logger.warning(
                f"Cannot reimport: importer '{importer_cls_name}' not "
                f"registered"
            )
            return None

        importer = importer_cls(
            data=source_asset.original_data,
            source_file=source_asset.source_file or Path("Untitled"),
        )
        import_result = importer.get_doc_items_for_reimport(
            source_asset, vectorization_spec
        )

        if not import_result or not import_result.payload:
            return import_result

        self._finalize_reimport(
            import_result.payload.items,
            position_mm,
            vectorization_spec,
            target_layer,
        )
        return import_result

    def _finalize_reimport(
        self,
        items: list[DocItem],
        position_mm: Point | None,
        vectorization_spec: VectorizationSpec | None = None,
        target_layer: Layer | None = None,
    ):
        """
        Commit reimported items to the document.

        Unlike _finalize_import_on_main_thread, this does NOT add a new
        SourceAsset -- the existing one is reused.
        """
        self._position_newly_imported_items(items, position_mm)

        mode = LayerImportMode.NEW_LAYERS
        if isinstance(vectorization_spec, PassthroughSpec):
            mode = vectorization_spec.layer_import_mode
        pairs = self._resolve_destinations(items, mode, target_layer)

        cmd_name = _("Re-Import")
        with self._editor.history_manager.transaction(cmd_name) as t:
            for owner, item in pairs:
                t.execute(
                    ListItemCommand(
                        owner_obj=owner,
                        item=item,
                        undo_command="remove_child",
                        redo_command="add_child",
                    )
                )

        dest_layers = []
        seen = set()
        for owner, _item in pairs:
            if isinstance(owner, Layer) and owner.uid not in seen:
                dest_layers.append(owner)
                seen.add(owner.uid)
        if dest_layers:
            self._editor.step.add_default_steps_for_layers(dest_layers)
