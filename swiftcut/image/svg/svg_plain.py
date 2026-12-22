"""
An SVG written so that everything that reads it reads the same.

raygeo makes the geometry of a file and librsvg its pictures, and
raygeo reads less of what SVG allows: a length with a unit, for one,
is 0 to it. plain_svg writes such things in the way both understand,
once, before either sees the file, so that what is shown, engraved and
cut is the same shape in the same place.
"""

from __future__ import annotations

import itertools
import math
import re
from xml.etree import ElementTree as ET

from .svg_tree import XLINK_HREF, _has_stroke, _local, _props, _viewbox
from .svgutil import INKSCAPE_NS, PPI, _draws

_LENGTH = re.compile(
    r"\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)\s*([a-z]*|%)\s*",
    re.IGNORECASE,
)
_PER_INCH = {"in": 1, "cm": 2.54, "mm": 25.4, "q": 101.6, "pt": 72, "pc": 6}

# Programs round a page's width and height and its viewBox: within this
# share of each other their proportions are the same.
_ROUNDED = 1e-3

# Where preserveAspectRatio puts a drawing in the space left over.
_ALIGN = {"Min": 0.0, "Mid": 0.5, "Max": 1.0}

# A width and a height in user units, None where not known.
_Area = tuple[float | None, float | None]

# A viewBox: x, y, width and height.
_Box = tuple[float, float, float, float]

# The elements placed by lengths, and those lengths by what a
# percentage of them is of: the width of the drawing area or its height
# (r: of both).
_PLACED = {"rect", "circle", "ellipse", "line", "image", "use"}
_ACROSS = ("x", "width", "cx", "rx", "x1", "x2")
_DOWN = ("y", "height", "cy", "ry", "y1", "y2")


def plain_svg(data: bytes, ppi: float) -> bytes:
    """
    The SVG with a viewBox raygeo reads, and every length of its shapes,
    images and <use> in user units. An inch is 96 of these, as in a
    browser, so that the drawing is the same at any ppi, the units per
    inch of the page (units_per_inch). Data that is not an SVG, or an
    SVG with nothing to rewrite, comes back unchanged.
    """
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return data
    if _local(root) != "svg":
        return data
    writer = _PlainWriter(root)
    writer.write_page(root)
    writer.write_layer_ids(root)
    writer.write(root, _drawing_area(root, ppi))
    writer.write_symbols()
    writer.write_proportions(root, ppi)
    if not writer.changed:
        return data
    return ET.tostring(root, encoding="utf-8")


def _user_units(
    text: str | None, whole: float | None = None, ppi: float = PPI
) -> float | None:
    """
    A length in user units; a percentage is of whole. None for one that
    is not known (absent, bad, relative to a font, of an unknown whole).
    """
    match = _LENGTH.fullmatch(text or "")
    if not match:
        return None
    value, unit = float(match.group(1)), match.group(2).lower()
    if unit in ("", "px"):
        return value
    if unit == "%":
        return None if whole is None else value * whole / 100
    if unit in _PER_INCH:
        return value * ppi / _PER_INCH[unit]
    return None


def _drawing_area(root: ET.Element, ppi: float) -> _Area:
    """What percentages are of: the viewBox's size, else the page's."""
    box = _viewbox(root)
    if box is not None:
        return box[2:]
    return (
        _user_units(root.get("width"), ppi=ppi),
        _user_units(root.get("height"), ppi=ppi),
    )


def _fit(
    element: ET.Element, box: _Box, width: float, height: float
) -> tuple[float, float, float, float]:
    """
    How the element's preserveAspectRatio fits a viewBox into a width
    and height: the scale across and down, the left and the top edge.
    """
    across, down = width / box[2], height / box[3]
    words = (element.get("preserveAspectRatio") or "xMidYMid").split()
    if words[:1] == ["none"]:
        return across, down, 0.0, 0.0
    scale = (max if words[1:] == ["slice"] else min)(across, down)
    align = words[0] if words else ""
    left = (width - box[2] * scale) * _ALIGN.get(align[1:4], 0.5)
    top = (height - box[3] * scale) * _ALIGN.get(align[5:8], 0.5)
    return scale, scale, left, top


def _viewport(area: _Area, *elements: ET.Element) -> _Area:
    """The width and height the first of the elements to have one sets."""
    width, height = (
        next((e.get(name) for e in elements if e.get(name)), "100%")
        for name in ("width", "height")
    )
    return _user_units(width, area[0]), _user_units(height, area[1])


def _box_transform(element: ET.Element, size: _Area) -> str:
    """
    The transform from an element's viewBox to a viewport of a size: ""
    when it changes nothing, or for a size or viewBox not known.
    """
    box = _viewbox(element)
    width, height = size
    if box is None or min(box[2:]) <= 0 or not width or not height:
        return ""
    across, down, left, top = _fit(element, box, width, height)
    place = across, 0, 0, down, left - box[0] * across, top - box[1] * down
    if place == (1, 0, 0, 1, 0, 0):
        return ""
    return f"matrix({' '.join(map(repr, place))})"


class _PlainWriter:
    """Rewrites a parsed SVG in place."""

    def __init__(self, root: ET.Element):
        self.changed = False
        self.symbols = {
            f"#{element.get('id')}": element
            for element in root.iter()
            if _local(element) == "symbol" and _viewbox(element) is not None
        }
        # Those whose viewBox the <use> elements hold now.
        self.placed_symbols: list[ET.Element] = []

    def write_page(self, root: ET.Element) -> None:
        """
        The root's width, height and viewBox as raygeo reads them:
        without the unit Q (a quarter of a mm), a unit in capitals, an
        exponent or commas. A width or height in percent is of the
        window a browser shows the file in: with a viewBox, which has
        the size, it is left out.
        """
        for name in ("width", "height"):
            match = _LENGTH.fullmatch(root.get(name, ""))
            if match is None:
                continue
            number, unit = match.groups()
            if unit in ("Q", "q"):
                self._set(root, name, f"{float(number) / 4!r}mm")
            elif unit != unit.lower() or "e" in number.lower():
                self._set(root, name, f"{float(number)!r}{unit.lower()}")
        box = _viewbox(root)
        if box is None or box[2] <= 0 or box[3] <= 0:
            return
        if "," in root.get("viewBox", ""):
            self._set(root, "viewBox", " ".join(map(repr, box)))
        for name in ("width", "height"):
            text = root.get(name, "").strip()
            if text.endswith("%") or text == "auto":
                del root.attrib[name]
                self.changed = True
        self._write_missing_side(root, box[2], box[3])

    def _write_missing_side(
        self, root: ET.Element, across: float, down: float
    ) -> None:
        """The width or height a page lacks, by its viewBox's shape."""
        for name, other, ratio in (
            ("width", "height", across / down),
            ("height", "width", down / across),
        ):
            match = _LENGTH.fullmatch(root.get(other, ""))
            if match and not root.get(name):
                side = float(match.group(1)) * ratio
                self._set(root, name, f"{side!r}{match.group(2)}")

    def write_proportions(self, root: ET.Element, ppi: float) -> None:
        """
        The viewBox in the proportions of the page, which the importer
        scales by its width: larger, with the drawing where
        preserveAspectRatio puts it on the page (smaller for "slice"),
        or with the drawing stretched, for "none".
        """
        box = _viewbox(root)
        width = _user_units(root.get("width"), ppi=ppi)
        height = _user_units(root.get("height"), ppi=ppi)
        if box is None or not width or not height or min(box[2:]) <= 0:
            return
        if abs((height / box[3]) / (width / box[2]) - 1) <= _ROUNDED:
            return
        scale, down_scale, left, top = _fit(root, box, width, height)
        stretch = down_scale / scale
        if stretch != 1:
            for child in root:
                if _draws(child, _local(child)):
                    own = child.get("transform", "")
                    self._set(
                        child, "transform", f"scale(1 {stretch!r}) {own}"
                    )
        box = (
            box[0] - left / scale,
            box[1] * stretch - top / scale,
            width / scale,
            height / scale,
        )
        self._set(root, "viewBox", " ".join(map(repr, box)))

    def write_layer_ids(self, root: ET.Element) -> None:
        """
        Another id for a top-level group with one that a group before
        it has: a layer is found by its id. It keeps its name, which
        chooses its operation.
        """
        ids = {element.get("id") for element in root.iter()}
        seen = set()
        for group in root:
            name = group.get("id")
            if _local(group) != "g" or not name:
                continue
            if name in seen:
                number = next(
                    n for n in itertools.count(2) if f"{name}-{n}" not in ids
                )
                self._set(group, "id", f"{name}-{number}")
                ids.add(group.get("id"))
                label = f"{{{INKSCAPE_NS}}}label"
                if not group.get(label):
                    group.set(label, group.get("data-name") or name)
            seen.add(name)

    def _set(self, element: ET.Element, name: str, value: str) -> None:
        element.set(name, value)
        self.changed = True

    def write(self, parent: ET.Element, area: _Area) -> None:
        for child in parent:
            if _is_paper(child):
                continue
            tag = _local(child)
            if tag in _PLACED:
                self._write_lengths(child, area)
            inner = area
            if tag == "svg":
                inner = self._write_nested(child, area)
            elif tag == "symbol" and (box := _viewbox(child)) is not None:
                inner = box[2:]
            elif tag == "use":
                self._write_symbol_use(child, area)
            self.write(child, inner)

    def write_symbols(self) -> None:
        """The symbols without the viewBox that every <use> holds."""
        for symbol in self.placed_symbols:
            symbol.attrib.pop("viewBox", None)
            symbol.set("overflow", "visible")

    def _write_nested(self, element: ET.Element, area: _Area) -> _Area:
        """
        A nested <svg> as what raygeo reads, a container with a
        transform: an <a>, as a <g> could be taken for a layer.
        Returns the drawing area of what it holds.
        """
        size = _viewport(area, element)
        transform = _box_transform(element, size)
        x = _user_units(element.get("x"), area[0]) or 0.0
        y = _user_units(element.get("y"), area[1]) or 0.0
        box = _viewbox(element)
        if transform or x or y:
            self._add_transform(element, f"translate({x!r} {y!r}){transform}")
            element.tag = element.tag[: -len("svg")] + "a"
            for name in ("x", "y", "width", "height", "viewBox"):
                element.attrib.pop(name, None)
        return size if box is None else box[2:]

    def _write_symbol_use(self, element: ET.Element, area: _Area) -> None:
        """The viewBox of the symbol a <use> draws, in its transform."""
        href = element.get("href") or element.get(XLINK_HREF) or ""
        symbol = self.symbols.get(href.strip())
        if symbol is None:
            return
        transform = _box_transform(symbol, _viewport(area, element, symbol))
        if transform:
            x = _user_units(element.get("x")) or 0.0
            y = _user_units(element.get("y")) or 0.0
            self._add_transform(element, f"translate({x!r} {y!r}){transform}")
            for name in ("x", "y", "width", "height"):
                element.attrib.pop(name, None)
            self.placed_symbols.append(symbol)

    def _add_transform(self, element: ET.Element, transform: str) -> None:
        own = element.get("transform", "")
        self._set(element, "transform", f"{own} {transform}".strip())

    def _write_lengths(self, element: ET.Element, area: _Area) -> None:
        width, height = area
        both = None
        if width is not None and height is not None:
            both = math.hypot(width, height) / math.sqrt(2)
        wholes = dict.fromkeys(_ACROSS, width) | dict.fromkeys(_DOWN, height)
        for name, whole in (wholes | {"r": both}).items():
            text = element.get(name)
            if text is None or _is_number(text):
                continue
            value = _user_units(text, whole)
            if value is not None:
                self._set(element, name, repr(value))


def _is_number(text: str) -> bool:
    """Whether a length is a bare number, which raygeo reads."""
    match = _LENGTH.fullmatch(text)
    return bool(match) and match.group(1) == text


def _is_paper(element: ET.Element) -> bool:
    """
    Whether an element is the paper programs for the web draw under a
    picture, a rect of 100 % by 100 % without an outline: it is not a
    part, and stays unread as it always was.
    """
    return (
        _local(element) == "rect"
        and element.get("width", "").strip() == "100%"
        and element.get("height", "").strip() == "100%"
        and not _has_stroke(_props(element, {}, {}))
    )
