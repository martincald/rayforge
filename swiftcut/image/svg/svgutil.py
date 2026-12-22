import logging
import re
import warnings
import zlib
from gettext import gettext as _
from typing import Any
from xml.etree import ElementTree as ET

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    import pyvips

from raygeo.geo.types import Rect
from raygeo.svg import svg_string_to_geometries_by_color
from raygeo.svg.color import ColorAttr
from raygeo.svg.length import parse_svg_length, svg_length_to_mm
from raygeo.svg.metadata import extract_svg_metadata

from .svg_fallback import (
    cairo_surface_to_vips,
    render_svg_to_cairo,
    svg_load_available,
)

logger = logging.getLogger(__name__)

# A DOCTYPE without an internal subset ("[ ... ]"), after the optional
# BOM, XML declaration and comments. Quoted ids may contain > or [.
_DOCTYPE_RE = re.compile(
    rb"\A((?:\xef\xbb\xbf)?\s*(?:<\?xml.*?\?>\s*)?(?:<!--.*?-->\s*)*)"
    rb"<!DOCTYPE(?:[^>\[\"']|\"[^\"]*\"|'[^']*')*>",
    re.DOTALL | re.IGNORECASE,
)

# The XML declaration, up to and with the name of its encoding.
_ENCODING_RE = re.compile(
    r"""\A(\s*<\?xml[^>]*?\sencoding\s*=\s*["'])([\w.:-]+)"""
)


def utf8_svg(data: bytes) -> bytes:
    """
    The SVG in UTF-8, the one encoding raygeo reads, by its byte order
    mark or its XML declaration, which then says UTF-8. Data already in
    UTF-8, or that its encoding does not read, comes back unchanged.
    """
    codec = None
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        codec = "utf-16"
    elif data[:4] == b"<\0?\0":
        codec = "utf-16-le"
    elif data[:4] == b"\0<\0?":
        codec = "utf-16-be"
    elif match := _ENCODING_RE.match(data[:200].decode("latin-1")):
        codec = match.group(2).lower()
        if codec.startswith(("utf-16", "utf16")):
            # Not so, its declaration being in single bytes: .NET
            # writes this in a file it then saves as UTF-8.
            codec = "utf-8-sig"
        elif codec in ("utf-8", "utf8"):
            return data
    if codec is None:
        return data
    try:
        text = data.decode(codec)
    except (LookupError, UnicodeDecodeError):
        return data
    return _ENCODING_RE.sub(r"\1UTF-8", text, count=1).encode("utf-8")


def strip_doctype(data: bytes) -> bytes:
    """
    Removes a plain <!DOCTYPE ...> (Illustrator, Affinity style), which
    the SVG parser of raygeo 1.38 rejects. A DOCTYPE with an internal
    subset is left alone: no entities are expanded.
    """
    return _DOCTYPE_RE.sub(rb"\1", data, count=1)


MAX_SVGZ_BYTES: int = 200 * 1024 * 1024
"""Largest decompressed size accepted for an SVGZ file (200 MB)."""


class SvgzError(ValueError):
    """An SVGZ file that cannot be unpacked. The message is for the user."""


def unpack_svgz(data: bytes, limit: int | None = None) -> bytes:
    """
    Returns the plain SVG inside gzip data (Inkscape's .svgz). Data
    that does not start with the gzip signature is returned as is.
    The unpacking stops at limit bytes, so a small file that expands
    without bound (a zip bomb) is refused, not loaded into memory.
    Raises SvgzError for corrupt or oversized data.
    """
    if data[:2] != b"\x1f\x8b":
        return data
    limit = MAX_SVGZ_BYTES if limit is None else limit
    out = bytearray()
    rest = data
    try:
        while rest:
            d = zlib.decompressobj(wbits=31)
            while rest and not d.eof:
                out += d.decompress(rest, limit + 1 - len(out))
                if len(out) > limit:
                    raise SvgzError(
                        _(
                            "This SVGZ file is too large when unpacked "
                            "(more than {mb} MB)."
                        ).format(mb=limit // (1024 * 1024))
                    )
                rest = d.unconsumed_tail
                if not rest:
                    break
            if not d.eof:
                raise zlib.error("truncated")
            rest = d.unused_data
    except zlib.error:
        raise SvgzError(
            _("This SVGZ file is damaged and could not be unpacked.")
        ) from None
    return bytes(out)


# A standard fallback conversion factor for pixel units. Corresponds to 96 DPI.
PPI: float = 96.0
"""Standard Pixels Per Inch, used for fallback conversions."""

MM_PER_PX: float = 25.4 / PPI
"""Conversion factor for pixels to millimeters, based on 96 PPI."""

ILLUSTRATOR_PPI: float = 72.0
"""User units per inch of an Illustrator SVG: a user unit is a point."""

# What Illustrator leaves in an SVG it writes, beside its generator
# comment: its namespace (xmlns:i) and layer and group names
# (data-name). Each starts with a literal, which keeps a search of a
# large file fast.
_ILLUSTRATOR_GENERATOR = b"Adobe Illustrator"
_ILLUSTRATOR_ATTRIBUTES = (
    re.compile(rb"xmlns:i\s*="),
    re.compile(rb"data-name\s*="),
)

# Raygeo bucket key for shapes whose chosen color attribute is `none` or
# unset. These shapes have no color but still contain real geometry.
NO_COLOR_KEY: str = "_no_color"

INKSCAPE_NS = "http://www.inkscape.org/namespaces/inkscape"
SVG_NS = "http://www.w3.org/2000/svg"

# Tags that represent vector geometry
SHAPE_TAGS = {
    "path",
    "rect",
    "circle",
    "ellipse",
    "line",
    "polyline",
    "polygon",
    "text",
    "image",
}

# Top-level elements that draw nothing themselves: beside layer groups
# they do not make a file layerless.
NON_DRAWING_TAGS = {
    "defs",
    "style",
    "metadata",
    "title",
    "desc",
    "clipPath",
    "mask",
    "symbol",
    "linearGradient",
    "radialGradient",
    "pattern",
    "marker",
    "filter",
    "script",
}


# Register namespaces to prevent ElementTree from mangling them (ns0:tags)
try:
    ET.register_namespace("", SVG_NS)
    ET.register_namespace("inkscape", INKSCAPE_NS)
    ET.register_namespace(
        "sodipodi", "http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd"
    )
    ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
except ValueError:
    pass  # Best effort registration


def _page_lengths(root: ET.Element) -> tuple[float, str, float, str] | None:
    """
    An SVG's width and height, each a value and its unit; without
    either, its viewBox's width and height in user units (no unit).
    None when it has neither.
    """
    w_str = root.get("width")
    h_str = root.get("height")
    if w_str and h_str:
        w_val, w_unit = parse_svg_length(w_str)
        h_val, h_unit = parse_svg_length(h_str)
        return float(w_val), w_unit, float(h_val), h_unit
    vb_str = root.get("viewBox")
    if w_str or h_str or not vb_str:
        return None
    _vb_x, _vb_y, vb_w, vb_h = map(float, vb_str.replace(",", " ").split())
    return vb_w, "", vb_h, ""


def _get_margins_from_data(
    data: bytes,
) -> Rect:
    """
    Calculates content margins as ratios from raw SVG data using pyvips.
    Returns (left, top, right, bottom) margins as fractions of total size.
    """
    if not data:
        return 0.0, 0.0, 0.0, 0.0

    try:
        root = ET.fromstring(data)

        # 1. Get original dimensions to determine aspect ratio.
        lengths = _page_lengths(root)
        if lengths is None:
            return 0.0, 0.0, 0.0, 0.0  # Cannot determine aspect ratio.

        # Normalise to numeric values (unit suffix is handled separately)
        orig_w, _w_unit, orig_h, _h_unit = lengths

        if orig_w <= 0 or orig_h <= 0:
            return 0.0, 0.0, 0.0, 0.0

        aspect_ratio = orig_w / orig_h

        # 2. Calculate proportional dimensions for rendering.
        measurement_size = 4096.0  # Use a larger size for better precision
        if aspect_ratio > 1:  # Wider than tall
            render_w = measurement_size
            render_h = measurement_size / aspect_ratio
        else:  # Taller than wide or square
            render_h = measurement_size
            render_w = measurement_size * aspect_ratio

        # 3. Modify SVG for a large, proportional render.
        root.set("width", f"{render_w}px")
        root.set("height", f"{render_h}px")
        root.set("preserveAspectRatio", "none")

        # Create viewBox if it's missing, which is crucial for the renderer
        # to have a coordinate system.
        if not root.get("viewBox"):
            root.set("viewBox", f"0 0 {orig_w} {orig_h}")

        # Add overflow:visible to ensure all geometry, including parts
        # defined by control points outside the viewBox, is rendered for
        # accurate margin calculation.
        root.set("style", "overflow: visible")

        if svg_load_available():
            img = pyvips.Image.svgload_buffer(ET.tostring(root))
        else:
            surface = render_svg_to_cairo(
                ET.tostring(root), int(render_w), int(render_h)
            )
            if not surface:
                return 0.0, 0.0, 0.0, 0.0
            img = cairo_surface_to_vips(surface)
            if not img:
                return 0.0, 0.0, 0.0, 0.0

        if img.bands < 4:
            img = img.bandjoin(255)  # Ensure alpha channel for trimming

        # Create a sharp, binary mask from the alpha channel.
        alpha = img[3]
        mask = alpha > 0
        # Explicitly tell find_trim that the background color is 0.
        left, top, w, h = mask.find_trim(background=0)

        if w == 0 or h == 0:
            # No content found, so no margins
            return 0.0, 0.0, 0.0, 0.0

        # 4. Calculate margins as a ratio of the PROPORTIONAL render size.
        return (
            left / render_w,
            top / render_h,
            (render_w - (left + w)) / render_w,
            (render_h - (top + h)) / render_h,
        )
    except (pyvips.Error, ET.ParseError, ValueError):
        # Return zero margins if SVG is invalid or processing fails
        return 0.0, 0.0, 0.0, 0.0


def trim_svg(data: bytes) -> bytes:
    """
    Crops an SVG to its content by adjusting the viewBox attribute.

    This function renders the SVG to a bitmap, finds the bounding box of the
    non-transparent content, and calculates new viewBox and dimensions to
    effectively trim the empty space. The original aspect ratio of the
    content is preserved.

    Args:
        data: The raw SVG data in bytes.

    Returns:
        The raw bytes of the modified, trimmed SVG. Returns original data if
        no trimming is necessary or if the SVG is invalid.
    """
    margins = _get_margins_from_data(data)
    # If there's nothing to trim (within a small tolerance), return the
    # original data.
    if all(m < 1e-5 for m in margins):
        return data

    left, top, right, bottom = margins

    try:
        root = ET.fromstring(data)

        lengths = _page_lengths(root)
        if lengths is None:
            return data  # Cannot proceed without dimensions

        w_val, w_unit, h_val, h_unit = lengths

        vb_str = root.get("viewBox")
        if vb_str:
            vb_x, vb_y, vb_w, vb_h = map(float, vb_str.split())
        else:
            # If no viewBox, it's implicitly '0 0 width height'
            vb_x, vb_y, vb_w, vb_h = 0, 0, w_val, h_val

        # Calculate new viewBox based on margins
        new_vb_x = vb_x + (left * vb_w)
        new_vb_y = vb_y + (top * vb_h)
        new_vb_w = vb_w * (1 - left - right)
        new_vb_h = vb_h * (1 - top - bottom)

        if new_vb_w <= 0 or new_vb_h <= 0:
            return data  # Avoid creating an invalid SVG

        root.set("viewBox", f"{new_vb_x} {new_vb_y} {new_vb_w} {new_vb_h}")

        # Update width and height to reflect the trimmed size
        new_w_val = w_val * (1 - left - right)
        new_h_val = h_val * (1 - top - bottom)
        root.set("width", f"{new_w_val}{w_unit or 'px'}")
        root.set("height", f"{new_h_val}{h_unit or 'px'}")

        # This attribute forces non-proportional scaling and causes issues
        # when rendering filtered layers. It's safer to rely on librsvg's
        # default proportional scaling.
        if "preserveAspectRatio" in root.attrib:
            del root.attrib["preserveAspectRatio"]

        return ET.tostring(root)

    except (ET.ParseError, ValueError):
        return data


def is_unitless_svg(data: bytes) -> bool:
    """
    Returns True if the SVG's dimensions have no physical unit, meaning the
    physical size depends on a DPI assumption. This is the case when:

    - width/height attributes are missing (viewBox-only), or
    - width/height use no unit (bare number) or the "px" unit.
    """
    if not data:
        return False
    try:
        meta = extract_svg_metadata(data.decode("utf-8"))
        if meta.width is None and meta.height is None:
            return True
        return meta.width_unit in ("", "px") and meta.height_unit in ("", "px")
    except (ValueError, ET.ParseError):
        return False


def is_illustrator_svg(data: bytes) -> bool:
    """
    Whether Adobe Illustrator wrote the SVG: its generator comment, its
    namespace (xmlns:i) or a data-name attribute is in the file. Read
    the file's own bytes: an SVG written again through ElementTree has
    lost its comments and unused namespace declarations.
    """
    return _has_illustrator_comment(data) or any(
        pattern.search(data) for pattern in _ILLUSTRATOR_ATTRIBUTES
    )


def _has_illustrator_comment(data: bytes) -> bool:
    """Whether "Adobe Illustrator" stands in a comment of the file."""
    pos = data.find(_ILLUSTRATOR_GENERATOR)
    while pos != -1:
        start = data.rfind(b"<!--", 0, pos)
        if start != -1 and data.find(b"-->", start, pos) == -1:
            return True
        pos = data.find(_ILLUSTRATOR_GENERATOR, pos + 1)
    return False


def units_per_inch(data: bytes, override: float | None = None) -> float:
    """
    The user units per inch of an SVG file, which size its px, unitless
    and viewBox-only lengths: the override when one is given (not
    None); else ILLUSTRATOR_PPI for a file Illustrator wrote (a user
    unit is a point), else PPI. data is the file's own bytes (see
    is_illustrator_svg).
    """
    if override is not None:
        return override
    return ILLUSTRATOR_PPI if is_illustrator_svg(utf8_svg(data)) else PPI


def get_natural_size(data: bytes, ppi: float) -> tuple[float, float] | None:
    """
    Analyzes raw SVG data to extract its natural, untrimmed dimensions in mm.

    Args:
        data: The raw SVG data in bytes.
        ppi: Pixels per inch used for converting unitless/px values to mm
            (units_per_inch of the file).

    Returns:
        A tuple of (width_mm, height_mm), or None if dimensions cannot be
        determined.
    """
    if not data:
        return None

    try:
        meta = extract_svg_metadata(data.decode("utf-8"))
        if meta.width is None and meta.height is None and meta.viewbox:
            # No width and height (Illustrator's responsive export): a
            # viewBox unit is a pixel at ppi.
            _x, _y, vb_w, vb_h = meta.viewbox
            return vb_w * 25.4 / ppi, vb_h * 25.4 / ppi
        if meta.width is None or meta.height is None:
            return None

        width_mm = svg_length_to_mm(f"{meta.width}{meta.width_unit}", dpi=ppi)
        height_mm = svg_length_to_mm(
            f"{meta.height}{meta.height_unit}", dpi=ppi
        )
        return width_mm, height_mm

    except (ValueError, ET.ParseError):
        return None


def _get_local_tag_name(element: ET.Element) -> str:
    """Robustly gets the local tag name, ignoring any namespace."""
    return element.tag.rsplit("}", 1)[-1]


def hex_color_to_rgb(color: str) -> tuple[float, float, float]:
    """
    Converts a "#rrggbb" hex color string to an RGB tuple in the 0-1 range.
    """
    value = color.lstrip("#")
    r = int(value[0:2], 16) / 255.0
    g = int(value[2:4], 16) / 255.0
    b = int(value[4:6], 16) / 255.0
    return r, g, b


def extract_color_manifest(
    data: bytes, color_attr: ColorAttr = ColorAttr.ANY
) -> list[dict[str, Any]]:
    """
    Parses the SVG to find distinct colors, treating each as a layer.

    Buckets shapes by their resolved color attribute (`fill`, `stroke`,
    `fill_else_stroke`, or `any`) using raygeo, and counts the number of
    geometric elements per color. In `any` mode a shape whose fill differs
    from its stroke lands in two buckets, one per color.

    Args:
        data: Raw SVG data in bytes.
        color_attr: The color attribute to bucket by.

    Returns:
        A list of layer dicts with keys "id", "name", "count" and "color".
    """
    if not data:
        return []

    try:
        buckets = svg_string_to_geometries_by_color(
            data.decode("utf-8"), 1.0, 1.0, color_attr
        )
    except (ValueError, ET.ParseError):
        return []

    layers = []
    for color_key, geos in buckets:
        count = len(geos)
        color = None if color_key == NO_COLOR_KEY else color_key
        layers.append(
            {
                "id": color_key,
                "name": f"Color {color_key}",
                "count": count,
                "color": color,
            }
        )
        logger.debug(f"Found color layer: ID='{color_key}', Count={count}")
    return layers


def layer_groups(root: ET.Element) -> list[tuple[ET.Element, str, str]]:
    """
    The layers of a parsed SVG: its top-level groups with an id, in
    file order, each as (group, id, name), when every top-level
    element that draws is such a group. A shape, image, text, <use>
    or group without an id beside them (Illustrator puts a one-layer
    file's content straight under the root) makes the file layerless:
    its id'd groups are groups then. A layer's name is the Inkscape
    label, else Illustrator's data-name, else the id.
    """
    layers = []
    for child in root:
        tag = _get_local_tag_name(child)
        layer_id = child.get("id")
        if tag == "g" and layer_id:
            name = (
                child.get(f"{{{INKSCAPE_NS}}}label")
                or child.get("data-name")
                or layer_id
            )
            layers.append((child, layer_id, name))
        elif _draws(child, tag):
            return []
    return layers


def _draws(element: ET.Element, tag: str) -> bool:
    """
    Whether a top-level element can draw: an SVG element that is not a
    definition, style or description (another namespace's elements,
    like Inkscape's namedview, draw nothing).
    """
    namespace = element.tag[1:].split("}", 1)[0] if "}" in element.tag else ""
    return namespace in ("", SVG_NS) and tag not in NON_DRAWING_TAGS


def extract_layer_manifest(data: bytes) -> list[dict[str, Any]]:
    """
    Parses the SVG to find top-level groups with IDs, treating them as layers.
    Also counts the number of geometric elements in each layer, a <use>
    (a clone, a symbol) as one.
    """
    if not data:
        return []

    layers = []
    logger.debug("--- Starting SVG Layer Extraction ---")
    try:
        root = ET.fromstring(data)
        for child, layer_id, label in layer_groups(root):
            # Count visual elements recursively to detect empty layers
            feature_count = 0
            for elem in child.iter():
                tag = _get_local_tag_name(elem)
                if tag in SHAPE_TAGS or tag == "use":
                    feature_count += 1

            layers.append(
                {
                    "id": layer_id,
                    "name": label,
                    "count": feature_count,
                }
            )
            logger.debug(
                f"Found layer: ID='{layer_id}', "
                f"Name='{label}', Count={feature_count}"
            )
    except ET.ParseError as e:
        logger.error(f"Failed to parse SVG for layer extraction: {e}")
        return []

    return layers


def remove_images(root: ET.Element) -> None:
    """Removes every <image> element from a parsed SVG."""
    for parent in list(root.iter()):
        for child in list(parent):
            if _get_local_tag_name(child) == "image":
                parent.remove(child)


def filter_svg_layers(data: bytes, visible_layer_ids: list[str]) -> bytes:
    """
    Returns a modified SVG with only specified top-level groups visible.
    """
    if not data:
        return b""

    try:
        root = ET.fromstring(data)
        elements_to_remove = []

        for child in root:
            tag = _get_local_tag_name(child)
            if tag == "g":
                layer_id = child.get("id")
                # If ID exists AND it is NOT in the visible list, remove it.
                if layer_id and layer_id not in visible_layer_ids:
                    elements_to_remove.append(child)

        for elem in elements_to_remove:
            root.remove(elem)

        # Registering namespaces at module level helps, but ET.tostring
        # needs to know we want to preserve the environment.
        return ET.tostring(root, encoding="utf-8")
    except ET.ParseError:
        return data
