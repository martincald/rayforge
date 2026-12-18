"""Our Ruida encoder's output, decoded by the third-party ``ruida-pa``.

``ruida-pa`` (MIT, https://pypi.org/project/ruida-pa/) is an independent
Ruida protocol analyser. It is a test-only dependency: it decodes the
bytes we produce and the assertions compare what it reads with what the
test put in. Nothing here changes the encoder.

Authority order (CLAUDE.md section 8): ``fixtures/rdworks_reference.rd``
is real RDWorks output and wins every conflict. Where ruida-pa cannot
read a command that fixture contains, the assertion is marked xfail with
the reason, limited to that fixture, and the disagreement is written up
in ``docs/reference/ruida-pa-crosscheck.md``.

Units (CLAUDE.md section 9): the model stores mm/min, the UI shows mm/s
and the encoder emits micrometres per second. The jobs below are written
in the model's mm/min; ruida-pa reports mm/s, so the expected values are
the mm/min figure divided by 60 here, in the test only.
"""

import types
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from raygeo.ops import Ops
from ruida_pa.protocols.ruida.ruida_parser import RdParser
from ruida_pa.rpalib.rd_binary_reader import RdBinaryStream
from ruida_pa.rpalib.rpa_emitter import RpaEmitter

from swiftcut.core.doc import Doc
from swiftcut.machine.driver.ruida.ruida_encoder import (
    RuidaEncoder,
    build_rd_bytes,
    commands_to_rd_bytes,
)
from swiftcut.machine.models.laser import Laser
from swiftcut.shared.units.definitions import get_unit

FIXTURE_DIR = Path(__file__).parent / "fixtures"
FIXTURES = sorted(FIXTURE_DIR.glob("*.rd"))
REFERENCE = "rdworks_reference.rd"

# Commands the real RDWorks file contains and ruida-pa 0.24.0 reports as
# unknown. Each is "<opcode> <sub-opcode>". See
# docs/reference/ruida-pa-crosscheck.md. Pinned exactly, so the document
# cannot drift from what ruida-pa really says.
RUIDA_PA_UNKNOWN_IN_FIXTURE = {"E7 3B", "C6 65", "F2 08"}
# The fixture also contains a bare E4, which ruida-pa has no table entry
# for. It does not report it for the fixture only because a stray 00
# byte before it (see the doc) puts its parser in recovery. The encoder
# replays that E4 too, and there ruida-pa does report it.
RUIDA_PA_UNKNOWN_IN_ENCODER_OUTPUT = RUIDA_PA_UNKNOWN_IN_FIXTURE | {"E4"}
# Known to ruida-pa by opcode, but only under the name "UNKNOWN_E732".
RUIDA_PA_UNNAMED_IN_FIXTURE = {"UNKNOWN_E732"}

MOTION_NAMES = {
    "MOVE_FAR_XY": ("move", True),
    "MOVE_NEAR_XY": ("move", False),
    "MOVE_NEAR_X": ("move", False),
    "MOVE_NEAR_Y": ("move", False),
    "CUT_FAR_XY": ("cut", True),
    "CUT_NEAR_XY": ("cut", False),
    "CUT_NEAR_X": ("cut", False),
    "CUT_NEAR_Y": ("cut", False),
}
RAW_MOTION_OPS = {0x88, 0x89, 0x8A, 0x8B, 0xA8, 0xA9, 0xAA, 0xAB}


# ---------------------------------------------------------------------
# The ruida-pa decode


@dataclass
class Cmd:
    name: str
    values: list
    decoded: str
    offset: int


@dataclass
class Decode:
    commands: list[Cmd] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)  # "E7 3B", ...
    problems: list[str] = field(default_factory=list)  # errors, warnings
    notes: list[str] = field(default_factory=list)  # info messages

    def named(self, name: str) -> list[Cmd]:
        return [c for c in self.commands if c.name == name]

    @property
    def unnamed(self) -> set[str]:
        return {c.name for c in self.commands if c.name.startswith("UNKNOWN")}


def decode_with_ruida_pa(path: Path) -> Decode:
    """Feed an .rd file through ruida-pa's own reader and parser."""
    stream = RdBinaryStream(str(path), magic=0x88)
    out = Decode()
    state = {"offset": 0, "last": [0, 0]}

    class Emitter(RpaEmitter):
        def write(self, message: str) -> None:
            if "is not a known command" in message:
                datum = int(message.split("0x")[1][:2], 16)
                prev = state["last"][1]
                out.unknown.append(
                    f"{prev:02X} {datum:02X}"
                    if prev >= 0x80
                    else f"{datum:02X}"
                )
            elif (
                ":ERR:" in message or ":FTL:" in message or ":WRN:" in message
            ):
                out.problems.append(message.strip())
            elif "Checksum OK" in message:
                out.notes.append(message.strip())
            elif "Checksum mismatch" in message:
                out.problems.append(message.strip())

    args = types.SimpleNamespace(
        output_file=None,
        quiet=True,
        stop_on_error=False,
        verbose=False,
        raw=False,
    )
    parser = RdParser(Emitter(args), str(path))
    parser.on_command = lambda **k: out.commands.append(
        Cmd(
            name=k["decoded"].split()[0],
            values=list(k["cmd_values"]),
            decoded=k["decoded"],
            offset=state["offset"],
        )
    )
    while (b := stream.next_byte()) is not None:
        parser.step(
            b, is_reply=False, take=stream.take, remaining=stream.remaining
        )
        state["offset"] += 1
        state["last"] = [state["last"][1], b]
    return out


def _um(mm: float) -> int:
    return round(mm * 1000)


def trace(decode: Decode) -> list[tuple[str, int, int]]:
    """Move/cut targets in micrometres, absolute, as ruida-pa read them."""
    x = y = 0
    points = []
    for c in decode.commands:
        if c.name not in MOTION_NAMES:
            continue
        kind, far = MOTION_NAMES[c.name]
        if far:
            x, y = _um(c.values[0]), _um(c.values[1])
        elif c.name.endswith("_XY"):
            x, y = x + _um(c.values[0]), y + _um(c.values[1])
        elif c.name.endswith("_X"):
            x += _um(c.values[0])
        else:
            y += _um(c.values[0])
        points.append((kind, x, y))
    return points


def per_layer(decode: Decode, name: str) -> list[float]:
    """Layer-indexed values (CUT_SPEED_LASER_1, LAYER_MAX_POWER_1...)."""
    rows = {int(c.values[0]): float(c.values[1]) for c in decode.named(name)}
    return [rows[i] for i in sorted(rows)]


def job_bounds_mm(decode: Decode, tr: str, bl: str):
    """The (min x, min y, max x, max y) pair a bounds command pair holds.

    Layer-scoped commands carry the layer index first; it is dropped.
    """
    a, b = decode.named(tr)[0].values, decode.named(bl)[0].values
    return tuple(float(v) for v in (*a[-2:], *b[-2:]))


# ---------------------------------------------------------------------
# Independent raw reading of the same bytes (no ruida-pa, no encoder)


def raw_commands(path: Path) -> list[bytes]:
    """Split the unswizzled stream into commands (MSB-set byte starts one).

    The unswizzle is ruida-pa's, the split is the protocol's own rule.
    """
    stream = RdBinaryStream(str(path), magic=0x88)
    data = bytearray()
    while (b := stream.next_byte()) is not None:
        data.append(b)
    cmds: list[bytearray] = []
    for b in data:
        if b >= 0x80 or not cmds:
            cmds.append(bytearray())
        cmds[-1].append(b)
    return [bytes(c) for c in cmds]


def _u(data: bytes) -> int:
    v = 0
    for b in data:
        v = (v << 7) | (b & 0x7F)
    return v


def _s35(data: bytes) -> int:
    v = _u(data)
    return v - (1 << 35) if v >= (1 << 34) else v


# ---------------------------------------------------------------------
# Jobs, written in model units (mm, mm/min, 0..1 power)


@pytest.fixture
def machine(isolated_machine):
    laser = Laser()
    laser.uid = "laser-1"
    isolated_machine.heads.clear()
    isolated_machine.add_head(laser)
    isolated_machine.active_wcs = "MACHINE"
    return isolated_machine


@dataclass
class Run:
    """One stretch of geometry cut at one speed and power."""

    speed_mm_min: float
    power: float
    steps: list[tuple[str, float, float]]  # ("move"|"cut", x_mm, y_mm)


def ops_for(runs: list[Run], layers: list[list[int]] | None = None) -> Ops:
    """Build the Ops. ``layers`` groups run indexes into UI layers."""
    layers = layers or [[i] for i in range(len(runs))]
    ops = Ops()
    ops.job_start()
    for n, group in enumerate(layers):
        ops.layer_start(f"layer-{n}")
        for i in group:
            run = runs[i]
            ops.set_power(run.power)
            ops.set_feed_rate(run.speed_mm_min)
            for kind, x, y in run.steps:
                if kind == "move":
                    ops.move_to(x, y, 0.0)
                else:
                    ops.line_to(x, y, 0.0)
        ops.layer_end(f"layer-{n}")
    ops.job_end()
    return ops


def expected_trace(runs: list[Run]) -> list[tuple[str, int, int]]:
    """The geometry in job-local micrometres: the job minimum is 0,0."""
    steps = [s for r in runs for s in r.steps]
    min_x = min(s[1] for s in steps)
    min_y = min(s[2] for s in steps)
    return [(k, _um(x - min_x), _um(y - min_y)) for k, x, y in steps]


def expected_bounds_mm(runs: list[Run]) -> tuple[float, float, float, float]:
    steps = [s for r in runs for s in r.steps]
    xs, ys = [s[1] for s in steps], [s[2] for s in steps]
    return (0.0, 0.0, max(xs) - min(xs), max(ys) - min(ys))


SEVERAL_SPEEDS_AND_POWERS = [
    Run(600, 0.8, [("move", 0, 0), ("cut", 10, 0)]),
    Run(1200, 0.3, [("cut", 10, 10)]),
    Run(300, 0.5, [("cut", 0, 10)]),
    Run(3000, 1.0, [("move", 20, 20), ("cut", 30, 25)]),
]

SQUARE_AT_OFFSET = [
    Run(
        900,
        0.6,
        [
            ("move", 30, 40),
            ("cut", 55, 40),
            ("cut", 55, 55),
            ("cut", 30, 55),
            ("cut", 30, 40),
        ],
    )
]

TWO_UI_LAYERS = [
    Run(1500, 0.4, [("move", 5, 5), ("cut", 25, 5), ("cut", 25, 15)]),
    Run(240, 0.9, [("move", 8, 30), ("cut", 8, 12), ("cut", 40, 12)]),
]

TRAVELLING = [
    Run(
        600,
        0.5,
        [
            ("move", 10, 10),
            ("cut", 20, 10),
            ("move", 50, 40),  # travel well outside the cut bbox
            ("move", 10, 10),
        ],
    )
]

CUT_JOBS = {
    "several_speeds_and_powers": (SEVERAL_SPEEDS_AND_POWERS, None),
    "square_with_known_bounds": (SQUARE_AT_OFFSET, None),
    "two_ui_layers": (TWO_UI_LAYERS, [[0], [1]]),
    "travel_beyond_cut": (TRAVELLING, None),
}


def raster_ops() -> Ops:
    ops = Ops()
    ops.job_start()
    ops.layer_start("layer-1")
    ops.set_power(0.5)
    ops.set_feed_rate(6000)  # 100 mm/s
    ops.move_to(10.0, 10.0, 0.0)
    ops.scan_to(30.0, 10.0, 0.0, bytearray([128] * 8))
    ops.move_to(10.0, 11.0, 0.0)
    ops.scan_to(30.0, 11.0, 0.0, bytearray([0, 255] * 4))
    ops.layer_end("layer-1")
    ops.job_end()
    return ops


def encode_to_file(
    ops, machine, tmp_path, name, follow_reference=True
) -> Path:
    path = tmp_path / f"{name}.rd"
    if follow_reference:
        path.write_bytes(build_rd_bytes(ops, machine, Doc()))
    else:
        encoded = RuidaEncoder(follow_reference=False).encode(
            ops, machine, Doc()
        )
        path.write_bytes(commands_to_rd_bytes(encoded.driver_data["commands"]))
    return path


# ---------------------------------------------------------------------
# (a) The RDWorks fixtures


def _fixture_params():
    return [pytest.param(p, id=p.name) for p in FIXTURES]


def test_there_is_a_fixture_to_decode():
    assert REFERENCE in {p.name for p in FIXTURES}


@pytest.mark.parametrize("path", _fixture_params())
def test_fixture_decodes_cleanly_and_the_checksum_agrees(path):
    """No parse errors, reaches EOF, and ruida-pa's own running sum
    agrees with the E5 05 value RDWorks wrote."""
    d = decode_with_ruida_pa(path)
    assert d.problems == []
    assert d.commands[-1].name == "EOF"
    assert any("Checksum OK" in n for n in d.notes)


def test_ruida_pa_has_no_table_entry_for_e4():
    """Why E4 is listed as a disagreement although ruida-pa stays quiet
    about it in the fixture: it is not in the command table."""
    from ruida_pa.protocols.ruida import ruida_protocol

    assert 0xE4 not in ruida_protocol.CT
    assert 0xE4 in {c[0] for p in FIXTURES for c in raw_commands(p)}


@pytest.mark.parametrize("path", _fixture_params())
def test_fixture_unknown_commands_are_exactly_the_documented_ones(path):
    """Pins what ruida-pa cannot read in the fixture, for the cross-check
    doc. A new unknown command, or a fixed one, fails here."""
    if path.name != REFERENCE:
        pytest.skip("only the reference fixture's gaps are documented")
    d = decode_with_ruida_pa(path)
    assert set(d.unknown) == RUIDA_PA_UNKNOWN_IN_FIXTURE
    assert d.unnamed == RUIDA_PA_UNNAMED_IN_FIXTURE


@pytest.mark.parametrize(
    "path",
    [
        pytest.param(
            p,
            id=p.name,
            marks=(
                pytest.mark.xfail(
                    strict=True,
                    reason=(
                        "ruida-pa 0.24.0 has no entry for E7 3B, C6 65 and "
                        "F2 08 and names E7 32 UNKNOWN_E732; the real RDWorks "
                        "fixture contains them and wins. See "
                        "docs/reference/ruida-pa-crosscheck.md"
                    ),
                )
                if p.name == REFERENCE
                else ()
            ),
        )
        for p in FIXTURES
    ],
)
def test_fixture_has_no_unknown_commands(path):
    d = decode_with_ruida_pa(path)
    assert d.unknown == []
    assert d.unnamed == set()


@pytest.mark.parametrize("path", _fixture_params())
def test_fixture_speeds_powers_bounds_match_the_raw_bytes(path):
    """What ruida-pa reads equals what the bytes say read by hand."""
    d = decode_with_ruida_pa(path)
    raw = raw_commands(path)

    raw_speeds = [_u(c[3:8]) / 1000 for c in raw if c[:2] == b"\xc9\x04"]
    assert raw_speeds
    assert per_layer(d, "CUT_SPEED_LASER_1") == pytest.approx(raw_speeds)

    for sub, name in (
        (0x31, "LAYER_MIN_POWER_1"),
        (0x32, "LAYER_MAX_POWER_1"),
    ):
        raw_power = [
            _u(c[3:5]) * 100 / 0x3FFF
            for c in raw
            if c[0] == 0xC6 and c[1] == sub
        ]
        assert raw_power
        assert per_layer(d, name) == pytest.approx(raw_power, abs=0.01)

    for sub, name in ((0x03, "JOB_TOP_RIGHT"), (0x07, "JOB_BOTTOM_LEFT")):
        cmd = next(c for c in raw if c[:2] == bytes([0xE7, sub]))
        want = (_s35(cmd[2:7]) / 1000, _s35(cmd[7:12]) / 1000)
        assert tuple(d.named(name)[0].values) == pytest.approx(want)


@pytest.mark.parametrize("path", _fixture_params())
def test_fixture_motion_count_and_extent_match_the_raw_bytes(path):
    d = decode_with_ruida_pa(path)
    raw = raw_commands(path)
    assert len(trace(d)) == sum(1 for c in raw if c[0] in RAW_MOTION_OPS)
    assert len(trace(d)) > 0

    pts = trace(d)
    xs, ys = [p[1] for p in pts], [p[2] for p in pts]
    bounds = job_bounds_mm(d, "JOB_TOP_RIGHT", "JOB_BOTTOM_LEFT")
    top, bottom = bounds[:2], bounds[2:]
    # The motion RDWorks wrote lies inside the extent it declared
    # (to a micrometre of rounding).
    assert min(xs) >= _um(top[0]) - 1 and max(xs) <= _um(bottom[0]) + 1
    assert min(ys) >= _um(top[1]) - 1 and max(ys) <= _um(bottom[1]) + 1


# ---------------------------------------------------------------------
# (b) Jobs built through our real encoder


def _check_known_by_ruida_pa(d: Decode):
    """The encoder replays the fixture's constants, so the only commands
    ruida-pa may not know are the ones it also does not know in the
    fixture. Anything else is a real undecodable command."""
    assert d.problems == []
    assert set(d.unknown) <= RUIDA_PA_UNKNOWN_IN_ENCODER_OUTPUT
    assert d.unnamed <= RUIDA_PA_UNNAMED_IN_FIXTURE
    assert d.commands[-1].name == "EOF"
    assert any("Checksum OK" in n for n in d.notes)


@pytest.mark.parametrize("job", CUT_JOBS)
def test_cut_job_decodes_with_no_unknown_commands_beyond_the_fixture_gaps(
    job, machine, tmp_path
):
    runs, layers = CUT_JOBS[job]
    d = decode_with_ruida_pa(
        encode_to_file(ops_for(runs, layers), machine, tmp_path, job)
    )
    _check_known_by_ruida_pa(d)


@pytest.mark.parametrize("job", CUT_JOBS)
def test_cut_job_without_reference_replay_has_no_unknown_commands(
    job, machine, tmp_path
):
    """With the fixture's unexplained constants switched off, ruida-pa
    reads every command the encoder still emits."""
    runs, layers = CUT_JOBS[job]
    d = decode_with_ruida_pa(
        encode_to_file(
            ops_for(runs, layers),
            machine,
            tmp_path,
            job,
            follow_reference=False,
        )
    )
    assert d.problems == []
    assert d.unknown == []
    assert d.unnamed == set()
    assert any("Checksum OK" in n for n in d.notes)


@pytest.mark.parametrize("job", CUT_JOBS)
def test_cut_job_motion_equals_the_geometry(job, machine, tmp_path):
    """Every move and cut, in order, lands where the geometry says,
    and the counts match."""
    runs, layers = CUT_JOBS[job]
    d = decode_with_ruida_pa(
        encode_to_file(ops_for(runs, layers), machine, tmp_path, job)
    )
    want = expected_trace(runs)
    got = trace(d)
    assert len(got) == len(want)
    assert sum(k == "cut" for k, *_ in got) == sum(
        k == "cut" for k, *_ in want
    )
    assert sum(k == "move" for k, *_ in got) == sum(
        k == "move" for k, *_ in want
    )
    assert got == want


@pytest.mark.parametrize("job", CUT_JOBS)
def test_cut_job_bounds_equal_the_geometry(job, machine, tmp_path):
    runs, layers = CUT_JOBS[job]
    d = decode_with_ruida_pa(
        encode_to_file(ops_for(runs, layers), machine, tmp_path, job)
    )
    want = expected_bounds_mm(runs)
    assert job_bounds_mm(
        d, "JOB_TOP_RIGHT", "JOB_BOTTOM_LEFT"
    ) == pytest.approx(want)
    assert job_bounds_mm(d, "DOCUMENT_TOP_RIGHT", "DOCUMENT_BOTTOM_LEFT") == (
        pytest.approx(want)
    )


def test_single_part_layer_bounds_equal_the_job_bounds(machine, tmp_path):
    d = decode_with_ruida_pa(
        encode_to_file(ops_for(SQUARE_AT_OFFSET), machine, tmp_path, "square")
    )
    assert job_bounds_mm(d, "LAYER_TOP_RIGHT", "LAYER_BOTTOM_LEFT") == (
        pytest.approx((0.0, 0.0, 25.0, 15.0))
    )
    assert job_bounds_mm(
        d, "JOB_TOP_RIGHT", "JOB_BOTTOM_LEFT"
    ) == pytest.approx((0.0, 0.0, 25.0, 15.0))


@pytest.mark.parametrize("job", CUT_JOBS)
def test_cut_job_speeds_and_powers_equal_what_was_encoded(
    job, machine, tmp_path
):
    """Each distinct speed/power stretch becomes a part; its speed and
    power read back equal (mm/min to mm/s here, once)."""
    runs, layers = CUT_JOBS[job]
    d = decode_with_ruida_pa(
        encode_to_file(ops_for(runs, layers), machine, tmp_path, job)
    )
    want_speed = [r.speed_mm_min / 60 for r in runs]
    want_power = [r.power * 100 for r in runs]

    # Per-part table written ahead of the geometry.
    assert per_layer(d, "CUT_SPEED_LASER_1") == pytest.approx(
        want_speed, abs=1e-3
    )
    # 14-bit power: one step is 0.0061 %.
    assert per_layer(d, "LAYER_MAX_POWER_1") == pytest.approx(
        want_power, abs=0.01
    )
    assert per_layer(d, "LAYER_MIN_POWER_1") == pytest.approx(
        want_power, abs=0.01
    )

    # The same values as the controller will apply them at cut time.
    in_job_speed = [c.values[0] for c in d.named("SPEED_LASER_1")]
    in_job_power = [c.values[0] for c in d.named("MAX_POWER_1")]
    assert in_job_speed == pytest.approx(want_speed, abs=1e-3)
    assert in_job_power == pytest.approx(want_power, abs=0.01)


def test_speed_set_in_the_ui_in_mm_s_arrives_unchanged(machine, tmp_path):
    """50 mm/s typed in the UI, stored as mm/min, read as 50 mm/s."""
    unit = get_unit("mm/s")
    assert unit is not None
    stored = unit.to_base(50)
    runs = [Run(stored, 0.5, [("move", 0, 0), ("cut", 10, 0)])]
    d = decode_with_ruida_pa(
        encode_to_file(ops_for(runs), machine, tmp_path, "ui_speed")
    )
    assert per_layer(d, "CUT_SPEED_LASER_1") == pytest.approx([50.0], abs=1e-3)
    assert [c.values[0] for c in d.named("SPEED_LASER_1")] == pytest.approx(
        [50.0], abs=1e-3
    )


def test_multi_layer_job_selects_each_layer_once_in_order(machine, tmp_path):
    runs, layers = CUT_JOBS["two_ui_layers"]
    d = decode_with_ruida_pa(
        encode_to_file(ops_for(runs, layers), machine, tmp_path, "layers")
    )
    assert [int(c.values[0]) for c in d.named("SELECT_LAYER")] == [0, 1]
    assert d.named("LAST_LAYER")[0].values == [1]


def test_raster_job_decodes_and_its_strips_equal_the_scan_lines(
    machine, tmp_path
):
    d = decode_with_ruida_pa(
        encode_to_file(raster_ops(), machine, tmp_path, "raster")
    )
    assert d.problems == []
    assert set(d.unknown) <= RUIDA_PA_UNKNOWN_IN_ENCODER_OUTPUT
    assert d.unnamed <= RUIDA_PA_UNNAMED_IN_FIXTURE

    assert per_layer(d, "CUT_SPEED_LASER_1") == pytest.approx(
        [100.0], abs=1e-3
    )
    assert per_layer(d, "LAYER_MAX_POWER_1") == pytest.approx([50.0], abs=0.01)

    pts = trace(d)
    moves = [p for p in pts if p[0] == "move"]
    assert moves == [("move", 0, 0), ("move", 0, 1000)]  # one per scan row

    # Walk the cuts: two rows of 20 mm, nothing off the rows.
    cut_um = 0
    prev = (0, 0)
    for kind, px, py in pts:
        if kind == "cut":
            assert py == prev[1]  # horizontal strips only
            cut_um += px - prev[0]
        prev = (px, py)
    assert cut_um == 2 * 20000

    # Pixel intensities in order: row one is 128 (uniform), row two
    # alternates 0 / 255 over 8 pixels.
    imd = [c.values[0] for c in d.named("IMD_POWER_1")]
    assert imd[0] == pytest.approx(128 / 255 * 100, abs=0.1)
    assert imd[1:] == pytest.approx([0.0, 100.0] * 4, abs=0.1)
    assert len(d.named("CUT_NEAR_X")) == 8
