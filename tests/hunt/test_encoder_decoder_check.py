"""encoder_rd_decode reads a real RDWorks file the way RDWorks wrote it.

Without this, a decoder that shared a mistake with the encoder would
make every test_encoder_* file pass.
"""

from pathlib import Path

from encoder_rd_decode import interpret, split, u, unswizzle

FIXTURE = (
    Path(__file__).parents[1]
    / "machine/driver/ruida/fixtures/rdworks_reference.rd"
)


def test_the_decoder_reads_the_rdworks_file():
    """10 mm/s and 60 % on a 17.04 x 19.96 mm shape, air on.

    interpret() rather than read_job(): the file's last cut has one
    byte more than its 99 others (docs/reference/ruida-pa-crosscheck.md).
    """
    job = interpret(split(unswizzle(FIXTURE.read_bytes())))
    assert job.bounds["process"] == job.bounds["document"]
    assert job.bounds["process"] == (0, 0, 17_040, 19_960)
    (part,) = job.parts
    assert part["speed"] == 10_000
    assert {part[k] for k in ("31", "32", "41", "42")} == {9829}
    assert abs(9829 / 16383 - 0.60) < 1e-4
    assert len(job.motions) == 101
    for m in job.motions:
        # RDWorks' own rounding takes one cut 1 um past its bounds.
        assert 0 <= m.x <= 17_041 and 0 <= m.y <= 19_960
    for cut in job.cuts:
        assert (cut.speed, cut.min_power, cut.max_power) == (
            10_000,
            9829,
            9829,
        )
        assert cut.air is True and cut.device == 0 and cut.imd_power is None
    checksum = job.commands[-2]
    assert checksum[:2] == b"\xe5\x05"
    assert u(checksum[2:]) == sum(map(sum, job.commands)) - sum(checksum)
