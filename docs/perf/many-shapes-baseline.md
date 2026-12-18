# Many shapes: scaling baseline

Baseline for the "too slow with many shapes" work (branch
`perf/many-shapes`). No app code was changed for it: only the bench
(`scripts/perf/scaling*.py`, `scripts/perf/ui_scaling.py`, a `scaling`
step in `scripts/perf/measure.py`). The raw numbers are in
`docs/perf/many-shapes-baseline.json`; this page is its reading.

Measured, not guessed: every number below comes from that JSON, one app
launch per N. Where this page says why something is slow, it says so
as a hypothesis for package B; the baseline itself only says which
actions grow how fast.

## Method

- **Machine**: AMD Ryzen 9 9900X (24 threads), AlmaLinux, Python 3.14,
  headless Xvfb at 2560 x 1600, GDK_SCALE=2, GTK Cairo software
  renderer (no GPU). Algorithmic costs carry to the Mac; absolute frame
  times do not (Mac frame-rate checks are NEEDS-OWNER).
- **Fixtures** (`scripts/perf/scaling_fixture.py`, deterministic, seed
  614, generated into `build/perf/scaling/`, not committed): N =
  100, 300, 1000, 3000, 10000 closed paths (rectangles, circles,
  hexagons, 2 to 6 mm wide), one per cell of a jittered grid over the
  ilab-614 bed (1400 x 900 mm), as a DXF on three DXF layers (contiguous
  thirds). DXF is what `many_shapes.dxf` is and what the importer turns
  into one workpiece per path. A DXF carries no groups, so a fifth of
  the shapes (groups of 5 consecutive shapes, every 25th) are put in
  `ItemGroup`s after the import, in one step, the way a document load
  installs them. Shapes 0 to 19 are never grouped (the array step's
  20-shape unit). (The first attempt made the groups with
  `GroupCmd.group_items` once per group: at 10000 shapes that setup alone
  ran over 15 minutes without finishing, which is itself a finding for
  package B; the command's cost is measured by `group_all`.)
- **Machine settings**: the bench config's machine with the ilab-614 bed;
  its driver name is set to RuidaDriver and its dialect to none, as
  `tests/perf/perf_encode.py` does, so the pipeline's encode node runs
  the Ruida encoder. The driver object stays the config's NoDeviceDriver:
  nothing connects to anything.
- **Run**: `scripts/with_xvfb.sh pixi run bench scaling --serial` (one
  app at a time, on the current display; `scaling` is not in the default
  step list). One launch per N, the actions in the order below on one
  document, a record written after each. Options and the subset/merge
  switches are at the top of `scripts/perf/scaling.py`
  (`PERF_SCALING_N`, `PERF_ACTIONS`, `PERF_SCALING_RUNS`,
  `PERF_SCALING_MERGE=1`, `PERF_SCALING_TIMEOUT_S`,
  `PERF_ACTION_TIMEOUT_S`, `PERF_FRAMES`). Fit and tables:
  `python scripts/perf/scaling_fit.py` (`docs/perf/many-shapes-baseline.json`).
  Tests of the generator and the fit: `tests/perf/test_scaling_tools.py`.
- **Per action** (`scripts/perf/ui_scaling.py`):
  - `settled_ms`: from the start of the action until the editor and the
    task manager had been quiet for the pipeline's debounce plus 0.2 s
    (so pipeline work and callbacks are in; the quiet window is not);
  - `call_ms`: the synchronous handler on the main thread;
  - `stall_ms`: the longest gap between ticks of a 5 ms GLib watchdog on
    the main loop, from the start to 0.25 s past the quiet moment: the
    longest time the main thread did not serve its loop (handler, signal
    fan-out, redraws, pipeline callbacks);
  - frame-driven gestures (`drag_all`, `pan`, `pan_selected`, `zoom`,
    `rubber_band`): 60 frames each, per-frame time before-paint to
    after-paint on the frame clock (p50/p95/max);
  - peak RSS during the action (`VmHWM`, reset before each action) and
    the RSS of the app plus its workers at its end;
  - `undo_delta` / `undo_top`: the change of the undo stack's depth and
    the name of its top: every mutating action must be one user-level
    undo step; `moved_mm` / `probe_pos_*`: proof that drag, nudge and
    auto layout moved a shape.
- **Cost used for the fits** (`scaling_fit.py`): `settled_ms` except for
  gestures (p95 frame ms), `copy_100` and `save_ryp` (`call_ms`: the
  settle after a save waited on unrelated pending work once, 4.7 s at
  N=1000), `job_ready_*`, `ruida_encode`, `preview_ready` (their own
  fields), `idle_cpu` (percent of one core, app plus workers).
  `log(cost) = log c + k log N`; `k` over every N that completed,
  `k_tail` over N >= 1000 (a `*` where fewer than two such points exist:
  then the slope over all N). Floors (the debounce, the settle polling)
  flatten `k` at small N, which is why `k_tail` is the number to read.
- **Targets**: `k_tail > 1.25` and more than 50 ms at the largest
  N >= 1000; or a timeout; or a longest stall over 100 ms at N=1000
  (250 ms at 3000); or a gesture whose p95 frame time at 3000 exceeds 1.5
  x that at 100. (The brief said "k clearly above 1"; 1.25 is where the
  line is drawn here, and the tables show every k so another line can be
  drawn.)
- One run per N, no repeats: run-to-run spread was checked only at
  N=100 (two launches: every action within a few percent, same
  `rd_sha256`). Treat differences under about 20 % as noise.

## What was driven, and how close it is to a user gesture

| action | driven through | note |
|---|---|---|
| import | `DocEditor.file.load_file_from_path` with the import dialog's default `PassthroughSpec` (what `ui_shapes.py` does) | the file chooser and dialog widgets are not driven; "accept to settled" starts at the load call |
| idle_cpu | nothing driven, 10 s after settling | CPU of the app plus workers |
| select_all | Gio action `select_all` (menu, Ctrl+A) | |
| drag_all | `WorkSurface.on_button_press`, `on_mouse_drag` per frame, `on_drag_end` | stand-in gesture object (no pointer headless); one way, 60 steps |
| nudge | `WorkSurface.on_key_pressed(Right)` | snapping on, as for the key |
| pan, zoom, pan_selected | the trackpad scroll/zoom handlers, as `ui_canvas.py` | |
| rubber_band | press on empty canvas, 60 drag steps, release | |
| layer_step_change | `ChangePropertyCommand` on the step's `cut_speed` through the history, as the step settings row commits it | the spin-row widget is not driven |
| layer_hide / layer_show | `LayerCmd.set_layer_visibility` (what the layer row's toggle calls) | |
| job_ready_recalculate / job_ready_after_edit | `Pipeline.recalculate()` or a speed edit, then `generate_job_artifact` until its callback | warm piece cache; cold generation of every piece is the import's settle minus `imported_ms` |
| ruida_encode | `build_rd_bytes(job.ops, machine, doc)` on the main thread, as the export callback runs it | its stall is the Export freeze, not a gesture |
| preview_ready | the Preview toggle (x16), until the model exists and plays | |
| group_all / ungroup_all | Gio actions `group` / `ungroup` with everything selected | |
| copy_100, paste_100 | the `copy_requested` / `paste_requested` signals Ctrl+C / Ctrl+V send, 100 selected | the system-clipboard image check is skipped |
| array_5x5 | `ArrayCmd.create_array` with 5 x 5 grid params on the 20-shape unit, then `select_items`, as the dialog's Apply does | the dialog is not opened |
| delete_all, undo_delete, redo_delete | Gio actions `remove`, `undo`, `redo` | |
| save_ryp, load_ryp | `FileCmd.save_project_to_path`, `MainWindow.load_project` | |
| auto_layout | Gio action `layout-pixel-perfect` with everything selected | capped at the action limit, then the task is cancelled |

Actions that did not settle within the action limit are recorded as `>180 s` (the limit of these runs)
and left out of the fits; so is an action that started while the one
before it was still busy.

## Limits and what the runs used

The numbers below were taken with a 180 s limit per action (and 3000 s
per launch for N=3000, 3600 s for N=10000). After the owner's steer the
bench defaults are **120 s per action and 15 min per N**: an action that
hits the limit is recorded as a timeout, the launch is killed (process
group, by pid) at the per-N limit with a stack dump of every thread
(`faulthandler`, SIGUSR1) and the action it was in (`in_progress`) kept
in the JSON. Settling also waits for the process's CPU use to fall under
15 % of a core: at 10000 shapes the main thread draws for minutes after
the editor reports quiet, and a redraw that is always pending starved the
harness's own idle callbacks (it now calls the main thread at default
priority).

## N = 10000: where it stood

The 10000 launch could not be finished and was stopped by hand after
1642 s (the cap at the time was 3600 s). What it recorded:

| action | result |
|---|---|
| import | settled at 979 s (16 min), longest stall 121 s; 400 groups installed in 3.4 s |
| idle_cpu | 1 % once settled (10 s window) |
| select_all | 2.5 s |
| drag_all | did not settle within 180 s |
| everything after | not reached |

**Stuck in** the harness's undo of the drag (the drag commits one
`Transform item(s)` CompositeCommand of 10000 matrix changes): stack of the
main thread at 100 % CPU, `history.undo` -> `CompositeCommand.undo` ->
`ChangePropertyCommand.undo` -> `Item.matrix` setter -> its signal ->
`item_properties._update_ui` (swiftcut/ui_gtk/doceditor/item_properties.py:224,
once per item). How long it had been in the undo when stopped is not known
(about two minutes by the launch's clock; the drag release itself and the
settle before it also took minutes). An earlier, discarded attempt showed
the same shape at the other end: with an always-pending redraw
(selection frame drawn per selected shape, `overlays.render_selection_frame`)
the main thread never went idle after the import. This is a hypothesis
list for package B, not a finding: per-item signals on undo/commit, and a
selection overlay that draws every selected shape.

## Results

Cells: times in ms unless the row says otherwise. Times were measured
against the tree with the group copy/paste/array fix (commit d38a20a2e), so
`paste_100` and `array_5x5` exercise the group-recreating code (20
shapes of the array unit are grouped first; the paste of 100 contains
whole groups where the first 100 shapes include them).

Cells: a number is a measurement; `>X s` is an action that did not settle within the cap; `not reached` is one the launch was killed before; `after a timeout` is one that started with the pipeline still busy from the one before (left out of the fits). k_tail is the slope over N >= 1000, `*` where fewer than two points exist there and it is the slope over every N.

### Cost per action (ms; idle_cpu in %)

| action (field) | N=100 | N=300 | N=1000 | N=3000 | N=10000 | k | k_tail |
|---|---|---|---|---|---|---|---|
| import (settled_ms) | 1337 | 2923 | 11710 | 84345 | 979355 | 1.44 | 1.92 |
| idle_cpu (cpu_pct) | 1 | 1 | 1 | 1 | 1 | 0.03 | 0.07 |
| select_all (settled_ms) | 16 | 28 | 646 | 806 | 2501 | 1.17 | 0.59 |
| drag_all (frame_ms_p95) | 8 | 11 | 21 | 50 | >180 s | 0.53 | 0.80 |
| nudge (settled_ms) | 985 | 2313 | 9568 | 90951 | not reached | 1.31 | 2.05 |
| pan_selected (frame_ms_p95) | 8 | 7 | 6 | 7 | not reached | -0.06 | 0.06 |
| pan (frame_ms_p95) | 6 | 6 | 5 | 6 | not reached | -0.02 | 0.06 |
| zoom (frame_ms_p95) | 7 | 6 | 7 | 8 | not reached | 0.05 | 0.18 |
| rubber_band (frame_ms_p95) | 11 | 17 | 40 | 131 | not reached | 0.73 | 1.07 |
| layer_step_change (settled_ms) | 948 | 2192 | 9866 | 67411 | not reached | 1.25 | 1.75 |
| layer_hide (settled_ms) | 941 | 1884 | 8791 | 58841 | not reached | 1.22 | 1.73 |
| layer_show (settled_ms) | 934 | 2134 | 9499 | 66059 | not reached | 1.25 | 1.77 |
| job_ready_recalculate (job_ready_ms) | 71 | 231 | 1492 | 14135 | not reached | 1.56 | 2.05 |
| job_ready_after_edit (job_ready_ms) | 292 | 474 | 1931 | 14549 | not reached | 1.15 | 1.84 |
| ruida_encode (encode_ms) | 8 | 24 | 80 | 229 | not reached | 0.99 | 0.96 |
| preview_ready (preview_ready_ms) | 3 | 5 | 7 | 8 | not reached | 0.31 | 0.14 |
| group_all (settled_ms) | 25 | 656 | 771 | 1645 | not reached | 1.11 | 0.69 |
| ungroup_all (settled_ms) | 15 | 39 | 755 | 1229 | not reached | 1.42 | 0.44 |
| copy_100 (call_ms) | 2 | 58 | 3 | 6 | not reached | -0.01 | 0.53 |
| paste_100 (settled_ms) | 1385 | 2763 | 9754 | 75250 | not reached | 1.16 | 1.86 |
| array_5x5 (settled_ms) | 6522 | 9596 | 17843 | 97269 | not reached | 0.76 | 1.54 |
| delete_all (settled_ms) | 236 | 272 | 928 | 2390 | not reached | 0.72 | 0.86 |
| undo_delete (settled_ms) | 1010 | 2169 | 11043 | 69365 | not reached | 1.26 | 1.67 |
| redo_delete (settled_ms) | 231 | 261 | 436 | 1777 | not reached | 0.58 | 1.28 |
| save_ryp (call_ms) | 7 | 16 | 45 | 140 | not reached | 0.88 | 1.03 |
| load_ryp (settled_ms) | 1069 | 2585 | 14916 | 117096 | not reached | 1.39 | 1.88 |
| auto_layout (settled_ms) | 2102 | 11856 | 94952 | >180 s | not reached | 1.66 | 1.66* |

### Longest main-thread stall (ms)

| action (field) | N=100 | N=300 | N=1000 | N=3000 | N=10000 | k | k_tail |
|---|---|---|---|---|---|---|---|
| import (stall) | 65 | 265 | 1602 | 10331 | 120813 | 1.74 | - |
| idle_cpu (stall) | 6 | 6 | 6 | 6 | 6 | -0.01 | - |
| select_all (stall) | 11 | 17 | 41 | 152 | 1699 | 1.30 | - |
| drag_all (stall) | 67 | 394 | 2246 | 19146 | >180 s | 1.68 | - |
| nudge (stall) | 55 | 255 | 2293 | 19123 | not reached | 1.87 | - |
| pan_selected (stall) | 14 | 16 | 23 | 58 | not reached | 0.54 | - |
| pan (stall) | 13 | 14 | 21 | 43 | not reached | 0.49 | - |
| zoom (stall) | 12 | 13 | 17 | 255 | not reached | 1.29 | - |
| rubber_band (stall) | 15 | 18 | 43 | 327 | not reached | 1.25 | - |
| layer_step_change (stall) | 69 | 228 | 889 | 9937 | not reached | 1.63 | - |
| layer_hide (stall) | 54 | 239 | 1223 | 13088 | not reached | 1.73 | - |
| layer_show (stall) | 55 | 158 | 1260 | 13284 | not reached | 1.92 | - |
| job_ready_recalculate (stall) | 55 | 158 | 1079 | 12800 | not reached | 1.90 | - |
| job_ready_after_edit (stall) | 67 | 173 | 1015 | 8774 | not reached | 1.70 | - |
| ruida_encode (stall) | 8 | 25 | 83 | 233 | not reached | 0.96 | - |
| preview_ready (stall) | 8 | 10 | 16 | 36 | not reached | 0.57 | - |
| group_all (stall) | 26 | 69 | 244 | 1210 | not reached | 1.24 | - |
| ungroup_all (stall) | 17 | 44 | 154 | 683 | not reached | 1.19 | - |
| copy_100 (stall) | 10 | 62 | 17 | 38 | not reached | -0.23 | - |
| paste_100 (stall) | 139 | 206 | 957 | 7874 | not reached | 1.58 | - |
| array_5x5 (stall) | 904 | 1138 | 2099 | 12732 | not reached | 1.04 | - |
| delete_all (stall) | 75 | 112 | 321 | 1775 | not reached | 1.19 | - |
| undo_delete (stall) | 83 | 289 | 1312 | 11031 | not reached | 1.58 | - |
| redo_delete (stall) | 32 | 58 | 250 | 1616 | not reached | 1.44 | - |
| save_ryp (stall) | 11 | 20 | 47 | 144 | not reached | 0.86 | - |
| load_ryp (stall) | 182 | 481 | 2911 | 30476 | not reached | 1.80 | - |
| auto_layout (stall) | 63 | 260 | 2367 | >180 s | not reached | 1.84 | - |

### Peak RSS during the action (MB)

| action (field) | N=100 | N=300 | N=1000 | N=3000 | N=10000 | k | k_tail |
|---|---|---|---|---|---|---|---|
| import (rss) | 440 | 514 | 647 | 1023 | 2353 | 1.74 | - |
| idle_cpu (rss) | 431 | 514 | 638 | 973 | 2212 | -0.01 | - |
| select_all (rss) | 431 | 514 | 638 | 979 | 2218 | 1.30 | - |
| drag_all (rss) | 453 | 529 | 668 | 1067 | >180 s | 1.68 | - |
| nudge (rss) | 477 | 560 | 692 | 1090 | not reached | 1.87 | - |
| pan_selected (rss) | 502 | 594 | 704 | 1079 | not reached | 0.54 | - |
| pan (rss) | 503 | 595 | 706 | 1080 | not reached | 0.49 | - |
| zoom (rss) | 488 | 579 | 687 | 1064 | not reached | 1.29 | - |
| rubber_band (rss) | 488 | 579 | 687 | 1064 | not reached | 1.25 | - |
| layer_step_change (rss) | 506 | 589 | 712 | 1138 | not reached | 1.63 | - |
| layer_hide (rss) | 505 | 599 | 723 | 1112 | not reached | 1.73 | - |
| layer_show (rss) | 510 | 605 | 733 | 1108 | not reached | 1.92 | - |
| job_ready_recalculate (rss) | 516 | 624 | 761 | 1131 | not reached | 1.90 | - |
| job_ready_after_edit (rss) | 521 | 631 | 764 | 1137 | not reached | 1.70 | - |
| ruida_encode (rss) | 519 | 626 | 750 | 1089 | not reached | 0.96 | - |
| preview_ready (rss) | 520 | 627 | 751 | 1091 | not reached | 0.57 | - |
| group_all (rss) | 520 | 636 | 762 | 1148 | not reached | 1.24 | - |
| ungroup_all (rss) | 519 | 636 | 763 | 1149 | not reached | 1.19 | - |
| copy_100 (rss) | 520 | 636 | 764 | 1149 | not reached | -0.23 | - |
| paste_100 (rss) | 556 | 670 | 792 | 1200 | not reached | 1.58 | - |
| array_5x5 (rss) | 627 | 750 | 851 | 1213 | not reached | 1.04 | - |
| delete_all (rss) | 623 | 745 | 832 | 1183 | not reached | 1.19 | - |
| undo_delete (rss) | 629 | 765 | 853 | 1251 | not reached | 1.58 | - |
| redo_delete (rss) | 589 | 720 | 802 | 1146 | not reached | 1.44 | - |
| save_ryp (rss) | 579 | 718 | 801 | 1158 | not reached | 0.86 | - |
| load_ryp (rss) | 590 | 744 | 892 | 1483 | not reached | 1.80 | - |
| auto_layout (rss) | 604 | 765 | 941 | >180 s | not reached | 1.84 | - |

### Ranking by growth exponent (k_tail, N >= 1000)

| rank | action | k_tail | k | ms @1000 | ms @3000 |
|---|---|---|---|---|---|
| 1 | nudge | 2.05 | 1.31 | 9568 | 90951 |
| 2 | job_ready_recalculate | 2.05 | 1.56 | 1492 | 14135 |
| 3 | import | 1.92 | 1.44 | 11710 | 84345 |
| 4 | load_ryp | 1.88 | 1.39 | 14916 | 117096 |
| 5 | paste_100 | 1.86 | 1.16 | 9754 | 75250 |
| 6 | job_ready_after_edit | 1.84 | 1.15 | 1931 | 14549 |
| 7 | layer_show | 1.77 | 1.25 | 9499 | 66059 |
| 8 | layer_step_change | 1.75 | 1.25 | 9866 | 67411 |
| 9 | layer_hide | 1.73 | 1.22 | 8791 | 58841 |
| 10 | undo_delete | 1.67 | 1.26 | 11043 | 69365 |
| 11 | auto_layout | 1.66* | 1.66 | 94952 | - |
| 12 | array_5x5 | 1.54 | 0.76 | 17843 | 97269 |
| 13 | redo_delete | 1.28 | 0.58 | 436 | 1777 |
| 14 | rubber_band | 1.07 | 0.73 | 40 | 131 |
| 15 | save_ryp | 1.03 | 0.88 | 45 | 140 |
| 16 | ruida_encode | 0.96 | 0.99 | 80 | 229 |
| 17 | delete_all | 0.86 | 0.72 | 928 | 2390 |
| 18 | drag_all | 0.80 | 0.53 | 21 | 50 |
| 19 | group_all | 0.69 | 1.11 | 771 | 1645 |
| 20 | select_all | 0.59 | 1.17 | 646 | 806 |
| 21 | copy_100 | 0.53 | -0.01 | 3 | 6 |
| 22 | ungroup_all | 0.44 | 1.42 | 755 | 1229 |
| 23 | zoom | 0.18 | 0.05 | 7 | 8 |
| 24 | preview_ready | 0.14 | 0.31 | 7 | 8 |
| 25 | idle_cpu | 0.07 | 0.03 | 1 | 1 |
| 26 | pan_selected | 0.06 | -0.06 | 6 | 7 |
| 27 | pan | 0.06 | -0.02 | 5 | 6 |

### Ranking by absolute cost at N=1000

| rank | action | cost ms | stall ms | k_tail |
|---|---|---|---|---|
| 1 | auto_layout | 94952 | 2367 | 1.66* |
| 2 | array_5x5 | 17843 | 2099 | 1.54 |
| 3 | load_ryp | 14916 | 2911 | 1.88 |
| 4 | import | 11710 | 1602 | 1.92 |
| 5 | undo_delete | 11043 | 1312 | 1.67 |
| 6 | layer_step_change | 9866 | 889 | 1.75 |
| 7 | paste_100 | 9754 | 957 | 1.86 |
| 8 | nudge | 9568 | 2293 | 2.05 |
| 9 | layer_show | 9499 | 1260 | 1.77 |
| 10 | layer_hide | 8791 | 1223 | 1.73 |
| 11 | job_ready_after_edit | 1931 | 1015 | 1.84 |
| 12 | job_ready_recalculate | 1492 | 1079 | 2.05 |
| 13 | delete_all | 928 | 321 | 0.86 |
| 14 | group_all | 771 | 244 | 0.69 |
| 15 | ungroup_all | 755 | 154 | 0.44 |
| 16 | select_all | 646 | 41 | 0.59 |
| 17 | redo_delete | 436 | 250 | 1.28 |
| 18 | ruida_encode | 80 | 83 | 0.96 |
| 19 | save_ryp | 45 | 47 | 1.03 |
| 20 | rubber_band | 40 | 43 | 1.07 |
| 21 | drag_all | 21 | 2246 | 0.80 |
| 22 | preview_ready | 7 | 16 | 0.14 |
| 23 | zoom | 7 | 17 | 0.18 |
| 24 | pan_selected | 6 | 23 | 0.06 |
| 25 | pan | 5 | 21 | 0.06 |
| 26 | copy_100 | 3 | 17 | 0.53 |

### Ranking by absolute cost at N=3000

| rank | action | cost ms | stall ms | k_tail |
|---|---|---|---|---|
| 1 | load_ryp | 117096 | 30476 | 1.88 |
| 2 | array_5x5 | 97269 | 12732 | 1.54 |
| 3 | nudge | 90951 | 19123 | 2.05 |
| 4 | import | 84345 | 10331 | 1.92 |
| 5 | paste_100 | 75250 | 7874 | 1.86 |
| 6 | undo_delete | 69365 | 11031 | 1.67 |
| 7 | layer_step_change | 67411 | 9937 | 1.75 |
| 8 | layer_show | 66059 | 13284 | 1.77 |
| 9 | layer_hide | 58841 | 13088 | 1.73 |
| 10 | job_ready_after_edit | 14549 | 8774 | 1.84 |
| 11 | job_ready_recalculate | 14135 | 12800 | 2.05 |
| 12 | delete_all | 2390 | 1775 | 0.86 |
| 13 | redo_delete | 1777 | 1616 | 1.28 |
| 14 | group_all | 1645 | 1210 | 0.69 |
| 15 | ungroup_all | 1229 | 683 | 0.44 |
| 16 | select_all | 806 | 152 | 0.59 |
| 17 | ruida_encode | 229 | 233 | 0.96 |
| 18 | save_ryp | 140 | 144 | 1.03 |
| 19 | rubber_band | 131 | 327 | 1.07 |
| 20 | drag_all | 50 | 19146 | 0.80 |
| 21 | preview_ready | 8 | 36 | 0.14 |
| 22 | zoom | 8 | 255 | 0.18 |
| 23 | pan_selected | 7 | 58 | 0.06 |
| 24 | copy_100 | 6 | 38 | 0.53 |
| 25 | pan | 6 | 43 | 0.06 |

### Targets

- **import**: k_tail 1.92 and 979355 ms at N=10000; stall 1602 ms at N=1000; stall 10331 ms at N=3000
- **drag_all**: timed out at N=10000 (>180 s); stall 2246 ms at N=1000; stall 19146 ms at N=3000; frame p95 49.9 ms at 3000 vs 8.2 at 100
- **nudge**: k_tail 2.05 and 90951 ms at N=3000; stall 2293 ms at N=1000; stall 19123 ms at N=3000
- **zoom**: stall 255 ms at N=3000
- **rubber_band**: stall 327 ms at N=3000; frame p95 130.6 ms at 3000 vs 11.0 at 100
- **layer_step_change**: k_tail 1.75 and 67411 ms at N=3000; stall 889 ms at N=1000; stall 9937 ms at N=3000
- **layer_hide**: k_tail 1.73 and 58841 ms at N=3000; stall 1223 ms at N=1000; stall 13088 ms at N=3000
- **layer_show**: k_tail 1.77 and 66059 ms at N=3000; stall 1260 ms at N=1000; stall 13284 ms at N=3000
- **job_ready_recalculate**: k_tail 2.05 and 14135 ms at N=3000; stall 1079 ms at N=1000; stall 12800 ms at N=3000
- **job_ready_after_edit**: k_tail 1.84 and 14549 ms at N=3000; stall 1015 ms at N=1000; stall 8774 ms at N=3000
- **group_all**: stall 244 ms at N=1000; stall 1210 ms at N=3000
- **ungroup_all**: stall 154 ms at N=1000; stall 683 ms at N=3000
- **paste_100**: k_tail 1.86 and 75250 ms at N=3000; stall 957 ms at N=1000; stall 7874 ms at N=3000
- **array_5x5**: k_tail 1.54 and 97269 ms at N=3000; stall 2099 ms at N=1000; stall 12732 ms at N=3000
- **delete_all**: stall 321 ms at N=1000; stall 1775 ms at N=3000
- **undo_delete**: k_tail 1.67 and 69365 ms at N=3000; stall 1312 ms at N=1000; stall 11031 ms at N=3000
- **redo_delete**: k_tail 1.28 and 1777 ms at N=3000; stall 250 ms at N=1000; stall 1616 ms at N=3000
- **load_ryp**: k_tail 1.88 and 117096 ms at N=3000; stall 2911 ms at N=1000; stall 30476 ms at N=3000
- **auto_layout**: k_tail 1.66 and 94952 ms at N=1000; timed out at N=3000 (>180 s); stall 2367 ms at N=1000

Actions without a target: idle_cpu, select_all, pan_selected, pan, ruida_encode, preview_ready, copy_100, save_ryp


## Reading

**Targets (package B starts here).** Everything in the Targets list above.
Worst by growth: `nudge`, `job_ready_*`, `import`, `load_ryp`,
`paste_100`, the three layer actions (`layer_step_change`, `layer_hide`,
`layer_show`), `undo_delete`, `auto_layout`, `array_5x5`. Every
interactive action that touches all shapes has a stall over 100 ms at
N=1000 (nudge 2.3 s, drag release 2.2 s, layer step 0.9 s, undo of a
delete 1.3 s, group 0.24 s, delete 0.32 s); at 3000 the worst are
`load_ryp` 30 s, `nudge` 19 s, `drag_all` release 19 s, `layer_*` 10 to
13 s, `array_5x5` 13 s, `paste_100` 8 s.

**Already about linear (or flat), no target**: `select_all` (k_tail 0.59,
0.8 s at 3000), `ruida_encode` (k 0.96, 80 ms at 1000, 230 ms at 3000),
`save_ryp` (k 1.03, 140 ms at 3000), `copy_100`, `pan`, `pan_selected`,
`zoom` (frame p95 flat at 5 to 8 ms: panning and zooming are cheap
because the ops are hidden during the gesture), `preview_ready` (about 8
ms: the preview model caps its segments), `idle_cpu` (1 %), and the
frame time of `drag_all` itself (p95 8 to 50 ms; the cost is the
release, see its stall). `delete_all`, `redo_delete`, `group_all`,
`ungroup_all` are about linear in time but their stall at 1000 is over
the 100 ms line.

**Peak memory** (whole run's peak RSS during an action, MB): N=100 about
450 to 650, N=300 520 to 760, N=1000 650 to 910, N=3000 950 to 1650 (the
tables above). Roughly 0.35 MB per shape plus a base of 400 MB. The memory
rule of the project (no more than +25 % at 3000) is judged against this
table.

**Job bytes.** `ruida_encode` records the SHA-256 of the encoded job after
the speed edit of `job_ready_after_edit` (the document state is the same
every run). It was identical across the two launches at N=100 and across
the earlier and later runs at N=100 and N=300 (the first, group-by-group,
setup and the final one-step setup give the same document): 100:
`7167d9570a7d...`, 300: `31b867e348...`. These are the reference values
for package C's byte-identical check; the JSON holds the full digests for
every N.

**Not measured / caveats.**
- Software Cairo on Xvfb: frame times are not the Mac's. Mac frame-rate
  checks are NEEDS-OWNER.
- One launch per N: differences under about 20 % are noise. Known noisy
  cells: `group_all`/`ungroup_all`/`copy_100` at 100 and 300 (a stray
  settle wait), `select_all` at 1000 (646 ms against 28 at 300; the
  CPU-aware settle waited on canvas work after the previous action).
- The import dialog, the file chooser, the array dialog and the step
  settings widgets are not driven; their handlers' commands are.
- The job is warm (per-piece ops cached) in `job_ready_*`; the cold
  generation of every piece is part of the `import` settle.
- `ruida_encode` runs on the main thread, as the Export callback does.
- `auto_layout` timed out at 3000 (>180 s) and was not run at 10000: at
  1000 it takes 95 s.
- N=10000 beyond import and select_all is not measured (see above); it
  is a goal for after the fixes, not a gate.
