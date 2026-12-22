"""PDF and Illustrator files with known geometry, imported with the
dialog's defaults."""

import numpy as np
import pytest
from import_files import PT, pdf_f, write_pdf
from import_harness import (
    import_file,
    letter_f,
    polygon,
    wrong,
)
from raster_harness import send

pytestmark = pytest.mark.asyncio


def bug(reason):
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=reason)


HELVETICA = (
    "/Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >>"
)
DIAMOND = ((70, 5), (90, 25), (70, 45), (50, 25))


def path_of(points, end):
    first, *rest = (f"{x * PT:.4f} {y * PT:.4f}" for x, y in points)
    return f"{first} m " + "".join(f"{p} l " for p in rest) + end + "\n"


@pytest.mark.parametrize(
    "content",
    [
        path_of(DIAMOND, "h S"),
        path_of(DIAMOND, "s"),
        path_of((*DIAMOND, DIAMOND[0]), "S"),
        path_of((*DIAMOND, DIAMOND[0]), "h S"),
    ],
    ids=["closed by h", "closed by s", "closed by a line", "line and h"],
)
@pytest.mark.parametrize("suffix", [".pdf", ".ai"])
async def test_a_turned_square_is_cut(doc_editor, tmp_path, content, suffix):
    path = write_pdf(tmp_path / f"f{suffix}", pdf_f(5, 5) + content)

    found = await import_file(doc_editor, path)

    expected = [letter_f(5, 5), polygon(DIAMOND)]
    assert wrong(found.strokes(), expected) is None


async def test_a_dashed_rectangle_does_not_stop_the_import(
    doc_editor, tmp_path
):
    """A fold line drawn as a dashed box."""
    path = write_pdf(
        tmp_path / "f.pdf",
        pdf_f(5, 5)
        + f"[10 10] 0 d {50 * PT} {5 * PT} {40 * PT} {20 * PT} re S\n",
    )

    found = await import_file(doc_editor, path)

    assert found.doc.all_workpieces, found.told


@pytest.mark.parametrize("suffix", [".ai", ".pdf"])
async def test_text_that_is_not_imported_is_reported(
    doc_editor, tmp_path, suffix
):
    path = write_pdf(
        tmp_path / f"f{suffix}",
        pdf_f(5, 5) + f"BT /F1 40 Tf {60 * PT} {20 * PT} Td (Name) Tj ET\n",
        resources=HELVETICA,
    )

    found = await import_file(doc_editor, path)

    assert found.told or wrong(found.strokes(), [letter_f()]) is not None


def layered_pdf(path, hidden=(), outside=False):
    """The F on layer Cut, an F on layer Engrave, and one on none."""
    # Loaded late: before pyvips it brings an older libstdc++ in here.
    import pymupdf

    document = pymupdf.open()
    page = document.new_page(width=200 * PT, height=100 * PT)
    layers = {
        name: document.add_ocg(name, on=name not in hidden)
        for name in ("Cut", "Engrave")
    }
    places = [("Cut", 5), ("Engrave", 55)] + [("", 105)] * outside
    for name, x in places:
        shape = page.new_shape()
        shape.draw_polyline(
            [
                pymupdf.Point(px * PT, (100 - py) * PT)
                for px, py in letter_f(x, 5)[:-1]
            ]
        )
        shape.finish(
            color=(0, 0, 0), width=0.2, closePath=True, oc=layers.get(name, 0)
        )
        shape.commit()
    document.save(path)
    return path


@pytest.mark.parametrize("suffix", [".ai", ".pdf"])
async def test_a_hidden_layer_is_reported(doc_editor, tmp_path, suffix):
    path = layered_pdf(tmp_path / f"f{suffix}", hidden=["Engrave"])

    found = await import_file(doc_editor, path)

    assert found.told


@pytest.mark.parametrize("suffix", [".ai", ".pdf"])
async def test_what_is_on_no_layer_is_imported_or_reported(
    doc_editor, tmp_path, suffix
):
    path = layered_pdf(tmp_path / f"f{suffix}", outside=True)

    found = await import_file(doc_editor, path)

    assert found.told or len(found.canvas()) == 3


@bug("only the first page is imported, without a word")
async def test_further_pages_are_reported(doc_editor, tmp_path):
    path = write_pdf(tmp_path / "f.pdf", pdf_f(5, 5), pdf_f(50, 5))

    found = await import_file(doc_editor, path)

    assert found.told or len(found.strokes()) == 2


@pytest.mark.parametrize("suffix", [".ai", ".pdf"])
async def test_engraving_a_layer_leaves_the_others_out(
    doc_editor, tmp_path, suffix
):
    """Two black squares on layer Engrave, a 20 mm hole on layer Cut
    between them: Name each layer for what it should do."""
    # Loaded late: before pyvips it brings an older libstdc++ in here.
    import pymupdf

    document = pymupdf.open()
    page = document.new_page(width=200 * PT, height=100 * PT)
    for name, rects in (
        ("Cut", [(45, 20, 65, 40)]),
        ("Engrave", [(20, 20, 30, 30), (80, 20, 90, 30)]),
    ):
        shape = page.new_shape()
        for rect in rects:
            shape.draw_rect(pymupdf.Rect(*(v * PT for v in rect)))
        cut = name == "Cut"
        shape.finish(
            color=(0, 0, 0) if cut else None,
            fill=None if cut else (0, 0, 0),
            width=1,
            oc=document.add_ocg(name),
        )
        shape.commit()
    document.save(tmp_path / f"f{suffix}")

    found = await import_file(doc_editor, tmp_path / f"f{suffix}")
    steps = {
        layer.name: [step.typelabel for step in layer.workflow.steps]
        for layer in found.doc.layers
    }
    assert steps["Engrave"] == ["Engrave"], steps
    for layer in found.doc.layers:
        if layer.name == "Cut":
            for step in list(layer.workflow.steps):
                layer.workflow.remove_step(step)
    _job, burns = send(found.doc, found.machine)

    left = min(min(b.x0, b.x1) for b in burns)
    over_the_hole = sum(
        b.length for b in burns if 15 < (b.x0 + b.x1) / 2 - left < 55
    )
    assert over_the_hole == pytest.approx(0)


async def test_a_line_after_a_closed_outline_is_a_part_of_its_own(
    doc_editor, tmp_path
):
    """One stroke for both: the laser burnt its way from one to the other."""
    content = path_of((*DIAMOND, DIAMOND[0]), "")
    content += path_of([(5, 5), (15, 15)], "S")

    found = await import_file(
        doc_editor, write_pdf(tmp_path / "f.pdf", content)
    )

    spans = [np.ptp(line, axis=0).tolist() for line in found.strokes()]
    assert sorted(spans) == [
        pytest.approx([10, 10], abs=0.02),
        pytest.approx([40, 40], abs=0.02),
    ]
