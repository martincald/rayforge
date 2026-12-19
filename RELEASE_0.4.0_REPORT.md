# SwiftCut 0.4.0 release report (2026-12-19)

> **Interim: the dry run is under way.** The owner re-enabled workflows.
> Attempt 1, a dry run on `bb729498e`, failed on six macOS-only test
> failures. Their fixes are the commits above it on `fix/ruida-driver`.
> The local tag `v0.4.0` was never pushed; it is re-created on the final
> green head before it is pushed once. The sections below still
> describe the state before workflows were re-enabled, and are
> rewritten when the release ends.

## Read this first

- **Pushed:** `fix/ruida-driver` (fast-forward) and the five work branches.
  `main` is untouched (`c52fcbc16`).
- **Versioned:** VERSION is 0.4.0, with a CHANGELOG entry, in one commit,
  `c71cfa323` (`chore(release): v0.4.0`). The commits above it (docs,
  then the macOS dry-run fixes) keep VERSION 0.4.0.
- **Not built.** GitHub has switched off workflows on this fork. The
  repository's Actions page says: "Workflows are not currently being run on
  this fork due to the scale of GitHub Actions usage. A repository
  maintainer can choose to re-enable these." Only the owner can turn them
  back on, with the button on that page. Every attempt to start a build was
  refused before a run existed, so there is no PKG, no DMG, no hash and no
  run URL.
- **The tag `v0.4.0` exists on this server only, on purpose.** A tag pushed
  while workflows are off builds nothing. GitHub does not replay the tag
  event later, and a pushed tag must never move. The commands to finish
  are under NEEDS-OWNER, in order.
- **Build attempts used: 0 of 5.** No run started.
- **The repository is public** (a fork of `rayforge-org/rayforge`).
- **Nothing was removed for size.** No Git LFS.

## What was pushed

Fast-forward only, no force, every ref named, no tags.

| Branch | Origin before | Origin now |
|---|---|---|
| `fix/ruida-driver` | `5db1e301e` | the head: commit 5 below |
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
5. `bb729498e` docs(release): safer owner steps, the Linux bundle probe
   and the saved results (`docs/release/0.4.0/`).
6. The macOS dry-run fixes, under Build attempts.

Tags on origin: `v0.1.0` only, as before.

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

**Tests.**

- `pixi run test`: 7895 passed, 12 skipped, 5 xfailed, exit 0. It ran
  three times with the same result: on `baef989ad`, on the tree of the
  version commit before committing it, and on `c71cfa323` itself. The
  numbers are the same as the smooth-and-lean report's final head. The
  summaries are in `docs/release/0.4.0/`.
- UI files, on `baef989ad` (no code changed after it):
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

**Size.**

- 388 commits and 1,473 new blobs, 62.9 MB uncompressed.
- The largest file is 1.87 MB
  (`docs/screens/ui-polish/playtest/session-02/session-02-import.mp4`).
- No file over 50 MB. The 13 clips come to 9.3 MB and the 236 PNGs to
  27 MB.

**Secrets.**

- Searched every version of all 1,224 text files in the 388 commits, not
  only the final diff, plus all commit messages.
- No GitHub, AWS, OpenAI-style, Slack or Google tokens, no private keys,
  no password or key assignments, no gmail address. The owner's personal
  email appears nowhere.
- All 388 commits carry one author and committer identity (name "Martin",
  the school work address). It is already on 169 commits on origin. The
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

## Version

- `scripts/version.py bump` only steps one level (`minor` gives 0.3.0), so
  VERSION was written as 0.4.0 directly.
- It was committed with CHANGELOG.md under bump's subject,
  `chore(release): v0.4.0` (`c71cfa323`).
- The tag `v0.4.0` is annotated "SwiftCut 0.4.0", as bump makes it. It
  goes on the head whose dry run is green, so the tag build is exactly
  the commit that passed.
- There is no v0.2.0 or v0.3.0 tag.
- `version.py check` prints 0.4.0.
- The CHANGELOG entry is written for students and Tech:
  - **Added:** Illustrator `.ai` (PDF-compatible) and the other new
    formats (SVGZ, HPGL, GIF, TIFF, WebP, SVG with a DOCTYPE), copies keep
    their groups, the layer chips, crash recovery.
  - **Changed:** much faster with many shapes, far less memory, faster
    USB reconnect.
  - **Fixed:** sturdier with damaged files.
  - **Known issues:** the four asked for (held arrow key, File > New
    memory, hidden layers still cut with the step-switch workaround, a
    job past the bed only warns), plus `.eps`/`.ps`/old `.ai`, nothing
    tried on a Mac and no real Illustrator file yet, and unsigned (Santa).
- Claims were checked against the reports. Linux-only numbers are
  labelled as such, and nothing marked missed is claimed. The
  hidden-layer workaround was checked in code: the step's switch sets
  `step.visible`, which the job builder skips.

## Workflow changes

**`release-pkg.yml` is the one tag-triggered Mac build.**

- **Why this file, not `build-mac.yml`:** GitHub already knows this file
  (it ran on v0.1.0), so it can be started by hand on a branch for a dry
  run. `build-mac.yml` had never run.
- **Triggers:** `v*` tags and `workflow_dispatch`.
- **One job on `macos-26`**, so a run waits for one arm64 runner. In
  October both arm64 jobs were cancelled: "The job was not acquired by
  Runner of type hosted", a GitHub capacity notice.
- **Steps, in order:**
  1. Checkout (full history and tags).
  2. setup-pixi v0.11.3 with pixi 0.87.0, `locked`. The old 0.68.1 pin
     may not read the `version: 7` lock.
  3. Compile the translations.
  4. `pixi run test`.
  5. Signing import (only with secrets; none exist).
  6. `pixi run build-pkg`.
  7. Bundle check:
     - `CFBundleShortVersionString` must equal VERSION;
     - no test-only package (ruida-pa, pytest and the rest of the test
       feature) as a file in the `.app`;
     - none as a module in PyInstaller's PYZ table of contents, which must
       list `swiftcut` itself so the check cannot pass empty.
  8. `sudo bash scripts/test_pkg.sh dist/SwiftCut-<version>.pkg unsigned`.
     This is safe on a runner: the VM is thrown away, and the script puts
     back what it changes.
  9. SHA256SUMS.
  10. Artifacts `SwiftCut-<version>-pkg` (PKG and SHA256SUMS) and
      `SwiftCut-<version>-dmg`.
- **Removed:** the GitHub Release step and `contents: write`. Artifacts
  only, as asked; the repository is public.
- **Checked:** the PYZ table-of-contents format with PyInstaller 6.22.3
  (the build's pin) on this server.
- **Predicted on Linux:** the spec's Analysis and PYZ ran here with the
  same PyInstaller, on the pixi interpreter, which has the test feature
  installed as on the runner. The spec's entry script, hidden imports,
  hooks and excludes were used, with only the libvips path changed for
  Linux.
  - Result: 1914 modules, `swiftcut` present, no test-only module.
  - `pluggy` is in it, but it is a runtime dependency (the addon
    manager), not test-only.
  - So the bundle check should pass on the Mac. The Mac's own package
    set (PyObjC and others) is not covered by this probe.
  - Details: `docs/release/0.4.0/pyz-probe.txt`.

**`build-mac.yml`:** manual trigger only.

**`lint-test`, `build-macos-universal`, `publish-to-pypi`, `build-exe` and
`website`:** `"!v*"` added under their tag triggers.

- `publish-to-pypi` calls `lint-test` with no repository guard.
- On v0.1.0, lint-test, the Windows build, the universal Mac build and
  the wheel failed, and the website built for nothing.
- Upstream's own tags (1.x, no `v`) are unchanged.

**Left alone:** `publish-deb`, `publish-to-snap-store` (guarded to the
upstream repository; skipped on v0.1.0).

**actionlint (with shellcheck):** 0 findings in `release-pkg`, `build-mac`
and `lint-test`. `website.yml` has one shellcheck info (SC2086) that was
there before the change.

## Build attempts

| # | What | Result |
|---|---|---|
| 1 | `gh workflow run release-pkg.yml --ref fix/ruida-driver` (dry run on `baef989ad`, VERSION still 0.2.0) | Refused: HTTP 422 "Actions has been disabled for this repository". No run created. |
| - | Diagnostic: `gh workflow run website.yml --ref main` (its deploy steps run only in the upstream repository) | The same 422: workflows are off for the whole repository, not only off the default branch. No run created. |
| - | The same dispatch of `release-pkg.yml` after `c71cfa323` was pushed | The same 422. No run created. |

- The Actions API still reports `enabled: true` and every workflow
  `active`. The block shows only on the Actions page (quoted above).
- It was not worked around: no settings were changed through the API, and
  no tag was pushed.
- Artifacts, sizes, SHA-256 and run URL: none yet.

## NEEDS-OWNER, in this order

1. **Turn workflows back on.** Open https://github.com/martincald/rayforge/actions
   and press the re-enable button on the banner.
   - Side effect: `main`'s scheduled workflows may start.
     `pixi-dependabot.yml` (weekly, opens lock-update pull requests on
     `main`) and `stale.yml` (daily, labels and closes issues and pull
     requests) have no repository guard. `download-stats.yml` is guarded.
   - To keep the first two off:
     `gh workflow disable pixi-dependabot.yml -R martincald/rayforge`
     and `gh workflow disable stale.yml -R martincald/rayforge`.
   - Untested: neither workflow is in `gh workflow list --all` today. If
     the commands are refused, disable them on the Actions tab.
2. **Dry run, never with the real tag.** It builds the branch head, the
   commit the tag names, as 0.4.0:
   `gh workflow run release-pkg.yml -R martincald/rayforge --ref fix/ruida-driver`,
   then `gh run watch -R martincald/rayforge` (pick the run).
   - If GitHub refuses the dispatch (the file is not on `main`), push a
     release-candidate tag on the same commit instead. It triggers the
     same workflow, and `version.py` ignores tags that are not plain
     `vX.Y.Z`:
     `git -C ~/projects/swiftcut tag -a v0.4.0-rc1 fix/ruida-driver -m "SwiftCut 0.4.0 rc1" && git -C ~/projects/swiftcut push origin v0.4.0-rc1`.
   - If it fails: fix on `fix/ruida-driver`, and dry-run again (`-rc2`,
     ...). Its artifacts are a dry run; the release artifacts come from
     the `v0.4.0` run.
3. **When the dry run is green, push the tag, from this server:**
   `git -C ~/projects/swiftcut push origin v0.4.0`. It triggers
   `release-pkg.yml` on the tag.
   - Watch with `gh run watch -R martincald/rayforge`; on a failure,
     `gh run view <id> -R martincald/rayforge --log-failed`.
   - From another machine:
     `git fetch origin && git tag -a v0.4.0 origin/fix/ruida-driver -m "SwiftCut 0.4.0" && git push origin v0.4.0`.
     Do this only while the head of `fix/ruida-driver` is still the
     commit the dry run built.
   - If the dry run needed a fix: move the local tag to the new head
     before pushing it, naming the branch, because the main clone is on
     another branch:
     `git -C ~/projects/swiftcut tag -f -a v0.4.0 fix/ruida-driver -m "SwiftCut 0.4.0"`.
     It was never on origin, so that is not retagging.
   - Once `v0.4.0` is pushed it never moves. A fix after that is 0.4.1:
     `version.py check` refuses to build 0.4.0 from any other commit.
4. **After a green tag run:**
   - Download with
     `gh run download <id> -R martincald/rayforge -D ~/swiftcut-0.4.0`.
   - Check the downloads against SHA256SUMS (`shasum -a 256 -c SHA256SUMS`
     in the pkg folder for the PKG).
   - The log's "Check the app bundle" step prints the bundle version and
     the test-package result. "Install the PKG on the runner" prints
     test_pkg.sh's checks: version gate, arm64 only, macOS minimum,
     root:wheel, install over an older version and over itself, refused
     under a newer one.
5. **Install the PKG on a lab Mac** and run the first five Mac checks of
   `SMOOTH_AND_LEAN_REPORT.md` before sending it to Tech for Company Portal:
   1. memory on the 8 GB M1 Air at 3000 and 10000 shapes;
   2. File > New after that;
   3. memory pressure;
   4. an hour-long session;
   5. drag feel at 3000 shapes.

   The app is unsigned, so Santa must allow it as before.
6. **Also on that Mac, from the earlier reports:**
   - a real `.ai` from the lab's Illustrator (UPSTREAM_PORT_REPORT,
     check 1);
   - GIF, TIFF and WebP import in the `.app`;
   - the time to reconnect after plugging in the USB cable.
7. **For Tech, once built:**
   - the PKG installs on Apple Silicon only: the pixi build is arm64, and
     `test_pkg.sh` checks the gate;
   - it needs macOS 12 or newer (`LSMinimumSystemVersion` 12.0 in the
     spec);
   - the bundle id stays `org.ilab.SwiftCut`.

## Not done here

- No laser or network device was contacted.
- No feature or performance work.
- No GitHub Release (the workflow only uploads artifacts).
- Nothing ran on a Mac.
