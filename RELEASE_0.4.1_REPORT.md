# SwiftCut 0.4.1 release report (2026-12-22)

**NOT FINISHED. The work stopped at a usage limit, before the tag.** There is
no tag `v0.4.1` and no release build, and nothing is in
`dist-release/0.4.1/`. `fix/ruida-driver` holds the merge, the version and the
test repairs.

## Not done or uncertain

1. **The tag and its Mac build.** Three of the at most four attempts are used,
   counting two for which GitHub had no Mac. The repaired tests have not run on
   a Mac yet. A tag run stops at the first failed test, before it builds.
2. Download, sizes, SHA-256 and the check of the PKG: not done.
3. Nothing was tried on a real laser or by hand on a Mac. **Not for the lab.**
4. JOB-01 is open: cut a letter F on scrap to see which way up a job is.
5. 27 known S1 faults are not fixed, and the bug hunt fixes bring rare new
   ones (IMP-57, IMP-58, RAS-12, FIL-19, FIL-20, PLT-18, PLT-19): see
   `BUG_HUNT_REPORT.md`.
6. Two rare controller races, also in 0.4.0, are not fixed (below).

## Is scipy in the Mac app?

**Yes, in the third dry run** (`14880b631`, same app code): 465 modules and 82
compiled files, and the built app on the Mac set a 100 mm line to 80.000 mm.
That run is red only because of four test problems, repaired since:
https://github.com/martincald/rayforge/actions/runs/51072602930
Its files are dry-run files, not the release: PKG `f68289fc520587f3fd2fc34c17d25a14908786818b16b22323f709da520c63ec`,
DMG `1a921bc0ba9d474c498394f06c7c2519bfa4102b449a9e3240a2e229ed3594da`.
Runs 1 and 2 got no machine: 51058595257, 51061674681.

## To finish

In `~/projects/.worktrees/swiftcut/release-0.4.1`, on the tip of
`fix/ruida-driver`:

1. `git tag -a v0.4.1 -m "SwiftCut 0.4.1"`, then
   `git push origin refs/tags/v0.4.1`. It starts only `release-pkg.yml` (two
   publishing workflows start and skip themselves). This is attempt 4.
2. When green, download the PKG and DMG to
   `~/projects/swiftcut/dist-release/0.4.1/`, compare with `SHA256SUMS`, and
   put sizes, hashes and the run link here.

First check on a Mac: draw a 100 mm sketch line, set it to 80, and see 80 on
the canvas. Then the Mac lists in `UI_SMOOTHER_REPORT.md` and
`RELEASE_0.4.0_REPORT.md`. Santa must allow the unsigned app.

## The merge

A new branch and worktree, `release/0.4.1` in
`~/projects/.worktrees/swiftcut/release-0.4.1`, from `783677c3a`, because
`fix/ruida-driver` is checked out in the 0.4.0 worktree. Origin had exactly
that commit, and the tag `v0.4.0` on `30ccfbf8b`.

| Order | Branch | At | Merge commit | Conflicts |
|---|---|---|---|---|
| 1 | `bughunt/0.4.x` | `7036d5bed` | `3acdde54e` | none |
| 2 | `ui/smoother` | `390b54854` | `29f769f0e` | `STATUS.md` only; both texts kept |
| 3 | `docs/agent-rules-opus-5-6` | `1a136945d` | `b1060c4e9` | none, documents only |

Commits on top of the merges:

1. `5fdc317c9` fix(build): scipy does not bring pytest into the Mac app
2. `809a5751b` ci(mac): the build checks that the app has scipy and uses it
3. `8f174c9b5` chore(release): v0.4.1 (VERSION and CHANGELOG.md, written by
   hand as for 0.4.0)
4. `0c2eb472b` fix(machine): two threads get the same controller
5. `8831ec7c2` ci(mac): a crash while solving the sketch fails the build
6. `dcc963e18` docs(changelog): 0.4.1 claims only what the bug report supports
7. `14880b631` docs(release): 0.4.1 status and test evidence
8. `d6e37f3d1` test(app): the running app of the reopen test is a process that
   ends
9. `bac7bd44e` test: two tests wait for the job of the project they open
10. `f8b635dd7` test(machine): threads an earlier test left are gone before the
    count
11. `363f2a0ba` test: an addon test does not hand its context to the next test
12. `217607649` test: the wait for an opened project covers its second build
13. `11fd0f35f` test(ruida): Stop has its turn before the encoding ends
14. a documents-only commit with this report

Commits 8 to 13 change tests only. The app is the same as in `14880b631`.

## Found and fixed on the way

1. **The first build with scipy would have been refused.** scipy names pytest
   in helpers that only its own tests call. PyInstaller followed that import
   and put about 75 pytest modules in the bundle, which the workflow's check
   for test packages rejects. I saw it in a Linux build of the same spec
   before the first Mac run. pytest is excluded now, with a test. scipy solves
   without it, tried in a frozen app on Linux.
2. **A race in the app, as old as 0.4.0** (`0c2eb472b`). The job builder reads
   the laser's driver from its own thread. If it and the window asked for a
   machine's controller first at the same moment, each made one, and the
   machine could be left with the one that never gets a driver. It showed as
   one failure in the second suite run
   (`test_a_picked_min_power_is_back_after_undoing_a_recipe[reopened-0.8]`).
   The same code is in 0.4.0, so the merge did not cause it. I fixed it with a
   lock and a test that fails without it. No other behaviour changes.

3. **Tests that failed for reasons of their own** (commits 8 to 13). No
   check was loosened; the shared 5 s limit for leftover work is unchanged.
   - The first Mac run that got a machine failed two tests of "SwiftCut opens
     again right after it was closed". The test ended the running app in a way
     macOS refuses. It is a real second process now, and it still fails on the
     0.4.0 code it was written for.
   - The same run failed the cleanup of two tests that open a large project:
     on the slow Mac its tracing took longer than 5 s. They wait for it now. A
     slowed-down run here found a third test with the same problem.
   - In the slowed-down and the last full run, two tests failed because of
     what an earlier test had left: USB threads, and a context with the lab
     machines. The second is new with the merge: the job builder now asks for
     the laser's driver, so that leftover started one. The app itself closes
     the driver from the right place (`swiftcut/app.py:887`).
   - A Stop test failed once under load. Stop was pressed in the same instant
     as the encoding ended, and the head move to the job's corner was sent just
     before the Stop. I forced that 117 times with the fake controller: Stop
     was always the last command, and no job data was sent. So a Stop in that
     instant can still see the head start to move, and then stop.

**Left alone, all also in 0.4.0:**

- Codex pointed out two rarer relatives of that race, by reading only: a
  controller made in the instant the other laser is chosen could still
  connect, and one made in the instant its machine is deleted could stay
  behind. Not tried, not fixed.
- `test_shape_tiles.py::test_a_tile_slot_freed_draws_a_waiting_canvas` failed
  once in the first round of UI files. The test stops waiting too early when
  all render threads are busy. With the threads kept busy on purpose it fails
  the same way on 0.4.0. It passed alone, and in the second round.
- `TestRoundTripSketch::test_round_trip_sketch` fails when the test files run
  in one unusual order, on 0.4.0 too. The normal order never does that.
- `test_opening_50_projects_leaves_no_file_thread_or_temp_file` fails on a
  starved core. The extra threads are asyncio's own capped pool, gone when the
  test ends; no leak. It is skipped on a Mac.

## Proof

| Check | On | Result |
|---|---|---|
| Full suite, `pixi run test --dist worksteal` | the merges, `b1060c4e9` | 8669 passed, 0 failed, 12 skipped, 105 expected failures |
| | the version commit, `8f174c9b5` | 8669 passed, **1 failed**: the race above |
| | with its fix, `0c2eb472b`, three runs | each 8671 passed, 0 failed, 12 skipped, 105 expected failures |
| UI files, one process and display each: all 167 of `tests/ui_gtk` and the 20 others with UI tests | `b1060c4e9` | 186 of 187 on the first try; the other one is the test above |
| | the pushed code, `14880b631` | 187 of 187. The memory gates ran alone: 2 passed, and the 3 known misses of 0.4.0 |
| Four Ruida job hashes against `docs/perf/many-shapes-baseline.json` | both | all the same: 100, 300, 1000 and 3000 shapes (`7167d957…`, `31b867e3…`, `5cc37154…`, `70b727a9…`) |
| Undo within a second of a resize (UIS-04) | both | 6 of 6 |
| The same after the test repairs | `363f2a0ba` | 8671 passed, 0 failed; UI files 186 of 186; hashes the same; UIS-04 6 of 6. Memory gates not repeated |
| The suite as the Mac runs it, 2 workers | `11fd0f35f` | 8671 passed, 0 failed |

The two extra tests are the ones for the pytest exclusion and for the race.
Details: `docs/release/0.4.1/`.

A Codex review (read only) covered the commits above the merges. It said hold.
What it found in the changelog (seven claims too strong) and in the new
build check (a crash was only a warning) is fixed; the two races are listed
above. The merged branches had their own reviews and were not reviewed again.

Before the push, the new commits were searched for secrets, mail addresses
and paths of this server: none. 747 new files or versions, 19 MB, none over
2 MB.
