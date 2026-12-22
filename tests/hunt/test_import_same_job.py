"""One drawing, one job: whatever the transforms it is written with,
the way it is imported, or a save and reopen in between."""

import asyncio
import dataclasses

import numpy as np
import pytest
from import_files import (
    LINE,
    add_f,
    dxf_drawing,
    lightburn_cut,
    lightburn_f,
    pdf_f,
    svg_f,
    write_lightburn,
    write_pdf,
    write_svg,
)
from import_harness import (
    F_MM,
    Imported,
    dialog_choice,
    import_file,
    polygon,
    wrong,
)

from swiftcut.core.doc import Doc
from swiftcut.doceditor.import_materializer import ImportGrouping

pytestmark = pytest.mark.asyncio

SHAPES = 40


def _matrix(kind, a, b):
    """An SVG transform and its matrix, by the SVG recommendation."""
    if kind == "translate":
        return f"translate({a} {b})", [[1, 0, a], [0, 1, b], [0, 0, 1]]
    if kind == "scale":
        a, b = a / 40, b / 40
        return f"scale({a},{b})", [[a, 0, 0], [0, b, 0], [0, 0, 1]]
    if kind == "rotate":
        c, s = np.cos(np.radians(a)), np.sin(np.radians(a))
        x = b - c * b + s * 5
        y = 5 - s * b - c * 5
        return f"rotate({a} {b} 5)", [[c, -s, x], [s, c, y], [0, 0, 1]]
    if kind == "skewX":
        return f"skewX({a})", [
            [1, np.tan(np.radians(a)), 0],
            [0, 1, 0],
            [0, 0, 1],
        ]
    m = [1, a / 90, b / 90, -1, a, b]
    return f"matrix({' '.join(map(str, m))})", [
        [m[0], m[2], m[4]],
        [m[1], m[3], m[5]],
        [0, 0, 1],
    ]


@pytest.mark.parametrize("seed", range(4))
async def test_nested_svg_transforms(doc_editor, tmp_path, seed):
    """Every F in up to four groups, each with a random transform."""
    rng = np.random.default_rng(seed)
    kinds = ["translate", "scale", "rotate", "skewX", "matrix"]
    body, expected = "", []
    for i in range(SHAPES):
        cell = f"translate({40 + i % 8 * 60} {40 + i // 8 * 60}) scale(0.1)"
        total = np.eye(3)
        groups = ""
        for _ in range(rng.integers(0, 5)):
            a, b = (round(float(v), 2) for v in rng.uniform(10, 60, 2))
            a, b = a * rng.choice([-1, 1]), b * rng.choice([-1, 1])
            text, matrix = _matrix(rng.choice(kinds), a, b)
            groups += f'<g transform="{text}">'
            total = total @ matrix
        points = np.array([(x, 50 - y, 1) for x, y in F_MM]) @ total.T
        reach = 100 / max(100.0, float(np.abs(points[:, :2]).max()))
        body += (
            f'<g transform="{cell}"><g transform="scale({reach})">{groups}'
            f"{svg_f(0, 0)}{'</g>' * groups.count('<g')}</g></g>"
        )
        points = points[:, :2] * reach * 0.1
        points += (40 + i % 8 * 60, 40 + i // 8 * 60)
        expected.append(polygon(points * (1, -1)))
    path = write_svg(
        tmp_path / "f.svg",
        body,
        'width="500mm" height="400mm" viewBox="0 0 500 400"',
    )

    found = await import_file(doc_editor, path)

    assert wrong(found.canvas(), expected, tolerance=0.01) is None


@pytest.mark.parametrize("seed", range(4))
async def test_nested_dxf_blocks(doc_editor, tmp_path, seed):
    """An F in a block in a block, mirrored, turned and stretched."""
    rng = np.random.default_rng(seed)
    drawing, space = dxf_drawing()
    add_f(drawing.blocks.new("LEAF", base_point=(3, 7)))
    add_f(space, -100, -100)
    expected = [polygon(F_MM, -100, -100)]

    def insert(target, name, base, where):
        sx, sy = rng.choice([-1, 1], 2) * rng.uniform(0.5, 1.2, 2).round(3)
        turn = float(rng.integers(0, 360))
        target.add_blockref(
            name,
            where,
            dxfattribs={"xscale": sx, "yscale": sy, "rotation": turn},
        )
        c, s = np.cos(np.radians(turn)), np.sin(np.radians(turn))

        def apply(points):
            moved = (np.asarray(points) - base) * (sx, sy)
            return moved @ np.array([[c, s], [-s, c]]) + where

        return apply

    for i in range(12):
        branch = drawing.blocks.new(f"BRANCH{i}", base_point=(-5, 2))
        inner = insert(branch, "LEAF", (3, 7), (10, 20))
        outer = insert(
            space, f"BRANCH{i}", (-5, 2), (i % 4 * 150, i // 4 * 150)
        )
        expected.append(polygon(outer(inner(F_MM))))
    drawing.saveas(tmp_path / "f.dxf")

    found = await import_file(doc_editor, tmp_path / "f.dxf")

    assert wrong(found.canvas(), expected) is None


def _svg(path):
    return write_svg(
        path,
        f'<g id="Cut">{svg_f(10, 10)}<g id="part">{svg_f(60, 10)}'
        f'<circle cx="75" cy="25" r="4" {LINE}/></g></g>'
        f'<g id="Scan"><path d="M110 20 q20 -20 40 0 t40 0" {LINE}/></g>',
    )


def _dxf(path):
    drawing, space = dxf_drawing(1)
    drawing.layers.add("HOLES")
    space.add_lwpolyline([(x / 9, y / 9) for x, y in F_MM], close=True)
    space.add_circle((7, 2), 0.5, dxfattribs={"layer": "HOLES"})
    space.add_spline(fit_points=[(8, 0), (9, 3), (11, 1), (12, 4)])
    drawing.saveas(path)
    return path


FILES = {
    "f.svg": _svg,
    "f.dxf": _dxf,
    "f.pdf": lambda path: write_pdf(path, pdf_f(5, 5) + pdf_f(60, 5)),
    "f.lbrn2": lambda path: write_lightburn(
        path,
        lightburn_cut(0),
        lightburn_cut(1, speed=99),
        lightburn_f(0, 0, 0),
        lightburn_f(1, 60, 0),
    ),
}


@pytest.mark.parametrize("name", FILES)
async def test_a_saved_import_gives_the_same_bytes(doc_editor, tmp_path, name):
    found = await import_file(doc_editor, FILES[name](tmp_path / name))
    sent = found.blob()
    project = tmp_path / "job.ryp"
    doc_editor.file.save_project_to_path(project)
    doc_editor.set_doc(Doc())

    assert doc_editor.file.load_project_from_path(project)
    while doc_editor.task_manager.has_tasks():
        await asyncio.sleep(0.01)

    assert Imported(doc_editor, found.machine).blob() == sent


@pytest.mark.parametrize("name", ["f.svg", "f.dxf"])
async def test_every_import_as_cuts_the_same_lines(doc_editor, tmp_path, name):
    path = FILES[name](tmp_path / name)
    spec, options, _warnings = dialog_choice(doc_editor, path)
    burnt = {}
    for grouping in ImportGrouping:
        doc_editor.set_doc(Doc())
        found = await import_file(
            doc_editor,
            path,
            (spec, dataclasses.replace(options, grouping=grouping)),
        )
        burnt[grouping] = found.strokes()

    single = burnt.pop(ImportGrouping.SINGLE)
    for grouping, strokes in burnt.items():
        # Curves are cut into lines per shape: within 0.05 mm.
        assert wrong(strokes, single, tolerance=0.06) is None, grouping
