"""
The color layers of an SVG: which shapes the layer of a color holds.

raygeo puts a shape whose stroke and fill have different colors on the
layer of each, where its line would be cut twice. one_color_svg gives
each shape the one layer PassthroughSpec says, for the geometry
(svg_vector) and for the pictures (the renderer) alike.
"""

from __future__ import annotations

from functools import lru_cache
from xml.etree import ElementTree as ET

from raygeo.svg import filter_svg_by_color, svg_string_to_geometries_by_color
from raygeo.svg.color import ColorAttr

from ...core.vectorization_spec import PassthroughSpec
from .svg_tree import SHAPES, _has_stroke, _local, _parse_declarations
from .svgutil import NO_COLOR_KEY, SVG_NS

_INHERITED = ("fill", "stroke", "color", "stroke-width", "stroke-opacity")

# Holds a shape's own style while its colors are set for raygeo.
_STYLE = "data-swiftcut-style"


def one_color_svg(data: bytes, spec: PassthroughSpec) -> bytes:
    """
    The SVG for reading its color layers: a shape with a stroke and a
    fill of two colors has only its stroke's (its fill's, if its stroke
    does not show), unless its fill's color has a layer apart
    (PassthroughSpec.fills_apart) or that layer is not imported. Only
    for raygeo and color_layer_svg. Unchanged when there is no such
    shape.
    """
    if spec.color_attr is not ColorAttr.ANY:
        return data
    return _one_color(
        data, frozenset(spec.active_layer_ids or ()), spec.fills_apart()
    )


@lru_cache(maxsize=4)
def _one_color(
    data: bytes, active: frozenset[str], apart: frozenset[str] | None
) -> bytes:
    if apart is None:
        return data
    root = ET.fromstring(data)
    changed = False
    # Each element with the style it inherits, in raygeo's reading.
    stack = [(root, dict.fromkeys(_INHERITED, ""))]
    while stack:
        element, inherited = stack.pop()
        style = _style(element, inherited)
        stack.extend((child, style) for child in element)
        if _local(element) not in SHAPES:
            continue
        stroke = _color_key(style["stroke"], style["color"])
        fill = _color_key(style["fill"], style["color"])
        if NO_COLOR_KEY in (stroke, fill) or stroke == fill:
            continue
        layer = stroke if _has_stroke(style) else fill
        if layer != fill and fill in apart:
            continue
        if active and layer not in active:
            continue
        element.set(_STYLE, element.get("style", ""))
        element.set("style", f"stroke:{layer};fill:{layer}")
        changed = True
    return ET.tostring(root, encoding="utf-8") if changed else data


def _style(element: ET.Element, inherited: dict[str, str]) -> dict[str, str]:
    """An element's _INHERITED: its attributes, its style over them."""
    own = _parse_declarations(element.get("style"))
    style = dict(inherited)
    for name in inherited:
        value = own.get(name, element.get(name, "inherit"))
        if value.strip() != "inherit":
            style[name] = value
    return style


@lru_cache(maxsize=1024)
def _color_key(paint: str, color: str) -> str:
    """The key of the layer raygeo puts a paint on."""
    shape = ET.Element(f"{{{SVG_NS}}}rect", width="1", height="1")
    shape.set("color", color or "black")
    shape.set("stroke", paint)
    svg = f'<svg xmlns="{SVG_NS}">{ET.tostring(shape, encoding="unicode")}'
    ((key, _shapes),) = svg_string_to_geometries_by_color(
        f"{svg}</svg>", 1.0, 1.0, ColorAttr.STROKE
    )
    return key


def color_layer_svg(
    data: bytes, color_key: str, color_attr: ColorAttr
) -> bytes:
    """
    The SVG with only the shapes on the layer of a color, drawn as the
    file draws them.
    """
    svg = filter_svg_by_color(
        data.decode("utf-8", errors="replace"), color_key, color_attr
    )
    if _STYLE not in svg:
        return svg.encode("utf-8")
    root = ET.fromstring(svg)
    for shape in root.iter():
        style = shape.attrib.pop(_STYLE, None)
        if style is not None:
            shape.set("style", style)
    return ET.tostring(root, encoding="utf-8")
