"""Deterministic fixtures for the many-shapes scaling bench.

``make_dxf(path, n)`` writes n small closed paths (rectangles, circles
and hexagons, 2 to 6 mm wide) on a jittered grid that spreads over the
ilab-614 bed (1400 x 900 mm). The same n and seed give the same
geometry. DXF is the form many_shapes.dxf uses, and the importer, with
the import dialog's default PassthroughSpec, turns each closed path
into its own workpiece, which is the "separate shapes" case.

A DXF has no layers or groups the app reads, so the structure is a
function of the shape's index, applied in the app through its own
commands (``structure(n)``): three layers (contiguous thirds) and one
ItemGroup of 5 consecutive shapes for every 25 (a fifth of the shapes
are grouped). Shapes 0..19 are never grouped: the array step groups
them as the "20-shape group". The generated files are not committed
(they are large); the generator is, and the fixtures are written to
build/perf/scaling/ on demand.

    python scripts/perf/scaling_fixture.py 1000 out.dxf
"""

import math
import random
import sys
from pathlib import Path

#: The ilab-614 bed, in mm.
BED_MM = (1400.0, 900.0)
MARGIN_MM = 20.0
SIZES = (100, 300, 1000, 3000, 10000)
LAYERS = 3
GROUP_SIZE = 5
GROUP_PERIOD = 25
SEED = 614


def grid(n):
    """(columns, rows, pitch_x, pitch_y) of the n-cell grid on the bed."""
    w = BED_MM[0] - 2 * MARGIN_MM
    h = BED_MM[1] - 2 * MARGIN_MM
    cols = max(1, math.ceil(math.sqrt(n * w / h)))
    rows = math.ceil(n / cols)
    return cols, rows, w / cols, h / rows


def shapes(n, seed=SEED):
    """
    The n shapes as (kind, cx, cy, size_mm), in index order (row by
    row). The jitter keeps every shape inside its own grid cell.
    """
    rng = random.Random(seed)
    cols, _rows, px, py = grid(n)
    out = []
    for i in range(n):
        row, col = divmod(i, cols)
        size = rng.uniform(2.0, min(6.0, 0.6 * min(px, py)))
        slack_x = max(0.0, px - size) / 2
        slack_y = max(0.0, py - size) / 2
        cx = MARGIN_MM + (col + 0.5) * px + rng.uniform(-1, 1) * slack_x
        cy = MARGIN_MM + (row + 0.5) * py + rng.uniform(-1, 1) * slack_y
        out.append((("rect", "circle", "hex")[i % 3], cx, cy, size))
    return out


def make_dxf(path, n, seed=SEED):
    """Writes the n-shape DXF; returns n."""
    import ezdxf

    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4  # mm
    msp = doc.modelspace()
    for k in range(LAYERS):
        doc.layers.add(f"LAYER{k + 1}", color=7)
    for i, (kind, cx, cy, size) in enumerate(shapes(n, seed)):
        attribs = {"layer": f"LAYER{layer_of(i, n) + 1}"}
        r = size / 2
        if kind == "circle":
            msp.add_circle((cx, cy), r, dxfattribs=attribs)
        elif kind == "rect":
            msp.add_lwpolyline(
                [
                    (cx - r, cy - r * 0.7),
                    (cx + r, cy - r * 0.7),
                    (cx + r, cy + r * 0.7),
                    (cx - r, cy + r * 0.7),
                ],
                close=True,
                dxfattribs=attribs,
            )
        else:
            msp.add_lwpolyline(
                [
                    (
                        cx + r * math.cos(math.pi / 3 * k),
                        cy + r * math.sin(math.pi / 3 * k),
                    )
                    for k in range(6)
                ],
                close=True,
                dxfattribs=attribs,
            )
    doc.saveas(path)
    return n


def layer_of(index, n):
    """The layer (0..2) of shape `index`: contiguous thirds."""
    return min(LAYERS - 1, index * LAYERS // n)


def structure(n):
    """
    The fixture's layers and groups as index lists:
    (layer index of each shape, list of groups, each a list of indices).
    """
    layers = [layer_of(i, n) for i in range(n)]
    groups = [
        list(range(start, start + GROUP_SIZE))
        for start in range(GROUP_PERIOD - GROUP_SIZE, n, GROUP_PERIOD)
        if start + GROUP_SIZE <= n
    ]
    return layers, groups


def main(argv):
    if len(argv) != 3:
        print(__doc__)
        return 2
    make_dxf(Path(argv[2]), int(argv[1]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
