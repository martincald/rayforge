"""Tracing a PDF page that a viewer shows cropped or turned."""

import numpy as np
import pytest
from import_files import PT, write_pdf
from import_harness import import_file

from swiftcut.core.vectorization_spec import TraceSpec
from swiftcut.doceditor.import_materializer import ImportOptions

pytestmark = pytest.mark.asyncio

# 30 x 20 mm, its lower left corner at (60, 30) of a 200 x 100 mm page.
BOX = f"{60 * PT} {30 * PT} {30 * PT} {20 * PT} re f\n"


@pytest.mark.parametrize(
    ("entry", "size", "corner", "page"),
    [
        ("", (30, 20), (60, 30), (200, 100)),
        (
            f"/CropBox [{50 * PT} 0 {150 * PT} {100 * PT}]",
            (30, 20),
            (10, 30),
            (100, 100),
        ),
        ("/Rotate 90", (20, 30), (30, 110), (100, 200)),
    ],
    ids=["plain", "cropped", "turned"],
)
async def test_the_page_is_traced_as_it_is_shown(
    doc_editor, tmp_path, entry, size, corner, page
):
    path = write_pdf(tmp_path / "f.pdf", BOX)
    # The table of offsets is off by then; the readers rebuild it.
    path.write_bytes(
        path.read_bytes().replace(
            b"/Type /Page ", f"/Type /Page {entry} ".encode(), 1
        )
    )
    spec = TraceSpec(threshold=0.5, auto_threshold=False, ppi=None)

    found = await import_file(
        doc_editor, path, (spec, ImportOptions(keep_images=False))
    )

    points = np.vstack(found.canvas())
    assert np.ptp(points, axis=0) == pytest.approx(size, abs=0.3)
    (shape,) = found.doc.all_workpieces
    assert points.min(axis=0) - shape.bbox[:2] == pytest.approx(
        corner, abs=0.3
    )
    assert shape.size == pytest.approx(page, abs=0.1)
