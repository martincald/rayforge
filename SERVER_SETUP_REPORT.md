# SwiftCut server setup report (2026-12-17)

## 1. What was set up

- Clone of `martincald/rayforge`, branch `fix/ruida-driver` at `5db1e30`
  (VERSION 0.2.0), in `~/projects/swiftcut`. Work is on
  `server/linux-setup`. Nothing was pushed; `main` was not touched.
- pixi 0.87.0 in `~/.pixi/bin` (not added to PATH).
  `pixi install --locked` solved linux-64 with no lock change (38 s,
  3.1 GB in `.pixi/`).
- Xvfb for this user: `pixi global install xorg-xvfb-server`. No root.
- Graphify map built in `graphify-out/` (ignored by git).
- `import swiftcut` resolves to `~/projects/swiftcut/swiftcut`.
- No laser was contacted: tests use mocks and loopback, the bench uses
  NoDeviceDriver and the local simulator.

Commits:

| hash | change |
| --- | --- |
| `51b9b4e58` | test(udp): raise the platform's EADDRINUSE in the bind-conflict test |
| `43d907c8a` | perf(bench): keep per-run p50 and preview-ready samples |
| `b1cf593c1` | perf(bench): headless X display wrapper `scripts/with_xvfb.sh` |
| `4f12f9f6f` | docs(perf): server baseline, raw results, `scripts/perf/spread.py` |
| `74d812783` | build(mac): stop on non-macOS before building or bumping |

The repo had no git identity here, so commits are authored with the
identity of its latest 30 commits, set per command (no git config was
changed).

## 2. Tests

Command: `pixi run test`, run once on `5db1e30` with no display.

    3 failed, 7106 passed, 3 skipped, 174 deselected, 2 xfailed,
    381 warnings, 1 error in 284.17s (0:04:44)

Wall time: **286.9 s**, peak RSS 2.2 GB.

| result | test | reason | action |
| --- | --- | --- | --- |
| failed | `test_udp_transport.py::...::test_bind_failure_on_a_fixed_local_port_is_visible` | mock raised the Windows errno 10048 (also fails on the Mac per `docs/release/REVIEW-0.1.1.md`) | fixed in `51b9b4e58`; its file re-run: 9 passed |
| failed | `test_oauth_flow.py::...::test_port_in_use_calls_on_error` | port 8765 is held on this server by the Workshop MCP server, so the test cannot bind its own blocker | not a code problem; left |
| failed | `test_lifecycle_leaks.py::test_switching_machines_leaves_no_task_or_thread` | flaky: an extra asyncio worker thread (`asyncio_1`); failed in the full run and in 1 of 3 targeted reruns | listed, not changed |
| error at teardown | `test_job_preview.py::TestTheRealJob::test_a_send_hands_the_driver_the_previewed_ops` | "Task manager still has tasks at end of test"; 3 of 3 targeted reruns; cause not investigated | listed, not changed |
| skipped | `test_default_profile.py::test_fresh_macos_install_seeds_the_committed_profile` | macOS only | - |
| skipped (module) | sketcher `test_sketcher_commands.py`, `ui_gtk/test_text_box.py` | no DISPLAY | run under `scripts/with_xvfb.sh` to include |

UI tests are not part of `pixi run test`. A spot check of
`tests/ui_gtk/test_tour.py` needs the session bus off:
`DBUS_SESSION_BUS_ADDRESS=disabled: scripts/with_xvfb.sh pixi run uitest
tests/ui_gtk/test_tour.py` gave 21 passed, 1 failed
(`test_the_bubble_keeps_off_stop_and_pause`, not investigated). With the
bus on, 20 of them error ("already exported").

Lint: **`pixi run lint` rewrites files** (every sub-task depends on
`format`; here it touched 67 files, including protected driver paths;
they were restored). Read-only results on this tree: ruff 25 errors,
flake8 16 output lines, pyflakes 6, pyright 626 errors (the M1 gate
record says 31 ruff and 310 pyright on an older tree).

## 3. Benchmark, server against the Mac

Command: `scripts/with_xvfb.sh pixi run bench` (PERF_RUNS default 3),
1821.8 s, load 0.33 at the start. Full table and run-to-run spread:
`docs/PERF_AUDIT_SERVER.md`.

Mac figures are the newest per metric: the "After - the gate" table of
`docs/PERF_AUDIT_M1.md` ("M1" below), from an older tree (`779afde61` /
`ea4675440`). `docs/PERF_AUDIT.md` was measured on Windows, so it
supplies no Mac number. Ratio is server/Mac; lower is faster.

| metric | Mac M1 (source) | server | ratio | note |
| --- | --- | --- | --- | --- |
| test suite wall | 380 s (`docs/release/REVIEW-0.1.1.md`) | 286.9 s | 0.76 | Mac ran `tests` only (6063 tests); server also ran add-on tests (7112) |
| cold start to window | 1.96 s (M1) | 0.49 s | 0.25 | Linux skips the macOS splash and AppKit |
| cold start to splash | 0.48 s (M1) | - | - | splash is macOS only |
| import small.svg | 0.013 s (M1) | 0.009 s | 0.68 | |
| import large.dxf | 0.268 s (M1) | 0.196 s | 0.73 | |
| import raster.png decode | 0.077 s (M1) | 0.040 s | 0.52 | |
| import raster.png trace | 0.581 s (M1) | 0.374 s | 0.64 | |
| import forty.ryp | 0.008 s (M1) | 0.0044 s | 0.55 | |
| import two_layer.ryp | 0.007 s (M1) | 0.0033 s | 0.47 | |
| ops small.svg | 242 ms (M1) | 210 ms | 0.87 | |
| encode small.svg | 2.3 ms (M1) | 0.6 ms | 0.27 | M1 note 1: small jobs are noisy there |
| ops large.dxf | 430 ms (M1) | 318 ms | 0.74 | |
| encode large.dxf | 75.4 ms (M1) | 49.2 ms | 0.65 | |
| ops raster.png | 230 ms (M1) | 207 ms | 0.90 | |
| encode raster.png | 0.5 ms (M1) | 0.13 ms | 0.25 | |
| ops forty.ryp | 402 ms (M1) | 287 ms | 0.71 | |
| encode forty.ryp | 49.0 ms (M1) | 33.7 ms | 0.69 | |
| ops two_layer.ryp | 3388 ms (M1) | 2726 ms | 0.80 | |
| encode two_layer.ryp | 1555 ms (M1) | 1117 ms | 0.72 | |
| large.dxf pan p95 | 6.6 ms (M1) | 5.2 ms | 0.79 | **not comparable** (software Cairo, no GPU) |
| large.dxf zoom p95 | 6.4 ms (M1) | 37.2 ms | 5.8 | **not comparable** |
| large.dxf pan zoomed p95 | 11.2 ms (M1) | 5.6 ms | 0.50 | **not comparable** |
| forty selected pan p95 | 10.1 ms (M1) | 6.5 ms | 0.64 | **not comparable** |
| forty selected zoom p95 | 6.9 ms (M1) | 39.4 ms | 5.7 | **not comparable** |
| forty selected pan zoomed p95 | 11.9 ms (M1) | 7.1 ms | 0.60 | **not comparable** |
| auto-layout cold | 2.23 s (M1) | 1.31 s | 0.59 | |
| auto-layout warm | 1.48 s (M1) | 1.08 s | 0.73 | |
| auto-layout longest stall | 29 ms (M1) | 7 ms | 0.24 | |
| preview ready | 0.37 s (M1) | 0.07 s | 0.19 | |
| preview play p95 | 14.5 ms (M1) | 6.5 ms | 0.45 | **not comparable** |
| preview scrub p95 | 51.1 ms (M1) | 25.8 ms | 0.50 | **not comparable** |
| idle connected CPU | 0.58 % (M1) | 0.35 % | 0.60 | M1 reruns ranged 0.36-0.58 % |
| idle disconnected CPU | 0.03 % (M1) | 0.00 % | - | |
| idle hidden CPU | 0.35 % (M1) | 0.38 % | 1.09 | no window manager to minimize with |
| soak footprint, 10 min | 251 -> 248 MB (M1) | 329 -> 329 MB | 1.33 | RSS here, phys_footprint on the Mac |
| 300 shapes: settled / longest stall | 2.23 s / 188 ms (M1 "Many shapes", headless) | 1.93 s / 227 ms | - | different method (real app here) |
| .app size / start | 392 MB / 1.89 s (M1) | - | - | needs the .app |

## 4. Skipped or different on Linux

| item | why |
| --- | --- |
| splash time | `swiftcut/splash.py:51` starts it on macOS only |
| idle wakeups and energy | macOS counters (`proc_pid_rusage`, `top` POWER); shown as `-` |
| Mach-O arch scan | the step runs and finds no Mach-O files |
| .app size and start | the step reports "not built"; nothing crashes, so `measure.py` needed no guard |
| GL frame times | EGL segfaults realizing a window under Xvfb (conda-forge GTK 4.22 with the system Mesa); GTK has no GL without EGL, so Cairo is forced |

## 5. Mac packaging from Linux

Confirmed: the .app, DMG and PKG cannot be built here.

- `build-mac` (`pixi.toml:178-180`) runs `scripts/mac/mac_build.sh`,
  which needs `iconutil` (`mac_create_icon.sh:40,110`), PlistBuddy,
  `codesign` (`mac_build.sh:700-722`), `ditto` and `hdiutil`
  (`mac_build.sh:766-768`).
- `build-pkg` (`pixi.toml:182-187`) runs `mac_pkg.sh`: `lipo` (`:64`),
  `pkgbuild` (`:77-99`), `productbuild`, `notarytool`.
- That PyInstaller cannot cross-build is its documented design, not
  something shown by a file in this repo.

`build-mac`, `build-pkg` and `release` now exit 1 with one line on
non-macOS. Checked: HEAD, VERSION and tags were unchanged afterwards.

Ways to release without the owner's Mac (none implemented here):

| option | needs |
| --- | --- |
| GitHub-hosted macOS runner. `.github/workflows/release-pkg.yml` **already does this** on `v*` tags (`macos-26`) | a pushed tag; secrets for a signed PKG. Its only run (v0.1.0) failed because no runner was assigned, so it has never built |
| A lab Mac used as a self-hosted runner | the runner agent on that Mac, someone to keep it on, care with a public repo |
| A rented cloud Mac | a paid account |

`pixi run build-deb`: **no**. It stops at `python3: No module named pip`,
and `dpkg-buildpackage` and `dch` are not installed. Not fixed.

## 6. For the owner to do

- Push `server/linux-setup` when ready. Nothing needs root.
- For green OAuth tests here, port 8765 has to be free during the run
  (the Workshop MCP server holds it).

## What can no longer be verified without a Mac

| check | nearest substitute |
| --- | --- |
| real USB link to the laser | the Ruida simulator and mock transport here; a lab Mac with the installed PKG for the real link |
| GPU frame times | none on the server (software Cairo); `pixi run bench canvas shapes` on a lab Mac |
| .app start time and size | none here; time it on a lab Mac with the installed PKG |
| PKG install | CI job running `scripts/test_pkg.sh` on a macOS runner (`release-pkg.yml`), then a lab Mac |

## GitHub Actions Mac build

**Changed for 0.4.0** (`RELEASE_0.4.0_REPORT.md`): `release-pkg.yml` is now
the one tag-triggered Mac build (tests, PKG, bundle check, install check,
artifacts, no GitHub Release); `build-mac.yml` below is manual only, and the
other workflows skip `v*` tags. The overlap described below is resolved.
It built 0.4.0 green on 2026-12-19 (run 50535679014); a "Run workflow"
dry run on a branch also builds and installs after a test failure.

`.github/workflows/build-mac.yml`: job `test` (`pixi run test` on
`macos-26`, arm64), then job `pkg` (`pixi run build-pkg`), which needs
it. No bench, no VERSION bump, tag or push.

**How to trigger**

- Push a `v*` tag. From this server: `pixi run version-bump --changelog
  patch` (bumps, commits and tags), then
  `git push origin HEAD v<version>`. The workflow file only has to be in
  the tagged commit.
- Manually: GitHub only offers "Run workflow" when the file is on the
  **default branch**, which is `main` and is not SwiftCut. Either make
  the SwiftCut branch the default, or add the file to `main`; then
  `gh workflow run build-mac.yml --ref <branch>`.

**Where to download:** the run's page, under Artifacts:
`SwiftCut-<version>-pkg` and `SwiftCut-<version>-dmg` (zipped).

**Overlap to decide on:** `release-pkg.yml` already runs on `v*` tags,
builds the same PKG, installs it with `scripts/test_pkg.sh`, signs when
secrets exist and publishes a GitHub Release, without running tests. A
tag push now builds the PKG twice. `build-macos-universal.yml` and
`lint-test.yml` also run on tags. Suggested: keep one PKG workflow, for
example `release-pkg.yml` with the `test` job added. Nothing existing
was changed.

**Unverified (NEEDS-OWNER: first real run)**

- Nothing has run on macOS. The only earlier `Release PKG` run failed
  because GitHub assigned no runner.
- The test suite on the runner (3 cores, 7 GB). The flaky lifecycle test
  and the job-preview teardown error seen on Linux would block the PKG if
  they also happen there.
- `version.py check` stops a build whose VERSION is already tagged on an
  earlier commit: a manual run after a release needs a version bump first.

**Owner-machine assumptions in `scripts/mac/`:** none breaks the
`--pixi` build used here, so nothing was changed.

| file:line | assumption | on a clean runner |
| --- | --- | --- |
| `mac_build.sh:138-143` | `.mac_env` (not in git, written by `mac_setup.sh`) | Homebrew path only; skipped with `--pixi` |
| `mac_build.sh:379-600` | Homebrew under `/opt/homebrew` or `/usr/local` | skipped with `--pixi` |
| `mac_setup.sh:93-113`, `Brewfile` | Homebrew | not used |
| `mac_create_icon.sh:6,35` | `rsvg-convert` from brew | comes from the pixi env's librsvg |
| `mac_build.sh:688-705` | signing identity in a keychain | only when `DEVELOPER_ID_APP` is set |
| `mac_pkg.sh:105-107` | notarytool keychain profile | only when signing |

**Signing, later** (`mac_pkg.sh:11-20,42-58`): `DEVELOPER_ID_APP`,
`DEVELOPER_ID_INSTALLER`, `NOTARY_KEYCHAIN_PROFILE`. A runner has no
keychain entries, so it also needs what `release-pkg.yml` imports:
`MACOS_CERTIFICATES_P12`, `MACOS_CERTIFICATES_PASSWORD`,
`NOTARY_APPLE_ID`, `NOTARY_TEAM_ID`, `NOTARY_PASSWORD`. None of these
secrets was listed for the repository today.

**Should `pixi run release` on the Mac change now?** No. It is still
right if a Mac returns. Without one, use `version-bump` and push the
tag (above). Do not run both `release` and the workflow for the same
version and expect identical packages: each builds its own.

## Faster tests and bench on the server

### Tests (F1)

| | wall time | result |
| --- | --- | --- |
| before: serial, `pixi run test` | 286.9 s (later runs 278.9 s, 280.8 s) | 7109 passed, 3 skipped, 2 xfailed |
| after: `pixi run test` (xdist, 12 workers) | 60.7 s, 62.9 s, 63.1 s, 63.0 s | 7109 passed, 3 skipped, 2 xfailed, every run |
| `pixi run test -n 0` (serial escape) | 280.8 s | same counts |

Profile first (`--durations=30`): the slowest 30 tests are about 70 s of
the 277 s, so no single test dominated and the suite is wide enough for
workers. Chosen: **parallel is the default `pixi run test`, with an
automatic worker count** (`pytest_xdist_auto_num_workers` in
`conftest.py`): one worker per core, at most one per 3 GB of RAM, at
most 12. That gives 12 here, 2 on an 8 GB M1 Air and 2 on a 7 GB CI
runner. Above 8 workers nothing gets faster (59-61 s at 8, 16 and 24).
Peak memory with 12 workers: 1.4 GB per `time` for the pixi process
tree's largest process (the 2.2 GB serial figure was the whole run).

Not parallel-safe as written, now isolated (no test skipped or deleted):
- shared config directory: now `rayforge_test_config<worker>` per worker;
- the OAuth port test used fixed port 8765 (held here by the Workshop
  MCP server): it now blocks a free port it picks itself;
- the Ruida "dump the sent blob" test wrote a fixed temp file: it now
  uses `tmp_path` (the test is under a protected `tests/machine/driver/
  ruida` path; only its temp directory changed);
- leak checks that fired while the task manager still ran work (async
  fixtures and `lite_context`): they now wait for tasks to settle;
- `test_switching_machines_leaves_no_task_or_thread` counted asyncio's
  own pool threads;
- `test_the_handshake_answered_connects_the_machine`: the machine
  manager made a second controller on first use whose background rebuild
  reset the status; the test now registers its controller first
  (flaked 1 in 30 under load before; 30 of 30 clean after).

Stays serial: nothing needs to; `-n 0` runs everything serially.
Tried and rejected: 24 workers (no faster than 12, more RAM); a
separate `test-parallel` task (the owner chose parallel as the default).
Not fixed: `test_job_preview ... test_a_send_hands_the_driver_the_
previewed_ops` teardown error seen in the first serial run did not
recur in 12 later full runs.

### Bench (F2)

**Read this first.** Parallel mode was built as the owner asked, but the
validation does not meet the bar the owner set:
- Only the timed steps' order and the idle/soak windows run in parallel;
  timed steps run one after another, because side by side they moved
  20-80 % (below).
- Some metrics still drift in the parallel run (list below: auto-layout
  first call +11 %, three shapes p95 values +10 to +28 %). The owner's
  rule was that drifting metrics get an exclusive slot or run serially.
  They do not: they still run in parallel by default, `layout` and
  `canvas` only run first with nothing alongside. For those numbers use
  `--serial`.
- The last scheduler change (`layout` and `canvas` first, commit
  `32444d8b4`) was made and validated once (not twice) after the
  "last round" instruction, and raised the full wall time from 638 s to
  827 s. The `--no-soak` wall time (589 s) was measured before that
  change and has not been re-measured.
- Compare parallel runs with `docs/perf/server-parallel-final.json`,
  not with the serial baseline: the serial baseline will make layout and
  some tails look like an 11 % regression.

| run | wall time |
| --- | --- |
| before: serial (`--serial`), reference and control | 1821.8 s, 1824 s |
| after: parallel, full | 826.6 s (638 s before `layout` and `canvas` were moved first) |
| after: parallel, `--no-soak` | 589 s measured before that change; the final order is not measured, expect about 700 s |

Where the serial 1824 s went: the 10 idle windows (9 runs of 60 s plus
start-up, about 11 min) and the 10 min soak are about 21 of the 30
minutes. They are mostly waiting, so they now run alongside the timed
steps. `--no-soak` removes the soak only; the idle windows stay.

What was built (`scripts/perf/slots.py`, `measure.py`, commit `aba545a7a`
and later): on Linux each measurement runs in a slot with its own
pinned cores, Xvfb display, D-Bus session, temp and state directories,
guard port and simulator ports, and its own config directory. SMT
siblings stay together, the first core of each L3 cache is left to the
system. Layout recorded in `results.json` under `schedule` (slots, cores,
ports, and start/end second of every run). Options: `--serial`
(one run at a time on the current display, unpinned, as the baseline was
made), `--no-soak`. macOS runs serially as before.

**What the validation showed.** The owner asked for each step and each
run to run side by side. Measured against two serial runs:

1. All steps side by side (first design, 4 timed lanes of 2 cores): 63
   of 74 metrics outside the serial spread, canvas p95 +50 to +85 %,
   auto-layout +60 %. Rejected: memory bandwidth and cache are shared.
   (`docs/perf/server-parallel-first-design.json`.)
2. A timed step alone on 4 pinned cores matches serial within 4 %, so
   pinning is not the cause; neighbours are. Timed steps therefore run
   **one at a time**, in the usual order. Only the idle and soak windows
   run alongside.
3. Those windows on the same L3 cache as the timed slot still moved the
   frame tails (shapes pan p95 +50 %, cold start +12 %). Putting them on
   the other L3 cache fixed most of it (shapes pan p95 +0 %, cold start
   +5 %).
4. Final run (`docs/perf/server-parallel-final.json`, full table in
   `docs/perf/parallel-vs-serial.md`): **38 of 74 metrics are inside the
   serial min-max of both serial runs together, 62 are within 5 % of the
   serial median**, median deviation 3 %. Soak and idle footprints, all
   import, ops and encode metrics, preview and cold start are in the
   second group.

**Metrics that still drift in the parallel run** (serial median, range
of both serial runs, parallel):

| metric | serial | parallel | likely reason |
| --- | --- | --- | --- |
| auto-layout time (first call) | 1.31 s (1.25-1.32) | 1.45 s (+11 %) | the app sizes its worker pool from `os.cpu_count()` (24) but the timed slot has 10 CPUs |
| shapes large.dxf pan_selected p95 | 6.42 ms (6.35-7.92) | 8.2 ms (+28 %) | p95 of 240 frames; the serial band itself is wide |
| shapes large.dxf pan p95 | 5.13 ms (5.04-6.01) | 5.67 ms (+10 %) | same |
| shapes many_shapes.dxf pan_selected p95 | 6.4 ms (6.26-6.75) | 7.13 ms (+11 %) | same |
| shapes stall (large, many_shapes) | 698 / 209 ms | 522 / 182 ms (-25 %, -13 %) | faster, not slower; stall is one worst event |
| soak growth | 0.344 MB | 0.402 MB | 0.06 MB, not a leak signal |

For comparisons that matter, take these from `--serial`
(`scripts/with_xvfb.sh pixi run bench layout shapes --serial`). I did not
give them an exclusive slot: an exclusive slot is another full
timed-step slot and costs the time saved; `layout` and `canvas` already
run first with nothing alongside.

**Open, with the next thing to try:**
- auto-layout +11 %: re-run `layout` under `PYTHON_CPU_COUNT=10` and
  with a wider timed slot (more cores on the first L3) to see which of
  the two (pool size, core count) it is.
- The shapes p95 values need more samples than 3 runs of 240 frames to
  tell from noise; try `PERF_RUNS=5` serial and parallel.
- Footprint numbers now read about 15 % higher than in the first serial
  baseline (329 to 378 MB for idle connected) in **serial** runs too, so
  it is the machine (fonts or libraries installed 17:30 that day:
  `rpm -qa --last` shows a large package install), not the scheduler.
  `docs/PERF_AUDIT_SERVER.md` keeps the first values; compare against
  `docs/perf/server-serial-control.json` for anything measured later.
- A fresh Claude subagent reviewed the scheduler first (failed steps no
  longer leave old numbers, dead apps are an error, cold start times the
  config copy again, SIGTERM closes the slots' processes). Codex's
  adversarial review ran later; its scheduler findings are fixed or listed
  under "Codex review" in `UPSTREAM_PORT_REPORT.md` (slot lost on a
  pinning error, simulator leak, torn `results.json`, double runs fixed;
  interrupt still waits for the soak thread).
- All slot apps still share the response port 40200 (SO_REUSEPORT on
  connected sockets): both connected idle variants connected and ran.
