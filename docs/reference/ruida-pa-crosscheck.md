# ruida-pa cross-check

`ruida-pa` 0.24.0 (MIT, PyPI, the version upstream Rayforge pins) is an
independent Ruida protocol analyser. It is a test-only dependency
(`[feature.test.pypi-dependencies]` in `pixi.toml`). The tests are in
`tests/machine/driver/ruida/test_encoder_decoded_by_ruida_pa.py`: they
decode every `.rd` fixture and several jobs built through our real
encoder (`build_rd_bytes`), and compare what ruida-pa reads with what was
encoded.

Authority (CLAUDE.md section 8): `fixtures/rdworks_reference.rd` is real
RDWorks output and wins every conflict, then `docs/reference/rdcam_*.md`.
ruida-pa never outranks either. Nothing in the encoder was changed because
of this cross-check.

## Where ruida-pa agrees

Against the fixture and against our encoder's output:

- Checksum: ruida-pa keeps its own running byte sum and checks it against
  the `E5 05` value at `D7`. It matches for the fixture and for every
  generated job. This is an independent check of our checksum formula.
- Speeds: `C9 04` (per layer) and `C9 02` (in the job) decode to the mm/s
  the job was built with (model mm/min divided by 60). ruida-pa reads
  `value / 1000` as mm/s, so the micrometre/s wire unit is confirmed.
- Powers: `C6 31/32/41/42`, `C6 01/02/21/22/50/51` decode to the requested
  percentage within one 14-bit step (see the scale note below).
- Bounds: `E7 03/07` and `E7 50/51` (and `E7 52/53` for a single part)
  decode to the geometry extent, job-local, minimum at 0,0.
- Motion: every move and cut, in order, absolute positions rebuilt from
  `88/A8` (far) and `89/8A/8B/A9/AA/AB` (near), equals the geometry, and
  the counts match. Raster rows decode as `IMD_POWER_1` plus `CUT_NEAR_X`
  strips whose intensities equal the scan-line bytes.
- Fixture: ruida-pa's decoded speeds, powers, bounds and motion count equal
  an independent reading of the same bytes, and the fixture's motion lies
  inside its declared extent.

## Disagreements with the real RDWorks fixture

These are commands the fixture contains and ruida-pa cannot read, or
reads differently. The fixture wins. The one assertion that needs
ruida-pa to know every command
(`test_fixture_has_no_unknown_commands[rdworks_reference.rd]`) is
`xfail(strict=True)`, and
`test_fixture_unknown_commands_are_exactly_the_documented_ones` pins the
list below to what ruida-pa really reports.

| Command | What ruida-pa says | What the fixture and our encoder say |
|---|---|---|
| `E7 3B 41` | `Datum 0x3B is not a known command` (E7 sub-command not in its table). It skips the `41` payload byte and resyncs on the next command. | Present in the fixture right after `F1 02 00` and before `D8 00`. The encoder replays it verbatim (`_REF_E7_3B`); its meaning is unknown to us as well. |
| `C6 65 <layer> 3D` | `Datum 0x65 is not a known command`. Reported once per layer. | Present in the fixture (`c6 65 00 3d`). The encoder replays it per part (`_REF_C6_65_VALUE`). `docs/process-ordering-audit.md` records it as a verified 4-byte C6 command of unknown meaning. |
| `F2 08 <x35> <y35>` | `Datum 0x08 is not a known command`. ruida-pa knows `F2 00` to `F2 07`. | Present in the fixture after `F2 07 00`, carrying the same pair as `E7 37` (`-width`, `height`). Replayed by the encoder. |
| `E7 32 <u35> <u35>` | Decodes, but only under the placeholder name `UNKNOWN_E732` with two raw 35-bit values. | Present in the fixture right after the reference point command. Replayed verbatim (`_REF_E7_32`). The bytes parse the same way both sides; only the name is missing. |
| `E4` (no parameters) | Not in ruida-pa's command table (`0xE4 not in CT`). In the fixture it stays silent anyway; see the next row. In encoder output it is reported as `Datum 0xE4 is not a known command`. | Present in the fixture before `EB E7 00` (block end). The encoder replays it. ruida-pa does know `EB` (`ARRAY_END`) and `E7 00`. |

Observation, not an assertion: the fixture's last `A9` (the final
cut before `E4`) is `a9 7b 50 7f 6b 00`, one byte longer than the 99
other `A9` commands (5 bytes). ruida-pa reads the first five bytes as the
cut and then ignores the stray `00` and the `E4` that follows without
a message, so its report for the fixture is missing the `E4` row above.
Our encoder does not emit that extra byte. We have no spec for it; the
fixture wins, nothing was changed, and no test depends on it.

## Disagreements between ruida-pa and our encoder only

None found. Every command our encoder emits, other than the replayed
reference constants in the table above, is known to ruida-pa and decodes
to the value that was encoded. With `RuidaEncoder(follow_reference=False)`
(which leaves out the replayed constants) ruida-pa reports no unknown
command and no `UNKNOWN_*` name for any generated job; this is asserted in
`test_cut_job_without_reference_replay_has_no_unknown_commands`.

## Differences that are not disagreements

- Power scale: ruida-pa divides the 14-bit value by 16384, so 60 %
  (`0x4C65` = 9829, the RDWorks value, and the value we encode with a
  16383 full scale) reads as 59.9915 % and full power as 99.994 %. The
  tests allow 0.01 percentage points. We keep the encoder's scale because
  it reproduces the fixture's bytes exactly.
- Bounds naming: ruida-pa names `E7 03` `JOB_TOP_RIGHT` and `E7 07`
  `JOB_BOTTOM_LEFT`. In our job-local frame they hold the minimum and
  maximum corner. Names only; values agree.
- Raster bounds start below zero (for example `-1.667 mm`) because the
  declared extent includes the controller's overscan; the existing
  encoder tests cover that. ruida-pa reads the values as written.

## What this cross-check cannot show

- ruida-pa is another community decode, not the controller. Agreement
  with it is evidence, not proof; the RDWorks fixture and RDCAM notes
  remain the authority.
- It has no entry for the five commands above, so it says nothing about
  their meaning or about whether the encoder should keep replaying them.
- Rotary, Z/U axis, frequency/pulse-width and multi-head jobs are not
  covered by these tests.
