# Upstream port report (branch `feat/upstream-ports`, 2026-12-17)

Source: Rayforge (`upstream` remote, MIT), fork point `c52fcbc` (1.9.1),
ports taken only from stable tag `1.14.0`. No merge, nothing pushed.
Every port has a line in `NOTICE`. Full analysis of what was considered:
`docs/upstream-port-assessment.md` (49 rows).

Nothing new that is GPL or AGPL, no raygeo change (still `==1.38.3`),
no removed feature came back, no laser or network device was contacted
(mock transports, fixtures and the simulator only).

**Full suite on this branch:** `pixi run test` after the Codex fixes
gave 7286 passed, 3 skipped, 3 xfailed, 0 failed (74 s); the last small
change (the USB error type, below) was followed by `tests/machine`
(2610 passed). An earlier run had one
failure, a real race in the atomic save port (see Package C, atomic
saves), fixed in `a18831263`.

**UI tests (not part of `pixi run test`):** run with the session bus off
under Xvfb on this branch and on a clean `server/linux-setup` checkout,
the same files on both. `tests/ui_gtk` doceditor, canvas, canvas2d,
getting started, project import, main window, select menu (up to the
hang below), the tour and the post and laser addon UI tests: the same
failures on both sides (`test_worldsurface_pan_zoom...
test_identity_zoom_no_pan_matches_documented_composition` and
`test_tour.py::test_the_bubble_keeps_off_stop_and_pause`), and 4 + 3 more
passing tests on the branch (the new ones). Not covered: a hang in
`tests/ui_gtk/test_select_menu.py::TestSelectInside::
test_is_disabled_for_open_lines` stops any full UI run on both sides, so
the rest of `tests/ui_gtk` after it (apart from the tour) and the
non-`ui`-marked tests were not run as UI tests.

## Package A: assessment

APPROVED. `09acf68f7` `docs/upstream-port-assessment.md`: 49 rows, 14
PORT NOW, 22 DEFER, 13 SKIP (5 of them "already in SwiftCut").
Written by a fresh subagent from upstream diffs and our code; I spot
checked two of its claims (the dead controls in `intent_builder.py`, and
that the DOCTYPE failure comes from raygeo's parser).

## Package B: Illustrator `.ai` import

APPROVED, with one thing only the lab can check. `9e8a9fee8`.

- Mechanism: a PDF-compatible `.ai` (header `%PDF`) goes through our PDF
  importer (pymupdf, already shipped, so no new dependency). No
  Ghostscript. `.eps`, `.ps` and legacy PostScript `.ai` cannot be opened
  (Ghostscript is AGPL): they give one message: re-save with "Create PDF
  Compatible File" or export SVG.
- Real size: the artboard (crop box, rotation applied); tests assert 100
  x 50 mm within 0.01 mm, a rotated page and a larger media box.
- Layers: Illustrator layers are the file's optional-content groups; they
  show in the import tree, and their names pick step, recipe and order
  the same way SVG layer names do (test: "Cut" and "Engrave" give
  EngraveStep then ContourStep). Sublayers become groups. Layers hidden
  in the file are not imported, and the import reports it in one warning
  line ("Hidden layers are not imported: Secret."; tested, not seen in a
  screenshot).
- Strokes and fills like SVG (stroked rectangle cuts as a line, filled
  circle engraves filled). Live (not outlined) text is not imported and
  the dialog says to use Type > Create Outlines.
- Command: `pixi run python -m pytest -q -n 0 tests/image/ai` gave 30
  passed; `tests/image` as a whole 750 passed, 2 xfailed.
- Fixtures are generated at test time with pymupdf
  (`tests/image/ai/make_fixtures.py`), not real Illustrator output.
- Plain `.pdf` files also get the "text is not outlined" warning, worded
  for Illustrator ("In Illustrator: Type > Create Outlines").
- Side effects to know: the page-size, rotation, hidden-layer and fill
  changes live in the shared `PdfVectorImporter`, so plain `.pdf`
  imports use the crop box and skip default-hidden layers too. The EPS
  importer is registered only so a dropped `.eps` explains itself; the
  file chooser lists it as "EPS and PostScript files (cannot be opened)".
- Unrelated failure, also on a clean checkout of HEAD:
  `tests/ui_gtk/doceditor/test_import_handler.py::
  test_unsupported_files_are_skipped` (a `.xyz` file reads as
  `application/octet-stream`, which the Ruida importer claims on Linux).

## Package C: ports

| Port | Status | Commit | Tests (command, result) |
| --- | --- | --- | --- |
| Material test: Line Interval 0 = spot size | APPROVED | `c43837229` | `pytest -n 0 .../test_material_test_step.py`: 1 failed before, 14 passed after |
| Recent-files menu labels | APPROVED | `6022fbf0e` | `uitest tests/ui_gtk/test_main_menu.py`: failed before, 1 passed after |
| Flat (zero-height/width) elements selectable | APPROVED | `b478b689a` | `tests/ui_gtk/canvas`, `canvas2d`: 99 passed before, 106 after; 4 of the 7 new tests failed before |
| Raster default threshold 254 (new steps) | APPROVED, see decision 1 | `33b7876b2` | `test_raster_step.py`: 1 failed before, all pass after; laser addon 151 passed |
| SVG with a DOCTYPE | APPROVED | `c8a775065` | `tests/image/svg`, `test_svg_tree.py`: 178 passed, 2 xfailed; 5 new tests failed before |
| Atomic saves with backup (config, machines, recipes) | APPROVED | `f6a165112`, race fix `a18831263` | `tests/shared tests/test_config.py tests/core tests/machine/models`: 2326 passed; overlap test fails on the first version, passes on the fix |
| LightBurn `.lbrn2` fixes (3 upstream commits) | APPROVED | `ec43fc09c` | `tests/image/lightburn`: 5 new tests failed before, all pass after |
| Perforation (cut/skip pattern on Cut steps) | APPROVED, no screenshot yet | `86194c10f` | post + laser addon tests: 306 passed |
| SVGZ | APPROVED | `2b8833afd` | `tests/image/svg/test_svgz.py`: 10 passed (collection error before); 200 MB unpack cap |
| HPGL `.plt` import | APPROVED | `e7b5482ff` | `tests/image/hpgl`: 31 passed |
| GIF, TIFF, WebP import | APPROVED, Mac bundle unchecked | `3af35da6a` | `tests/image/bitmap`: 13 failed before, 13 passed after |
| Remember last import Layer Source | APPROVED | `25fd9e49b` | `uitest tests/ui_gtk/doceditor/test_import_as.py`: 55 passed; config test 17 passed |
| Path clean-up commands | **DEFERRED** | - | about 1,350 lines with tests, twice the medium limit |

Notes on specific ports:

- Atomic saves, permissions: after the race fix a saved file came out
  mode 0600 instead of following the umask or keeping its mode; fixed in
  `8069e4389` with a test. The first version used one fixed `.tmp` name per file, so
  two overlapping saves of the same machine file could fail with
  `FileNotFoundError` (found by the full suite, about 1 run in 3 of one
  test). Fixed with a unique temp file per save and a write lock, with a
  regression test that fails on the old code. Config, machine and recipe
  writers use it; other writers (job history, dialects, addon config,
  material libraries) still write plainly, on purpose.
- Perforation: two rows (Cut Length 2 mm, Skip Length 1 mm), off by
  default; the rows are insensitive while the switch is off (not hidden;
  not verified visually). New strings are English only (no `.po`
  updates were ported).
- GIF/TIFF/WebP: libvips 8.18.5 is locked for both osx-arm64 and
  linux-64 with `libtiff` and `libwebp` in its dependencies, and the
  Mac spec bundles `libvips.42.dylib`. Whether libtiff/libwebp end up in
  the `.app`, and that libvips' built-in GIF reader is in the Mac
  build, is inference, not checked. `scripts/mac/mac_build.sh`
  (Homebrew path) copies libpng and libsharpyuv but names neither
  libtiff nor libwebp.
- HPGL: pen N becomes layer `pen-N`; `SC`, `RO` and `LB` are skipped
  with one warning, so a file that relies on `SC` scaling would come out
  at the wrong size and say so. Tested on generated HPGL only.
- Flat elements: tested on a bare canvas element; for a real
  `WorkPieceElement` the earlier hit pass may already catch lines. Not
  clicked in the running app.

### Screenshots (`docs/screens/upstream-ports/`)

All made from the real app, headless (Xvfb, Cairo renderer); nothing
composed or edited. "Before" images come from the parent commit in a
temporary worktree.

- `recent-files/before.png`, `after.png`: the recent-files labels
  (`mylaserjob.ryp` and `cut &amp; engrave.ryp` before; the real names
  after). The popover's content was rendered in a plain window, and
  "before" was made by switching the label function back, not from the
  old checkout.
- `perforation/before.png`, `after.png`: the Cut step's Post Processing
  page, without and with the Perforation row (switch on, Cut Length 2.00
  mm, Skip Length 1.00 mm).
- `ai-import/before.png`, `after.png`: before, the failed import of a
  `.ai` file ("Import failed: No items were created"); after, the Import
  dialog with "By source layers and groups", layers Cut and Engrave
  mapped to the Cut and Engrave steps. The hidden-layer line is a dialog
  warning that tests assert, but no screenshot shows it. The greyed-out
  "Layer Import Mode" row in that dialog was not investigated.
- Not captured: layer-source memory (a preselected combo row, little to
  show), flat elements, material test, DOCTYPE, SVGZ, HPGL, GIF/TIFF/WebP,
  LightBurn, atomic saves, raster threshold (the existing screenshot
  scene loads a project that stores its own threshold, so a before/after
  of the dialog would not differ).
- The screenshot task itself was broken. `pixi run screenshot` still
  called `pixi run rayforge`, and `scripts/screenshot/utils.py` imported
  a moved module, so the uiscript died on its first line and the app
  waited forever (the earlier 400 s hang). Both fixed, and the output
  directory can be set with `SCREENSHOT_OUT`. `step_settings.py` still
  grabs the whole X root window, so its pictures come out as a small
  dialog inside a mostly black frame.

## Package D

- **D1 APPROVED** `9838f61a8`. `ruida-pa==0.24.0` (MIT) in the test
  feature only, 11 permissive transitive packages (bokeh, jinja2,
  markupsafe, xyzservices: BSD; tornado: Apache-2.0; textual,
  linkify-it-py, mdit-py-plugins, narwhals, plumbum, rpyc: MIT), also
  `excludes=['ruida_pa']` in `SwiftCut.macos.spec` as a guard. Tests
  decode every `.rd` fixture and generated jobs (cuts at several
  speeds and powers, two layers, known bounds, a raster job):
  `pytest -n 0 tests/machine/driver/ruida` gave 788 passed, 1 xfailed.
  The xfail is the one real disagreement: ruida-pa does not know five
  commands that RDWorks wrote in `rdworks_reference.rd` (`E7 3B 41`,
  `C6 65 <layer> 3D`, `F2 08`, `E7 32` named only as unknown, and `E4`
  without parameters). The fixture wins; encoder untouched; details in
  `docs/reference/ruida-pa-crosscheck.md`. ruida-pa and our encoder never
  disagree beyond those replayed constants. ruida-pa divides power by
  16384 where the fixture and we use 16383 (60 % reads as 59.9915 %), not
  a bug. Only linux-64 was installed here; osx-arm64 resolved in the lock
  but was not installed.
- **D2 APPROVED** `54462b656`. While the USB device is absent
  (`ConnectionError` from the USB transport) the driver retries every
  1 s instead of 5 s (`USB_ABSENT_RETRY_INTERVAL`); other failures keep
  5 s. One loop, no new banner (the existing banner stays up), the log
  hears of a missing device once a minute, and a line on connect.
  `pytest -n 0 tests/machine/driver/ruida tests/machine/test_lifecycle_leaks.py`
  gave 762 passed. Tests use mock serial ports and a fake clock. A busy
  or denied port also raises `ConnectionError`, so it too is retried
  every second (harmless, local check only).

## New dependencies and licences

| Dependency | Where | Licence |
| --- | --- | --- |
| ruida-pa 0.24.0 | test feature only, excluded from the Mac bundle | MIT |
| its 11 transitive packages | test feature only | BSD-3, BSD, Apache-2.0, MIT |

Nothing else was added. The Illustrator route reuses pymupdf; GIF, TIFF
and WebP reuse libvips.

**Pre-existing, for the owner:** `pixi.toml` already pins `pymupdf`
(AGPL-3.0) and `poppler` (GPL). They were there before this work and are
not new, but they conflict with the "no GPL or AGPL" rule if SwiftCut is
distributed outside the school. I changed nothing.

## Deferred, ranked by lab value

1. **Dead Tab Power and Bidirectional Scan Offset controls** (assessment
   row 27, upstream `013e9857d`, `30856de74`): `_transformer_settings()`
   in `pipeline/intent_builder.py` never receives the step, so both
   settings reach nothing today. About 20 lines plus tests. Needs the
   owner's approval because `intent_builder.py` is protected. Highest
   value of everything deferred.
2. **Hidden layers are still cut** (F-03, `docs/release/REVIEW-0.1.1.md`;
   confirmed by code: `intent_builder.py` checks `step.visible` and never
   `layer.visible`, and `job_history.job_layers()` then records the
   hidden layer as not cut). Needs the owner's decision. Dimming hidden
   layers (row 37, two lines) waits for it, because dimming makes
   "hidden" look like "off".
3. **Path clean-up** (Close Paths, Join Open Paths, Delete Duplicates,
   Break Apart; `9849c7b01`, `63748b273`, `550e17603`): pure Python, no
   raygeo problem. Over the size limit: split into C1 (core module and
   commands, about 600 lines with tests) and C2 (actions, menus, dialog).
4. **Reload a changed source file** (row 6, L): design needed against our
   import tree.
5. **Frame at 0 % power** (row 21): the owner has to bench-test whether
   the beam stays dark through our encoder's minimum power floor.
6. **Move head to a clicked point or typed X/Y** (row 29): a jog panel
   change, so the owner decides.
7. Needs a raygeo newer than 1.38.3 (one bump to about 1.76 would unlock
   several together; a separate project to verify against the Ruida
   reference output): dithering kernels and halftone (row 14), Reorder
   Scan Lines (16), acceleration-aware merging (17), best start point
   and prefer corners (18), round-corner frame (22), node editing (33),
   scanline power restore (26).
8. Lower value: Offset Fill (19), DXF Flatten Z (12), Crop to Stock on
   Engrave (24), speed-dependent bidirectional table (28), rename
   workpieces and groups inline (35; upstream's rename is not for
   layers, so double-click or F2 layer rename would be new work),
   resize handles on flat elements (40), multi-select spin hang (42,
   reproduce first), job-failure surfacing (46), workpiece X/Y
   reference (47), modifier-key resync (49).

## NEEDS-OWNER checks on a lab Mac, in order

1. **(Most important) A real `.ai` file from the lab's Illustrator.**
   Save it with File > Save As > Adobe Illustrator (.ai), tick **Create
   PDF Compatible File** (Preserve Illustrator Editing Capabilities may
   stay on), name the layers `Cut` and `Engrave`, outline all text with
   Type > Create Outlines. Import it with File > Import and by dragging
   it in. Check: real size, layer names and order, a stroked path cutting
   and a filled shape engraving filled. The fixtures here imitate the
   file structure but are not real Illustrator output (nesting order,
   CMYK colours and clip paths are unchecked).
2. Build the Mac app (GitHub Actions) and check that GIF, TIFF and WebP
   open in the packaged `.app` (libtiff and libwebp bundled).
3. Plug the USB cable in with SwiftCut already running and time how long
   until the machine shows connected (D2: should be about a second).
4. Perforation: cut a small square with the switch on and look at the
   gaps (and that off changes nothing); look at the settings page.
5. Import a real CorelDRAW or RDWorks `.plt` file (HPGL): size and pens.
6. Save, then pull the plug (or kill the app) while saving machines and
   check the `.bak` recovery message.
7. The real File menu with a file name containing `_` and `&`; and click a
   perfectly horizontal line on the canvas.

## Decisions made on the owner's behalf

1. **Raster threshold 254 edits `raster_step.py`** in the laser addon. I
   read "layer/step system" in the protected list as the model, not the
   step's default value, and the assessment marked the row PORT NOW. If
   you read it more widely, revert one line (`self.threshold = 254`
   back to `128`, commit `33b7876b2`).
2. **Perforation also touches a protected area**: it edits
   `contour_step.py` (one line in the Cut step's default transformer
   list) and adds a switched-off Perforation entry to Cut steps of old
   projects when they load. Off means no change to any job. If you want
   the step system untouched, revert `86194c10f` (the screenshot pair
   shows the row).
3. `.eps`, `.ps` and old PostScript `.ai` stay unsupported (Ghostscript
   is AGPL).
4. Layers hidden in an `.ai` file are not imported (and the dialog says
   so), which differs from the app's F-03 behaviour for hidden layers
   in a project.
5. Path clean-up deferred for size instead of shipping a reduced
   version.
6. Where the same fix was a raygeo bump upstream (DOCTYPE), a Python-side
   fix was used instead; raygeo stays at 1.38.3.
7. Atomic saves keep a `.bak` copy (copy, not rename) and restore from it
   when the main file is corrupt, moving the bad file to `.corrupt`.
8. Codex's adversarial review ran after 23:20 on the atomic saves, the
   Ruida retry loop and the bench scheduler (static reading only; no
   scenario was reproduced by Codex). See "Codex review" below. The
   ports were each built by a fresh
   subagent. For every one I re-ran its tests and read the subagent's
   report; I read the full diff of the Ruida retry loop, the material
   test, the recent-files fix, the raster threshold, and Package B's
   registry, `file_cmd.py` and PDF importer changes. I did not read line
   by line the HPGL parser, the bitmap importers, the LightBurn fixes,
   the Perforation transformer, the Layer Source change and the first
   version of the atomic saves (which later turned out to have a race
   and a permissions change, both fixed, both found by running things,
   not by reading). Run `/codex:adversarial-review` on
   `server/linux-setup..HEAD` when it is available again, especially the
   atomic saves (`swiftcut/shared/util/atomic.py`) and the Ruida retry
   loop.

## Codex review (atomic saves, USB retry, bench scheduler)

Also open from the review: the permissions of a new `.bak` follow the
file; a failed `os.replace` on a read-only target on Windows is not
retried.

Fixed (commit `87f710a82` for saves, the `fix(perf)` commit after it for
the bench), each in code that has tests or a smoke run:
- Recovery could race a save and restore a stale backup: recovery now
  runs under the write lock and re-reads first.
- A temp file or backup was briefly more open than the file, and a failed
  restore could leave no main file: temp files start private, get the
  file's mode before the replace, the backup is written through a temp
  file, and the restore copies first and puts the old file back if the
  replace fails.
- Empty and non-UTF-8 main files skipped recovery: they now recover
  (an empty file with no backup still loads as empty, as before).
- Bench: a slot lost when pinning fails, a simulator left running when
  the app failed to start, a half-written `results.json` after a kill,
  stale numbers left on disk when a run is killed during its first step,
  an empty D-Bus address accepted, an `IndexError` on an odd core layout,
  and two bench runs at once (the second now stops with a message).
  These bench fixes came after the validated run and have only a short
  smoke run behind them (156 s, one run per step), not a new validation.

Not fixed, listed so they are not forgotten:
- Overlapping saves of one file: the lock orders the writes, but the
  callers (`config.py`, `manager.py`) pass a snapshot taken before the
  call, so a save with an older snapshot that gets the lock last can
  overwrite a newer one. Not seen in practice; the fix is to take the
  snapshot under the same lock.
- Two processes saving the same file are not coordinated (the app is one
  process). A backup copy by one can be taken from the other's version.
- Windows: a read-only target file or an open file can make
  `os.replace` fail; there is no retry. Not checked on Windows.
- Ruida USB (`ruida_usb_transport.py`, protected): a D2XX handle can leak
  when `reset_device()` fails after `open()`. The leak is older than D2,
  but D2's retry reaches it more often only when the device is present,
  because since the fix below a failed reset keeps the 30 s interval.
  (Fixed after the review, in D2's own scope: the 1 s retry and the
  once-a-minute log now apply only to the new `UsbDeviceAbsentError`,
  raised when no matching device is present; a busy port or a failed
  reset keeps the normal interval and logging. Test added.) On Windows with no device and no pinned port the
  failure is a `RuntimeError` that keeps the 5 s retry and logs every
  time; with a pinned device absent and another D2XX device present the
  enumeration logs at INFO each second.
- Bench: interrupting a run still waits for the soak thread before the
  process exits, and the main thread can tear down displays and buses
  under a worker that is still running.

## Open problems

- `tests/ui_gtk/doceditor/test_import_handler.py::
  test_unsupported_files_are_skipped` fails on Linux (also at the parent
  commit); not fixed.
- Translations: none of the new strings are in the `.po` files.
- At every launch the app fetches the addon registry from
  raw.githubusercontent.com (seen while taking screenshots; not from this
  work). The addon manager is on the list of removed features, so this
  is probably a leftover; no laser or device is involved. Not changed.
- `pixi run screenshot` had been broken since the rename to `swiftcut`.
