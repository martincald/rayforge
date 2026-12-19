"""
WorkPiece.render_region_to_pixels: one tile of a render far too large to
make whole (a shape zoomed in past the view), for every kind of renderer.

The part must be the same pixels as the whole render cropped, and making
it must not make the whole: at the largest zoom a whole render of a large
shape is gigabytes.
"""

import io
import json
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import cast
from unittest.mock import Mock

import cairo
import ezdxf
import numpy as np
import pytest
from raygeo.geo import Geometry, Matrix

from swiftcut.core.layer import Layer
from swiftcut.core.vectorization_spec import (
    LayerImportMode,
    PassthroughSpec,
    ProceduralSpec,
    TraceSpec,
)
from swiftcut.core.workpiece import WorkPiece
from swiftcut.image.dxf.importer import DxfImporter
from swiftcut.image.material_test_grid_renderer import MaterialTestRenderer
from swiftcut.image.ops_renderer import OPS_RENDERER
from swiftcut.image.pdf.importer import PdfImporter
from swiftcut.image.png.importer import PngImporter
from swiftcut.image.procedural.importer import ProceduralImporter
from swiftcut.image.svg.importer import SvgImporter

PNG_DIR = Path(__file__).parent.parent / "image" / "png"

SVG = b"""<svg width="50mm" height="30mm" viewBox="0 0 50 30"
xmlns="http://www.w3.org/2000/svg">
<rect x="2" y="2" width="46" height="26" fill="none" stroke="black"
stroke-width="0.4"/>
<circle cx="25" cy="15" r="9" fill="#c03030"/></svg>"""


def draw_rings(ctx: cairo.Context, width: int, height: int, params: dict):
    """A procedural drawing in the full width x height."""
    ctx.set_source_rgb(0.1, 0.3, 0.8)
    for k in range(1, 6):
        ctx.arc(width / 2, height / 2, min(width, height) * k / 12, 0, 6.3)
        ctx.set_line_width(max(1.0, width / 200))
        ctx.stroke()


def ring_size(params: dict) -> tuple[float, float]:
    return 40.0, 30.0


def _link(payload) -> WorkPiece:
    item = payload.items[0]
    if isinstance(item, Layer):
        item = item.workpieces[0]
    wp = cast(WorkPiece, item)
    source = payload.source
    doc = Mock()
    doc.source_assets = {source.uid: source}
    doc.get_source_asset_by_uid.side_effect = doc.source_assets.get
    parent = Mock()
    parent.doc = doc
    parent.get_world_transform.return_value = Matrix.identity()
    wp.parent = parent
    return wp


def make_dxf() -> WorkPiece:
    doc = ezdxf.new()  # type: ignore
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    msp.add_circle(center=(20, 15), radius=12)
    msp.add_lwpolyline([(0, 0), (40, 0), (40, 30), (0, 30)], close=True)
    buffer = io.StringIO()
    doc.write(buffer)
    importer = DxfImporter(buffer.getvalue().encode("utf-8"))
    spec = PassthroughSpec(layer_import_mode=LayerImportMode.FLATTEN)
    result = importer.get_doc_items(vectorization_spec=spec)
    assert result and result.payload
    return _link(result.payload)


def make_svg() -> WorkPiece:
    result = SvgImporter(SVG).get_doc_items(vectorization_spec=None)
    assert result and result.payload
    return _link(result.payload)


def make_png() -> WorkPiece:
    data = (PNG_DIR / "8-bit-with-1-bit-color.png").read_bytes()
    result = PngImporter(data).get_doc_items(vectorization_spec=TraceSpec())
    assert result and result.payload
    return _link(result.payload)


def make_pdf() -> WorkPiece:
    buf = io.BytesIO()
    surface = cairo.PDFSurface(buf, 142, 85)
    ctx = cairo.Context(surface)
    ctx.set_line_width(2)
    ctx.rectangle(10, 10, 120, 60)
    ctx.stroke()
    ctx.arc(70, 40, 20, 0, 6.3)
    ctx.fill()
    surface.finish()
    result = PdfImporter(buf.getvalue()).get_doc_items(vectorization_spec=None)
    assert result and result.payload
    return _link(result.payload)


def make_procedural() -> WorkPiece:
    importer = ProceduralImporter(
        drawing_function_path=f"{__name__}.draw_rings",
        size_function_path=f"{__name__}.ring_size",
        params={},
        name="rings",
    )
    result = importer.get_doc_items(ProceduralSpec())
    assert result and result.payload
    return _link(result.payload)


MAKERS = {
    "dxf": make_dxf,
    "svg": make_svg,
    "png": make_png,
    "pdf": make_pdf,
    "procedural": make_procedural,
}


def _pixels(surface: cairo.ImageSurface) -> np.ndarray:
    surface.flush()
    h, w, stride = (
        surface.get_height(),
        surface.get_width(),
        surface.get_stride(),
    )
    data = np.frombuffer(surface.get_data(), np.uint8).reshape(h, stride)
    return data[:, : w * 4].reshape(h, w, 4).astype(int)


@pytest.mark.parametrize("kind", sorted(MAKERS))
def test_a_region_is_the_whole_render_cropped(kind):
    wp = MAKERS[kind]()
    width, height = 900, 640
    region = (120, 150, 256, 256)
    whole = wp.render_to_pixels(width, height)
    part = wp.render_region_to_pixels(width, height, region)
    assert whole is not None and part is not None
    assert (part.get_width(), part.get_height()) == (256, 256)
    x, y, w, h = region
    expected = _pixels(whole)[y : y + h, x : x + w]
    got = _pixels(part)
    assert expected.any(), "the region holds part of the drawing"
    # Antialiasing of curves may differ by a few levels at a few pixels.
    delta = np.abs(expected - got).max(axis=-1)
    assert delta.max() <= 16
    assert (delta > 2).mean() < 0.002


@pytest.mark.parametrize("kind", sorted(MAKERS))
def test_a_region_at_the_edge_is_cut_to_the_render(kind):
    wp = MAKERS[kind]()
    part = wp.render_region_to_pixels(500, 300, (400, 250, 256, 256))
    assert part is not None
    assert (part.get_width(), part.get_height()) == (100, 50)


@pytest.mark.parametrize(
    "renderer, data, kwargs",
    [
        (
            OPS_RENDERER,
            b"",
            {"boundaries": None},
        ),
        (
            MaterialTestRenderer(),
            json.dumps(
                {
                    "grid_dimensions": [4, 3],
                    "shape_size": 10.0,
                    "spacing": 2.0,
                    "speed_range": [100, 1000],
                    "power_range": [10, 90],
                }
            ).encode(),
            {},
        ),
    ],
)
def test_a_cairo_renderer_draws_a_region_alone(renderer, data, kwargs):
    if "boundaries" in kwargs:
        geo = Geometry()
        geo.move_to(0, 0)
        geo.line_to(40, 0)
        geo.line_to(40, 30)
        geo.line_to(0, 30)
        geo.close_path()
        geo.move_to(5, 5)
        geo.line_to(35, 25)
        kwargs = {"boundaries": geo}
    whole = renderer.render_base_image(data, 800, 600, **kwargs)
    part = renderer.render_base_region(
        data, 800, 600, (300, 250, 256, 200), **kwargs
    )
    assert part is not None
    assert (part.width, part.height) == (256, 200)
    expected = np.ndarray(
        buffer=whole.crop(300, 250, 256, 200).write_to_memory(),
        dtype=np.uint8,
        shape=(200, 256, whole.bands),
    ).astype(int)
    got = np.ndarray(
        buffer=part.write_to_memory(),
        dtype=np.uint8,
        shape=(200, 256, part.bands),
    ).astype(int)
    assert expected.any()
    delta = np.abs(expected[..., :4] - got[..., :4]).max(axis=-1)
    assert delta.max() <= 16
    assert (delta > 2).mean() < 0.002


CHILD = textwrap.dedent(
    """
    import importlib.util, resource, sys
    spec = importlib.util.spec_from_file_location("t", sys.argv[1])
    t = importlib.util.module_from_spec(spec)
    sys.modules["t"] = t
    spec.loader.exec_module(t)
    wp = t.MAKERS[sys.argv[2]]()
    w, h = 60000, 45000
    wp.render_region_to_pixels(300, 225, (0, 0, 256, 225))
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    part = wp.render_region_to_pixels(w, h, (w // 2, h // 2, 256, 256))
    assert part is not None and part.get_width() == 256
    after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # ru_maxrss is in bytes on macOS and in kilobytes on Linux.
    per_mb = 1024 * 1024 if sys.platform == "darwin" else 1024
    print((after - before) // per_mb)
    """
)


@pytest.mark.parametrize("kind", sorted(MAKERS))
def test_a_region_of_a_huge_render_does_not_make_it_whole(kind):
    """
    A 60000 x 45000 render is 10 GB of RGBA; its 256 x 256 tile must
    cost a few tens of megabytes at most.
    """
    proc = subprocess.run(
        [sys.executable, "-c", CHILD, __file__, kind],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    added_mb = int(proc.stdout.strip().splitlines()[-1])
    assert added_mb < 150, f"{kind}: {added_mb} MB for one tile"


def test_the_measure_sees_a_whole_render():
    """The control: making the whole render (here 8000 x 6000, 190 MB)
    shows in the same measure."""
    child = CHILD.replace(
        "wp.render_region_to_pixels(w, h, (w // 2, h // 2, 256, 256))",
        "wp.render_to_pixels(8000, 6000)",
    ).replace("part.get_width() == 256", "part.get_width() == 8000")
    proc = subprocess.run(
        [sys.executable, "-c", child, __file__, "dxf"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    added_mb = int(proc.stdout.strip().splitlines()[-1])
    assert added_mb > 150, f"a whole render measured {added_mb} MB"
