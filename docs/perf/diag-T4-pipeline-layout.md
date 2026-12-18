# T4: why job-ready and Auto Layout grow like N squared

Diagnosis only (no app code changed). Tooling, all in `scripts/perf/diag/`:
`run_t4.py` + `diag_t4.py` (the `ui_scaling` scenario with monkeypatched
timers and counters on the pipeline, a per-thread sampling profiler, an optional
cProfile of `_reattach`, and the `DIAG_FASTFANOUT=1` experiment),
`layout_t4.py` (offline profile of `shared.placement.arrange` on the
argument tuple of a real Auto Layout run, pickled by `diag_t4.py`),
`layout_cull_t4.py`, `layout_proto_t4.py`.
Compact data of every run (counts, sends, records; samples stripped):
`docs/perf/diag-T4-data.json`. Raw outputs (with samples and cProfile):
`/tmp/claude-1001/s/371748794034/scratchpad/diagT4/` (not committed).

How to run (the `dbus-run-session` and private state dir are needed when
another SwiftCut runs, else the app exits rc 0 with "No window created"):

    XDG_STATE_HOME=<private dir> PERF_GUARD_PORT=<free port> [DIAG_CPROFILE=1] \
      [DIAG_FASTFANOUT=1] dbus-run-session -- scripts/with_xvfb.sh pixi run \
      python scripts/perf/diag/run_t4.py N <outdir> \
      job_ready_recalculate,job_ready_after_edit,ruida_encode,auto_layout

`auto_layout` also writes `<outdir>/layout_args_<pieces>.pkl`, the input of
`layout_t4.py`, `layout_cull_t4.py` and `layout_proto_t4.py`.

Method notes. Same fixture, same document state as the baseline (the actions
that were undone in the baseline are skipped, and the job SHA-256 after
`job_ready_after_edit` equals the baseline's at N=100, 300, 1000 and 3000:
the instrumentation does not change the job). Other diagnosis agents ran apps
at the same time, so absolute times carry a few tens of percent of noise;
exponents and shares do not. Counts are exact for the signals and functions
that were reached (see the caveats below). "Share" = wall of the function
(from the monkeypatch timers) over the action's `job_ready_ms` or over the
main thread's callback time, as stated.

Caveats of the instrumentation, found in review. (1) The uiscript runs after
the window exists, so class patches do not reach bound methods that were
connected to a signal earlier: `IntentController._on_doc_changed`,
`Pipeline._on_wp_output` and `ViewManager.on_workpiece_artifact_ready` read 0
or none in the data and are not measured; the number of doc events that reach
the controller is therefore known only through its `_schedule_rebuild` calls
(one per action). (2) In the runs before `h1000`, `_on_completed` and
`_on_batch_progress` were wrapped twice (counts and walls doubled); the
committed JSON and the numbers in this page are halved/corrected.

## 1. Where the pipeline's compute really runs

- `IntentController._rebuild` (`pipeline/intent_controller.py:380-455`) runs
  `IntentBuilder.build` and `run_intent` on one task-manager thread
  ("intent-rebuild"). `build` fans the per-workpiece `_wp_stage` calls out to
  the asyncio loop's thread pool (`intent_builder.py:_build_workpiece_nodes`).
  The node compute itself is raygeo (Rust, rayon threads); on a cache hit it
  does nothing but call back.
- Each finished node calls `_on_completed` on a rayon thread **with the GIL**
  (`intent_controller.py:469`), which queues `_reattach` on the GTK main thread
  (`schedule_on_main_thread`, line 523). All N workpiece nodes are completed
  and reattached in every generation, changed or not (counts below).
- So the wall of a rebuild is mostly the main thread draining N callbacks:
  `run_intent` shows 9.1 s of wall at N=3000 with 0.003 s of CPU in the
  worker thread. That this is waiting for the GIL (and for the queue) is
  supported by the experiment below: with the main thread's fan-out routed,
  the same `run_intent` takes 1.0 s (N=3000) and 0.29 s (N=1000, 1.27 s
  before).
- Auto Layout: `NestLayoutStrategy` is built on the main thread
  (22 ms at N=1000), then `arrange` runs in a worker **process**
  (`layout_cmd.py:366`, `run_process`), the result is applied on the main
  thread. It is pure numpy and raygeo calls: nothing of it is in the GIL fight.

## 2. Pipeline: job_ready_recalculate / job_ready_after_edit

Measured at N=100 / 300 / 1000 / 3000 (instrumented runs; `job_ready_ms`):
recalculate 84 / 468 / 1743 / 16920, after_edit 321 / 787 / 2239 / 17157
(baseline: 71 / 231 / 1492 / 14135 and 292 / 474 / 1931 / 14549).

Per-rebuild counts (identical in every action at that N; N=1000 shown):

| count | recalculate | after_edit | note |
|---|---|---|---|
| rebuilds started | 1 | 1 | no cancel/restart storm: `_schedule_rebuild` called once (after_edit) or `force_rebuild` once; at import 4 calls, 3 debounce restarts, 1 rebuild |
| `_wp_stage` (workpieces re-prepared) | 1000 | 1000 | all N every time, 0.047-0.050 s |
| `_compute_token` | 1000 (+6 aggregate) | same | 0.026-0.028 s |
| compute-cache misses (nodes with progress "start" messages, 9 per computed node) | 0 | about 333 (2997 msgs) | the speed edit changes one layer of three; import 1000 misses (9000 msgs) |
| compute-cache hits | 1000 | about 667 | inferred from progress messages (raygeo exposes no hit counter) |
| `_on_completed` (workpiece nodes; 1006 incl. step/job) | 1000 | 1000 | hits and misses alike |
| `_reattach` on the main thread | 1005 | 1005 | 1.59 s / 1.64 s wall, 1.45 s CPU |
| `_on_batch_progress` calls (rayon thread, each queues a main-thread call) | 2037 | 5034 | `_update_rebuild_progress` the same count, 0.055 s / 0.245 s |
| `schedule_on_main_thread` calls | 3044 | 6041 | = N reattach + 1 per progress message + a few |
| `_update_actions_and_ui` (mainwindow.py:1892, per task update) | 341 | 360 | each builds the workpiece list twice, see P2 |

### Ranked causes (N=1000 unless stated)

**P1. Every workpiece artifact is broadcast to every canvas element (N x N
handler calls).** Fact: each `WorkPieceElement.__init__` connects four
bound methods to the ViewManager's signals with no sender filter
(`ui_gtk/canvas2d/elements/workpiece.py:174-185`: `source_artifact_ready`,
`view_artifact_updated`, `view_artifact_created`, `generation_finished`), and
the handler returns at once unless the uid is its own (`workpiece.py:588`,
`:613`, `:1168`). `ViewManager` sends them once per workpiece
(`pipeline/view/view_manager.py:485` source_artifact_ready from
`on_workpiece_artifact_ready`, `:747` view_artifact_created, `:763`
generation_finished), so a send costs N receiver calls (blinker's
`receivers_for` and `iscoroutinefunction` per receiver, then the call).
Measured (sends on the main thread, `main_thread_sends` in diag.json):
`:485` 1000 sends, 1,000,000 receiver calls, 1.03-1.18 s; `:763` 1000 sends,
1,000,000 receiver calls, 1.36-1.40 s; receiver calls are exactly N^2
(10^4, 9x10^4, 10^6, 9x10^6 at N=100/300/1000/3000) at about 1.2-1.4 us each.
Share: `:485` is 71 % of `_reattach` wall (1.13 of 1.59 s) and about 65 % of
`job_ready_ms`; `:763` runs in the view-render completion callbacks and adds
another 1.4 s to the main-thread stall. At N=3000: `:485` 13.4-14.0 s, `:763`
18.1-18.5 s (of `job_ready_ms` 17 s).
A/B experiment (monkeypatch of the live ViewManager so each signal calls
only the receiver of that workpiece; `DIAG_FASTFANOUT=1`, no product change,
same job SHA-256):
`job_ready_recalculate` 1743 -> 577 ms (N=1000), 16920 -> 2465 ms (N=3000);
`job_ready_after_edit` 2239 -> 1145 ms and 17157 -> 3434 ms;
longest main-thread stall 978 -> 305 ms (N=1000) and 11260 -> 1494 ms
(N=3000; baseline 12800 ms, target 250 ms at 3000); settle after recalculate
9.2 s -> 4.3 s (N=1000), 75 s -> 19.6 s (N=3000).

**P2. `doc.all_workpieces` rebuilt per callback, from three sites.** Fact:
`Doc.all_workpieces` (`core/doc.py:355`) walks the whole tree and builds an
N-item list (`Item.get_descendants`, `core/item.py:736`). Callers at
N=1000 (caller attribution with `sys._getframe`, `h1000`; per action):
`view_manager.py:434` (`any(wp.uid == workpiece.uid for wp in doc.all_workpieces)`
in `on_workpiece_artifact_ready`, once per workpiece): 1000 calls, 0.083-0.089 s;
`core/doc.py:511 has_workpiece()` (`bool(self.all_workpieces)`, called twice per
UI refresh from `mainwindow.py:1831,1834`): 682-720 calls, 0.084-0.095 s;
`mainwindow.py:1892` in `_update_actions_and_ui`: 341-360 calls, 0.030 s.
Total 0.20 s at N=1000, about 13 % of the 1.5 s `_reattach` wall; the share
under `view_manager.py:434` alone is 5-6 %. At N=3000 the total is 1.9 s
(6031 calls, exponent 2.0; callers not split there) and, once P1 is routed away,
it is 1.55 s of the remaining 1.6 s of `_reattach` wall. Two of the three sites
are UI refreshes driven by progress messages (P4), not by the artifacts; a fix
must cover all three (a uid index for the first, an O(1) "is there any
workpiece" for the second).

**P3. All N nodes are re-attached, re-stored and re-rendered on every
rebuild, changed or not.** Fact: `_on_completed` (`intent_controller.py:469-523`)
queues `_reattach` for every completed node; `Pipeline._on_wp_output`
(`pipeline.py:320-345`) creates a new `WorkPieceArtifact`, `store.put`s it
and releases the old handle every time; the new handle key differs, so
`on_workpiece_artifact_ready` takes the "not same artifact" branch
(`view_manager.py:470-495`): `request_view_render` for each of the N
workpieces plus the broadcast of P1. A recalculate that hit the cache for
all 1000 nodes still does 1000 x (reattach + put + view render). This is why
one edit of one shape costs O(N) callbacks in the first place, and why
`settled_ms` (8.4 s at N=1000) is five times `job_ready_ms` (1.7 s): the view
renders after the job is ready are the tail. The tail itself was not
dissected here (canvas worker threads in `render_to_pixels`).
No separate number: it multiplies P1 and P2 (N callbacks each).

**P4. Progress message flood, and the UI refresh it drives.** Fact: raygeo calls
`_on_batch_progress` (`intent_controller.py:526`) 5034 times in the N=1000
after_edit (333 nodes computed: 9 "start" messages each, about 15 messages
each in all); each queues a main-thread `_update_rebuild_progress`
(line 545) which builds a status string (gettext lookups that hit the file
system, `status_messages.py` via `gettext.find`: 63 of 936 main-thread
samples), updates the task, whose `tasks_updated` fan-out reaches
`ui_gtk/mainwindow.py:_on_tasks_changed_idle` -> `_update_actions_and_ui`
(about 350 per action) and the progress bar (`tasker/manager.py:889`: 9005
sends, 0.18 s). Linear in computed nodes: N=1000 after_edit 0.245 s
(`_update_rebuild_progress`) + 0.18 s (task fan-out) on the main thread, about
20 % of the action; N=3000 `_on_batch_progress` about 1.4 s wall (corrected).
Designs: **A.** coalesce in the controller: keep the latest `(fraction,
active window)` and schedule one main-thread update per 100 ms timer instead
of one idle callback per message (`intent_controller.py:526-560`), with the
final tick always delivered; **B.** keep per-message delivery but make it
cheap: translate the fixed labels once (`status_messages.py`), and debounce
`_update_actions_and_ui` (`mainwindow.py:1646-1669`) so a burst of task
updates refreshes the actions once, which also removes the two
`has_workpiece` list builds per refresh.

**P4b. G-code preview refresh at the end of the job (constant).** Fact: the
`job:encode` reattach sends `job_generation_finished` (`intent_controller.py:666`
-> `pipeline.py:422` -> `mainwindow.py:1487 -> 1457 -> 1427 -> 986` ->
`gcodeedit/editor.py:154 set_text` + highlighter): 0.20-0.22 s on the main
thread at N=1000 and at N=3000 alike (the preview is capped), 35 % of the
routed job-ready time at N=1000 (577 ms) and 8 % at N=3000 (2465 ms). It does
not grow with N, so it is a floor after P1-P3, not a cause of the growth.

**P5 (ruled out). The Python side of the builder.** `IntentBuilder.build` is
0.022 / 0.050 / 0.124 / 0.330 s at N=100/300/1000/3000 (linear, k 1.04):
1.4-2.1 % of the action at N=3000, 5.5 % at N=1000. Of that, `_wp_stage`
(`build_compute_payload` + `populate_payload` + `_build_transformer_specs`)
0.141 s, `_compute_token` 0.078 s, `_aggregate_token` (hashing N placement
matrices) 0.037 s, `_hash_int`/`_canonical` 0.044 / 0.032 s at N=3000.
`_stock_revision` is not exercised (the fixture has no stock item; static
read: O(stock items) per position-sensitive workpiece x step, would matter
only with a stock and many workpieces). The cross-thread
`run_coroutine_threadsafe(...).result()` is 3 calls per build.
`_refresh_key_to_item_map` 0.0001 s (N=100), not measurable. A per-workpiece
memo of the prepared payload would save at most about 0.3 s at N=3000 and is
not worth doing before P1-P3.

**P6 (ruled out). Concatenation/encode nodes.** Not separable from GIL
waits in `run_intent`; `ruida_encode` (the Python encoder, run on the main
thread as Export does) is linear: 8.4 / 24 / 80.8 / 247-267 ms at N=100 /
300 / 1000 / 3000, op counts 7138 at N=1000, k 0.96, about 11 us per op
(`_handle_command` in `machine/driver/ruida/ruida_encoder.py`, protected,
not changed). Confirmed linear; 0.9 s extrapolated at N=10000.

### Designs for P1-P3 (Package C should let these compete)

P1 (the biggest, the only one proven by experiment):
- **A. Keyed dispatch in ViewManager.** `ViewManager` keeps
  `{workpiece_uid: [receivers]}` per signal (`connect_for(uid, ...)`) and
  sends only to those. Files: `pipeline/view/view_manager.py` (4 send sites +
  new connect API), `ui_gtk/canvas2d/elements/workpiece.py:174-185` (connect
  and, important, disconnect on element removal). This is what the
  experiment did. Risk: other connectors of these signals
  (`grep source_artifact_ready|view_artifact_|generation_finished`) must be
  moved or keep an ANY list.
- **B. One subscriber at canvas level.** `WorkSurface` (or the existing
  element `registry`, `workpiece.py:171`) connects once and looks up the
  element by uid in a dict; elements drop their four connections. Files:
  `ui_gtk/canvas2d/surface.py` (or registry), `elements/workpiece.py`. Fewer
  moving parts in `pipeline/`, UI-only change; the dict is also what P2 needs.
- **C. Batch signals.** One `artifacts_ready(list)` per rebuild instead of N
  sends. Larger change to handler signatures; combine with P3.
Check: job SHA-256 unchanged (not touched), UI check that canvas views still
update after step edits (manual / `ui_shapes.py`), receiver-call count per
action (`diag_t4.py` counter) must fall from N^2 to N.

P2: **A.** uid set/dict on `Doc` maintained on add/remove (`core/doc.py`,
invalidated by `descendant_added/removed`); **B.** the ViewManager asks the
pipeline's `_workpieces_by_uid` (`intent_controller.py:692`) that the
rebuild already builds per generation (no `core/` change, but a stale map
between rebuild and callback needs care); **C.** drop the check: the
`doc.descendant_removed` handler (`view_manager.py:_on_doc_item_removed`)
already drops removed workpieces' handles. Files: `view_manager.py:433` (+
`core/doc.py` for A).

P3 (removes the N from every edit, the structural fix):
- **A. Diff by token.** The builder already computes each node's
  `version_token` (`intent_builder.py:_compute_token`). The controller keeps
  `{key: token}` of the last delivered generation and `_on_completed` skips
  `_reattach` for a node whose token is unchanged and whose artifact is
  already attached. Files: `pipeline/intent_controller.py` (`_on_completed`,
  `_refresh_key_to_item_map`), small. Risk: handles released elsewhere
  (view clear, document reload) need the map cleared (`set_doc`,
  `set_machine`).
- **B. Per-workpiece version stamp** (`geometry_revision`, `transform_revision`
  plus the step's cache params) compared in `Pipeline._on_wp_output` to keep
  the old handle and not call `request_view_render` when the artifact is
  unchanged. Files: `pipeline/pipeline.py:320`, `view_manager.py:470`. More
  local to the artifact store, but the callbacks still run (O(N) cheap).
- **C. Memo of the builder's prepared payloads keyed by (workpiece version,
  step version)**: attacks the wrong cost (P5, at most 0.3 s at N=3000);
  listed so it is rejected on evidence, not skipped.
Byte-identical check for any of them: run `scripts/perf/diag/run_t4.py N`
(actions `job_ready_recalculate,job_ready_after_edit,ruida_encode`) and
compare `ruida_encode.rd_sha256` with the baseline JSON
(`docs/perf/many-shapes-baseline.json`, by_n[N].actions.ruida_encode);
verified here to reproduce at N=100, 300, 1000, 3000 (`7167d957...`,
`31b867e3...`, `5cc37154...`, `70b727a9...`). Also compare the number of
`workpiece_artifact_ready` sends after a move of one shape (must be 1) and
that a speed edit still updates the canvas ops overlay.

Expected effect, from the experiment and the counters: P1 alone takes
N=3000 from 17 s to 2.5-3.4 s; adding P2 (all three sites) removes about 1.5-1.9 s of that
(the 1.55 s of `_reattach` left at N=3000); P3 then makes a one-shape edit independent of
N for the reattach part (the builder's 0.33 s and the Rust compute remain).

## 3. Auto Layout

Measured: real runs (Auto Layout of everything) N=100 / 300 / 1000:
2102 / 11856 / 94952 ms (baseline; instrumented runs 2.7 / 12.6 / 104 s).
Of the 104 s at N=1000: `arrange` in the worker process about 95 s,
`_apply_deltas` 2.4 s on the main thread, strategy construction 22 ms, the
pipeline rebuild after the move 1.4 s (`_reattach`; its rebuild starts once, the
840 matrix changes only restart the debounce timer: 3 schedule calls). The
worker's time is the algorithm: offline `layout_t4.py` on the pickled
arguments (840 pieces from N=1000, no obstacles at the start because
everything is selected; the first k pieces by size):

| pieces placed | wall | k vs previous |
|---|---|---|
| 100 | 1.63 s | |
| 200 | 5.81 s | 1.83 |
| 400 | 21.06 s | 1.86 |
| 840 | 95.35 s | 2.03 |

(252 pieces, from N=300: 8.7 s alone, 12.8 s under cProfile/contention.)
The fit of the real runs (baseline, N=100/300/1000, 2102 / 11856 / 94952 ms):
k = 1.65 (1.66 in the baseline table, over 100-1000; offline over 400-840
pieces: 2.0). Candidate evaluations per piece (840 pieces): 1.78
`find_position` calls (turns after de-duplication), each over a grid of about
286,000 candidate cells (`classify_grid_cells` 426.9 M / 1493 calls) with 556
obstacles on average (988 obstacle visits per piece), and about 61 exact
`is_free` tests per call (90,853 in all). At N=3000 the layout was not run
(more than 180 s in the baseline; extrapolating k = 2: about 15 min).

### Ranked causes (840 pieces, 95.3 s)

**L1. `_Search.classify` visits every placed piece as an obstacle, in Python,
for every candidate turn of every piece.** Fact: `shared/placement/engine.py:454-490`
loops `for obstacle in self.obstacles:` doing `_hull` (raygeo call),
`_minkowski`, `_span` x2, `_inside` (and for non-convex 8 more `_inside`) per
obstacle. 829,607 obstacle visits in total (1493 `find_position` calls, 988
visits per piece on average, 1.78 turns per piece after de-duplication);
60.8 s = **63.8 %**, about 73 us per visit, of which `_minkowski`
20.6 %, `_inside` 14.2 %, `_hull` 11.7 % of the whole run. Visits grow as
pieces x placed pieces: N^2.
**L2. `_Search.__init__` rebuilds the obstacle data on every call.** Fact:
`engine.py:425-452` converts every obstacle with `_points` (67.3 million
vertices over the run, circles polygonize to about 70 points) and builds the
boxes array, per piece and per turn, from the same `fixed` list
(`layout.py:136-152` extends it by one piece at a time). 26.3 s = **27.6 %**
(19.5 % at 252 pieces: it also grows with the pile).
**L3. The rest** (is_free 2.2 %, slide 1.5 %, refine 1.0 %, own overhead): 7 %.
Not causes: `item_world_polygons` on the main thread (`nest.py:100-130`) is
22 ms in total at N=1000; `_best_turn` x angles costs 1.78 `find_position` per
piece, not 4.
Also seen: `_apply_deltas` (`layout_cmd.py:152-183`) 2.4 s at N=1000 (0.29 s at
N=300, exponent about 1.5): 98 % of its main-thread samples are in the
property panel's `item_properties.py:201 _update_ui`, called by the
`Item.matrix` setter for each of the 840 commands (same root as the
undo-of-drag finding in the baseline).

### Culling obstacles by one bounding box does not help (measured)

`layout_cull_t4.py` re-executes the engine with a hook after `todo` is decided
and counts the obstacles whose no-fit-polygon bounding box (obstacle box grown
by the piece's reach) meets the **one bounding box** of the cells the search can
still reach (cost <= the cheapest clear cell; 8 % of the grid in cells). At
252 pieces **99.9 %** of the visits pass that test (74,305 of 74,361): the
reachable cells include the whole pile, where all obstacles are. So a
per-piece box query (a uniform grid, an R-tree or a sweep over obstacle
boxes used that way) culls nothing. What was **not** tested: culling per cell
or tile, or by what an obstacle adds (obstacles whose NFP covers only cells
already blocked by others), which is design B below.

### Designs for Package C

- **A. Prepared obstacles (exact).** Compute each obstacle's float point
  list, bounding box and convex hull once when it enters `fixed`
  (`layout.py:136-152` `fixed.extend(...)`), pass the prepared records to
  `_Search`; classify uses the cached hull, `__init__` only concatenates.
  Files: `shared/placement/engine.py` (`_Search`, `classify`),
  `shared/placement/layout.py` (build the records), `nest.py` unaffected.
  Prototype in `layout_proto_t4.py` (monkeypatch only): **1.41x at 252
  pieces, 1.51x at 400, placements identical** (np.allclose on angle/dx/dy
  and equal `fits`). It removes L2 and the `_hull` part of L1; the exponent
  stays near 2.
- **B. Incremental occupancy raster plus a summed-area skip (exact except
  for the `MAX_TESTS` budget).** Keep a boolean raster of space certainly
  occupied by placed outlines (fully covered pixels only, so it is a sound
  under-approximation); a grid cell is "blocked" if any of a few sample
  points of the piece (the existing `_SAMPLES` hull vertices), shifted to the
  cell, lands on an occupied pixel: a shifted OR over the grid, independent of
  the number of obstacles. A summed-area table of the remaining undecided
  cells lets `classify` skip, in one vectorized bbox test over all obstacles,
  every obstacle whose NFP covers only already-blocked cells (the pile's
  interior). Expected cost per piece: O(grid + rim obstacles) instead of
  O(all obstacles), so perhaps N^1.3 overall (an estimate; to test first: for
  each `find_position` count the obstacles that add at least one cell to the
  blocked mask that the earlier-visited ones left, which bounds the gain). Files: `engine.py`
  (`classify`, new occupancy helper), `layout.py` (update raster after each
  placement). Not prototyped; risk is the sound-only marking and the raster
  resolution; placements must be compared to the current ones on the
  fixtures (identical unless `MAX_TESTS` was reached).
- **C. Batch in Rust.** Move the per-obstacle NFP loop into raygeo (one call
  per piece with all hulls). Largest possible gain, but raygeo is outside this
  repo's Python; listed for completeness.
- **D. Non-exact.** Restrict candidate positions to the pile's box grown by the
  piece size plus the free space nearest it, or lay out in independent tiles
  (placements change; needs a quality comparison of the pile boxes).
Check for any of A-C: `layout_t4.py`-style comparison of the arrange result
dict (angle, dx, dy, fits) on the pickled arguments of N=100/300/1000 (exact
equality or `np.allclose`), plus the existing placement tests
(`tests/shared/placement` / `test_placement`) and the time at 252 / 840 pieces.
Auto Layout has no job-bytes check; the pipeline's SHA-256 is unaffected
(positions only).

## 4. Recommendation

1. P1 (keyed dispatch or canvas-level router) + P2 (uid index and O(1)
   `has_workpiece`): small changes; P1 alone measured 5-7x on `job_ready_*` at
   N=3000 with the job byte-identical; first. Floor afterwards: the 0.2 s preview
   refresh (P4b) and the progress traffic (P4).
2. P3 (skip unchanged nodes by token): structural, makes edits independent of
   N; compete A (token diff in the controller) against B (stamp in
   `_on_wp_output`).
3. Layout: A (prepared obstacles) is safe and gives about 1.5x; B (raster +
   summed-area skip) is the only design in sight that changes the exponent
   without changing results (estimate, not measured: it assumes the rim
  obstacles per piece stay about constant); the two compose.
4. Not worth doing: a per-workpiece memo of the builder's prepared payload,
   spatial indexes over obstacle boxes.

## 5. Not verified

- Timings were taken with other diagnoses running (noise tens of percent).
- Cache hits/misses are inferred from progress messages (raygeo has no counter).
- `stock_revision` cost with a stock item, other drivers' encoders, and the
  post-job view-render tail (`settled_ms` minus `job_ready_ms`) were not
  profiled; the tail is the N view renders P3 triggers.
- The fan-out experiment routes by `element.data.uid`; elements that listen
  without `.data` were kept on the broadcast list. Mac numbers: NEEDS-OWNER.
