"""
raygeo leaks the Clipper path of every polygon it cleans (Linux, glibc).

Geometry.to_polygons and Part.from_geometry_multi_face go through
raygeo's clean_polygon, whose clipper_path64_of_points allocation is
never freed (memray, native stacks). This calls to_polygons on one
small closed shape again and again and prints glibc's heap in use:
it grows by the same amount every round (about 144 bytes a call for
this five-point shape; 3.6 kB a call on traced shapes in the app).
Seen with raygeo 1.38.3, 1.39.0 and 1.49.0; 2.9.5 does not leak.

    pixi run python scripts/perf/diag/raygeo_polygon_leak.py
"""

import ctypes
import gc
from importlib.metadata import version

from raygeo.geo import Geometry


class _Mallinfo2(ctypes.Structure):
    _fields_ = [(name, ctypes.c_size_t) for name in "abcdefghij"]


_libc = ctypes.CDLL("libc.so.6")
_libc.mallinfo2.restype = _Mallinfo2


def in_use_mb() -> float:
    return _libc.mallinfo2().h / 2**20  # uordblks


def main(rounds: int = 4, calls: int = 20000) -> None:
    shape = Geometry()
    shape.move_to(0, 0)
    for x, y in ((10, 0), (10, 5), (5, 8), (0, 5)):
        shape.line_to(x, y)
    shape.close_path()
    print(f"raygeo {version('raygeo')}")
    start = in_use_mb()
    for i in range(1, rounds + 1):
        for _ in range(calls):
            shape.to_polygons(0.1)
        gc.collect()
        grown = in_use_mb() - start
        print(
            f"{i * calls} calls: glibc heap in use +{grown:.2f} MB "
            f"({grown * 2**20 / (i * calls):.0f} bytes a call)"
        )


if __name__ == "__main__":
    main()
