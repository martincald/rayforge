"""Min, median and max over the runs of every bench metric.

    python scripts/perf/spread.py [results.json]

Reads what measure.py wrote and prints a markdown table. Frame metrics
are the spread of the per-run p50 and p95; the value measure.py reports
for them pools the frames of all runs, shown in the "reported" column.
"""

import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
GESTURES = {
    "canvas": ("pan", "zoom", "pan_zoomed"),
    "shapes": ("pan", "pan_selected", "zoom", "drag"),
    "preview": ("play", "scrub"),
}


def _row(name, unit, samples, reported=None):
    samples = [s for s in samples if s is not None]
    if not samples:
        return None
    median = statistics.median(samples)
    return {
        "name": name,
        "unit": unit,
        "min": min(samples),
        "median": median,
        "max": max(samples),
        "reported": median if reported is None else reported,
        "n": len(samples),
    }


def _frames(prefix, gestures, data):
    for gesture in gestures:
        frames = data[gesture]
        for q in ("p50", "p95"):
            yield _row(
                f"{prefix} {gesture} {q}",
                "ms",
                frames[f"per_run_{q}_ms"],
                frames[f"{q}_ms"],
            )


def _items(results, step):
    for key, value in results.get(step, {}).items():
        if isinstance(value, dict):
            yield key, value


def _all_rows(r):
    if "cold" in r:
        yield _row("cold start to window", "s", r["cold"]["samples"])
        yield _row("cold start to splash", "s", r["cold"]["splash_samples"])
    for label, v in _items(r, "import"):
        yield _row(f"import {label}", "s", v.get("samples", []))
    for asset, v in _items(r, "encode"):
        yield _row(f"ops {asset} (cold)", "ms", v["ops_cold_samples"])
        yield _row(f"encode {asset}", "ms", v["encode_samples"])
    for scene, v in _items(r, "canvas"):
        yield from _frames(f"canvas {scene}", GESTURES["canvas"], v)
    if "layout" in r:
        for key in ("time", "warm", "stall"):
            samples = [run[key] for run in r["layout"]["runs"]]
            yield _row(f"auto-layout {key}", "s", samples)
    if "preview" in r:
        v = r["preview"]
        yield _row("preview ready", "s", v["preview_ready_samples"])
        yield from _frames("preview", GESTURES["preview"], v)
    for scene, v in _items(r, "shapes"):
        for key, unit in (
            ("imported_s", "s"),
            ("settled_s", "s"),
            ("stall_ms", "ms"),
        ):
            samples = [run[key] for run in v["runs"]]
            yield _row(f"shapes {scene} {key}", unit, samples)
        yield from _frames(f"shapes {scene}", GESTURES["shapes"], v)
        for key in ("motion_ms_p50", "motion_ms_p95"):
            samples = [run["hit"][key] for run in v["runs"]]
            yield _row(f"shapes {scene} {key}", "ms", samples)
        samples = [run["idle"]["cpu_pct"] for run in v["runs"]]
        yield _row(f"shapes {scene} idle CPU", "%", samples)
    for name, v in _items(r, "idle"):
        for key, unit in (("cpu_pct", "%"), ("footprint_mb", "MB")):
            samples = [run[key] for run in v["runs"]]
            yield _row(f"idle {name} {key}", unit, samples)
    if "soak" in r:
        for key in ("footprint_start_mb", "footprint_end_mb", "growth_mb"):
            samples = [run[key] for run in r["soak"]["runs"]]
            yield _row(f"soak {key}", "MB", samples)


def rows(results):
    return [row for row in _all_rows(results) if row]


def main(argv):
    path = Path(argv[1]) if argv[1:] else ROOT / "build/perf/results.json"
    results = json.loads(path.read_text(encoding="utf-8"))
    print("| metric | unit | reported | min | median | max | n |")
    print("| --- | --- | --- | --- | --- | --- | --- |")
    for r in rows(results):
        values = " | ".join(
            f"{r[k]:.3g}" for k in ("reported", "min", "median", "max")
        )
        print(f"| {r['name']} | {r['unit']} | {values} | {r['n']} |")


if __name__ == "__main__":
    main(sys.argv)
