"""The scaling bench's fixture generator and fit script (no app needed).

Named test_*.py, unlike the measurement files of this directory: these
are fast and belong in the suite.
"""

import math
import sys
from pathlib import Path

import ezdxf

sys.path.insert(
    0, str(Path(__file__).resolve().parents[2] / "scripts" / "perf")
)
import scaling_fit
import scaling_fixture as fixture


def test_shapes_are_deterministic_and_on_the_bed():
    a = fixture.shapes(300)
    assert a == fixture.shapes(300)
    assert a != fixture.shapes(300, seed=1)
    for _kind, cx, cy, size in a:
        assert 2.0 <= size <= 6.0
        assert 0 < cx - size / 2 and cx + size / 2 < fixture.BED_MM[0]
        assert 0 < cy - size / 2 and cy + size / 2 < fixture.BED_MM[1]


def test_shapes_do_not_overlap_each_other():
    shapes = fixture.shapes(1000)
    boxes = sorted(
        (cx - s / 2, cy - s / 2, cx + s / 2, cy + s / 2)
        for _k, cx, cy, s in shapes
    )
    cols, _rows, px, py = fixture.grid(1000)
    # Each shape stays in its own grid cell, so neighbours cannot touch.
    for i, (_k, cx, cy, s) in enumerate(shapes):
        row, col = divmod(i, cols)
        assert fixture.MARGIN_MM + col * px <= cx - s / 2
        assert cx + s / 2 <= fixture.MARGIN_MM + (col + 1) * px
        assert fixture.MARGIN_MM + row * py <= cy - s / 2
        assert cy + s / 2 <= fixture.MARGIN_MM + (row + 1) * py
    assert len(boxes) == 1000


def test_dxf_has_one_closed_path_per_shape_on_three_layers(tmp_path):
    path = tmp_path / "n.dxf"
    fixture.make_dxf(path, 100)
    msp = ezdxf.readfile(path).modelspace()
    entities = list(msp)
    assert len(entities) == 100
    assert {e.dxf.layer for e in entities} == {"LAYER1", "LAYER2", "LAYER3"}
    for e in entities:
        assert e.dxftype() == "CIRCLE" or e.closed


def test_structure_groups_a_fifth_and_leaves_the_array_unit_alone():
    layers, groups = fixture.structure(1000)
    assert sorted(set(layers)) == [0, 1, 2]
    assert layers == sorted(layers)
    flat = [i for g in groups for i in g]
    assert len(flat) == len(set(flat)) == 200
    assert min(flat) >= 20  # shapes 0..19 stay free for the array step
    assert all(len(g) == fixture.GROUP_SIZE for g in groups)
    # A small N keeps whole groups only.
    assert fixture.structure(100)[1][-1][-1] < 100


def test_fit_recovers_known_exponents():
    for k in (0.0, 1.0, 2.0):
        pts = [(n, 3.0 * n**k) for n in (100, 300, 1000, 3000, 10000)]
        fitted, c = scaling_fit.fit_exponent(pts)
        assert math.isclose(fitted, k, abs_tol=1e-9)
        assert math.isclose(c, 3.0, rel_tol=1e-9)
    assert scaling_fit.fit_exponent([(100, 5.0)]) is None


def _data(cost, stall=None):
    sizes = (100, 300, 1000, 3000, 10000)
    return {
        "by_n": {
            str(n): {
                "actions": {
                    "paste_100": {
                        "settled_ms": cost(n),
                        "stall_ms": (stall or cost)(n),
                        "rss_peak_mb": 500.0,
                    },
                    "undo_delete": {"missing": True},
                }
            }
            for n in sizes
        }
    }


def test_quadratic_action_is_a_target_and_linear_is_not():
    quad = scaling_fit.analyse(_data(lambda n: n * n / 1000.0))
    row = next(r for r in quad if r["action"] == "paste_100")
    assert row["k_tail"] > 1.9
    assert row["targets"]
    lin = scaling_fit.analyse(_data(lambda n: n / 100.0, lambda n: 20.0))
    row = next(r for r in lin if r["action"] == "paste_100")
    assert math.isclose(row["k_tail"], 1.0, abs_tol=1e-9)
    assert not row["targets"]


def test_long_stall_at_1000_is_a_target():
    rows = scaling_fit.analyse(
        _data(lambda n: 10.0, lambda n: 150.0 if n == 1000 else 5.0)
    )
    row = next(r for r in rows if r["action"] == "paste_100")
    assert any("N=1000" in t for t in row["targets"])


def test_markdown_renders_with_missing_actions():
    text = scaling_fit.markdown(_data(lambda n: n / 10.0))
    assert "paste_100" in text and "Targets" in text


def test_timeouts_and_cancelled_runs_are_not_fitted():
    data = _data(lambda n: n / 10.0)
    data["by_n"]["3000"]["actions"]["paste_100"] = {
        "settled_ms": 180000.0,
        "timeout_s": 180.0,
    }
    data["by_n"]["10000"]["actions"]["paste_100"] = {
        "settled_ms": 181000.0,
        "cancelled_at_s": 180.0,
    }
    row = next(
        r for r in scaling_fit.analyse(data) if r["action"] == "paste_100"
    )
    assert set(row["cost"]) == {100, 300, 1000}
    assert row["why"] == {3000: ">180 s", 10000: ">180 s"}
    assert any("timed out at N=3000" in t for t in row["targets"])
    assert ">180 s" in scaling_fit.markdown(data)
