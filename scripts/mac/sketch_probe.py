"""Does the packaged app apply a sketch dimension? (PLT-01)

Run inside the app, by the release workflow:

    SwiftCut --config DIR --uiscript scripts/mac/sketch_probe.py

Draws a 100 mm line, sets its dimension to 80 mm, solves, writes one
line to $SKETCH_PROBE_OUT ("ok ..." or "FAIL ...") and ends the app.
$SKETCH_PROBE_OUT.started, made first, tells a crash while solving from
an app that never opened its window. SwiftCut 0.4.0 held no scipy, so
its line stayed 100 mm long.
"""

import math
import os
import traceback
from pathlib import Path

from swiftcut.core.asset_registry import asset_type_registry


def solved_length() -> float:
    sketch = asset_type_registry.get("sketch")(name="probe")
    end = sketch.add_point(100, 0)
    sketch.add_line(sketch.origin_id, end)
    sketch.constrain_horizontal(sketch.origin_id, end)
    sketch.constrain_distance(sketch.origin_id, end, 80)
    sketch.solve()
    points = sketch.registry
    a, b = points.get_point(sketch.origin_id), points.get_point(end)
    return math.hypot(b.x - a.x, b.y - a.y)


out = Path(os.environ["SKETCH_PROBE_OUT"])
Path(f"{out}.started").touch()
try:
    length = solved_length()
    import scipy

    verdict = "ok" if abs(length - 80) < 0.001 else "FAIL"
    line = (
        f"{verdict} a 100 mm line set to 80 mm is {length:.3f} mm "
        f"(scipy {scipy.__version__}, {scipy.__file__})"
    )
except Exception:  # noqa: BLE001 - the workflow prints it
    line = "FAIL " + traceback.format_exc()

part = out.with_suffix(".part")
part.write_text(line + "\n", encoding="utf-8")
part.rename(out)
os._exit(0)
