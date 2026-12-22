"""Small files with known geometry, for the test_import_* files.

Not a test file. Every size is in mm unless it says otherwise.
"""

from pathlib import Path

import ezdxf
from import_harness import F_MM

SVG_NS = (
    'xmlns="http://www.w3.org/2000/svg" '
    'xmlns:xlink="http://www.w3.org/1999/xlink"'
)
INKSCAPE_NS = 'xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"'
LINE = 'fill="none" stroke="#000" stroke-width="0.1"'
PT = 72 / 25.4


def write_svg(
    path: Path,
    body: str,
    attrs: str = 'width="200mm" height="100mm" viewBox="0 0 200 100"',
) -> Path:
    path.write_text(f"<svg {SVG_NS} {attrs}>{body}</svg>", encoding="utf-8")
    return path


def svg_f(x: float, y: float, style: str = LINE, scale: float = 1.0) -> str:
    """The F, its top left corner at (x, y) in user units."""
    points = " L".join(
        f"{x + px * scale:g} {y + (50 - py) * scale:g}" for px, py in F_MM
    )
    return f'<path d="M{points}Z" {style}/>'


def dxf_drawing(units: int = 4):
    drawing = ezdxf.new("R2010")
    drawing.header["$INSUNITS"] = units
    return drawing, drawing.modelspace()


def add_f(space, x: float = 0.0, y: float = 0.0, **attribs):
    return space.add_lwpolyline(
        [(px + x, py + y) for px, py in F_MM], close=True, dxfattribs=attribs
    )


def pdf_f(x: float, y: float) -> str:
    """The F as PDF path operators, stroked."""
    points = [f"{(px + x) * PT:.4f} {(py + y) * PT:.4f}" for px, py in F_MM]
    return (
        f"{points[0]} m " + " ".join(f"{p} l" for p in points[1:]) + " h S\n"
    )


def write_pdf(
    path: Path, *pages: str, resources: str = "", unit: int = 1
) -> Path:
    """A PDF of 200 x 100 mm pages, written by hand. unit is the
    page's UserUnit: how many points a unit of its content is."""
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Count {} /Kids [{}] >>".format(
            len(pages), " ".join(f"{3 + 2 * i} 0 R" for i in range(len(pages)))
        ),
    ]
    box = f"0 0 {200 * PT / unit:.4f} {100 * PT / unit:.4f}"
    for i, content in enumerate(pages):
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [{box}] /UserUnit {unit} "
            f"/Resources << {resources} >> /Contents {4 + 2 * i} 0 R >>"
        )
        content = f"{1 / unit:g} 0 0 {1 / unit:g} 0 0 cm 0.2 w\n{content}"
        objects.append(
            f"<< /Length {len(content)} >>\nstream\n{content}\nendstream"
        )
    text = "%PDF-1.7\n"
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(text))
        text += f"{number} 0 obj\n{body}\nendobj\n"
    start = len(text)
    text += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
    text += "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
    text += (
        f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{start}\n%%EOF\n"
    )
    path.write_bytes(text.encode("latin-1"))
    return path


def lightburn_cut(index: int, kind: str = "Cut", **values) -> str:
    """A cut setting as LightBurn writes it: percent and mm/s."""
    tag = "CutSetting_Img" if kind == "Image" else "CutSetting"
    fields = {"maxPower": 20, "speed": 10, **values}
    return (
        f'<{tag} type="{kind}"><index Value="{index}"/>'
        f'<name Value="C{index:02d}"/>'
        + "".join(f'<{k} Value="{v}"/>' for k, v in fields.items())
        + f"</{tag}>"
    )


def lightburn_shape(kind: str, cut: int, x: float, y: float, inner="", **at):
    attributes = "".join(f' {k}="{v}"' for k, v in at.items())
    return (
        f'<Shape Type="{kind}" CutIndex="{cut}"{attributes}>'
        f"<XForm>1 0 0 1 {x} {y}</XForm>{inner}</Shape>"
    )


def lightburn_f(cut: int, x: float, y: float) -> str:
    n = len(F_MM)
    verts = "".join(f"V{px:g} {py:g}c0x1c1x1" for px, py in F_MM)
    prims = "".join(f"L{i} {(i + 1) % n}" for i in range(n))
    return lightburn_shape(
        "Path",
        cut,
        x,
        y,
        f"<VertList>{verts}</VertList><PrimList>{prims}</PrimList>",
    )


def write_lightburn(path: Path, *parts: str) -> Path:
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<LightBurnProject AppVersion="1.4.03" FormatVersion="1" '
        'MaterialHeight="0" MirrorX="False" MirrorY="False">'
        + "".join(parts)
        + "</LightBurnProject>",
        encoding="utf-8",
    )
    return path
