# SwiftCut 0.4.0 release report (2026-12-19)

## Read this first

- **Built and green.** SwiftCut 0.4.0, unsigned, from the tag `v0.4.0` on
  `30ccfbf8b`. The tag build:
  https://github.com/martincald/rayforge/actions/runs/50535679014
  (tests, build, bundle check, install check, artifacts: all passed).
- **The files:**

  | File | Bytes | SHA-256 |
  |---|---|---|
  | `SwiftCut-0.4.0.pkg` | 164,176,075 | `7f29dcd69cb0377302222eef9abcd804f943ccf0ff0d453c35a1f03687de1911` |
  | `SwiftCut-0.4.0.dmg` | 201,022,228 | `a3dcc7dcfd39f0d1fd00432a5913e07b849917f3421dcd14907b5874c9bd6b75` |

  - On GitHub: the run's artifacts `SwiftCut-0.4.0-pkg` (the PKG and
    `SHA256SUMS`, a 163,030,420-byte zip) and `SwiftCut-0.4.0-dmg` (a
    180,977,972-byte zip). GitHub deletes them on 2027-03-19.
  - On the server: `~/projects/swiftcut/dist-release/0.4.0/` (untracked),
    checked against `SHA256SUMS` after the copy.
- **Bundle checks passed, on the runner and again here:**
  - the version is 0.4.0, build 4609, in the PKG receipt, in the app's
    `Info.plist` and in the DMG's app;
  - ruida-pa, pytest and the rest of the test packages are not in the
    bundle, neither as files nor as modules;
  - `test_pkg.sh` installed it as root (over 0.3.0, over itself, refused
    under 1.0.0, rollback build): "All checks passed."
- **Build attempts: 3 of 5.** One red dry run, one green dry run, then the
  green tag build.
- **The red dry run** showed six test failures on macOS:
  - two were problems of the test environment (memory units, `/proc`);
  - one was a real timing bug in a helper that only tests call.
  - All three were fixed, and none was skipped. Nothing in the app failed
    on the Mac. Details under Build attempts.
- **The tag was pushed once**, after the green dry run, on exactly the
  commit that passed. Before that it was re-created locally twice; it was
  never on origin until then. It never moves: a fix from now on is 0.4.1.
- **Scheduled workflows on `main`:** disabling `pixi-dependabot.yml` and
  `stale.yml` was refused (HTTP 404, "not found on the default branch").
  GitHub does not list them as workflows, and neither has run. They were
  left alone.
- **The repository is public** (a fork of `rayforge-org/rayforge`).
  Nothing was removed for size. No Git LFS.
- **Still for the owner:** install it on a lab Mac and run the first five
  Mac checks before it goes to Tech. It is unsigned, so Santa must allow
  it as before. Nobody has launched this build on a Mac yet; the runner
  only installed it.

## What was pushed

Fast-forward only, no force, every ref named.

| Branch | Origin before | Origin now |
|---|---|---|
| `fix/ruida-driver` | `5db1e301e` | the final head: commit 13 below |
| `server/linux-setup` | (new) | `9fa03b26e` |
| `feat/upstream-ports` | (new) | `d38a20a2e` |
| `perf/many-shapes` | (new) | `08e94f18d` |
| `fix/ui-polish` | (new) | `ec97040a3` |
| `fix/smooth-and-lean` | (new) | `2b2ed9555` |

The commits on `fix/ruida-driver` above the release head `2b2ed9555`
(final code head `8d99cbfa4` plus documentation):

1. `baef989ad` ci(mac): one tag-triggered Mac build, with tests and the
   install check
2. `f047e4850` ci(website): skip SwiftCut's v* release tags
3. `9b874db71` docs(release): this report, STATUS.md, a pointer in
   SERVER_SETUP_REPORT.md
4. `c71cfa323` chore(release): v0.4.0 (VERSION and CHANGELOG.md)
5. `bb729498e` docs(release): safer owner steps, the Linux bundle probe,
   saved results (dry run 1 built this)
6. `6c1ac9c8f` test(render): read ru_maxrss in bytes on macOS
7. `f52666567` test(link): count open descriptors in /dev/fd on macOS
8. `ba1fda216` fix(tasker): wait_until_settled times out by the clock
9. `fcb196e19` ci(mac): a dry run builds after a test failure and still
   ends red
10. `8796470ab` test: the macOS-fixed checks print what they measured
11. `30ccfbf8b` docs(release): interim state while the dry run runs.
    **Tagged `v0.4.0`**; dry run 2 and the tag build built this.
12. `f725537db` docs(release): this final report, STATUS.md and the saved
    Mac results. Docs only, above the tag.
13. docs(release): five corrections to this report and STATUS.md. Docs
    only.

Tags on origin: `v0.1.0`, and `v0.4.0` (annotated "SwiftCut 0.4.0", tag
object `9de528e1c`, on `30ccfbf8b`). `main` is untouched (`c52fcbc16`).

Two pushes failed with "HTTP 401" in the middle of a large upload: the
first push of all six branches at once, and `fix/ui-polish` alone, which
carries most of the playtest clips. Authentication itself worked: a dry run
push passed and the account has admin rights. Pushing one branch at a time,
with `git -c http.postBuffer=524288000 push` for the large ones, went
through. No git configuration was changed.

## Pre-flight

**Working trees.**

- The release worktree `~/projects/.worktrees/swiftcut/release-0.4.0`
  (new, on `fix/ruida-driver`) and `perf-shapes` are clean.
- The main clone `~/projects/swiftcut` (on `feat/upstream-ports`) has a
  modified STATUS.md and three untracked report copies. None of it was
  committed, because all of it is already committed in a newer form:
  - its STATUS.md edit is an older draft of the STATUS.md committed on
    `fix/smooth-and-lean`;
  - `SMOOTH_AND_LEAN_REPORT.md` and `UI_POLISH_REPORT.md` are
    byte-identical to the committed files;
  - `PERF_MANY_SHAPES_REPORT.md` is a 174-line early draft of the
    350-line committed report.
- A commit on `feat/upstream-ports` would also have split the stack, which
  is linear: `server/linux-setup` -> `feat/upstream-ports` ->
  `perf/many-shapes` -> `fix/ui-polish` -> `fix/smooth-and-lean`.
- After the release, as asked, the release STATUS.md was copied over the
  main clone's STATUS.md. That replaced its stale uncommitted edit: the
  2026-12-17 wording of the many-shapes paragraph, which later commits
  rewrote. The file now shows as modified there, because the clone is on
  `feat/upstream-ports`.
- Also untracked there now: `RELEASE_0.4.0_REPORT.md` (a copy of this
  file) and `dist-release/0.4.0/` (the PKG, the DMG and `SHA256SUMS`).

**Tests on Linux.**

- `pixi run test`: 7895 passed, 12 skipped, 5 xfailed, exit 0, on
  `baef989ad`, on the tree of the version commit and on `c71cfa323`
  itself. These numbers match the final head in the smooth-and-lean report.
- On the tagged commit `30ccfbf8b`: 7896 passed, 12 skipped, 5 xfailed.
  The extra test is the new tasker test.
- UI files, on `baef989ad`, and again on the tagged code `30ccfbf8b`
  after the tasker fix: the `lite_context` fixture's teardown calls it,
  and UI tests use that fixture and the `machine` fixtures built on it.
  Both runs gave the same results:
  - Every `tests/ui_gtk` file ran alone on its own Xvfb display, 6 at a
    time. Then `perf/test_memory_gates.py` ran alone with the report's
    command (`-m "ui or not ui" -n 0 -rxX`).
  - 130 files green.
  - 20 files have no test marked `ui`, so `uitest` selects nothing (exit
    5). Their 460 tests pass with `-m "ui or not ui"`.
  - All 570 tests in `tests/ui_gtk` that are not marked `ui` pass
    (`uitest tests/ui_gtk -m "not ui"`). Neither `test` nor `uitest`
    runs them.
  - `test_memory_gates.py`, alone: 2 passed, 3 xfailed. These are the
    documented gate misses: File > New 1.25× and 1.77×, and +46 MB from
    document to document.
  - `canvas/test_view_tiles.py`: 1 xfailed, the documented text-in-tiles
    defect.
  - No red file.
- `test_about_dialog.py` on the 0.4.0 tree: 7 passed.
- Summaries: `docs/release/0.4.0/` (`suite.txt`, `ui-results.tsv`,
  `ui-results-30ccfbf8b.tsv`, `ui-extra.txt`).

**Tests on the Mac** (the dry run 2 and tag builds, `macos-26` arm64):
7895 passed, 11 skipped, 5 xfailed.

- The xfails are the same five as on Linux.
- Skipped on both: 7 hostile `.ryp` files, which are opened as projects
  and so have no importer, and a dangling link and a folder ("not a
  file").
- Skipped only on the Mac: one test that reads `/proc` and one that is
  about glibc's malloc. Skipped only on Linux: one test of the macOS
  config paths.
- Linux also counts two sketcher test files as one skip each ("DISPLAY
  not set"). Every test in them is marked `ui`. The Mac collects them and
  deselects them all, so they count as nothing there. That is why the
  totals differ by 2.
- The per-file counts of the tests that ran are identical on the two
  platforms.

**Size.**

- 388 commits and 1,473 new blobs, 62.9 MB uncompressed.
- The largest file is 1.87 MB
  (`docs/screens/ui-polish/playtest/session-02/session-02-import.mp4`).
- No file over 50 MB. The 13 clips come to 9.3 MB and the 236 PNGs to
  27 MB.
- The release commits after that are text only.

**Secrets.**

- Searched every version of all 1,224 text files in the 388 commits, not
  only the final diff, plus all commit messages.
- No GitHub, AWS, OpenAI-style, Slack or Google tokens, no private keys,
  no password or key assignments, no gmail address. The owner's personal
  email appears nowhere.
- All commits carry one author and committer identity (name "Martin", the
  school work address). It is already on 169 commits on origin. The
  address appears in no file content of the range.
- Disclosure: the first pushed version of this report (`9b874db71`) quoted
  that work address once in its text. It is reworded here, but the old text
  stays in the branch history. The address was already public in commit
  metadata.
- Images and clips: no paths or emails in their embedded strings.
- The file chooser and About screenshots were looked at by eye. They show
  test fixtures, scratch and worktree paths, and the lab machine names
  ilab-614 and ilab-626, which are already public in `docs/profiles/`.
- `192.168.1.100` is the app's default UDP host, quoted in a playtest
  finding.

**`/home/dev` paths.** 2,139 added lines contain one. Origin had none
before.

- Almost all are in stack traces of the monkey's hang logs and in bench
  JSON under `docs/perf/`, pointing into
  `~/projects/.worktrees/swiftcut/`.
- Also 8 to `~/projects/swiftcut/.pixi`, one to `~/.pixi/bin` and one to
  a Codex plugin cache.
- They show the account name `dev` and the folder layout, and nothing
  else. Judged safe and kept: the reports cite these files.
- The release evidence files in `docs/release/0.4.0/` have none.

## Version

- `scripts/version.py bump` only steps one level (`minor` gives 0.3.0), so
  VERSION was written as 0.4.0 directly.
- It was committed with CHANGELOG.md under bump's subject,
  `chore(release): v0.4.0` (`c71cfa323`). VERSION stays 0.4.0 in every
  commit above it. Those commits are docs, three test fixes, one CI change
  and the tasker fix.
- The tag `v0.4.0` is annotated "SwiftCut 0.4.0", as bump makes it, on
  `30ccfbf8b`, the head whose dry run was green. The tag build is exactly
  the commit that passed.
  - Before its one push it was re-created locally on `bb729498e` and then
    on `30ccfbf8b`. It was never on origin before that push, so neither
    counts as retagging.
- There is no v0.2.0 or v0.3.0 tag.
- `version.py check` prints 0.4.0. The build checked it again on the Mac:
  `mac_build.sh` refuses a VERSION tagged on another commit.
- The CHANGELOG entry is written for students and Tech:
  - **Added:** Illustrator `.ai` (PDF-compatible) and the other new
    formats (SVGZ, HPGL, GIF, TIFF, WebP, SVG with a DOCTYPE), copies keep
    their groups, the layer chips, crash recovery.
  - **Changed:** much faster with many shapes, far less memory, faster
    USB reconnect.
  - **Fixed:** sturdier with damaged files.
  - **Known issues:**
    - the four asked for: a held arrow key, File > New memory, hidden
      layers still cut (with the step-switch workaround), a job past the
      bed only warns;
    - `.eps`, `.ps` and old `.ai` cannot be opened;
    - nothing tried on a Mac yet, and no real Illustrator file yet;
    - unsigned, so Santa must allow it.
- Claims were checked against the reports. Linux-only numbers are
  labelled as such, and nothing marked missed is claimed. The
  hidden-layer workaround was checked in code: the step's switch sets
  `step.visible`, which the job builder skips.
- The changelog does not mention the tasker fix. It changes nothing a user
  sees: the app never calls that function.

## Workflow changes

**`release-pkg.yml` is the one tag-triggered Mac build.**

- **Why this file, not `build-mac.yml`:** GitHub already knows this file
  (it ran on v0.1.0), so it can be started by hand on a branch for a dry
  run. `build-mac.yml` had never run.
- **Triggers:** `v*` tags and `workflow_dispatch`.
- **One job on `macos-26`**, so a run waits for one arm64 runner. In
  October both arm64 jobs were cancelled: "The job was not acquired by
  Runner of type hosted", a GitHub capacity notice. This time a runner
  started each job within seconds.
- **Steps, in order:**
  1. Checkout (full history and tags).
  2. setup-pixi v0.11.3 with pixi 0.87.0, `locked`. The old 0.68.1 pin
     may not read the `version: 7` lock.
  3. Compile the translations.
  4. `pixi run test -rsx`, which also prints the skip and xfail reasons.
  5. Signing import (only with secrets; none exist).
  6. `pixi run build-pkg`.
  7. Bundle check:
     - `CFBundleShortVersionString` must equal VERSION;
     - no test-only package (ruida-pa, pytest and the rest of the test
       feature) as a file in the `.app`;
     - none as a module in PyInstaller's PYZ table of contents, which must
       list `swiftcut` itself so the check cannot pass empty.
  8. SHA256SUMS.
  9. Artifacts `SwiftCut-<version>-pkg` (PKG and SHA256SUMS) and
     `SwiftCut-<version>-dmg`. They are uploaded before the install check,
     so a package that fails that check can still be looked at. The run is
     red either way.
  10. `sudo bash scripts/test_pkg.sh dist/SwiftCut-<version>.pkg unsigned`.
      This is safe on a runner: the VM is thrown away, and the script puts
      back what it changes.
  11. On a dry run only: fail the run if the tests failed.
- **Dry runs** (`workflow_dispatch`) carry on to build, check, upload and
  install after a test failure (`continue-on-error` on the test step for
  dispatch only). One run then shows every problem, and the last step
  still turns it red. A tag run stops at the tests, as before. This was
  added after dry run 1, whose test failure skipped the build.
- **Removed:** the GitHub Release step and `contents: write`. Artifacts
  only, as asked; the repository is public.
- **Predicted on Linux, then confirmed on the Mac:**
  - Before any run, the spec's Analysis and PYZ ran here with the same
    PyInstaller: 1914 modules, `swiftcut` present, no test-only module
    (`docs/release/0.4.0/pyz-probe.txt`).
  - The Mac build has 1985 modules, also with no test-only one.

**`build-mac.yml`:** manual trigger only.

**`lint-test`, `build-macos-universal`, `publish-to-pypi`, `build-exe` and
`website`:** `"!v*"` added under their tag triggers.

- `publish-to-pypi` calls `lint-test` with no repository guard.
- On v0.1.0, lint-test, the Windows build, the universal Mac build and
  the wheel failed, and the website built for nothing.
- On `v0.4.0` none of them started.
- Upstream's own tags (1.x, no `v`) are unchanged.

**Left alone:** `publish-deb` and `publish-to-snap-store`. Both started on
the `v0.4.0` tag, as on v0.1.0, and skipped every job: their jobs run
only in the upstream repository. Nothing was built or published.

**actionlint (with shellcheck):** 0 findings in `release-pkg` (after the
dry-run change too), `build-mac` and `lint-test`. `website.yml` has one
shellcheck info (SC2086) that was there before the change.

## Build attempts

Before the owner re-enabled workflows, three dispatches were refused with
HTTP 422 "Actions has been disabled for this repository". No run was
created, so they do not count as attempts.

| # | Run | Commit | Result |
|---|---|---|---|
| 1 | dry run, [50531380877](https://github.com/martincald/rayforge/actions/runs/50531380877) | `bb729498e` | **Failure.** 7888 passed, 6 failed (below). The build steps were skipped. |
| 2 | dry run, [50533913409](https://github.com/martincald/rayforge/actions/runs/50533913409) | `30ccfbf8b` | **Success.** 7895 passed, 11 skipped, 5 xfailed. Build, bundle check, upload and install check passed. |
| 3 | tag `v0.4.0`, [50535679014](https://github.com/martincald/rayforge/actions/runs/50535679014) | `30ccfbf8b` | **Success**, the same results. 15 minutes. These are the release files. |

The dry run 2 files have other hashes (PKG `cc199656…ea2d1`): every build
stamps its own times. Only the tag build's files are the release.

**The six failures of dry run 1, and what was done.** All six were
macOS-only.

1. **`test_a_region_of_a_huge_render_does_not_make_it_whole`, four cases
   (pdf, png, procedural, svg): the test environment.**
   - `ru_maxrss` is in bytes on macOS and in kilobytes on Linux. The test
     divided by 1024 and called the result megabytes, so the Mac reported
     "66464 MB for one tile".
   - In real megabytes the Mac's numbers were 65, 0.8, 0.2 and 15, under
     the 150 MB limit and in line with Linux's 76, 3, 4 and 17.
   - Fixed in `6c1ac9c8f`, with the same limit.
   - The whole-render control had passed on the Mac only because of the
     wrong unit. It measures about 820 MB on Linux and passes on the Mac
     with the right unit.
2. **`test_a_reconnect_storm_leaves_no_leaked_sockets_or_tasks`: the test
   environment.**
   - It counted open descriptors in `/proc/self/fd`, which macOS does not
     have. It now uses `/dev/fd` there (`f52666567`).
   - Its body had never run on macOS. It now passes within its limit: at
     most 4 more open descriptors and 4 more tasks after 25 reconnects.
   - The Ruida driver it exercises (a protected path) was not touched.
3. **`test_wait_until_settled_timeout`: a real bug, though not one in the
   app.**
   - `TaskManager.wait_until_settled` counted its timeout as the sum of the
     10 ms waits it asked for, not as elapsed time. On the slower Mac
     runner a 0.5 s wait outlived a 2 s task and said "settled".
   - Only tests call this function. The screenshot scripts use
     `DocEditor.wait_until_settled_sync`, and the app never calls either.
   - Fixed in `ba1fda216` by waiting until a monotonic deadline (6 lines
     in, 5 out).
     A new test with slow polls reproduced the Mac failure on Linux before
     the fix and passes after it.
   - **Codex adversarial review** (required for concurrency changes): no
     blocking regression. Two limitations that predate this commit remain,
     and were left as they are:
     - a task that ends while the waiting thread is descheduled past the
       deadline can still give "settled";
     - the signal receiver stays connected if `has_tasks()` raises.
   - Codex flagged five machine tests with 2 s waits as possible new
     flakes on the Mac. They pass the function to `asyncio.to_thread`,
     which is why my own search missed them. All five passed in dry run 2
     and in the tag build.

**Checked again on this server**, on the downloaded tag artifacts:

- Both files match `SHA256SUMS`.
- The PKG, unpacked with 7z:
  - identifier `org.ilab.SwiftCut`, version 0.4.0, installs to
    `/Applications`, not relocatable;
  - arm64 only, macOS 12.0 or newer, no downgrade;
  - the app's `Info.plist` says 0.4.0, build 4609, minimum macOS 12.0;
  - the executable is Mach-O arm64.
- Modules, listed with PyInstaller's archive viewer: 1985 in the archive,
  571 of them `swiftcut`.
  - No `ruida_pa`, pytest or other test-only module.
  - As a positive control, `pluggy` (a runtime dependency) is found.
  - The app's own Ruida driver is there (12 modules).
- libvips, libtiff and libwebp are in the bundle, for the new image
  formats.
- The DMG (APFS) holds the same app, 0.4.0 build 4609.
- Details: `docs/release/0.4.0/mac-runs.txt` (all three runs, the test
  summary, the bundle check, `test_pkg.sh`'s output) and
  `docs/release/0.4.0/pkg-unpacked.txt`.

## NEEDS-OWNER, in this order

1. **Install the PKG on a lab Mac** and run the first five Mac checks of
   `SMOOTH_AND_LEAN_REPORT.md` before sending it to Tech for Company
   Portal. The PKG is in `~/projects/swiftcut/dist-release/0.4.0/`, or in
   the tag run's artifacts. The checks:
   1. memory on the 8 GB M1 Air at 3000 and 10000 shapes;
   2. File > New after that;
   3. memory pressure;
   4. an hour-long session;
   5. drag feel at 3000 shapes.

   The app is unsigned, so Santa must allow it as before.
   - `test_pkg.sh` on the runner: installed from the PKG, the app is not
     quarantined, so Gatekeeper does not prompt at launch.
   - `spctl` (Gatekeeper's assessment) rejects it, as expected for an
     unsigned app.
   - The runner has no Santa, so the Santa rule was not tested.
   - This build has not been launched anywhere yet.
2. **Also on that Mac, from the earlier reports:**
   - a real `.ai` from the lab's Illustrator (UPSTREAM_PORT_REPORT,
     check 1);
   - GIF, TIFF and WebP import in the `.app`;
   - the time to reconnect after plugging in the USB cable.
3. **For Tech:**
   - the PKG installs on Apple Silicon only, on macOS 12 or newer, to
     `/Applications`;
   - the bundle id stays `org.ilab.SwiftCut`;
   - it refuses to replace a newer SwiftCut;
   - check it against the PKG's SHA-256 above before uploading it to
     Company Portal.
4. **Keep a copy off the server** if one is wanted: GitHub deletes the
   artifacts on 2027-03-19.
5. **`pixi-dependabot.yml` and `stale.yml`:** GitHub refused to disable
   them because it does not list them. Neither has run. If either starts
   running on `main`, disable it on the Actions tab.
6. **A fix from now on is 0.4.1**, never a moved `v0.4.0`:
   1. bump and commit VERSION on `fix/ruida-driver`;
   2. dry-run it with
      `gh workflow run release-pkg.yml -R martincald/rayforge --ref fix/ruida-driver`;
   3. push `v0.4.1` once it is green.

## Not done here

- No laser or network device was contacted.
- No feature or performance work. The one change to shipped code is the
  small tasker fix above, in a function only tests call.
- No GitHub Release (the workflow only uploads artifacts).
- The app was installed on a Mac runner but not launched; no Mac check of
  the smooth-and-lean list was done.
