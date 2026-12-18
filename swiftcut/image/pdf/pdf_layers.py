"""
The layers of a PDF: its optional-content groups (OCGs), which is how
Illustrator saves its layers and sublayers.

A group's name is its id. The layer panel's order (/OCProperties /D
/Order) gives the nesting: an array right after a group holds that
group's sublayers. Groups the order does not list are top-level ones.
What the file does not say is not made up: a PDF without groups has no
layers.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

# A reference ("12 0 R"), a bracket, a (string) or a <hex string>.
_TOKEN = re.compile(
    r"\[|\]|\d+\s+\d+\s+R|\((?:\\.|[^\\)])*\)|<[0-9a-fA-F\s]*>"
)


@dataclass
class PdfLayer:
    """One optional-content group, with its sublayers."""

    name: str
    xref: int
    visible: bool = True
    children: list[PdfLayer] = field(default_factory=list)

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()


@dataclass
class PdfLayers:
    """The top-level layers of a document, in the order Illustrator shows."""

    top: list[PdfLayer] = field(default_factory=list)

    def all(self) -> list[PdfLayer]:
        return [layer for top in self.top for layer in top.walk()]

    def top_of(self) -> dict[str, str]:
        """Every group's name, to the name of its top-level layer."""
        return {
            layer.name: top.name for top in self.top for layer in top.walk()
        }

    def listed(self) -> list[PdfLayer]:
        """The top-level layers that show something: not all off."""
        return [top for top in self.top if any(g.visible for g in top.walk())]

    def hidden_names(self) -> list[str]:
        """
        Names of the groups that are off by default, unless another
        group of the same name is on (they are one layer here).
        """
        visible = {g.name for g in self.all() if g.visible}
        names: list[str] = []
        for group in self.all():
            if (
                not group.visible
                and group.name not in visible
                and group.name not in names
            ):
                names.append(group.name)
        return names


def read_layers(doc) -> PdfLayers:
    """The layers of an open pymupdf document, as the file has them."""
    try:
        ocgs = doc.get_ocgs()
    except (RuntimeError, ValueError, AttributeError):
        return PdfLayers()
    if not ocgs:
        return PdfLayers()
    # ocg["on"] of get_ocgs does not follow the default configuration
    # (/OFF); get_layer does.
    try:
        off = set(doc.get_layer(-1).get("off", []))
    except (RuntimeError, ValueError, AttributeError):
        off = set()
    layers = {
        xref: PdfLayer(
            name=info.get("name") or str(xref),
            xref=xref,
            visible=xref not in off,
        )
        for xref, info in ocgs.items()
    }
    top = _read_order(doc, layers)
    placed = {layer.xref for t in top for layer in t.walk()}
    top.extend(layer for xref, layer in layers.items() if xref not in placed)
    return PdfLayers(top=top)


def _read_order(doc, layers: dict[int, PdfLayer]) -> list[PdfLayer]:
    try:
        kind, value = doc.xref_get_key(
            doc.pdf_catalog(), "OCProperties/D/Order"
        )
    except (RuntimeError, ValueError):
        return []
    tokens = _TOKEN.findall(value) if kind == "array" else []
    if not tokens or tokens[0] != "[":
        return []
    return _parse(iter(tokens[1:]), layers, set())[0]


def _parse(tokens, layers, seen: set[int]) -> tuple[list[PdfLayer], bool]:
    """
    The groups of one array, up to its closing bracket, and whether
    it starts with a label (a string).
    """
    out: list[PdfLayer] = []
    previous: PdfLayer | None = None
    labelled = False
    first = True
    for token in tokens:
        if token == "]":
            break
        if token == "[":
            nested, nested_labelled = _parse(tokens, layers, seen)
            # An array after a group holds its sublayers; a labelled
            # one only titles its members, which count as siblings.
            if previous is not None and not nested_labelled:
                previous.children.extend(nested)
            else:
                out.extend(nested)
        elif token[0] in "(<":
            labelled = labelled or first
        else:
            xref = int(token.split()[0])
            layer = layers.get(xref)
            if layer is not None and xref not in seen:
                seen.add(xref)
                out.append(layer)
                previous = layer
        first = False
    return out, labelled
