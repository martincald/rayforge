"""
Builds the Illustrator (.ai) test files with pymupdf. No real
Illustrator was available, so these have the shape of what it writes
with "Create PDF Compatible File": a PDF whose layers are optional
content groups (OCGs), the artboard its page, strokes and fills drawn
on a layer each.

The tests write them into tmp_path through these functions; run this
script to write them next to it to look at them::

    python tests/image/ai/make_fixtures.py
"""

from pathlib import Path

import pymupdf

MM = 72.0 / 25.4
# Strokes and fills: red outline, blue fill, green detail.
RED = (1.0, 0.0, 0.0)
BLUE = (0.0, 0.0, 1.0)
GREEN = (0.0, 0.502, 0.0)
BLACK = (0.0, 0.0, 0.0)


def mm(value: float) -> float:
    """Millimetres as PDF points."""
    return value * MM


def _doc(width_mm: float = 100.0, height_mm: float = 50.0):
    """A document of one page: an artboard of that size."""
    doc = pymupdf.open()
    page = doc.new_page(width=mm(width_mm), height=mm(height_mm))
    return doc, page


def _save(doc, path: Path) -> Path:
    doc.save(str(path), garbage=0)
    doc.close()
    return path


def _rect(page, x, y, w, h, **kwargs):
    page.draw_rect(pymupdf.Rect(mm(x), mm(y), mm(x + w), mm(y + h)), **kwargs)


def named_layers(path: Path) -> Path:
    """
    100 x 50 mm. Layer "Cut": a red stroked rectangle the size of the
    artboard. Layer "Engrave": a blue filled circle (no stroke).
    """
    doc, page = _doc()
    cut = doc.add_ocg("Cut")
    engrave = doc.add_ocg("Engrave")
    _rect(page, 0, 0, 100, 50, color=RED, fill=None, width=1, oc=cut)
    page.draw_circle(
        (mm(50), mm(25)), mm(10), color=None, fill=BLUE, oc=engrave
    )
    return _save(doc, path)


def hidden_layer(path: Path) -> Path:
    """Layer "Shown" (a stroked rectangle) and "Secret", off by default."""
    doc, page = _doc()
    shown = doc.add_ocg("Shown")
    secret = doc.add_ocg("Secret", on=False)
    _rect(page, 0, 0, 100, 50, color=BLACK, fill=None, width=1, oc=shown)
    _rect(page, 10, 10, 20, 20, color=GREEN, fill=None, width=1, oc=secret)
    return _save(doc, path)


def nested_layers(path: Path) -> Path:
    """
    Layer "Artwork" with sublayers "Outline" (a stroked rectangle) and
    "Details" (a filled circle), and a layer "Cut" beside it. The
    layer panel's order nests them: Artwork [Outline Details] Cut.
    """
    doc, page = _doc()
    artwork = doc.add_ocg("Artwork")
    outline = doc.add_ocg("Outline")
    details = doc.add_ocg("Details")
    cut = doc.add_ocg("Cut")
    _rect(page, 0, 0, 100, 50, color=RED, fill=None, width=1, oc=outline)
    page.draw_circle(
        (mm(50), mm(25)), mm(8), color=None, fill=BLUE, oc=details
    )
    page.draw_line(
        (mm(5), mm(5)), (mm(25), mm(5)), color=GREEN, width=1, oc=cut
    )
    doc.xref_set_key(
        doc.pdf_catalog(),
        "OCProperties/D/Order",
        f"[{artwork} 0 R [{outline} 0 R {details} 0 R] {cut} 0 R]",
    )
    return _save(doc, path)


def outlined_text(path: Path) -> Path:
    """
    An "L" and an "O" as closed filled shapes, as Type > Create
    Outlines leaves them: paths, and no fonts.
    """
    doc, page = _doc()
    layer = doc.add_ocg("Engrave")
    page.draw_polyline(
        [
            (mm(10), mm(10)),
            (mm(15), mm(10)),
            (mm(15), mm(35)),
            (mm(25), mm(35)),
            (mm(25), mm(40)),
            (mm(10), mm(40)),
        ],
        color=None,
        fill=BLACK,
        closePath=True,
        oc=layer,
    )
    page.draw_circle(
        (mm(45), mm(25)), mm(10), color=None, fill=BLACK, oc=layer
    )
    return _save(doc, path)


def live_text(path: Path) -> Path:
    """Text left as text (a font), beside a stroked rectangle."""
    doc, page = _doc()
    layer = doc.add_ocg("Cut")
    _rect(page, 0, 0, 100, 50, color=BLACK, fill=None, width=1, oc=layer)
    page.insert_text((mm(10), mm(25)), "Hello laser", fontsize=14)
    return _save(doc, path)


def rotated(path: Path) -> Path:
    """
    A 50 x 100 mm page turned 90 degrees (shown 100 x 50 mm) with a
    stroked rectangle in the corner that is top left as shown: 0..20
    mm across and 0..10 mm down.
    """
    doc, page = _doc(50, 100)
    layer = doc.add_ocg("Cut")
    page.set_rotation(90)
    # Unrotated, the shown top left corner is the page's bottom left.
    _rect(page, 0, 80, 10, 20, color=RED, fill=None, width=1, oc=layer)
    return _save(doc, path)


def cropped(path: Path) -> Path:
    """
    A 200 x 150 mm media box whose crop box (the artboard) is the
    100 x 50 mm at 20 mm, 30 mm; a stroked rectangle fills the crop
    box.
    """
    doc, page = _doc(200, 150)
    layer = doc.add_ocg("Cut")
    _rect(page, 20, 30, 100, 50, color=RED, fill=None, width=1, oc=layer)
    page.set_cropbox(pymupdf.Rect(mm(20), mm(30), mm(120), mm(80)))
    return _save(doc, path)


def legacy_postscript(path: Path) -> Path:
    """A pre-CS Illustrator file: PostScript, no PDF inside."""
    path.write_bytes(
        b"%!PS-Adobe-3.0 EPSF-3.0\n%%Creator: Adobe Illustrator(R) 8.0\n"
        b"%%BoundingBox: 0 0 283 142\n%%EndComments\n"
        b"0 0 moveto 283 142 lineto stroke\n%%EOF\n"
    )
    return path


def eps(path: Path) -> Path:
    """An EPS file."""
    return legacy_postscript(path)


def leading_junk(path: Path) -> Path:
    """named_layers with some bytes before the %PDF header."""
    inner = named_layers(path.with_name("inner.pdf"))
    path.write_bytes(b"\x00\x01junk\n" + inner.read_bytes())
    inner.unlink()
    return path


def pdf_header_but_broken(path: Path) -> Path:
    """Starts like a PDF but is not one pymupdf can open."""
    path.write_bytes(b"%PDF-1.7\nthis is not a pdf at all\n")
    return path


ALL = {
    "named_layers.ai": named_layers,
    "hidden_layer.ai": hidden_layer,
    "nested_layers.ai": nested_layers,
    "outlined_text.ai": outlined_text,
    "live_text.ai": live_text,
    "rotated.ai": rotated,
    "cropped.ai": cropped,
    "legacy_postscript.ai": legacy_postscript,
    "drawing.eps": eps,
}


if __name__ == "__main__":
    out = Path(__file__).parent / "fixtures"
    out.mkdir(exist_ok=True)
    for name, build in ALL.items():
        print(build(out / name))
