import io
import logging
import math
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import replace
from gettext import gettext as _
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from raygeo.geo import Geometry
from raygeo.geo.types import Rect

from ...core.source_asset import SourceAsset
from ...core.vectorization_spec import (
    LayerImportMode,
    PassthroughSpec,
    VectorizationSpec,
)
from ...image.geo_renderer import render_geometry_to_png
from ..base_importer import (
    Importer,
    ImporterFeature,
)
from ..engine import NormalizationEngine
from ..import_tree import ImportTree
from ..structures import (
    ImportManifest,
    LayerGeometry,
    LayerInfo,
    ParsingResult,
    VectorizationResult,
)
from .dxf_tree import build_dxf_tree
from .renderer import DXF_RENDERER

if TYPE_CHECKING:
    import ezdxf.document
    import ezdxf.math

# ezdxf is imported where a drawing is read: it takes about 0.2 s,
# too long to pay before the window is up.

logger = logging.getLogger(__name__)

US_SURVEY_FOOT_MM = 1200000 / 3937

# $INSUNITS, but for the astronomical units (17 to 20).
units_to_mm = {
    0: 1.0,
    1: 25.4,
    2: 304.8,
    3: 1609344.0,
    4: 1.0,
    5: 10.0,
    6: 1000.0,
    7: 1000000.0,
    8: 0.0000254,
    9: 0.0254,
    10: 914.4,
    11: 0.0000001,
    12: 0.000001,
    13: 0.001,
    14: 100.0,
    15: 10000.0,
    16: 100000.0,
    21: US_SURVEY_FOOT_MM,
    22: US_SURVEY_FOOT_MM / 12,
    23: US_SURVEY_FOOT_MM * 3,
    24: US_SURVEY_FOOT_MM * 5280,
}


class DxfImporter(Importer):
    label = "DXF files (2D)"
    mime_types = ("image/vnd.dxf",)
    extensions = (".dxf",)
    features: ClassVar[set[ImporterFeature]] = {
        ImporterFeature.DIRECT_VECTOR,
        ImporterFeature.LAYER_SELECTION,
    }

    def __init__(self, data: bytes, source_file: Path | None = None):
        super().__init__(data, source_file)
        self._dxf_doc: ezdxf.document.Drawing | None = None  # type: ignore
        self._geometries_by_layer: dict[str | None, Geometry] = {}

    def scan(self) -> ImportManifest:
        import ezdxf
        from ezdxf.lldxf.const import DXFStructureError

        try:
            data_str = self.raw_data.decode("utf-8", errors="replace")
            normalized_str = data_str.replace("\r\n", "\n")
            doc = ezdxf.read(io.StringIO(normalized_str))  # type: ignore
        except DXFStructureError as e:
            logger.warning(f"DXF scan failed: {e}")
            self.add_error(_("DXF file structure is invalid: {}").format(e))
            return ImportManifest(
                title=self.source_file.name, errors=self._errors
            )
        except Exception as e:
            logger.exception("DXF scan error")
            self.add_error(
                _("Unexpected error while scanning DXF: {}").format(e)
            )
            return ImportManifest(
                title=self.source_file.name, errors=self._errors
            )

        # Count entities per layer to detect empty layers
        counts: defaultdict[str, int] = defaultdict(int)
        for _entity, layer_name, _transform in self._drawn_entities(doc):
            counts[layer_name] += 1

        # The LAYER table need not hold every layer that is drawn on.
        manifest_data = self._get_layer_manifest(doc)
        listed = {m["id"] for m in manifest_data}
        manifest_data += [
            {"id": name, "name": name} for name in counts if name not in listed
        ]
        layers = []
        for m in manifest_data:
            lid = m["id"]
            count = counts.get(lid, 0)
            layers.append(
                LayerInfo(id=lid, name=m["name"], feature_count=count)
            )

        bounds = self._get_bounds_mm(doc)
        size_mm = (bounds[2], bounds[3]) if bounds else None

        return ImportManifest(
            title=self.source_file.name,
            layers=layers,
            natural_size_mm=size_mm,
            warnings=self._warnings,
            errors=self._errors,
        )

    def build_tree(self, ppi: float | None = None) -> ImportTree | None:
        import ezdxf

        doc = self._dxf_doc
        if doc is None:
            data_str = self.raw_data.decode("utf-8", errors="replace")
            doc = ezdxf.read(io.StringIO(data_str.replace("\r\n", "\n")))
        return build_dxf_tree(self, doc)

    def create_source_asset(self, parse_result: ParsingResult) -> SourceAsset:
        _, _, w, h = parse_result.document_bounds
        width_mm = w * parse_result.native_unit_to_mm
        height_mm = h * parse_result.native_unit_to_mm

        thumbnail_data = self._render_thumbnail()

        source = SourceAsset(
            source_file=self.source_file,
            original_data=self.raw_data,
            renderer=DXF_RENDERER,
            metadata={"is_vector": True},
            thumbnail_data=thumbnail_data,
            width_mm=width_mm,
            height_mm=height_mm,
        )
        return source

    def _render_thumbnail(self, size: int = 256) -> bytes | None:
        merged = Geometry()
        for geo in self._geometries_by_layer.values():
            if geo:
                merged.extend(geo)
        if merged.is_empty():
            return None
        return render_geometry_to_png(
            merged,
            size,
            line_width=2.0,
            color=(0.2, 0.2, 0.2, 1.0),
        )

    def _merged_geometry(self) -> Geometry | None:
        if not self._geometries_by_layer:
            return None
        merged = Geometry()
        for geo in self._geometries_by_layer.values():
            if geo:
                merged.extend(geo)
        return merged if not merged.is_empty() else None

    def vectorize(
        self,
        parse_result: ParsingResult,
        spec: VectorizationSpec,
    ) -> VectorizationResult:
        """
        Prepares the final vector geometry based on the user's specification.
        This method is "spec-aware" and handles the merging of geometries
        if requested.
        """
        split_layers = False
        active_layers_set = None
        if isinstance(spec, PassthroughSpec):
            split_layers = spec.layer_import_mode != LayerImportMode.FLATTEN
            if spec.active_layer_ids:
                active_layers_set = set(spec.active_layer_ids)

        # Filter geometries based on the active layers in the spec
        geometries_to_process: dict[str | None, Geometry]
        if active_layers_set:
            geometries_to_process = {
                layer_id: geo
                for layer_id, geo in self._geometries_by_layer.items()
                if layer_id in active_layers_set
            }
        else:
            geometries_to_process = self._geometries_by_layer

        final_geometries: dict[str | None, Geometry]
        if split_layers:
            # For a "split" strategy, return the dictionary of individual
            # layer geometries.
            final_geometries = geometries_to_process
        else:
            # For a "merge" strategy, combine all active geometries into a
            # single Geometry object under the `None` key.
            merged_geo = Geometry()
            for geo in geometries_to_process.values():
                merged_geo.extend(geo)
            final_geometries = {None: merged_geo}

        # Hack: Updating the parsing result bounds if layers were filtered
        # is a violation of the pipelines sequential nature. Ideally this
        # updated window would be communicated back to the layout engine in a
        # cleaner way. However, for now this ensures that the preview renderer
        # and layout engine remain in sync when layers are filtered out.

        # If we have filtered layers, we must recalculate the bounds in the
        # parsing result. Otherwise, the preview renderer (which renders based
        # on the filtered geometry) and the layout engine (which uses the
        # original whole-doc parsing result for the background image) will
        # disagree, causing the vector overlay to drift from the image.
        final_parse_result = parse_result
        if active_layers_set:
            union_bounds = self._calculate_geometry_union(
                final_geometries.values()
            )
            if union_bounds:
                final_parse_result = self._update_parse_result_bounds(
                    parse_result, union_bounds
                )

        return VectorizationResult(
            geometries_by_layer=final_geometries,
            source_parse_result=final_parse_result,
        )

    def _calculate_geometry_union(
        self, geometries: Iterable[Geometry]
    ) -> Rect | None:
        """Calculates the bounding box of a collection of geometries."""
        min_x, min_y, max_x, max_y = (
            float("inf"),
            float("inf"),
            float("-inf"),
            float("-inf"),
        )
        has_content = False

        for geo in geometries:
            if not geo or geo.is_empty():
                continue
            gx1, gy1, gx2, gy2 = geo.rect()
            min_x = min(min_x, gx1)
            min_y = min(min_y, gy1)
            max_x = max(max_x, gx2)
            max_y = max(max_y, gy2)
            has_content = True

        if not has_content:
            return None

        return (min_x, min_y, max_x - min_x, max_y - min_y)

    def _update_parse_result_bounds(
        self,
        original: ParsingResult,
        new_bounds: Rect,
    ) -> ParsingResult:
        """
        Creates a new ParsingResult with updated bounds and transform matrices
        to reflect a subset of the original document.
        """
        x, y, w, h = new_bounds
        scale = original.native_unit_to_mm

        # Recalculate world frame of reference (mm)
        new_world_frame = (x * scale, y * scale, w * scale, h * scale)

        # Create a temp result to allow the Engine to calculate the matrix
        # mapping the new bounds to the new world frame.
        # Note: We must preserve is_y_down=False for DXF (Y-Up).
        temp_result = replace(
            original,
            document_bounds=new_bounds,
            world_frame_of_reference=new_world_frame,
        )

        bg_item = NormalizationEngine.calculate_layout_item(
            new_bounds, temp_result
        )

        return replace(
            original,
            document_bounds=new_bounds,
            world_frame_of_reference=new_world_frame,
            background_world_transform=bg_item.world_matrix,
        )

    def _get_layer_manifest(self, doc) -> list[dict[str, str]]:
        return [
            {"id": layer.dxf.name, "name": layer.dxf.name}
            for layer in doc.layers
            if layer.dxf.name.lower() != "defpoints"
        ]

    def parse(self) -> ParsingResult | None:
        import ezdxf
        from ezdxf.lldxf.const import DXFStructureError

        try:
            data_str = self.raw_data.decode("utf-8", errors="replace")
            normalized_str = data_str.replace("\r\n", "\n")
            doc = ezdxf.read(io.StringIO(normalized_str))  # type: ignore
            self._dxf_doc = doc
        except DXFStructureError as e:
            self._dxf_doc = None
            self.add_error(_("DXF file is corrupt or invalid: {}").format(e))
            return None

        # 1. Bounds
        doc_bounds = self._get_bounds_native(self._dxf_doc)
        if not doc_bounds:
            doc_bounds = (0.0, 0.0, 0.0, 0.0)

        # 2. Extract with Flattening & Sorting
        geometries_by_layer = self._extract_geometries(self._dxf_doc)
        self._geometries_by_layer = geometries_by_layer

        # 3. Consolidate (Adaptive Tolerance)
        w, h = doc_bounds[2], doc_bounds[3]
        adaptive_tolerance = self._gap_tolerance(doc, math.hypot(w, h))

        for layer_name, geo in geometries_by_layer.items():
            if geo and not geo.is_empty():
                geo.close_gaps(tolerance=adaptive_tolerance)

        # 4. Create temporary result to calculate transforms
        native_unit_to_mm = self._get_scale_to_mm(self._dxf_doc)
        temp_result = ParsingResult(
            document_bounds=doc_bounds,
            native_unit_to_mm=native_unit_to_mm,
            is_y_down=False,
            layers=[],
            # Dummy values, will be replaced
            world_frame_of_reference=(0, 0, 0, 0),
            background_world_transform=None,  # type: ignore
        )

        # 5. Calculate authoritative frames using centralized logic
        x, y, w, h = doc_bounds
        world_frame = (
            x * native_unit_to_mm,
            y * native_unit_to_mm,
            w * native_unit_to_mm,
            h * native_unit_to_mm,
        )
        bg_layout_item = NormalizationEngine.calculate_layout_item(
            doc_bounds, temp_result
        )

        # 6. Final Result
        result = ParsingResult(
            document_bounds=doc_bounds,
            native_unit_to_mm=native_unit_to_mm,
            is_y_down=False,
            layers=[],
            world_frame_of_reference=world_frame,
            background_world_transform=bg_layout_item.world_matrix,
        )

        for layer_name, geo in geometries_by_layer.items():
            if layer_name is None or geo.is_empty():
                continue

            min_x, min_y, max_x, max_y = geo.rect()
            w = max_x - min_x
            h = max_y - min_y

            result.layers.append(
                LayerGeometry(
                    layer_id=layer_name,
                    name=layer_name,
                    content_bounds=(min_x, min_y, w, h),
                )
            )

        return result

    def _layer_name(self, entity, doc, insert_layer: str | None) -> str:
        """
        The layer an entity is on, as the LAYER table spells it if it
        holds it: upper and lower case are alike in a DXF. What a block
        draws on layer 0 is on insert_layer, the layer of its insert.
        """
        name = entity.dxf.layer
        if name == "0" and insert_layer is not None:
            return insert_layer
        if doc.layers.has_entry(name):
            return doc.layers.get(name).dxf.name
        return name

    @staticmethod
    def _copies(insert) -> Iterable:
        """
        An insert as the single inserts it stands for: one with rows
        and columns places its block once in each cell.
        """
        return insert.multi_insert() if insert.mcount > 1 else (insert,)

    @staticmethod
    def _attribs(insert) -> list:
        """
        The attributes (texts) an insert shows. They are placed beside
        the insert, not in its block.
        """
        return [a for a in insert.attribs if not a.is_invisible]

    def _drawn_entities(self, doc) -> Iterator[tuple]:
        """
        Every entity the drawing shows as (entity, layer, transform):
        those of a block once for each insert, with the transform that
        takes them to the drawing.
        """
        import ezdxf.math

        def walk(entities, transform: ezdxf.math.Matrix44, insert_layer=None):
            for entity in entities:
                kind = entity.dxftype()
                layer_name = self._layer_name(entity, doc, insert_layer)
                if kind == "INSERT":
                    if entity.dxf.name not in doc.blocks:
                        continue
                    # Transform Composition: ezdxf matrices take row
                    # vectors, so the insert's own matrix comes first,
                    # its parent's after.
                    for insert in self._copies(entity):
                        yield from walk(
                            doc.blocks.get(insert.dxf.name),
                            insert.matrix44() @ transform,
                            layer_name,
                        )
                        yield from walk(
                            self._attribs(insert), transform, layer_name
                        )
                    continue
                # An ATTDEF is a template: its insert holds the text.
                if layer_name.lower() != "defpoints" and kind != "ATTDEF":
                    yield entity, layer_name, transform

        yield from walk(doc.modelspace(), ezdxf.math.Matrix44())

    def _entity_paths(self, entity, transform) -> list:
        """
        An entity's ezdxf paths, text as outlines, taken to the drawing
        by transform.
        """
        import ezdxf.path
        from ezdxf.addons import text2path

        kind = entity.dxftype()
        try:
            if kind == "MTEXT" or (
                kind == "ATTRIB" and entity.has_embedded_mtext_entity
            ):
                return [
                    path
                    for part in self._mtext_parts(entity)
                    for path in self._entity_paths(part, transform)
                ]
            if kind in ("TEXT", "ATTRIB"):
                paths = text2path.make_paths_from_entity(entity)
            else:
                paths = [ezdxf.path.make_path(entity)]  # type: ignore
            return [path.transform(transform) for path in paths]
        except Exception:
            logger.debug(
                "Failed to convert DXF entity %s", kind, exc_info=True
            )
            return []

    @staticmethod
    def _mtext_parts(entity) -> list:
        """
        The words of an MTEXT (or of an ATTRIB that holds one) as TEXT,
        with the lines drawn at them. Its background is an area, not a
        line to cut.
        """
        from ezdxf.addons.mtxpl import MTextExplode
        from ezdxf.layouts.base import VirtualLayout

        doc = entity.doc
        if entity.dxftype() == "ATTRIB":
            entity = entity.virtual_mtext_entity()
            entity.doc = doc
        if not doc.styles.has_entry(entity.dxf.style):
            entity = entity.copy()
            entity.dxf.style = "Standard"
        layout = VirtualLayout()
        with MTextExplode(layout, doc) as renderer:
            renderer.explode(entity, destroy=False)
        parts = [part for part in layout if part.dxftype() != "SOLID"]
        for part in parts:
            part.doc = doc  # Its text style is looked up there.
        return parts

    def _extract_geometries(self, doc) -> dict[str | None, Geometry]:
        """
        Recursively extracts, flattens, sorts, and consumes DXF entities.
        Sorting is critical for creating continuous paths from scrambled
        modelspace entities.
        """
        raw_paths_by_layer: defaultdict[str, list] = defaultdict(list)

        # 1. Collect all paths (Disordered)
        for entity, layer_name, transform in self._drawn_entities(doc):
            raw_paths_by_layer[layer_name].extend(
                self._entity_paths(entity, transform)
            )

        # 2. Sort/Chain paths and Consume
        final_geometries = {}
        join = self._join_distance(doc)
        for layer_name, paths in raw_paths_by_layer.items():
            if not paths:
                continue

            # Sort paths so end[i] approx== start[i+1]
            sorted_paths = self._chain_paths(paths, join)

            geo = Geometry()
            for path in sorted_paths:
                self._consume_native_path(geo, path, join)

            if not geo.is_empty():
                final_geometries[layer_name] = geo

        return final_geometries

    def _chain_paths(self, paths: list, join: float) -> list:
        """
        Greedy sorting of paths to restore continuity.
        Groups paths that share endpoints into contiguous chains.
        """
        if not paths:
            return []

        # Index start points for O(1) lookups
        # Precision: ten times the distance at which ends are joined
        precision = 0.1 / join
        start_map: defaultdict[tuple[int, int], list[int]] = defaultdict(list)

        for i, p in enumerate(paths):
            s = p.start
            key = (int(s.x * precision), int(s.y * precision))
            start_map[key].append(i)

        ordered = []
        visited = [False] * len(paths)

        for i in range(len(paths)):
            if visited[i]:
                continue

            # Start a new chain
            current_idx = i
            while True:
                visited[current_idx] = True
                p = paths[current_idx]
                ordered.append(p)

                # Look for a path starting where this one ends
                e = p.end
                end_key = (int(e.x * precision), int(e.y * precision))

                candidates = start_map.get(end_key)
                next_idx = -1

                if candidates:
                    for c_idx in candidates:
                        if not visited[c_idx]:
                            next_idx = c_idx
                            break

                if next_idx != -1:
                    current_idx = next_idx
                else:
                    # Chain broken
                    break

        return ordered

    def _consume_native_path(self, geo: Geometry, path, join: float):
        from ezdxf.path import Command

        if not path:
            return

        start = path.start

        # Check continuity with the *internal* geometry cursor
        is_continuous = False
        if not geo.is_empty():
            lx, ly, lz = geo.get_last_point()
            if (lx - start.x) ** 2 + (ly - start.y) ** 2 + (
                lz - start.z
            ) ** 2 < join**2:
                is_continuous = True

        if not is_continuous:
            geo.move_to(start.x, start.y, start.z)

        for cmd in path.commands():
            end = cmd.end
            if cmd.type == Command.LINE_TO:
                geo.line_to(end.x, end.y, end.z)
            elif cmd.type == Command.CURVE4_TO:
                c1, c2 = cmd.ctrl1, cmd.ctrl2
                geo.bezier_to(end.x, end.y, c1.x, c1.y, c2.x, c2.y, z=end.z)
            elif cmd.type == Command.CURVE3_TO:
                start_x, start_y, _ = geo.get_last_point()
                ctrl = cmd.ctrl
                c1x = start_x + (2 / 3) * (ctrl.x - start_x)
                c1y = start_y + (2 / 3) * (ctrl.y - start_y)
                c2x = end.x + (2 / 3) * (ctrl.x - end.x)
                c2y = end.y + (2 / 3) * (ctrl.y - end.y)
                geo.bezier_to(end.x, end.y, c1x, c1y, c2x, c2y, z=end.z)
            elif cmd.type == Command.MOVE_TO:
                # Check internal continuity of the path object itself
                cx, cy, cz = geo.get_last_point()
                if (cx - end.x) ** 2 + (cy - end.y) ** 2 + (
                    cz - end.z
                ) ** 2 > join**2:
                    geo.move_to(end.x, end.y, end.z)

    def _get_scale_to_mm(self, doc, default: float = 1.0) -> float:
        # Without a HEADER section ezdxf makes one, in metres.
        if b"$INSUNITS" not in self.raw_data:
            return default
        insunits = doc.header.get("$INSUNITS", 0)
        return units_to_mm.get(insunits, default) or default

    def _join_distance(self, doc) -> float:
        """
        How near two ends are one point, in drawing units: 0.0001, but
        never over 0.01 mm.
        """
        return min(1e-4, 0.01 / self._get_scale_to_mm(doc))

    def _gap_tolerance(self, doc, diagonal: float) -> float:
        """
        The gap that is closed in a drawing with this diagonal: 0.01
        mm, or more in a large one. All in drawing units.
        """
        return max(0.01 / self._get_scale_to_mm(doc), diagonal / 20000.0)

    def _get_bounds_native(self, doc):
        from ezdxf import bbox

        entity_bbox = bbox.extents(doc.modelspace(), fast=True)
        if not entity_bbox.has_data:
            return None
        min_p, max_p = entity_bbox.extmin, entity_bbox.extmax
        return (min_p.x, min_p.y, (max_p.x - min_p.x), (max_p.y - min_p.y))

    def _get_bounds_mm(self, doc):
        from ezdxf import bbox

        entity_bbox = bbox.extents(doc.modelspace(), fast=True)
        if not entity_bbox.has_data:
            return None
        min_p, max_p = entity_bbox.extmin, entity_bbox.extmax
        scale = self._get_scale_to_mm(doc)
        return (
            min_p.x * scale,
            min_p.y * scale,
            (max_p.x - min_p.x) * scale,
            (max_p.y - min_p.y) * scale,
        )
