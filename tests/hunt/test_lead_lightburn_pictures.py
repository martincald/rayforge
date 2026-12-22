"""LightBurn pictures: each one is engraved where it lies, alone."""

import base64
import io
from dataclasses import replace

import numpy as np
import pytest
from import_files import (
    lightburn_cut,
    lightburn_f,
    lightburn_shape,
    write_lightburn,
)
from import_harness import dialog_choice, import_file
from PIL import Image
from raster_harness import send

from swiftcut.core.vectorization_spec import TraceSpec
from swiftcut.doceditor.import_materializer import (
    ImportGrouping,
    ImportOptions,
)

pytestmark = pytest.mark.asyncio


def picture(cut, x, y, ink, matrix="1 0 0 1") -> str:
    """40 x 30 mm around (x, y); ink is its black box in mm from its
    lower left corner. LightBurn stores the bottom row first."""
    x0, y0, x1, y1 = (10 * v for v in ink)
    pixels = np.full((300, 400), 255, np.uint8)
    pixels[y0:y1, x0:x1] = 0
    data = io.BytesIO()
    Image.fromarray(pixels).save(data, "PNG")
    text = base64.b64encode(data.getvalue()).decode()
    return lightburn_shape("Bitmap", cut, x, y, W=40, H=30, Data=text).replace(
        "<XForm>1 0 0 1", f"<XForm>{matrix}"
    )


def burnt_boxes(found):
    """The box of what each layer of the import burns, by layer name,
    from the lower left of everything the import brought."""
    left = min(wp.bbox[0] for wp in found.doc.all_workpieces)
    low = min(wp.bbox[1] for wp in found.doc.all_workpieces)
    boxes = {}
    layers = [layer for layer in found.doc.layers if layer.all_workpieces]
    for wanted in layers:
        for layer in layers:
            for step in layer.workflow.steps:
                step.set_visible(layer is wanted)
        _job, burns = send(found.doc, found.machine)
        x = [v for b in burns for v in (b.x0, b.x1)]
        y = [v for b in burns for v in (b.y0, b.y1)]
        boxes[wanted.name] = (
            min(x) - left,
            min(y) - low,
            max(x) - left,
            max(y) - low,
        )
    return boxes


async def test_two_pictures_on_two_layers(doc_editor, tmp_path):
    path = write_lightburn(
        tmp_path / "f.lbrn2",
        lightburn_cut(0, "Image", interval=0.1),
        lightburn_cut(1, "Image", interval=0.1),
        picture(0, 20, 15, (0, 0, 10, 10)),
        picture(1, 120, 15, (25, 15, 40, 30)),
    )

    found = await import_file(doc_editor, path)

    boxes = burnt_boxes(found)
    assert boxes["C00"] == pytest.approx((0, 0, 10, 10), abs=0.2)
    assert boxes["C01"] == pytest.approx((125, 15, 140, 30), abs=0.2)


async def test_a_picture_in_a_turned_group(doc_editor, tmp_path):
    """The group is turned a quarter: (x, y) goes to (100 - y, x)."""
    group = lightburn_shape(
        "Group",
        0,
        0,
        0,
        f"<Children>{picture(0, 20, 15, (0, 0, 10, 10))}</Children>",
    ).replace("<XForm>1 0 0 1 0 0", "<XForm>0 1 -1 0 100 0", 1)
    path = write_lightburn(
        tmp_path / "f.lbrn2", lightburn_cut(0, "Image", interval=0.1), group
    )

    found = await import_file(doc_editor, path)

    # The picture's box is x 70 to 100, y 0 to 40.
    assert burnt_boxes(found)["C00"] == pytest.approx((20, 0, 30, 10), abs=0.2)


@pytest.mark.parametrize("mode", ["layers", "shapes"])
async def test_two_pictures_on_one_layer(doc_editor, tmp_path, mode):
    path = write_lightburn(
        tmp_path / "f.lbrn2",
        lightburn_cut(0, "Image", interval=0.1),
        lightburn_cut(1),
        picture(0, 20, 15, (0, 0, 10, 10)),
        picture(0, 20, 115, (25, 15, 40, 30)),
        lightburn_f(1, 60, 0),
    )

    spec, options, _warnings = dialog_choice(doc_editor, path)
    if mode == "shapes":
        options = replace(options, grouping=ImportGrouping.INDIVIDUAL)
    found = await import_file(doc_editor, path, (spec, options))

    pieces = 2 if mode == "layers" else 3
    assert len(found.doc.all_workpieces) == pieces
    assert burnt_boxes(found)["C00"] == pytest.approx((0, 0, 40, 130), abs=0.2)


async def test_a_traced_picture(doc_editor, tmp_path):
    """Trace mode cuts the outline of the ink, in its real size."""
    path = write_lightburn(
        tmp_path / "f.lbrn2",
        lightburn_cut(0, "Image", interval=0.1),
        lightburn_cut(1),
        picture(0, 20, 15, (5, 5, 15, 25)),
        lightburn_f(1, 60, 0),
    )
    spec = TraceSpec(threshold=0.5, auto_threshold=False, ppi=None)
    options = ImportOptions(keep_images=False)

    found = await import_file(doc_editor, path, (spec, options))

    points = np.vstack(found.canvas())
    corner = np.array(found.doc.all_workpieces[0].bbox[:2])
    box = (*(points.min(axis=0) - corner), *(points.max(axis=0) - corner))
    assert box == pytest.approx((5, 5, 15, 25), abs=0.3)
