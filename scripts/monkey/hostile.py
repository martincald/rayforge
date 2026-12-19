# ruff: noqa: S110, SIM115, UP031
"""Hostile import files, generated (never committed).

``make_all(dir, small=True)`` writes, for every importer, truncated,
empty, random, wrong-extension, malformed, deeply nested and (with
small=False) large variants of a valid sample, and returns the paths.
Sizes stay bounded: the largest file is well under 200 MB.
"""

import gzip
import random
import shutil
import struct
import zlib
from pathlib import Path

import pool

ROOT = Path(__file__).resolve().parents[2]
IMPORT = ROOT / "tests" / "fixtures" / "import"

FORMATS = {
    "svg": ".svg",
    "svgz": ".svgz",
    "dxf": ".dxf",
    "ai": ".ai",
    "pdf": ".pdf",
    "png": ".png",
    "jpg": ".jpg",
    "bmp": ".bmp",
    "gif": ".gif",
    "tif": ".tif",
    "webp": ".webp",
    "hpgl": ".plt",
    "lbrn": ".lbrn2",
    "rd": ".rd",
    "ryp": ".ryp",
}


def _pdf():
    return (
        b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]"
        b"/Contents 4 0 R>>endobj\n"
        b"4 0 obj<</Length 44>>stream\n10 10 100 100 re S\n"
        b"20 20 m 150 150 l S\nendstream endobj\n"
        b"trailer<</Root 1 0 R/Size 5>>\n%%EOF\n"
    )


def _ai():
    return (
        b"%!PS-Adobe-3.0\n%%Creator: Adobe Illustrator(R) 24.0\n"
        b"%%BoundingBox: 0 0 200 200\n%AI9_PrivateDataBegin\n"
        b"%%EndComments\n10 10 m 100 100 l S\n%%EOF\n"
    )


def _hpgl():
    return b"IN;SP1;PU0,0;PD1000,0,1000,1000,0,1000,0,0;PU;SP0;"


def _lbrn():
    return (
        b'<?xml version="1.0" encoding="UTF-8"?>\n'
        b'<LightBurnProject AppVersion="1.4.00" FormatVersion="1">'
        b'<CutSetting type="Cut"><index Value="0"/></CutSetting>'
        b'<Shape Type="Rect" CutIndex="0" W="30" H="20">'
        b"<XForm>1 0 0 1 50 50</XForm></Shape></LightBurnProject>"
    )


def _dxf():
    return (IMPORT / "cad_plate.dxf").read_bytes()


def _svg():
    return pool.svg_text(25, 3).encode()


def _ryp():
    p = ROOT / "tests" / "assets" / "twolayer.ryp"
    return p.read_bytes()


def samples():
    s = {
        "svg": _svg(),
        "svgz": gzip.compress(_svg()),
        "dxf": _dxf(),
        "ai": _ai(),
        "pdf": _pdf(),
        "png": pool.png_bytes(),
        "hpgl": _hpgl(),
        "lbrn": _lbrn(),
        "ryp": _ryp(),
    }
    # tiny valid bitmaps via PIL when present
    try:
        import io

        from PIL import Image

        im = Image.new("L", (40, 30), 128)
        for fmt, key in (
            ("JPEG", "jpg"),
            ("BMP", "bmp"),
            ("GIF", "gif"),
            ("TIFF", "tif"),
            ("WEBP", "webp"),
        ):
            b = io.BytesIO()
            im.save(b, fmt)
            s[key] = b.getvalue()
    except Exception:  # noqa: BLE001
        pass
    # a .rd from the reference fixtures when there is one
    ref = ROOT / "tests" / "machine" / "driver" / "ruida" / "fixtures"
    rd = ref / "rdworks_reference.rd"
    if rd.exists():
        s["rd"] = rd.read_bytes()
    return s


def mutations(data: bytes, rng: random.Random):
    """(label, bytes) variants of valid data."""
    out = [
        ("empty", b""),
        ("one-byte", data[:1]),
        ("trunc10", data[: max(1, len(data) // 10)]),
        ("trunc50", data[: len(data) // 2]),
        ("trunc99", data[: max(1, len(data) - 3)]),
        ("zeros", b"\x00" * min(4096, max(16, len(data)))),
        ("random", bytes(rng.randrange(256) for _ in range(2048))),
        ("garbage-prefix", b"\xff\xfe\x00junk" * 20 + data),
        ("garbage-suffix", data + b"\x00\xff" * 500),
    ]
    for i in range(3):
        b = bytearray(data)
        for _ in range(max(1, len(b) // 50)):
            b[rng.randrange(len(b))] = rng.randrange(256)
        out.append((f"flip{i}", bytes(b)))
    if len(data) > 8:
        b = bytearray(data)
        a = rng.randrange(len(b))
        del b[a : a + rng.randrange(1, max(2, len(b) // 3))]
        out.append(("cut-middle", bytes(b)))
    return out


def structured(small):
    """Format-specific malformed, nested and large inputs: name -> bytes."""
    n_deep = 2000 if small else 20000
    out = {}
    out["svg-nested-g.svg"] = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="10mm" '
        b'height="10mm">'
        + b"<g>" * n_deep
        + b'<rect width="5" height="5"/>'
        + b"</g>" * n_deep
        + b"</svg>"
    )
    out["svg-nested-transform.svg"] = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="10mm" '
        b'height="10mm">'
        + b'<g transform="scale(1.5) translate(1 1)">' * 60
        + b'<rect width="5" height="5"/>'
        + b"</g>" * 60
        + b"</svg>"
    )
    out["svg-billion-laughs.svg"] = (
        b'<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY a "aaaaaaaaaa">'
        b'<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
        b'<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">'
        b'<!ENTITY d "&c;&c;&c;&c;&c;&c;&c;&c;&c;&c;">'
        b'<!ENTITY e "&d;&d;&d;&d;&d;&d;&d;&d;&d;&d;">'
        b'<!ENTITY f "&e;&e;&e;&e;&e;&e;&e;&e;&e;&e;">]>'
        b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
        b"<text>&f;</text></svg>"
    )
    out["svg-external-entity.svg"] = (
        b'<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY x SYSTEM '
        b'"file:///etc/passwd">]><svg xmlns="http://www.w3.org/2000/svg" '
        b'width="10" height="10"><text>&x;</text></svg>'
    )
    out["svg-huge-viewbox.svg"] = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="1e30" '
        b'height="1e30" viewBox="0 0 1e30 1e30"><rect width="1e29" '
        b'height="1e29"/></svg>'
    )
    out["svg-zero-size.svg"] = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="0" height="0" '
        b'viewBox="0 0 0 0"><rect width="0" height="0"/></svg>'
    )
    out["svg-nan.svg"] = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="nan" height="inf">'
        b'<path d="M nan nan L inf -inf Z"/><circle r="-5"/></svg>'
    )
    out["svg-bad-path.svg"] = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
        b'<path d="M 0 0 L 10"/><path d="M 0 0 A 0 0 0 0 0 5 5"/>'
        b'<path d="MMMMM"/><path d=""/></svg>'
    )
    out["svg-not-xml.svg"] = b"<svg><<<>>> not xml at all &&&"
    out["svg-binary-as-svg.svg"] = pool.png_bytes()
    out["svg-use-loop.svg"] = (
        b'<svg xmlns="http://www.w3.org/2000/svg" '
        b'xmlns:xlink="http://www.w3.org/1999/xlink" width="10" height="10">'
        b'<g id="a"><use xlink:href="#b"/></g>'
        b'<g id="b"><use xlink:href="#a"/></g><use xlink:href="#a"/></svg>'
    )
    paths = b" ".join(
        b'<path d="M %d 0 L %d 10 L 0 5 Z"/>' % (i % 90, i % 70)
        for i in range(300 if small else 200000)
    )
    out["svg-many-paths.svg"] = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="100mm" '
        b'height="100mm">' + paths + b"</svg>"
    )
    out["svgz-bomb.svgz"] = gzip.compress(
        b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
        + b"<!--"
        + b"A" * (2_000_000 if small else 150_000_000)
        + b"-->"
        b"</svg>",
        1,
    )
    out["svgz-not-gzip.svgz"] = _svg()
    out["svgz-truncated.svgz"] = gzip.compress(_svg())[:-20]
    out["dxf-empty-sections.dxf"] = (
        b"0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n"
    )
    out["dxf-bad-numbers.dxf"] = (
        b"0\nSECTION\n2\nENTITIES\n0\nLINE\n10\nabc\n20\nnan\n11\ninf\n21\n"
        b"1e999\n0\nCIRCLE\n10\n0\n20\n0\n40\n-5\n0\nENDSEC\n0\nEOF\n"
    )
    out["dxf-huge-radius.dxf"] = (
        b"0\nSECTION\n2\nENTITIES\n0\nCIRCLE\n10\n0\n20\n0\n40\n1e300\n"
        b"0\nARC\n10\n0\n20\n0\n40\n1e12\n50\n0\n51\n360\n"
        b"0\nENDSEC\n0\nEOF\n"
    )
    out["dxf-text-binary.dxf"] = (
        b"AutoCAD Binary DXF\r\n\x1a\x00" + b"\x00" * 200
    )
    out["dxf-polyline-many.dxf"] = (
        b"0\nSECTION\n2\nENTITIES\n0\nLWPOLYLINE\n90\n"
        + str(5000 if small else 500000).encode()
        + b"\n70\n1\n"
        + b"".join(
            b"10\n%d\n20\n%d\n" % (i % 100, (i * 7) % 100)
            for i in range(5000 if small else 500000)
        )
        + b"0\nENDSEC\n0\nEOF\n"
    )
    out["dxf-nested-blocks.dxf"] = (
        b"0\nSECTION\n2\nBLOCKS\n0\nBLOCK\n2\nA\n0\nINSERT\n2\nA\n0\nENDBLK\n"
        b"0\nENDSEC\n0\nSECTION\n2\nENTITIES\n0\nINSERT\n2\nA\n"
        b"0\nENDSEC\n0\nEOF\n"
    )
    out["hpgl-garbage.plt"] = b"PU;PD;PA1,2,3;PA;PD99999999999999,-1e9;" * 50
    out["hpgl-huge-coords.plt"] = (
        b"IN;PU0,0;PD2147483647,2147483647,-2147483648,0;"
    )
    out["hpgl-many.plt"] = b"IN;PU0,0;" + b"".join(
        b"PD%d,%d;" % (i % 5000, (i * 3) % 5000)
        for i in range(20000 if small else 2000000)
    )
    out["hpgl-binary.plt"] = bytes(range(256)) * 20
    out["lbrn-nested.lbrn2"] = (
        b'<?xml version="1.0"?><LightBurnProject>'
        + b'<Shape Type="Group"><Children>' * (300 if small else 5000)
        + b'<Shape Type="Rect" W="5" H="5"/>'
        + b"</Children></Shape>" * (300 if small else 5000)
        + b"</LightBurnProject>"
    )
    out["lbrn-bad-values.lbrn2"] = (
        b'<?xml version="1.0"?><LightBurnProject><Shape Type="Rect" '
        b'W="abc" H="nan"><XForm>1 2 x</XForm></Shape>'
        b'<Shape Type="Path"><VertList>V1 2c3 x</VertList></Shape>'
        b"</LightBurnProject>"
    )
    out["lbrn-entity.lbrn2"] = out["svg-billion-laughs.svg"]
    out["ryp-nested.ryp"] = b"[" * (3000 if small else 100000) + b"]" * (
        3000 if small else 100000
    )
    out["ryp-not-json.ryp"] = b"{this is not json"
    out["ryp-wrong-types.ryp"] = (
        b'{"version": "x", "layers": 5, "assets": {"a": []}, '
        b'"item_groups": null, "machine": 3}'
    )
    out["ryp-empty-obj.ryp"] = b"{}"
    out["ryp-array.ryp"] = b"[1, 2, 3]"
    out["ryp-huge-numbers.ryp"] = b'{"layers": [], "x": ' + b"9" * 5000 + b"}"
    out["png-bad-crc.png"] = (
        pool.png_bytes()[:30] + b"\xde\xad\xbe\xef" + (pool.png_bytes()[34:])
    )
    big_ihdr = (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">IIBBBBB", 2**31 - 1, 2**31 - 1, 8, 0, 0, 0, 0)
        + struct.pack(
            ">I",
            zlib.crc32(
                b"IHDR"
                + struct.pack(">IIBBBBB", 2**31 - 1, 2**31 - 1, 8, 0, 0, 0, 0)
            )
            & 0xFFFFFFFF,
        )
        + struct.pack(">I", 0)
        + b"IEND"
        + struct.pack(">I", zlib.crc32(b"IEND") & 0xFFFFFFFF)
    )
    out["png-huge-dimensions.png"] = big_ihdr
    out["png-zero-size.png"] = (
        pool.png_bytes(0, 0)
        if False
        else (
            big_ihdr.replace(
                struct.pack(">II", 2**31 - 1, 2**31 - 1),
                struct.pack(">II", 0, 0),
            )
        )
    )
    out["png-large.png"] = pool.png_bytes(
        400 if small else 6000, 400 if small else 6000, 4
    )
    out["bmp-huge-header.bmp"] = (
        b"BM"
        + struct.pack("<IHHI", 54, 0, 0, 54)
        + struct.pack(
            "<IiiHHIIiiII", 40, 2**30, 2**30, 1, 24, 0, 0, 0, 0, 0, 0
        )
    )
    out["bmp-negative.bmp"] = (
        b"BM"
        + struct.pack("<IHHI", 54, 0, 0, 54)
        + struct.pack("<IiiHHIIiiII", 40, -5, 0, 1, 24, 0, 0, 0, 0, 0, 0)
    )
    out["pdf-no-pages.pdf"] = (
        b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[]/Count 0>>endobj\n"
        b"trailer<</Root 1 0 R/Size 3>>\n%%EOF\n"
    )
    out["pdf-kids-loop.pdf"] = (
        b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[2 0 R]/Count 1>>endobj\n"
        b"trailer<</Root 1 0 R/Size 3>>\n%%EOF\n"
    )
    out["pdf-bad-stream.pdf"] = _pdf().replace(b"re S", b"re re re S S")
    out["pdf-huge-mediabox.pdf"] = _pdf().replace(
        b"[0 0 200 200]", b"[0 0 1e9 1e9]"
    )
    out["ai-no-pdf.ai"] = _ai() * 50
    out["ai-binary.ai"] = bytes(range(256)) * 40
    out["rd-short.rd"] = b"\xd8\x00"
    out["rd-random.rd"] = random.Random(5).randbytes(5000)
    out["rd-all-ff.rd"] = b"\xff" * 4000
    return out


def make_all(directory: Path, small=True):
    directory.mkdir(parents=True, exist_ok=True)
    rng = random.Random(42)
    paths = []

    def write(name, data):
        p = directory / name
        p.write_bytes(data)
        paths.append(p)

    base = samples()
    for key, data in base.items():
        ext = FORMATS[key]
        for label, mutated in mutations(data, rng):
            write(f"{key}-{label}{ext}", mutated)
        # right bytes, every other extension: the extension picks the
        # importer, so each importer sees each format's content
    keys = list(base)
    for key, ext in FORMATS.items():
        for other in rng.sample(keys, min(4, len(keys))):
            if other != key:
                write(
                    f"wrongext-{other}-as{ext.replace('.', '-')}{ext}",
                    base[other],
                )
    for name, data in structured(small).items():
        write(name, data)
    if not small:
        write(
            "svg-50mb.svg",
            b'<svg xmlns="http://www.w3.org/2000/svg">'
            + b"<!-- "
            + b"x" * 50_000_000
            + b" --></svg>",
        )
    # a directory and an unreadable file where a file is expected
    (directory / "dir.svg").mkdir(exist_ok=True)
    paths.append(directory / "dir.svg")
    link = directory / "dangling.svg"
    if not link.is_symlink():
        link.symlink_to(directory / "no-such-file.svg")
    paths.append(link)
    return paths


if __name__ == "__main__":
    import sys

    target = Path(sys.argv[1])
    if target.exists():
        shutil.rmtree(target)
    files = make_all(target, small="--large" not in sys.argv)
    print(len(files), "files in", target)
