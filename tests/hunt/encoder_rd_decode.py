"""A Ruida .rd reader that shares no code with the encoder.

The byte rules come from the RDWorks reference file
(tests/machine/driver/ruida/fixtures/rdworks_reference.rd) and
docs/reference: the 0x88 swizzle, an MSB-set byte starts a command,
encode14 and encode35 as big-endian 7-bit groups, E5 05 as the byte
sum. A command that is not in the fixture, C9 03 or C7, or that has
another length than there, is an error.
"""

from dataclasses import dataclass, field

# Command lengths, opcode included, read off the reference file.
LENGTHS = {
    b"\xd8": 2,
    b"\xe7\x32": 12,
    b"\xf0": 1,
    b"\xf1\x02": 3,
    b"\xf1\x03": 12,
    b"\xf1\x00": 3,
    b"\xf1\x01": 3,
    b"\xe7\x3b": 3,
    b"\xe7\x06": 12,
    b"\xe7\x38": 3,
    b"\xe7\x03": 12,
    b"\xe7\x07": 12,
    b"\xe7\x50": 12,
    b"\xe7\x51": 12,
    b"\xe7\x04": 16,
    b"\xe7\x05": 3,
    b"\xc9\x04": 8,
    b"\xc6\x65": 4,
    b"\xc6\x31": 5,
    b"\xc6\x32": 5,
    b"\xc6\x41": 5,
    b"\xc6\x42": 5,
    b"\xca\x06": 8,
    b"\xca\x41": 4,
    b"\xe7\x52": 13,
    b"\xe7\x53": 13,
    b"\xe7\x61": 13,
    b"\xe7\x62": 13,
    b"\xca\x22": 3,
    b"\xe7\x54": 8,
    b"\xe7\x55": 8,
    b"\xf2\x00": 3,
    b"\xf2\x03": 12,
    b"\xf2\x04": 12,
    b"\xf2\x05": 16,
    b"\xf2\x06": 12,
    b"\xf2\x07": 3,
    b"\xf2\x08": 12,
    b"\xe7\x0a": 7,
    b"\xea": 2,
    b"\xe7\x60": 4,
    b"\xe3": 2,
    b"\xe7\x0b": 3,
    b"\xe7\x13": 12,
    b"\xe7\x17": 12,
    b"\xe7\x23": 12,
    b"\xe7\x24": 3,
    b"\xe7\x37": 12,
    b"\xe7\x08": 16,
    b"\xca\x01": 3,
    b"\xca\x02": 3,
    b"\xca\x03": 3,
    b"\xca\x10": 3,
    b"\xc9\x02": 7,
    b"\xc6\x12": 7,
    b"\xc6\x13": 7,
    b"\xc6\x50": 4,
    b"\xc6\x51": 4,
    b"\xc6\x01": 4,
    b"\xc6\x02": 4,
    b"\xc6\x21": 4,
    b"\xc6\x22": 4,
    b"\x88": 11,
    b"\xa8": 11,
    b"\x89": 5,
    b"\xa9": 5,
    b"\x8a": 3,
    b"\x8b": 3,
    b"\xaa": 3,
    b"\xab": 3,
    b"\xe4": 1,
    b"\xeb": 1,
    b"\xe7\x00": 2,
    b"\xda\x01": 14,
    b"\xe5\x05": 7,
    b"\xd7": 1,
    # Not in the reference file: axis speed and per-sample power.
    b"\xc9\x03": 7,
    b"\xc7": 3,
}

MOVES = {0x88, 0x89, 0x8A, 0x8B}
CUTS = {0xA8, 0xA9, 0xAA, 0xAB}


def unswizzle(data: bytes) -> bytes:
    """Undo the 0x88 swizzle: -1, xor, then swap bits 0 and 7."""
    out = bytearray()
    for b in data:
        b = ((b - 1) & 0xFF) ^ 0x88
        out.append((b & 0x7E) | ((b & 1) << 7) | (b >> 7))
    return bytes(out)


def split(stream: bytes) -> list[bytes]:
    commands: list[bytearray] = []
    for b in stream:
        if b & 0x80 or not commands:
            commands.append(bytearray())
        commands[-1].append(b)
    return [bytes(c) for c in commands]


def u(data: bytes) -> int:
    value = 0
    for b in data:
        assert b < 0x80
        value = value * 128 + b
    return value


def signed(data: bytes) -> int:
    value, half = u(data), 1 << (7 * len(data) - 1)
    return value - 2 * half if value >= half else value


@dataclass
class Motion:
    """One move or cut and what the controller was last told before it."""

    cut: bool
    relative: bool
    x: int
    y: int
    start: tuple[int, int] | None
    part: int | None
    speed: int | None
    axis_speed: int | None
    min_power: int | None
    max_power: int | None
    imd_power: int | None
    air: bool | None
    device: int | None


@dataclass
class Job:
    commands: list[bytes]
    motions: list[Motion] = field(default_factory=list)
    parts: list[dict] = field(default_factory=list)
    bounds: dict[str, tuple[int, int, int, int]] = field(default_factory=dict)
    last_part: int | None = None

    @property
    def cuts(self) -> list[Motion]:
        return [m for m in self.motions if m.cut]


def _head(command: bytes) -> bytes:
    return command[:2] if command[:2] in LENGTHS else command[:1]


def read_job(blob: bytes) -> Job:
    """Decode a swizzled .rd blob, checking every byte of its framing."""
    commands = split(unswizzle(blob))
    for c in commands:
        length = LENGTHS.get(_head(c))
        assert length is not None, f"unknown command {c.hex(' ')}"
        assert len(c) == length, f"{c.hex(' ')} is not {length} bytes"
    assert commands[-1] == b"\xd7"
    assert commands[-2][:2] == b"\xe5\x05"
    # The fixture's rule: every byte but the E5 05 command itself.
    total = sum(sum(c) for c in commands) - sum(commands[-2])
    assert u(commands[-2][2:]) == total
    return interpret(commands)


def interpret(commands: list[bytes]) -> Job:
    job = Job(commands)
    table: dict[int, dict] = {}
    corner: dict[str, tuple[int, int]] = {}
    s: dict = dict.fromkeys(
        (
            "part",
            "speed",
            "axis_speed",
            "min_power",
            "max_power",
            "imd_power",
            "air",
            "device",
        )
    )
    pos: tuple[int, int] | None = None
    for c in commands:
        head, rest = c[:2], c[2:]
        if head in (b"\xe7\x03", b"\xe7\x07", b"\xe7\x50", b"\xe7\x51"):
            corner[head[1:].hex()] = signed(rest[:5]), signed(rest[5:])
        elif head == b"\xc9\x04":
            table.setdefault(rest[0], {})["speed"] = u(rest[1:])
        elif head in (b"\xc6\x31", b"\xc6\x32", b"\xc6\x41", b"\xc6\x42"):
            table[rest[0]][head[1:].hex()] = u(rest[1:])
        elif head in (b"\xe7\x52", b"\xe7\x53", b"\xe7\x61", b"\xe7\x62"):
            table[rest[0]][head[1:].hex()] = (
                signed(rest[1:6]),
                signed(rest[6:]),
            )
        elif head == b"\xca\x22":
            job.last_part = rest[0]
        elif head == b"\xca\x02":
            s = dict.fromkeys(s)
            s["part"] = rest[0]
            pos = None
        elif head == b"\xca\x01" and rest[0] in (0x10, 0x11):
            s["device"] = rest[0] - 0x10
        elif head == b"\xca\x01" and rest[0] in (0x12, 0x13):
            s["air"] = rest[0] == 0x13
        elif head == b"\xc9\x02":
            s["speed"] = u(rest)
        elif head == b"\xc9\x03":
            s["axis_speed"] = u(rest)
        elif head == b"\xc6\x01":
            s["min_power"] = u(rest)
        elif head == b"\xc6\x02":
            s["max_power"] = u(rest)
        elif c[0] == 0xC7:
            s["imd_power"] = u(c[1:])
        elif c[0] in MOVES | CUTS:
            kind = c[0] & 0x0F
            start = pos
            if kind == 8:
                pos = signed(c[1:6]), signed(c[6:])
            else:
                assert pos is not None, "relative move from nowhere"
                dx = signed(c[1:3]) if kind != 0x0B else 0
                dy = {9: c[3:5], 0x0A: b"\0\0", 0x0B: c[1:3]}[kind]
                dy = signed(dy)
                pos = pos[0] + dx, pos[1] + dy
            job.motions.append(
                Motion(c[0] in CUTS, kind != 8, *pos, start=start, **s)
            )
    job.parts = [table[n] for n in sorted(table)]
    assert sorted(table) == list(range(len(table)))
    job.bounds = {
        "process": corner["03"] + corner["07"],
        "document": corner["50"] + corner["51"],
    }
    return job
