import logging
import warnings
from typing import TYPE_CHECKING, Any, Optional, cast
from xml.etree import ElementTree as ET

from ...core.vectorization_spec import TraceSpec
from ..base_renderer import Renderer, RenderSpecification
from ..ops_renderer import OPS_RENDERER, surface_to_vips
from ..svg.svg_fallback import (
    cairo_surface_to_vips,
    render_svg_to_cairo,
    svg_load_available,
)

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    import pyvips

if TYPE_CHECKING:
    from raygeo.geo import Matrix
    from raygeo.geo.types import Rect

    from ...core.source_asset_segment import SourceAssetSegment
    from ...core.workpiece import RenderContext
    from ...image.structures import ImportResult

logger = logging.getLogger(__name__)

# Source metadata of a project with pictures: whether a layer holds
# nothing else, by layer id.
PICTURE_LAYERS = "lightburn_picture_layers"


def shown_picture_layers(
    segment: Optional["SourceAssetSegment"], metadata: dict[str, Any]
) -> list[str]:
    """
    The layers whose pictures a workpiece of a LightBurn project is made
    of, none for one made of shapes.
    """
    layers = metadata.get(PICTURE_LAYERS, {})
    if segment is None:
        return []
    if segment.layer_id is not None:
        shown = [segment.layer_id]
    else:
        spec = segment.vectorization_spec
        shown = list(getattr(spec, "active_layer_ids", None) or layers)
    return shown if all(layers.get(layer) for layer in shown) else []


def _svg_window(
    segment: "SourceAssetSegment",
) -> tuple[float, float, float, float]:
    """
    The part of the picture SVG (Y down) a workpiece shows. Its crop
    window is in the project's coordinates (Y up), but counted from the
    top of the layer's box, as every piece split off a workpiece is.
    """
    x, y, width, height = cast("Rect", segment.crop_window_px)
    to_native = cast("Matrix", segment.normalization_matrix).invert()
    _left, bottom = to_native.transform_point((0.0, 0.0))
    _right, top = to_native.transform_point((1.0, 1.0))
    return x, (y - bottom) - top, width, height


class LightBurnRenderer(Renderer):
    def compute_render_spec(
        self,
        segment: Optional["SourceAssetSegment"],
        target_size: tuple[int, int],
        source_context: "RenderContext",
    ) -> "RenderSpecification":
        kwargs: dict[str, Any] = {
            "boundaries": source_context.boundaries,
        }
        data = source_context.data
        metadata = source_context.metadata
        if (
            segment is not None
            and segment.crop_window_px
            and PICTURE_LAYERS in metadata
        ):
            shown = shown_picture_layers(segment, metadata)
            if isinstance(segment.vectorization_spec, TraceSpec):
                kwargs["viewbox"] = _svg_window(segment)
            elif shown:
                kwargs["picture_layers"] = shown
                kwargs["viewbox"] = _svg_window(segment)
            else:
                data = b""
        return RenderSpecification(
            width=target_size[0],
            height=target_size[1],
            data=data,
            kwargs=kwargs,
            apply_mask=False,
        )

    def render_preview_image(
        self,
        import_result: "ImportResult",
        target_width: int,
        target_height: int,
    ) -> pyvips.Image | None:
        if not import_result.payload:
            return None

        source = import_result.payload.source
        data_to_render = source.base_render_data or source.original_data
        if not data_to_render:
            return None

        return self.render_base_image(
            data=data_to_render, width=target_width, height=target_height
        )

    def render_base_image(
        self,
        data: bytes,
        width: int,
        height: int,
        **kwargs,
    ) -> pyvips.Image | None:
        if data and data.startswith(b"<svg"):
            return self._render_svg_image(
                data,
                width,
                height,
                kwargs.get("picture_layers"),
                kwargs.get("viewbox"),
            )

        boundaries = kwargs.get("boundaries")
        if not boundaries or boundaries.is_empty():
            logger.warning("LightBurnRenderer: No boundaries or SVG data.")
            return None

        surface = OPS_RENDERER._render_to_cairo_surface(
            boundaries, width, height
        )
        if not surface:
            return None

        h, w = surface.get_height(), surface.get_width()
        vips_image = pyvips.Image.new_from_memory(
            surface.get_data(), w, h, 4, "uchar"
        )
        b, g, r, a = (
            vips_image[0],
            vips_image[1],
            vips_image[2],
            vips_image[3],
        )
        return r.bandjoin([g, b, a])

    def render_base_region(
        self,
        data: bytes,
        width: int,
        height: int,
        region: tuple[int, int, int, int],
        **kwargs,
    ) -> pyvips.Image | None:
        if data and data.startswith(b"<svg"):
            # svgload renders only the part read (see Renderer).
            return None
        boundaries = kwargs.get("boundaries")
        if not boundaries or boundaries.is_empty():
            return None
        surface = OPS_RENDERER._render_to_cairo_surface(
            boundaries, width, height, region
        )
        return surface_to_vips(surface) if surface else None

    def _render_svg_image(
        self,
        svg_data: bytes,
        width: int,
        height: int,
        layers: list[str] | None = None,
        viewbox: tuple[float, float, float, float] | None = None,
    ) -> pyvips.Image | None:
        """
        The project's pictures; only those of the layers, and only the
        viewbox stretched over the image, when these are given.
        """
        try:
            root = ET.fromstring(svg_data)
        except ET.ParseError:
            return None
        root.set("width", f"{width}px")
        root.set("height", f"{height}px")
        root.set("preserveAspectRatio", "xMidYMid meet")
        if viewbox is not None:
            root.set("preserveAspectRatio", "none")
            root.set("viewBox", " ".join(str(value) for value in viewbox))
        if layers is not None:
            for image in list(root):
                if image.get("data-layer") not in layers:
                    root.remove(image)
        svg_bytes = ET.tostring(root)
        try:
            if svg_load_available():
                return pyvips.Image.svgload_buffer(svg_bytes)
            surface = render_svg_to_cairo(svg_bytes, width, height)
            if surface:
                return cairo_surface_to_vips(surface)
        except pyvips.Error as e:
            logger.warning(f"Failed to render SVG image: {e}")
            return None
        return None


LIGHTBURN_RENDERER = LightBurnRenderer()
