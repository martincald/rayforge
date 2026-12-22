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

import svgelements
from raygeo.svg.transform import parse_svg_transform

from ...shared.util.localized import get_system_language
from .svg_tree import (
    XLINK_HREF,
    _css,
    _has_stroke,
    _local,
    _props,
    _style_rules,
    _viewbox,
)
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

# The functions of a CSS transform, each as in a transform attribute,
# and what its values are: a length across or down, an angle or a
# number.
_FUNCTION = re.compile(r"\s*([a-z]+)\(([^()]*)\)\s*", re.IGNORECASE)
_FUNCTIONS = {
    "matrix": ("matrix({} {} {} {} {} {})", "nnnnnn"),
    "translate": ("translate({} {})", "ad"),
    "translatex": ("translate({} 0)", "a"),
    "translatey": ("translate(0 {})", "d"),
    "scale": ("scale({} {})", "nn"),
    "scalex": ("scale({} 1)", "n"),
    "scaley": ("scale(1 {})", "n"),
    "rotate": ("rotate({})", "r"),
    "skewx": ("skewX({})", "r"),
    "skewy": ("skewY({})", "r"),
}
_DEGREES = {"": 1, "deg": 1, "rad": 180 / math.pi, "grad": 0.9, "turn": 360}
_SIDES = {
    "left": "0",
    "top": "0",
    "center": "50%",
    "right": "100%",
    "bottom": "100%",
}

# What a property that is not inherited is where nothing sets it.
_UNSET = {"display": "inline", "opacity": "1", "clip-path": "none"}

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
    The SVG as raygeo and librsvg both read it: a page in the
    proportions of its viewBox; the lengths of shapes, images and <use>
    in user units; what CSS, a nested <svg>, a symbol's viewBox and a
    <switch> do in plain transforms and containers; round shapes as
    curves where something is stretched; an id for each layer. An inch is 96 user units, as in a browser, so that the
    drawing is the same at any ppi, the units per inch of the page
    (units_per_inch). Data that is not an SVG, or an SVG with nothing
    to rewrite, comes back unchanged. So does one with a DOCTYPE left
    (strip_doctype): writing it again would expand its entities.
    """
    if b"<!DOCTYPE" in data:
        return data
    try:
        root = ET.fromstring(data)
    except (ET.ParseError, LookupError, ValueError):
        # Damaged, or in an encoding the reader does not know.
        return data
    if _local(root) != "svg":
        return data
    writer = _PlainWriter(root)
    writer.write_page(root, ppi)
    writer.write_layer_ids(root)
    writer.write(root, _drawing_area(root, ppi))
    writer.write_symbols()
    writer.write_proportions(root, ppi)
    writer.write_stretched_arcs(root)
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


def _css_transform(text: str, area: _Area) -> str | None:
    """
    A CSS transform as a transform attribute's text, "" for none; None
    when it has something this does not know (a 3D function).
    """
    if text.strip().lower() == "none":
        return ""
    if _FUNCTION.sub("", text):
        return None
    functions = []
    for name, values in _FUNCTION.findall(text):
        form, kinds = _FUNCTIONS.get(name.lower(), ("", ""))
        words = values.replace(",", " ").split()
        if name.lower() == "translate" and len(words) == 1:
            words.append("0")
        elif name.lower() == "scale" and len(words) == 1:
            words *= 2
        numbers = [
            _css_number(word, kind, area)
            for word, kind in zip(words, kinds, strict=False)
        ]
        if not form or len(words) != len(kinds) or None in numbers:
            return None
        functions.append(form.format(*map(repr, numbers)))
    return " ".join(functions)


def _css_number(text: str, kind: str, area: _Area) -> float | None:
    """A value of a function in _FUNCTIONS, None for a bad one."""
    if kind in "ad":
        return _user_units(text, area["ad".index(kind)])
    match = _LENGTH.fullmatch(text)
    if match is None:
        return None
    value, unit = float(match.group(1)), match.group(2).lower()
    if kind == "r":
        return value * _DEGREES[unit] if unit in _DEGREES else None
    return {"": value, "%": value / 100}.get(unit)


def _css_origin(text: str, area: _Area) -> tuple[float, float] | None:
    """A transform-origin in user units, None for one not known."""
    words = [*text.lower().split(), "center"][:2]
    if words[0] in ("top", "bottom") or words[1] in ("left", "right"):
        words.reverse()
    x, y = (
        _user_units(_SIDES.get(word, word), whole)
        for word, whole in zip(words, area, strict=True)
    )
    return None if x is None or y is None else (x, y)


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
        self.rules = _style_rules(root)
        self.symbols = {
            f"#{element.get('id')}": element
            for element in root.iter()
            if _local(element) == "symbol" and _viewbox(element) is not None
        }
        # Those whose viewBox the <use> elements hold now.
        self.placed_symbols: list[ET.Element] = []

    def write_page(self, root: ET.Element, ppi: float) -> None:
        """
        The root's width, height and viewBox as raygeo reads them:
        without the unit Q (a quarter of a mm), a unit in capitals, an
        exponent or commas. A width or height in percent is of the
        window a browser shows the file in: with a viewBox, which has
        the size, it is left out. Without a viewBox the page is its
        width and height in px, as what renders it at another size has
        to know.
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
        if not root.get("viewBox"):
            width = _user_units(root.get("width"), ppi=ppi)
            height = _user_units(root.get("height"), ppi=ppi)
            if width and height:
                self._set(root, "viewBox", f"0 0 {width!r} {height!r}")
            return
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
            self._stretch(root, stretch)
        box = (
            box[0] - left / scale,
            box[1] * stretch - top / scale,
            width / scale,
            height / scale,
        )
        self._set(root, "viewBox", " ".join(map(repr, box)))

    def _stretch(self, root: ET.Element, scale: float) -> None:
        """
        The drawing scaled down the page: each top-level element is, so
        a <use> of one of them, inside the scale itself, takes it back.
        """
        ids = set()
        for child in root:
            if _draws(child, _local(child)):
                own = child.get("transform", "")
                self._set(child, "transform", f"scale(1 {scale!r}) {own}")
                ids.add(f"#{child.get('id')}")
        for element in root.iter():
            if _local(element) == "use" and _href(element) in ids:
                self._move_use(element, f"scale(1 {1 / scale!r})")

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

    def write_stretched_arcs(self, root: ET.Element) -> None:
        """
        Circles, rounded corners and arcs as curves, where something is
        stretched or slanted: raygeo leaves a circle's arc an arc of a
        circle there, of another size than the oval it draws.
        """
        looks = {}
        for element in self._stretched(root):
            path = _curves(element)
            if path is None:
                continue
            if _local(element) != "path":
                looks[element] = _css(element, self.rules)
                element.tag = element.tag[: -len(_local(element))] + "path"
            self._set(element, "d", path)
        if looks:
            self._keep_looks(root, looks)

    def _keep_looks(
        self, root: ET.Element, looks: dict[ET.Element, dict[str, str]]
    ) -> None:
        """
        What CSS set on elements before they became paths, in their style
        where it sets something else on them now: the rules for their old
        tag no longer reach them, and those for paths do.
        """
        self.rules = _style_rules(root)
        has_important = any(
            "!" in (e.text or "") for e in root.iter() if _local(e) == "style"
        )
        mark = " !important" if has_important else ""
        for element, look in looks.items():
            now = _css(element, self.rules)
            for name in dict.fromkeys([*look, *now]):
                if look.get(name) == now.get(name):
                    continue
                other = element.get(name) or _UNSET.get(name, "inherit")
                value = look.get(name, other)
                self._add_style(element, f"{name}:{value}{mark}")

    @staticmethod
    def _stretched(root: ET.Element) -> list[ET.Element]:
        """What a transform stretches or slants, clones' originals too."""
        elements = list(root.iter())
        found = [e for e in elements if not _keeps_circles(e.get("transform"))]
        if not found:
            return []
        by_id = {f"#{e.get('id')}": e for e in elements if e.get("id")}
        seen = set(found)
        for element in found:
            inside = list(element)
            if _local(element) == "use" and _href(element) in by_id:
                inside.append(by_id[_href(element)])
            found += [e for e in inside if e not in seen]
            seen.update(inside)
        return found

    def _set(self, element: ET.Element, name: str, value: str) -> None:
        element.set(name, value)
        self.changed = True

    def write(self, parent: ET.Element, area: _Area) -> None:
        if _local(parent) == "switch":
            self._write_switch(parent)
        for child in parent:
            if _is_paper(child):
                continue
            self._write_transform(child, area)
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
            self._add_style(symbol, "overflow:visible")

    def _write_switch(self, switch: ET.Element) -> None:
        """
        Of what a <switch> holds only the first child whose conditions
        hold draws: the others are hidden, for raygeo reads them all.
        """
        children = [c for c in switch if _draws(c, _local(c))]
        drawn = next(filter(_is_drawn_by_switch, children), None)
        for child in children:
            if child is not drawn:
                self._add_style(child, "display:none")
            elif child.attrib.pop("systemLanguage", None) is not None:
                self.changed = True

    def _write_transform(self, element: ET.Element, area: _Area) -> None:
        """
        The transform an element's CSS sets, and the origin of its
        transform, in its transform attribute. One about the element's
        own box (transform-box) is left unread.
        """
        css = _css(element, self.rules)
        origin = css.get("transform-origin", element.get("transform-origin"))
        transform = element.get("transform")
        if "transform" in css:
            transform = _css_transform(css["transform"], area)
        elif origin is None:
            return
        box = css.get("transform-box", element.get("transform-box"))
        place = _css_origin(origin, area) if origin else (0.0, 0.0)
        if transform is None or place is None or box not in (None, "view-box"):
            return
        x, y = place
        if transform and (x or y):
            back = f"translate({-x!r} {-y!r})"
            transform = f"translate({x!r} {y!r}) {transform} {back}"
        self._set(element, "transform", transform)
        element.attrib.pop("transform-origin", None)
        if "style" in element.attrib:
            kept = [
                item
                for item in element.get("style", "").split(";")
                if item.partition(":")[0].strip().lower()
                not in ("transform", "transform-origin")
            ]
            element.set("style", ";".join(kept))

    def _write_nested(self, element: ET.Element, area: _Area) -> _Area:
        """
        A nested <svg> as what raygeo reads, a container with a
        transform. Returns the drawing area of what it holds.
        """
        size = _viewport(area, element)
        if 0 in size:
            self._add_style(element, "display:none")
            return size
        transform = _box_transform(element, size)
        x = _user_units(element.get("x"), area[0]) or 0.0
        y = _user_units(element.get("y"), area[1]) or 0.0
        box = _viewbox(element)
        if transform or x or y:
            self._add_transform(element, f"translate({x!r} {y!r}){transform}")
            self._add_style(element, "overflow:visible")
            for name in ("x", "y", "width", "height", "viewBox"):
                element.attrib.pop(name, None)
        return size if box is None else box[2:]

    def _write_symbol_use(self, element: ET.Element, area: _Area) -> None:
        """The viewBox of the symbol a <use> draws, in its transform."""
        symbol = self.symbols.get(_href(element))
        if symbol is None:
            return
        size = _viewport(area, element, symbol)
        transform = _box_transform(symbol, size)
        if 0 in size:
            self._add_style(element, "display:none")
        elif transform:
            self._move_use(element, transform)
            self.placed_symbols.append(symbol)

    def _move_use(self, element: ET.Element, transform: str) -> None:
        """A <use> with a transform after its x and y."""
        x = _user_units(element.get("x")) or 0.0
        y = _user_units(element.get("y")) or 0.0
        self._add_transform(element, f"translate({x!r} {y!r}){transform}")
        for name in ("x", "y", "width", "height"):
            element.attrib.pop(name, None)

    def _add_style(self, element: ET.Element, declaration: str) -> None:
        own = element.get("style", "")
        self._set(element, "style", f"{own};{declaration}".lstrip(";"))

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


def _is_drawn_by_switch(element: ET.Element) -> bool:
    """
    Whether the conditions of a child of a <switch> hold. Those of a
    foreignObject never do: it is a web page, or what Illustrator
    keeps for itself.
    """
    if (
        _local(element) == "foreignObject"
        or element.get("requiredExtensions") is not None
    ):
        return False
    languages = element.get("systemLanguage")
    if languages is None:
        return True
    own = get_system_language().split("_")[0]
    return any(
        language.strip().lower().split("-")[0] == own
        for language in languages.split(",")
    )


def _keeps_circles(transform: str | None) -> bool:
    """Whether a transform attribute leaves a circle a circle."""
    if not transform:
        return True
    try:
        (a, c, _e), (b, d, _f), _row = parse_svg_transform(transform)
    except ValueError:
        return True
    slack = 1e-6 * (a * a + b * b + c * c + d * d)
    stretch = abs(a * a + b * b - c * c - d * d)
    return stretch <= slack and abs(a * c + b * d) <= slack


def _curves(element: ET.Element) -> str | None:
    """The path data, without arcs, of a shape that has some; else None."""

    def size(name: str) -> float | None:
        return _user_units(element.get(name))

    tag = _local(element)
    # One that is not set is as large as the other; 0 is no curve at all.
    rx = size("r" if tag == "circle" else "rx")
    ry = size("r" if tag == "circle" else "ry")
    rx, ry = (ry if rx is None else rx), (rx if ry is None else ry)
    try:
        if tag == "path":
            data = element.get("d", "")
            if "a" not in data.lower():
                return None
            path = svgelements.Path(data)
        elif tag not in ("circle", "ellipse", "rect") or not rx or not ry:
            return None
        elif tag == "rect":
            box = (size(name) or 0 for name in ("x", "y", "width", "height"))
            path = svgelements.Path(svgelements.Rect(*box, rx, ry))
        else:
            center = (size(name) or 0 for name in ("cx", "cy"))
            path = svgelements.Path(svgelements.Ellipse(*center, rx, ry))
        path.approximate_arcs_with_cubics()
        return path.d(relative=False, smooth=False) or None
    except (ValueError, IndexError, TypeError):
        return None  # Damaged: left to raygeo as it is.


def _href(element: ET.Element) -> str:
    return (element.get("href") or element.get(XLINK_HREF) or "").strip()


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
