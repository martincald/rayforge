"""Pixel comparison of two directories of canvas PNGs.

    pixi run python scripts/perf/pixel_diff.py BEFORE_DIR AFTER_DIR [--max-delta N]

For every PNG in BEFORE_DIR, the same name in AFTER_DIR: the number of
pixels that differ, the largest channel difference, and the bounding
box of the differing pixels. With --max-delta N, a pixel counts as
different only when a channel differs by more than N (antialiasing
tolerance; the default 0 is exact). Exit status 1 when any image
differs or is missing, 0 when all are identical.
"""

import argparse
import sys
from pathlib import Path

import numpy as np


def load(path: Path) -> np.ndarray:
    import gi

    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf

    pb = GdkPixbuf.Pixbuf.new_from_file(str(path))
    w, h, n = pb.get_width(), pb.get_height(), pb.get_n_channels()
    raw = np.frombuffer(pb.get_pixels(), dtype=np.uint8)
    rows = raw[: pb.get_rowstride() * (h - 1) + w * n]
    out = np.zeros((h, w, n), dtype=np.uint8)
    for y in range(h):
        start = y * pb.get_rowstride()
        out[y] = rows[start : start + w * n].reshape(w, n)
    return out


def compare(a: np.ndarray, b: np.ndarray, max_delta: int) -> dict:
    if a.shape != b.shape:
        return {"shape": (a.shape, b.shape)}
    delta = np.abs(a.astype(np.int16) - b.astype(np.int16)).max(axis=-1)
    mask = delta > max_delta
    result = {"pixels": int(mask.sum()), "max_delta": int(delta.max())}
    if mask.any():
        ys, xs = np.nonzero(mask)
        result["bbox"] = (
            int(xs.min()),
            int(ys.min()),
            int(xs.max()),
            int(ys.max()),
        )
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--max-delta", type=int, default=0)
    args = parser.parse_args()
    failed = False
    for before in sorted(args.before.glob("*.png")):
        after = args.after / before.name
        if not after.exists():
            print(f"{before.name}: MISSING in {args.after}")
            failed = True
            continue
        result = compare(load(before), load(after), args.max_delta)
        same = result.get("pixels") == 0
        failed |= not same
        verdict = "IDENTICAL" if same else "DIFFERS"
        print(f"{before.name}: {verdict} {result}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
