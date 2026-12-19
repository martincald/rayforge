# UI polish round: report

Branch `fix/ui-polish` (from `perf/many-shapes`), worktree `~/projects/.worktrees/swiftcut/perf-shapes`. Nothing pushed, `main` untouched, no laser contacted (simulator and mock transports only). One commit per fix, merged from six part branches (`ui/A`, `ui/C`, `ui/E`, `ui/F`, `ui/G`, `ui/H`).

## Read this first: what is NOT fixed

| Item | State | Why |
|---|---|---|
| Ghost selection frame left on the canvas after File > New (retest, `retest/r01/08-after-new.png`) | OPEN | Found in the retest, the last step of the round. Not investigated. Probably a canvas element or selection overlay that File > New does not remove. Possibly related to F's "File > New leaked views" fixes. Small, but I had no test for it. |
| The tour card floats over the import dialog and the file chooser | OPEN | Astra (retest 00:08–00:15). It is the existing tour; pausing it while a dialog is open is a workflow change. Proposal, 0.5 d. |
| Import dialog dropdown values still truncate when the subtitle is long ("By layers and g…", "Map to Existi…") | PARTLY FIXED | PT-15 is fixed for the corrupt-file dialog and the short-subtitle case, not for the vector dialog with a long subtitle. |
| After Ctrl+Z of a layer move the selection shrinks to the 3 items that were on the first layer | OBSERVED, not investigated | The chip state is correct for that selection (Astra called it "stale"; I checked the screenshot and it matches). The shrinking selection is existing undo behaviour. |
| Unsaved work is lost on a crash (no autosave) | PROPOSED | About 1 day. See Reliability. |
| Memory: 75+ shapes at maximum zoom still peak at 10–33 GB in the monkey test | PROPOSED | The four worst causes are fixed. The rest needs off-screen culling (1–2 d). |
| Ungroup into hundreds of pieces freezes the UI for more than 10 s | PROPOSED | Quadratic layer-list rebuild. Monkey seed 44 ends in this. |
| Only ONE of the 12 playtest sessions was re-recorded and re-judged by Astra | LIMITATION | The retest covers import, the layer chips, the corrupt SVG, File > New and Unsaved Changes. The other fixes are covered by tests only (listed per finding). |
| No before/after screenshots for most Part H and G fixes | LIMITATION | The desk app refused to start in those workers (single-instance port). Tests cover them. |
| Job History still has no completed/failed status | PROPOSED | The recorder only knows "send task completed". About 1 day. |
| macOS full-screen import | NEEDS-OWNER | Not reproducible on Linux (60 rounds, 0 failures). See "Full-screen import". |

## Where this ran

`desk` (the dedicated Linux desktop tool on this server): **Xvfb + openbox, no compositor**, 1600x1000 screen, app window 1440x900, GDK x11 with the **Cairo software renderer** (`GDK_BACKEND=x11 GDK_DISABLE=egl,vulkan GSK_RENDERER=cairo`), private D-Bus session and private XDG folders. Instances `play` (baseline playtest) and `play2` (retest); both stopped. The simulator was the Ruida UDP simulator. **Windows was not used** (decided earlier; `winvm` has no base image). `droid` is irrelevant. Astra = GPT 6.3 astra through Codex; it sees small stills, so every claim was checked against a full-size screenshot.

## Part A: layer-move redesign

The owner said the old control was "click it and then it opens and it's ugly".

**Every way found to move something to a layer** (screenshots `docs/screens/ui-polish/A/before-*.png`): canvas right-click "Move to Layer" (a second menu page of plain rows); layers-panel item right-click; groups card "Move All to Layer"; Ctrl+PageUp/PageDown and Arrange menu (adjacent layer, wraps); drag a row onto a layer column. All end in `LayerCmd.move_items_to_layer`.

**Chosen:** a new first row "Layer" in Item Properties (`ui_gtk/doceditor/property_providers/layer.py`): a wrapping row of chips, one per layer, with the same colour chip as the layers panel. The current layer is tinted and ticked; a selection spanning layers marks none and says "Several layers" (this is also what a group across layers shows). Hidden layers are dimmed with an eye-off icon and a "(hidden)" tooltip and stay valid targets. One click, one undo step, goes through the existing `win.move-to-layer` action. Keyboard: Tab/arrows/Enter/Space, focus kept after the move. Hidden when there is one layer or no selection. 11 tests (`tests/ui_gtk/test_layer_chooser.py`).

| Variant | Worktree | What | Result |
|---|---|---|---|
| A1 chips | `ui-A1` | wrapping chips | **Chosen by Astra** (with A2's tick and hidden indicators) |
| A2 rows | `ui-A2` | vertical list with a tick | Tall; the tick is far from the name |
| A3 dropdown | `ui-A3` | popover | Two clicks and hides the layers; closest to what the owner disliked |

Screens: `A/variant-1..3`, `A/final/` (one layer, two layers, group across layers, hidden target, ten layers, focus ring); Astra's raw pick: `A/astra-pick-raw.txt`. Retest: `retest/r01/03-imported.png` ("Several layers", no tick), `04-moved-to-layer.png` (ticked after one click, tooltip "current layer"). Risk: the row adds 50–90 px to the properties panel. A move into a hidden layer drops the items from the canvas selection (existing behaviour; PT-07 now says so with a toast). Nothing else was restyled.

## Part B: Astra playtest, raw findings and what happened to each

Evidence: `docs/screens/ui-polish/playtest/` (12 session clips, ~130 full-size PNGs, `astra-NN-session.md` raw answers, `FINDINGS.md` with the full table and the warning table). Retest: `docs/screens/ui-polish/retest/r01/` (clip, screenshots, `astra-retest-01.md`, `run.log`).

Status key: FIXED = commit + test; PROPOSED = not built (why, size); REJECTED/NOT REPRODUCED.

| id | Finding (short) | Status | Detail |
|---|---|---|---|
| PT-01 | "Unsaved Changes" lands behind the Job History window | FIXED | `a7fdcd07a` (`ProjectCmd._dialog_parent()`), also dialogs are now `Adw.AlertDialog` on the main window (E). Test `test_job_history_window.py`. Retest shows the dialog centred over the main window. Other `Adw.MessageDialog` sites (about 25) could still land behind it: PROPOSED (1–2 d, E). |
| PT-02 | RecursionError in the view render queue | FIXED | `c2141b920` (iterative drain). Regression test failed before. Monkey seeds 1,3,4,5 hit it. |
| PT-03 | A job past the bed seems to be sent 3 times | NOT A BUG (owner decision) | F: `_warn_if_job_overruns_bed` is a warning only, by design ("Toast, without blocking"); one job per Start press (test passes). If the owner wants overruns refused that is a protected job-path change; strict xfail `test_a_job_past_the_bed_is_not_sent` carries it. |
| PT-04 | Stale toast "Last run on ilab-614; this is ilab-626" | FIXED | `4b9f96144` (toasts dismissed when the active machine changes). Side effect: also removes unrelated visible toasts. |
| PT-05 | Job History rows all "Untitled", 00:00, no status | PARTLY FIXED | `5ac676a45`: seconds in the date, "Load" renamed "Open Copy", tooltips, Unsaved prompt names the job. Status column PROPOSED (1 d). |
| PT-06 | File > New keeps selection, inspector, estimate | PARTLY FIXED | `1c99b7a34`. Inspector and estimate clear (retest `08-after-new.png`). **A ghost selection frame remains on the canvas: OPEN.** |
| PT-07 | Move into a hidden layer vanishes silently | FIXED | `c44478bfd` calm toast. "Layer Above/Below" wording is an owner decision (below). |
| PT-08 | Layer strip overflow, truncated names, 78× baseline warning | PARTLY FIXED | Warning fixed (`1d859a1ba`, test `test_rows_scroller.py`, `test_layer_column_baseline.py`). Strip overflow/scroll-into-view PROPOSED (workflow/layout, 1 d). |
| PT-09 | Imported art lands tiny, no fit | PARTLY | E eases the view to the whole bed if the imported items' centre is off screen (`26e0912cd`..). Zoom-to-selection after import/array/auto-layout PROPOSED (1 d). |
| PT-10 | Readouts after rotate/shear | PROPOSED | Footprint readout, anchor selector, shear clamp, 1–2 d. |
| PT-11 | Onboarding | PARTLY FIXED | Enter on a tour card is Next (`d95f08b06`, `test_tour_keys.py`); Stop button overlap fixed (`3b213fbdc`). Esc asks "Leave the tour?" PROPOSED (0.5 d). Author credit on step 7 is deliberate and tested: owner decision. Spotlight on Go Scale is insensitive with no laser (existing design). Retest: tour card still floats over modal dialogs (OPEN). |
| PT-12 | Machine panel (Home enabled while disconnected, permanent banner) | PROPOSED | Jog panel is protected; 1–2 d. |
| PT-13 | Machine settings (UDP fields while USB) | PROPOSED | Layout change, 1–2 d. |
| PT-14 | Corrupt SVG/empty DXF show parser text | FIXED | `a42f4c158`: "This file could not be read. It may be damaged or not a valid SVG file. Close this window and choose another file." Confirmed by Astra on the retest (`retest/r01/06b-corrupt-svg.png`, `G/after-pt14-corrupt-svg.png`). Empty DXF wording and a "Choose another file" button PROPOSED (30 lines). |
| PT-15 | Import-as truncated, disabled Trace Settings look active | PARTLY FIXED | `cc9f762c5` hides Trace Settings in vector mode; choice renamed "By layers and groups" (`559e59757`). Long-subtitle truncation remains (OPEN, above). mm size readout PROPOSED. |
| PT-16 | Empty default Layer 1 stays after import; items named after the file | PROPOSED | Reuse empty layer, naming: 0.5–1 d. Retest still shows the Layer 1/"Color …" pair. |
| PT-17 | Duplicate "Group 1", "Multiple Items" header after Group, pasted copies on originals | PARTLY FIXED | `a93ac568b`, `e3abd153e`. Array now selects only the new copies (`24b34298b`). Paste offset PROPOSED (`edit_cmd.py`, protected from this round, 2 h). Grid Array/Auto Layout dialogs PROPOSED (1 d each). |
| PT-18 | Stuck tooltips, silent revert of invalid input | PARTLY | Invalid input now shows "Enter a number" (`f69fd9660`, 8 table rows in `test_numeric_entry.py`). Stuck tooltips NOT REPRODUCED in tests; they recurred in the retest clip (tooltip over the file chooser) and are most likely xdotool/Xvfb pointer artifacts. Needs a real-mouse check. |
| PT-19 | "Scan Settings" title over a "Cut Settings" body | FIXED | `b9017c16b`. |
| PT-20 | Cut Scale power without %, Choose Spot unclear | PARTLY | `%` added (`31d992cab`). Choose Spot left alone. |
| PT-21 | Small windows lose panels | PROPOSED | Layout, 1–2 d. |
| PT-22 | Linux fullscreen import | NOT REPRODUCED | See "Full-screen import". |
| PT-23 | Settings vocabulary, Materials search, empty states | PROPOSED | Small each, owner call on wording. |
| PT-24 | Terminology (Frame / Go Scale, Send Job / Start) | PROPOSED | Owner decision. |
| PT-25 | Preview improvements | PROPOSED | Features, not polish. |
| PT-26 | Low contrast of disabled controls, no units on X/Y readout and REF0 | PROPOSED | Theme tokens are protected; units need the owner's call on the look (about 20 lines). |
| warnings | see below | FIXED | |

New from the retest (Astra, checked by me): ghost frame after File > New (OPEN, medium); tour card over modal dialogs (OPEN, medium); dropdown truncation (OPEN, medium); empty Preview container sliver after File > New (low, not looked at); after a layer move the active layer stays "Layer 1" while the items are on the other layer (low, existing design: active layer is separate from assigned layer).

## Part C: known items

Fixed (14 commits, merged `2bf5ff333`): array selects only the new copies (`24b34298b`); locked "Layer Import Mode" rows now say why ("Set by Import as: By layers and groups", `b3b04250f`, follow-ups `aa1b00796`, `c72e56871`); tour bubble no longer overlaps Stop (`3b213fbdc`); the select-menu test hang is fixed at its cause: main windows were never freed in one pytest process because `ActionManager` kept registry connections (`6a7cd7a13`), and the fixed D-Bus app id now includes the pid (`f2c5509e2`); `get_importer_info` no longer falls back to the Ruida importer for `application/octet-stream` with a suffix (`77df83eb7`); pan/zoom test pins derived from the real layout (`9b29bf96e`); `take_screenshot(output, window=dialog)` crops to the dialog (`b5552f225`); `pixi run lint` is now a read-only alias of `lint-check`, with `lint-fix` for rewriting (`54e692582`; CLAUDE.md/AGENTS.md updated; pyright not run); `_RowsScroller` baseline warning (`1d859a1ba`); PT-01 (`a7fdcd07a`).
Rejected: perforation rows. They already follow the dominant "insensitive when the enable switch is off" convention; hiding them would be a convention change across about 7 groups (about 1 h).
Proposed: `MainMenu`/`MainToolbar` registry connections (small), the `tasks_changed` leak (medium), the same fixed-id pattern in 5 other test files.

## Warnings collected

Baseline table: `playtest/FINDINGS.md`. After the round (retest `run.log`): no vips "5 bands" (fixed `fbb7a994f`), no `_RowsScroller` baseline warning, no app-process Gtk-CRITICAL, no cancel-as-ERROR, no RecursionError. Fixed in G/F also: import-preview cancel noise (`83563ba21`), canvas "non-positive" now debug (`d69ee74ec`), cancelled file dialogs at debug (`f582d1737`; F's duplicate fix `1059e1acc` dropped in the merge), Save Debug Log CRITICAL (`7581dd77f`), sketch re-entry double shortcut controller (`273880291`), import dialog mode row Adwaita-CRITICAL (`85ca9242b`, no deterministic repro, test pins the invariant). Still present and expected: the corrupt-file ERROR line for a bad SVG (handled with the banner), "No FTDI USB device" (no laser), portal/D-Bus/GOA environment lines (xdg-desktop-portal Gtk-CRITICAL is the portal process, not SwiftCut), Gtk-WARNING about missing `gtk-3.0/bookmarks` from the GTK chooser.

## Full-screen import

Owner's report: "sometimes when you import while it's in full screen, it goes invisible" (macOS).

Audit (E): every dialog, popover and secondary window checked for parent/modal. The audit table lives in E's hand-back (not saved as a file); evidence in `docs/screens/ui-polish/E/` (dialog screenshot, the 60-round JSON for old and new code). Summary: the import dialog (a separate `PatchedDialogWindow`) is now an `Adw.Dialog` presented on the main window; the larger-than-bed, batch-import and Unsaved Changes dialogs are `Adw.AlertDialog` on the main window; start-position and licence dialogs use the new `dialog_parent()` helper (`ui_gtk/shared/dialog_parent.py`); dialog windows are capped to 95% of the parent. After an import the view eases to the whole bed if the imported items' centre is outside the widget (the "shapes are off screen" suspect). Commits `26e0912cd`, `06f5e5f11`, `f0d6afe75`, `d28f3bae7`.
Tests: `test_dialog_parents.py` (12: every dialog has the main window as parent), `test_fullscreen_import.py` (an import while fullscreen leaves the items inside the view).
Reproduction attempts: `scripts/ui/fullscreen_import.py`, 60 rounds on the old code and 60 on the new, **0 failures on both**. Nothing reproduces on Linux/openbox; the Linux chooser is a separate modal window transient for the main window and shows in front. Not reproduced means not proven fixed: the likely macOS causes (chooser on another Space, focus restore, shapes outside the view) are each addressed or instrumented, but I cannot see macOS.
Not built: migrating about 25 `Adw.MessageDialog` sites and about 14 `PatchedDialogWindow` users (1–2 d), replacing the `root else None` fallbacks, a real-window-manager fullscreen test, the `Gtk.ColorDialog` parent check; addon sketcher/print-and-cut dialogs were not read.
NEEDS-OWNER (lab Mac), see list below, item 2.

## Reliability

Tools (`scripts/monkey/`, README inside): seeded `run` (options `--sim --quit --only --corrupt --seeds --jobs`; writes `result.json`, `last50.jsonl`, `actions.jsonl`, hang/growth/memory diagnostics), `replay <outdir>` (same seed, same options), `startup_sweep` (8 config files × 6 kinds of damage), `hostile.py` (about 305 hostile files, run by `tests/image/test_hostile_inputs.py`; `HOSTILE_FULL=1` with `-n 0` for all), and `SWIFTCUT_DEBUG_THREADS=1` (`=raise` to raise): reports any widget touched off the main thread (on by default in the monkey).

**Fixed, ranked by how likely a student hits it** (each has a regression test that failed first):
1. A damaged config.yaml (or machine, dialect, recipe, material, library file) stopped the app with no window. 48/48 now start; a bad config.yaml is kept as `.corrupt`. `b9611fc19`, `58f6dd6f5`, `14274f4c3`, `364539563`, `dcd266e4d`.
2. Import of a folder, missing, broken-link or unknown file raised or vanished silently (20 hostile files gave no message). `91c3ad850`, `2886c1106`.
3. Memory growth to OOM at 66–83 GB (replay seeds 11, 13, 15, 44): removed workpieces kept artifacts (`81214e3c3`); File > New/Open leaked the old document's artifacts and views (`5d58d6155`, `8cf3ca145`); every shape rendered an 8192×8192 buffer at max zoom (`ea6c5457b`, `89642df78`: 16 MP per shape and a 2 GB shared budget); the asset thumbnail was re-scaled on every change and stalled the main thread for minutes (`947f702c7`).
4. UI froze forever: ops-cache eviction looped on the main thread (seed 41 step 163, `398551535`; seed 41 now passes 3500 steps).
5. RecursionError in the render queue (seeds 1, 3, 4, 5; PT-02, `c2141b920`).
6. Smaller: tab handle assert off canvas (`8f79b5c83`, seed 32); sketch re-entry (`273880291`); Save Debug Log CRITICAL (`7581dd77f`); layer-list baseline (`5b055f354`); import mode row CRITICAL (`85ca9242b`); cancelled file dialog logged as ERROR.
7. Safety net (`da9dc89b8`): callback, thread, asyncio and task exceptions are logged with the traceback and shown as one calm toast, at most one a minute. Before, the first callback exception closed the session log for good.

**Machine link** (`tests/machine/test_link_failures.py`, 20 tests; simulator-backed UDP device plus mock drivers; never a real laser): disconnect, timeout, garbage reply, OSError and RuntimeError at upload, device vanishing mid-upload (after 0, 1, 3 replies), stall then timeout, pause/stop/jog on a dead link, silent device while idle, reconnect storm (25 cycles, no leaked sockets or tasks), a second Start while a job runs. Every failed job ends with callbacks run, monitor released, Start accepted again; the driver runs exactly once per press and after a failure the device sees no resend. No protocol or driver code was changed.
PROPOSED (protected driver/transport, strict xfail attached): the driver reports Connected to a device that answers with non-Ruida garbage; validate the first reply before CONNECTED. Home/Frame pressed as the link drops raises "ConnectionError: Not connected" inside a managed task and gives the generic safety-net toast; a specific message needs a change near the jog panel (protected).

**What the monkey survives now:** last clean runs: seeds 11–13, 1500 steps each (4500 steps, 0.17 h); seed 41, 3500 steps; seeds 42 and 43, 5000 steps each (these ran before the last two fixes, with a few 10–11 s main-loop stalls); quit-during-work seeds 31–34, 600 steps each, all exit 0. Total over the round about 35,000 steps in about 1.5 h wall time, three seeds in parallel. Thread guard: zero violations in every batch. Hostile sweep: about 305 files, 0 failures serially after the fixes (20 silent before); importers covered: SVG, SVGZ (zip bomb), DXF, AI/PDF, PNG/JPG/BMP/GIF/TIF/WEBP, HPGL, LightBurn, .rd, .ryp.
**Not clean:** seed 44 ends at exit 70 (hang) at step 1589: ungroup into hundreds of pieces rebuilds the layer list per add (perf, not fixed). Seed 45 died on the memory cap and seed 44 was OOM-killed at 33 GB, both before the last memory fixes and not rerun. Peak memory 10–33 GB with 75+ shapes at max zoom.
**Not covered:** macOS and Wayland; real USB/Ethernet hardware; runs longer than about 1.5 h; `tests/ui_gtk` was never run in full (it stalls; run per file); native memory above 10 GB has no single owner (diagnosis tooling is in the monkey).

**Autosave/recovery:** none exists (only the close-request dialog). PROPOSED, not built: a 60 s timer while dirty writing `write_project` atomically to `XDG_STATE/autosave/<id>.ryp`, a "Recover?" prompt at start, delete on clean save or quit. About 200 lines plus tests, about 1 day. Config, machine and recipe saves are already atomic with `.bak` recovery.
**PROPOSED:** cull off-screen shape renders, cap pipeline view bitmaps (up to 256 MB each), `MALLOC_ARENA_MAX=2` (RSS about halved in one test, 1–2 d); wrong-typed values in otherwise valid recipe/dialect/material files still load unvalidated.

## Layer-move redesign, decisions and owner decisions

Owner decisions (not touched, per instructions): hidden layers still cut; dead Tab Power and Bidirectional Scan Offset controls; author credit on the tour's last step; "Move Layer Above/Below" wording (vertical words for a horizontal strip, 1 h); strictness of the bed-overrun warning (PT-03); terminology Frame/Go Scale. Pre-existing licensing concern, unchanged: `pixi.toml` pins `pymupdf` (AGPL) and `poppler` (GPL).

## Proposals, ranked

1. Autosave and recovery (1 d). 2. Memory culling and arena cap (1–2 d). 3. Ghost selection after File > New (needs a look; small). 4. Pause the tour while a dialog is open (0.5 d). 5. Zoom to selection after import/array/auto-layout (1 d). 6. Layer strip overflow and scroll into view (1 d). 7. Reuse the empty Layer 1 on import and better item naming (0.5–1 d). 8. Job History completed/failed status (1 d). 9. Specific "not connected" messages near the jog panel (protected). 10. Machine panel and machine settings layout, small-window panels (1–2 d each, protected or layout). 11. Remaining `Adw.MessageDialog` and `PatchedDialogWindow` migration (1–2 d). 12. Esc in the tour asks "Leave the tour?" (0.5 d). 13. Units on X/Y readouts (20 lines, owner's look). 14. Footprint readout, anchor selector, shear clamp (1–2 d). 15. Validate the first reply before CONNECTED (protected driver). 16. Faster ungroup.

## Full-suite result

On the merged head of `fix/ui-polish` (after the F merge): `pixi run test` = **7604 passed, 12 skipped, 5 xfailed, 0 failed** (120 s). UI test files run one at a time under Xvfb, all passing after the merges: `test_import_handler` (16), `test_file_dialog_cancel_log` (2), `test_layer_chooser` (11), `test_dialog_parents` (12), `test_fullscreen_import` (1), `test_job_history_window` (32), `test_import_as` (59), `test_ui_state_fixes` (3), `test_tour_keys` (2), `test_rows_scroller` (4), `test_mainwindow` (39, before the F merge), `test_ops_cache_registry`, `test_tab_handle_attach`, `test_view_update_resolution` (6), `test_layer_column_baseline` (2), `test_thread_guard` (3), `test_debug_log_dialog_focus`, `test_sketch_mode_reentry`. `tests/ui_gtk` as a whole was not run. The 5 xfails include F's two strict ones (bed overrun refused; Connected on garbage). `test_unsupported_files_are_skipped`, which F reported failing on its baseline, passes on the merged head. The known timing-flaky USB test `test_a_stop_mid_stream_ends_it_within_a_chunk_with_one_stop` passed. `ruff` on touched files: 5 findings in 5 files this branch did not touch (`step_settings/dialog.py`, `device_settings_page.py`, `jog_widget.py`, `settings_dialog.py`, `pref_rows/base.py`), pre-existing and left alone. pyright was not run.

## NEEDS-OWNER: checks on a lab Mac, in this order

GPU rendering and macOS-only UI cannot be seen here: this was software Cairo under Xvfb, no AppKit menu bar, no native file chooser, no trackpad gestures, no Retina scaling.
1. Layer chip row (Item Properties): look, focus ring and Tab/arrows/Enter in the macOS build; one click moves, Cmd+Z undoes in one step; select shapes on two layers and read "Several layers".
2. Full-screen import: green button to full screen, Cmd+I ten times, then a Finder drag-drop. Then Esc in the chooser; leave and re-enter full screen while the dialog is open; zoom into a corner, then import; quit with unsaved changes while full screen. A chooser that opens on another Space = suspect macOS `Gtk.FileDialog`; a main window that vanishes after the chooser closes = focus restore (`PatchedDialogWindow.do_close_request` calls `parent.present()`); missing shapes = send the log line "Placed N imported item(s) at frame ...".
3. Import dialog sits inside the main window on macOS and the long dropdown values ("By layers and groups") fit.
4. Unsaved Changes while Job History is open (PT-01).
5. HiDPI canvas rendering and memory at large zoom with 50+ shapes (F's 16 MP per-shape cap, 2 GB budget): watch Activity Monitor.
6. Trackpad pinch/scroll zoom and pan after the pan/zoom test changes.
7. Tooltips that stick (PT-18) with a real mouse.
8. A damaged `config.yaml` on the Mac: app starts, `.corrupt` copy kept.

## Reproducing

Monkey: `scripts/monkey/README.md`; replay a failing run with `scripts/monkey/replay <outdir>`. Playtest clips and screenshots: `docs/screens/ui-polish/{A,C,E,G,playtest,retest}/` (about 30 MB of clips). Retest Astra answer: `docs/screens/ui-polish/retest/r01/astra-retest-01.md`.
