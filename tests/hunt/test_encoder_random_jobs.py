"""Random jobs, encoded and read back by a decoder that is not ours.

The model is the machine-independent reading of an op stream: a cut
runs at the last speed, power and air assist set before it, wherever
that was set, and goes where the op says. The decoder keeps what the
controller was told and the two must agree, segment by segment.
"""

import math
from dataclasses import dataclass
from types import SimpleNamespace

from encoder_rd_decode import Motion, read_job
from hypothesis import example, given
from hypothesis import strategies as st
from raygeo.ops import Ops
from raygeo.ops.state import AirAssistMode

from swiftcut.machine.driver.ruida.ruida_encoder import build_rd_bytes

ACCELERATION = 1000  # mm/s2, both bundled profiles
# Point and origin are each cut to whole um; the rest is float noise.
TWO_UM = 2.001
MACHINE = SimpleNamespace(
    heads=[SimpleNamespace(uid="head", tool_number=0)],
    acceleration=ACCELERATION,
)
# Per layer uid, the Min Power of the step that owns it.
FLOORS = {"L0": None, "L1": 0.1, "L2": 0.5, "L3": None, "L4": 1.0}
DOC = SimpleNamespace(
    layers=[
        SimpleNamespace(
            uid="doc-layer",
            workflow=SimpleNamespace(
                steps=[
                    SimpleNamespace(uid=uid, min_power=floor)
                    for uid, floor in FLOORS.items()
                ]
            ),
        )
    ]
)


@dataclass
class Want:
    """One op of motion and the settings in force when it runs."""

    kind: str
    start: tuple[float, float]
    end: tuple[float, float]
    uid: str
    speed: int
    power: float
    air: bool
    samples: bytes = b""
    centre: tuple[float, float] = (0.0, 0.0)


# 0.01 mm steps over a bed and a little outside it.
mm = st.integers(-5_000, 145_000).map(lambda v: v / 100)
near = st.integers(-1_700, 1_700).map(lambda v: v / 100)
point = st.one_of(st.tuples(mm, mm), st.tuples(near, near))
setting = st.one_of(
    st.tuples(st.just("power"), st.integers(0, 100).map(lambda v: v / 100)),
    st.tuples(st.just("speed"), st.integers(6, 60_000)),
    st.tuples(st.just("air"), st.booleans()),
)
ignored = st.one_of(
    st.tuples(st.just("travel"), st.integers(6, 60_000)),
    st.tuples(st.just("head"), st.just("head")),
)
motion = st.one_of(
    st.tuples(st.just("move"), point),
    st.tuples(st.just("line"), point),
    st.tuples(st.just("scan"), point, st.binary(min_size=1, max_size=9)),
    st.tuples(st.just("arc"), point, st.floats(-1.0, 1.0), st.booleans()),
)
layer = st.tuples(
    st.lists(st.one_of(setting, motion, ignored), max_size=8),
    st.lists(setting, max_size=2),
)
jobs = st.tuples(
    st.lists(setting, max_size=2), st.lists(layer, min_size=1, max_size=4)
)


def _build(job) -> tuple[Ops, list[Want]]:
    before, layers = job
    ops = Ops()
    ops.job_start()
    now = {"speed": 0, "power": 0.0, "air": False}

    def put(name, value):
        if name == "power":
            ops.set_power(value)
        elif name == "speed":
            ops.set_feed_rate(value)
        elif name == "air":
            ops.set_air_assist(
                AirAssistMode.ON if value else AirAssistMode.OFF
            )
        elif name == "travel":
            ops.set_rapid_rate(value)
            return
        else:
            ops.set_head(value)
            return
        now[name] = value

    # A real step always states these; the order after that is free.
    put("power", 0.33)
    put("speed", 1800)
    for name, value in before:
        put(name, value)
    wants: list[Want] = []
    at = None
    for n, (items, after) in enumerate(layers):
        uid = f"L{n}"
        ops.layer_start(uid)
        for item in items:
            if item[0] in ("power", "speed", "air", "travel", "head"):
                put(*item)
                continue
            if at is None:
                at = (3.0, 4.0)
                ops.move_to(*at, 0.0)
                wants.append(Want("move", at, at, uid, **now))
            kind, end = item[0], item[1]
            if math.dist(at, end) < 0.05:
                continue
            want = Want(kind, at, end, uid, **now)
            if kind == "move":
                ops.move_to(*end, 0.0)
            elif kind == "line":
                ops.line_to(*end, 0.0)
            elif kind == "scan":
                want.samples = item[2]
                ops.scan_to(*end, 0.0, bytearray(item[2]))
            else:
                # Any centre on the chord's perpendicular bisector.
                dx, dy = end[0] - at[0], end[1] - at[1]
                want.centre = (
                    (at[0] + end[0]) / 2 - dy * item[2],
                    (at[1] + end[1]) / 2 + dx * item[2],
                )
                ops.arc_to(
                    *end,
                    want.centre[0] - at[0],
                    want.centre[1] - at[1],
                    item[3],
                    0.0,
                )
            wants.append(want)
            at = end
        ops.layer_end(uid)
        for name, value in after:
            put(name, value)
    ops.job_end()
    return ops, wants


def _runs(samples: bytes) -> list[tuple[int, int]]:
    """Equal neighbouring samples as (count so far, value)."""
    runs: list[tuple[int, int]] = []
    for n, value in enumerate(samples, 1):
        if runs and runs[-1][1] == value:
            runs.pop()
        runs.append((n, value))
    return runs


def _on(motion: Motion, x_mm: float, y_mm: float, origin) -> bool:
    """Whether the motion ends there, within TWO_UM."""
    return (
        abs(motion.x - (x_mm - origin[0]) * 1000) < TWO_UM
        and abs(motion.y - (y_mm - origin[1]) * 1000) < TWO_UM
    )


def _take(motions: list[Motion], want: Want, origin) -> list[Motion]:
    """The decoded motions that are this op, in order."""
    if want.kind in ("move", "line"):
        taken = [motions.pop(0)]
        assert taken[0].cut == (want.kind == "line")
    elif want.kind == "scan":
        runs = _runs(want.samples)
        taken = [motions.pop(0) for _ in runs]
        for got, (count, value) in zip(taken, runs, strict=True):
            f = count / len(want.samples)
            x = want.start[0] + (want.end[0] - want.start[0]) * f
            y = want.start[1] + (want.end[1] - want.start[1]) * f
            assert got.cut and _on(got, x, y, origin), (got, want)
            assert got.imd_power is not None
            assert abs(got.imd_power - value / 255 * 16383) < 1
    else:
        taken = []
        radius = math.dist(want.start, want.centre) * 1000
        while not taken or not _on(taken[-1], *want.end, origin):
            got = motions.pop(0)
            assert got.cut
            taken.append(got)
            centre = [(c - o) * 1000 for c, o in zip(want.centre, origin)]
            assert abs(math.dist((got.x, got.y), centre) - radius) < 4
    assert _on(taken[-1], *want.end, origin), (taken[-1], want)
    return taken


# An arc and a scan row that end exactly 2 um from where they should,
# point and origin each losing 1 um the opposite way.
ARC_2_UM = [
    ("move", (0.0, -2.01)),
    ("line", (0.0, -0.12)),
    ("arc", (0.0, 0.04), 0.0, False),
    ("line", (0.0, 5.0)),
]
SCAN_2_UM = [
    ("move", (0.0, -2.03)),
    ("line", (0.0, 10.76)),
    ("scan", (0.0, 1.94), b"\0\0\0\0\0\0\0\1\0"),
]


@given(jobs)
@example(([], [([("line", (9.0, 4.0)), ("speed", 600)], [])] * 5))
@example(([], [(ARC_2_UM, [])]))
@example(([], [(SCAN_2_UM, [])]))
def test_every_cut_runs_where_and_how_the_ops_say(job):
    """Geometry, speed, both powers and air of every segment, whatever
    the order the settings came in, and the header row of its part."""
    ops, wants = _build(job)
    decoded = read_job(build_rd_bytes(ops, MACHINE, DOC))
    origin = ops.rect()[:2]
    motions = list(decoded.motions)
    for want in wants:
        for got in _take(motions, want, origin):
            if not got.cut:
                continue
            floor = FLOORS[want.uid]
            low = want.power if floor is None else min(floor, want.power)
            assert abs(got.speed - want.speed * 1000 / 60) < 1, (got, want)
            assert abs(got.max_power - want.power * 16383) < 1, (got, want)
            assert abs(got.min_power - low * 16383) < 1, (got, want)
            assert got.air == want.air
            assert got.device == 0
            row = decoded.parts[got.part]
            assert row["speed"] == got.speed
            assert row["31"] == row["41"] == got.min_power
            assert row["32"] == row["42"] == got.max_power
    assert motions == []
    # Every declared part is selected once, in order, and CA 22 names
    # the last one.
    selected = [c[2] for c in decoded.commands if c[:2] == b"\xca\x02"]
    if wants:
        assert selected == list(range(len(decoded.parts)))
    assert decoded.last_part == max(0, len(decoded.parts) - 1)


def _run_up_um(speed_mm_min: float) -> float:
    """v^2 / 2a, in um: how far past a row the controller overscans."""
    return (speed_mm_min / 60) ** 2 / (2 * ACCELERATION) * 1000


@given(jobs)
def test_declared_bounds_hold_every_motion_and_no_more(job):
    """The job's box and each part's, for travel, arcs and overscan."""
    ops, wants = _build(job)
    decoded = read_job(build_rd_bytes(ops, MACHINE, DOC))
    if not wants:
        return
    origin = ops.rect()[:2]
    motions = list(decoded.motions)
    reach: dict[int, list[tuple[float, float]]] = {}
    for want in wants:
        for got in _take(motions, want, origin):
            points = reach.setdefault(got.part, [])
            points.append((got.x, got.y))
            # The head enters the part from where the last one ended.
            points += [
                (
                    (want.start[0] - origin[0]) * 1000,
                    (want.start[1] - origin[1]) * 1000,
                )
            ]
            if want.kind == "scan":
                pad = _run_up_um(want.speed)
                dx = want.end[0] - want.start[0]
                dy = want.end[1] - want.start[1]
                size = math.hypot(dx, dy)
                for (x, y), side in ((want.start, -1), (want.end, 1)):
                    points.append(
                        (
                            (x - origin[0]) * 1000 + side * pad * dx / size,
                            (y - origin[1]) * 1000 + side * pad * dy / size,
                        )
                    )
    assert sorted(reach) == list(range(len(decoded.parts)))
    everything = [p for points in reach.values() for p in points]
    boxes = [(decoded.bounds["process"], everything)]
    boxes.append((decoded.bounds["document"], everything))
    for n, row in enumerate(decoded.parts):
        boxes.append((row["52"] + row["53"], reach[n]))
        boxes.append((row["61"] + row["62"], reach[n]))
    for box, points in boxes:
        xs, ys = zip(*points)
        true = (min(xs), min(ys), max(xs), max(ys))
        for declared, wanted in zip(box, true):
            assert abs(declared - wanted) < TWO_UM, (box, true)
