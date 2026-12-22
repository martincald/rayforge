"""Pictures with known ink and resolution, imported with the dialog's
defaults, then engraved or traced."""

import base64
import io

import numpy as np
import pytest
from import_files import (
    PT,
    lightburn_cut,
    lightburn_shape,
    write_lightburn,
    write_pdf,
    write_svg,
)
from import_harness import import_file, letter_f, size, wrong
from PIL import Image
from raster_harness import send

from swiftcut.core.step_registry import step_registry
from swiftcut.core.vectorization_spec import TraceSpec
from swiftcut.doceditor.import_materializer import ImportOptions

pytestmark = pytest.mark.asyncio

TRACE = (
    TraceSpec(threshold=0.5, auto_threshold=False),
    ImportOptions(),
)


def bug(reason):
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=reason)


def picture(width, height, *boxes) -> Image.Image:
    """White, with black boxes (left, top, right, bottom) in pixels."""
    pixels = np.full((height, width), 255, np.uint8)
    for left, top, right, bottom in boxes:
        pixels[top:bottom, left:right] = 0
    return Image.fromarray(pixels)


def picture_of_f() -> Image.Image:
    """The F in a 100 x 80 mm picture at 254 dpi, 10 pixels a mm."""
    return picture(
        1000,
        800,
        (100, 200, 180, 700),
        (100, 200, 420, 300),
        (100, 400, 340, 500),
    )


async def ink_box(doc_editor, path) -> tuple[float, float, bool]:
    """Width and height of what an engraving burns, in mm, and whether
    its top row is the widest."""
    found = await import_file(doc_editor, path)
    (layer,) = (la for la in found.doc.layers if la.all_workpieces)
    for step in list(layer.workflow.steps):
        layer.workflow.remove_step(step)
    layer.workflow.add_step(
        step_registry.get("EngraveStep").create(doc_editor.context)
    )
    _job, burns = send(found.doc, found.machine)
    # Not the noise a JPEG has round an edge, a hundredth of the power.
    black = max(b.power for b in burns)
    burns = [b for b in burns if b.power > black / 10]
    x = [v for b in burns for v in (b.x0, b.x1)]
    y = [b.y0 for b in burns]
    rows: dict[float, float] = {}
    for b in burns:
        rows[round(b.y0, 2)] = rows.get(round(b.y0, 2), 0.0) + b.length
    heights = sorted(rows)
    top_heavy = rows[heights[-5]] > rows[heights[4]]
    return max(x) - min(x), max(y) - min(y), top_heavy


@pytest.mark.parametrize(
    ("name", "convert"),
    [
        ("f.png", "L"),
        ("f.png", "1"),
        ("f.png", "P"),
        ("f.jpg", "L"),
        ("f.jpg", "CMYK"),
        ("f.bmp", "RGB"),
        ("f.tif", "L"),
    ],
)
async def test_a_picture_is_engraved_at_its_size(
    doc_editor, tmp_path, name, convert
):
    path = tmp_path / name
    picture_of_f().convert(convert).save(path, dpi=(254, 254))

    width, height, top_heavy = await ink_box(doc_editor, path)

    assert (width, height) == pytest.approx((32, 50), abs=0.15)
    assert top_heavy


@bug("the orientation a camera writes in the file is not applied")
@pytest.mark.parametrize("orientation", [3, 6, 8])
async def test_a_photo_is_the_way_up_it_was_taken(
    doc_editor, tmp_path, orientation
):
    """EXIF orientation: 3 is upside down, 6 and 8 are on their side.
    The pixels are turned so that every viewer shows the F upright."""
    turn = {
        3: Image.Transpose.ROTATE_180,
        6: Image.Transpose.ROTATE_90,
        8: Image.Transpose.ROTATE_270,
    }[orientation]
    exif = Image.Exif()
    exif[0x0112] = orientation
    path = tmp_path / "photo.jpg"
    picture_of_f().transpose(turn).save(
        path, dpi=(254, 254), exif=exif, quality=95
    )

    width, height, top_heavy = await ink_box(doc_editor, path)

    assert (width, height) == pytest.approx((32, 50), abs=0.15)
    assert top_heavy


async def test_a_small_picture_is_traced_at_its_size(doc_editor, tmp_path):
    path = tmp_path / "f.png"
    picture_of_f().save(path, dpi=(254, 254))

    found = await import_file(doc_editor, path, TRACE)

    assert wrong(found.strokes(), [letter_f()], tolerance=0.05) is None


@bug("a picture over 1.2 megapixels is traced too large")
async def test_a_large_picture_is_traced_at_its_size(doc_editor, tmp_path):
    """A 400 x 300 mm picture with two holes 360 mm apart."""
    path = tmp_path / "jig.png"
    picture(4000, 3000, (100, 100, 200, 200), (3700, 100, 3800, 200)).save(
        path, dpi=(254, 254)
    )

    found = await import_file(doc_editor, path, TRACE)

    centers = sorted(
        (line.min(axis=0) + line.max(axis=0))[0] / 2
        for line in found.strokes()
    )
    assert centers[1] - centers[0] == pytest.approx(360, abs=0.1)


@bug("without a resolution a PNG or JPEG is at 72 dpi, the others at 96")
async def test_the_file_type_does_not_change_the_size(doc_editor, tmp_path):
    """One drawing without a resolution in it, saved three ways."""
    sizes = {}
    for name in ("f.png", "f.jpg", "f.gif", "f.bmp"):
        picture_of_f().save(tmp_path / name)
        found = await import_file(doc_editor, tmp_path / name)
        newest = found.doc.all_workpieces[-1]
        sizes[name] = round(newest.size[0], 1)

    assert len(set(sizes.values())) == 1, sizes


BLACK = 'fill="#000"'
SQUARE = f"{20 * PT} {20 * PT} {30 * PT} {30 * PT} re f"


def _picture_project(path):
    data = io.BytesIO()
    picture(400, 300, (100, 0, 400, 300)).save(data, "PNG", dpi=(254, 254))
    text = base64.b64encode(data.getvalue()).decode()
    return write_lightburn(
        path,
        lightburn_cut(0, "Image"),
        lightburn_shape("Bitmap", 0, 50, 50, W=40, H=30, Data=text),
    )


@pytest.mark.parametrize(
    ("name", "write"),
    [
        (
            "viewbox.svg",
            lambda path: write_svg(
                path, f'<rect x="20" y="20" width="30" height="30" {BLACK}/>'
            ),
        ),
        pytest.param(
            "no viewbox.svg",
            lambda path: write_svg(
                path,
                '<rect x="75.591" y="75.591" width="113.386" '
                f'height="113.386" {BLACK}/>',
                'width="200mm" height="100mm"',
            ),
            marks=bug("an SVG without a viewBox is traced out of shape"),
        ),
        ("page.pdf", lambda path: write_pdf(path, SQUARE)),
        pytest.param(
            "large page.pdf",
            lambda path: write_pdf(path, SQUARE, unit=10),
            marks=bug("the UserUnit of a page is left out when it is traced"),
        ),
        pytest.param(
            "picture.lbrn2",
            _picture_project,
            marks=bug("a LightBurn picture is traced at a millimetre a pixel"),
        ),
    ],
)
async def test_a_traced_drawing_keeps_its_size(
    doc_editor, tmp_path, name, write
):
    """Each file has one black square of 30 x 30 mm."""
    found = await import_file(doc_editor, write(tmp_path / name), TRACE)

    assert size(found.strokes()) == pytest.approx((30, 30), abs=0.3)
