# ruff: noqa: S110, SIM115, UP031
"""Small valid and hostile files the monkey imports.

``make_pool(dir)`` writes a handful of good files of each format (the
fixtures of tests/fixtures/import, a DXF, an SVG with many paths, a PNG)
and ``hostile.make_all`` the hostile ones. Nothing is committed.
"""

import random
import shutil
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def png_bytes(w=64, h=48, seed=1):
    rng = random.Random(seed)
    raw = b""
    for y in range(h):
        raw += b"\x00" + bytes(
            rng.choice((0, 255)) if (x // 8 + y // 8) % 2 else 255
            for x in range(w)
        )

    def chunk(kind, data):
        body = kind + data
        return (
            struct.pack(">I", len(data))
            + body
            + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def svg_text(n=30, seed=1, size=80):
    rng = random.Random(seed)
    parts = []
    for _ in range(n):
        x, y = rng.uniform(0, size), rng.uniform(0, size)
        r = rng.uniform(1, 6)
        if rng.random() < 0.5:
            parts.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="{r:.2f}"/>')
        else:
            parts.append(
                f'<rect x="{x:.2f}" y="{y:.2f}" width="{r:.2f}" '
                f'height="{r:.2f}"/>'
            )
    body = "\n".join(parts)
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="%dmm" height="%dmm"'
        ' viewBox="0 0 %d %d" fill="none" stroke="black">\n%s\n</svg>\n'
        % (size, size, size, size, body)
    )


def make_pool(directory: Path):
    """Returns a list of good files to import."""
    directory.mkdir(parents=True, exist_ok=True)
    files = []
    for src in (ROOT / "tests" / "fixtures" / "import").iterdir():
        if src.suffix in (".svg", ".dxf"):
            dst = directory / src.name
            shutil.copy(src, dst)
            files.append(dst)
    for i, n in enumerate((3, 40, 400)):
        p = directory / f"gen{i}.svg"
        p.write_text(svg_text(n, i), encoding="utf-8")
        files.append(p)
    p = directory / "gen.png"
    p.write_bytes(png_bytes())
    files.append(p)
    return files
