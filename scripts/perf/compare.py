"""Which metrics of one or more runs fall outside a reference's spread.

    python scripts/perf/compare.py reference.json run.json [run.json...]

For every metric: the reference's min/median/max over its runs, then
each other file's median. A median outside the reference's min..max is
marked with "*". The last lines count the marks by metric.
"""

import json
import sys
from pathlib import Path

import spread


def _load(path):
    results = json.loads(Path(path).read_text(encoding="utf-8"))
    return {r["name"]: r for r in spread.rows(results)}


def compare(reference, others):
    """[(name, unit, ref row, [(median, outside), ...]), ...]"""
    out = []
    for name, ref in reference.items():
        cells = []
        for other in others:
            if name not in other:
                cells.append((None, False))
                continue
            median = other[name]["median"]
            outside = not ref["min"] <= median <= ref["max"]
            cells.append((median, outside))
        out.append((name, ref["unit"], ref, cells))
    return out


def table_names(table):
    return [row[0] for row in table]


def _cell(median, outside, ref):
    if median is None:
        return "-"
    change = ""
    if ref["median"]:
        change = f" ({(median / ref['median'] - 1) * 100:+.0f} %)"
    return f"{median:.3g}{change}{' *' if outside else ''}"


def main(argv):
    if len(argv) < 3:
        print(__doc__)
        return 2
    others = [_load(p) for p in argv[2:]]
    table = compare(_load(argv[1]), others)
    heads = " | ".join(Path(p).stem for p in argv[2:])
    print(f"| metric | unit | reference median (min-max) | {heads} |")
    print("| --- | --- | --- |" + " --- |" * len(others))
    for name, unit, ref, cells in table:
        spread_text = (
            f"{ref['median']:.3g} ({ref['min']:.3g}-{ref['max']:.3g})"
        )
        values = " | ".join(_cell(m, o, ref) for m, o in cells)
        print(f"| {name} | {unit} | {spread_text} | {values} |")
    outside = [n for n, _, _, cells in table if any(o for _, o in cells)]
    print(f"\n{len(outside)} of {len(table)} metrics outside the spread.")
    for path, other in zip(argv[2:], others):
        missing = sorted(set(table_names(table)) - set(other))
        if missing:
            print(f"Missing from {Path(path).stem}: {', '.join(missing)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
