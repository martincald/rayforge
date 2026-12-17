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
