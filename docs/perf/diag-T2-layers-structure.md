# Diagnosis T2: layer actions and structure changes at many shapes

Branch `perf/many-shapes`, diagnosis only: no file under `swiftcut/` was
changed. Everything below was measured in the real app (Xvfb, GTK Cairo
renderer, same machine and fixtures as `many-shapes-baseline.md`) with
monkeypatches made inside `scripts/perf/diag/ui_diag_t2.py`. Raw records:
`docs/perf/diag-T2-data/`. Other diagnosis agents ran apps on the same
machine at the same time, so absolute times move by 5 to 15 % between
runs (three runs of `layer_hide` at N=1000: 8.9, 9.1, 9.9 s); the shares
and counts do not.

## Reproduce

    export PIXI_NO_TELEMETRY=1 PERF_GUARD_PORT=<own port>
    # private D-Bus session: the app is single-instance
    dbus-run-session -- scripts/with_xvfb.sh ~/.pixi/bin/pixi run \
        python scripts/perf/diag/run_t2.py 1000 plain OUTDIR
    # modes: plain (counters, wall timers, frame stats, per-thread CPU),
    #        prof  (main-thread stack sampler, ~3 ms, with stall episodes),
    #        call  (cProfile of the synchronous handler only)
    # env: DIAG_THROTTLE_MS=200   experiment: Canvas.queue_draw at most every 200 ms
    #      DIAG_SKIP_REATTACH=1   experiment: drop repeated work piece outputs
    python scripts/perf/diag/stacks_report.py OUTDIR 1000

The actions run in the baseline's order and on the baseline's fixture
(`scaling_fixture.py`, N=300 and N=1000; a fifth of the shapes in groups
of five). cProfile on Python 3.14 uses `sys.monitoring` and sees every
thread, so the sampler thread's own work polluted the first profiles;
the numbers below come from wall timers around methods (plain mode), the
frame clock, and a main-thread-only stack sampler. Handler profiles
(`call` mode) are inflated about 3 x by the profiler: they are used for
shares inside a handler, not for milliseconds.

## Summary (what is slow, ranked)

The suspects in the brief (layer column rebuild, groups column rebuild,
per-child natural size, `update_row_selection`) are real but small. They
are **not** why the layer actions take 9 s at N=1000. Those 9 s are the
main thread handling a stream of 1000 per-work-piece pipeline results
(0 of 1000 changed for hide/show; 333 of 1000 changed for the step
change), each of which is treated as a new artifact, fans out to 1000
receivers and triggers a full-canvas redraw.

| # | Cause (fact, with place) | Share of layer_hide at N=1000 (9.06 s settled, 7.4 s main-thread CPU) | k (300 to 1000) |
|---|---|---|---|
| 1 | Every pipeline pass re-delivers all N work piece outputs as new artifacts (`pipeline.py:320-345`, `view_manager.py:397-509`); version tokens: hide/show 0 of 1000 changed, step change 333 of 1000 | 79 % of the action (experiment: 9.1 s to 1.9 s when repeats are dropped); it is the trigger of 2, 3, 4 | n/a (N events) |
| 2 | Each event is a redraw: 2 `queue_draw` per work piece, 300 to 350 full-canvas frames (`workpiece.py:1197`, `:646`, `canvas.py:273`) | frame paint 4.1 s = 45 % of the action (56 % of main-thread CPU) | frames 1.1 to 1.2 (step change 1.13), paint 1.5 to 1.9 (step 1.46, hide 1.9) |
| 3 | O(N) fan-out of two ViewManager signals to one handler per work piece (`workpiece.py:175-186`) | 2.3 s = 26 % (1.0 s source_artifact_ready + 1.3 s generation_finished) | 1.9 (exact N^2: 1 us per receiver call) |
| 4 | `MainWindow._update_actions_and_ui` run per `tasks_updated` idle (`mainwindow.py:1646-1669`): about 340 runs per action | 0.50 to 0.61 s = 6 % | not measured at 300 |
| 5 | G-code preview refresh: `_update_gcode_preview` -> `set_gcode` -> `highlighter._highlight_line` on the main thread (`mainwindow.py:986`) | 0.21 to 0.41 s (1 to 2 calls) = 2 to 4 % | linear in job size |
| 6 | `doc.all_workpieces` rebuilt and scanned per event (`view_manager.py:433-445`) | 0.19 s = 2 % | 1.8 |
| 7 | File log at DEBUG (app default, `logging_setup.py:241`) with a flush per record on the main thread: 9 700 to 11 000 records per action | 0.18 to 0.21 s = 2 % | linear |
| 8 | Progress text per node (`_update_rebuild_progress`, `intent_controller.py:561`, 2 037 to 11 037 calls; its `_()` does `gettext.translation` -> `os.path.exists` each time) | 0.05 s hide/show, 0.23 s step change, 0.73 s undo_delete (6 %) | linear in N events |
| 9 | `task_mgr.tasks_updated.send` (progress bar, status label): 6 000 to 15 000 sends | 0.12 to 0.23 s = 1.5 to 2 % | linear |
| - | `_rebuild_workpiece_list`, `GroupsColumn._rebuild`, `update_row_selection`, `on_doc_changed` (`LayerElement.sync_with_model` is reached once per layer-level signal: 1 for hide/show, 3 for undo/redo, but could not be timed alone) | 23 + 30 + 1.4 + 1.4 ms = about 0.6 % | 0.4 to 1.0 |

For the structure actions (delete, undo/redo of delete, group, ungroup;
stalls of 150 to 450 ms at N=1000) the picture is different: see
"Structure actions" below. There the suspects are the cause.

## Layer actions (layer_step_change, layer_hide, layer_show) and undo_delete

### What happens, counted (N=1000, plain mode, per action)

| count | layer_step_change | layer_hide | layer_show | undo_delete | redo_delete |
|---|---|---|---|---|---|
| handler `call_ms` | 17 | 69 | 70 | 446 | 296 |
| `settled_ms` | 8888 | 9059 | 9443 | 11616 | 453 |
| `layer.updated` emissions | 0 (a step's `updated`: 1) | 1 | 1 | 0 | 0 |
| `descendant_added/removed` bubbled at layer (batched to 3 at the doc) | 0 | 0 | 0 | 1000 (3) | 1000 (3) |
| history commands executed | 1 | 1 | 1 | 1 (composite of 1000 undone) | 1 (composite of 1000 redone) |
| `_rebuild_workpiece_list` calls (rows created) | 0 | 1 (533 rows) | 1 (533) | 3 (1600) | 3 |
| groups column `_rebuild` | 0 | 1 | 1 | 3 | 3 |
| `_recalculate_natural_size` | 0 | 0 | 0 | 1000 | 1000 |
| `intent-rebuild` schedules | 1 | 1 | 1 | 3 | 3 |
| `_reattach workpiece` (main thread) | 1000 | 1000 | 1000 | 1000 | 0 |
| views that said `same_artifact=False` | 1000 | 1000 | 1000 | 1000 | 0 |
| `render_workpiece_view_in_process` runs | 1000 | 1000 | 1000 | 1000 | 0 |
| `Canvas.queue_draw` calls | 2014 | 2016 | 2016 | 5038 | 38 |
| frames painted (paint time) | 301 (3.3 s) | 352 (4.4 s) | 307 (3.1 s) | 328 (4.8 s) | 17 (0.01 s) |
| `Doc.all_workpieces` getter calls (ms) | 2039 (188) | 2024 (216) | 2063 (186) | 2066 (213) | 31 (0.2) |
| fan-out of `source_artifact_ready` / `generation_finished` (ms)* | 1148 / 1349 | 1011 / 1311 | 1004 / 1418 | 1040 / 1326 | 0 |
| main-thread CPU (s) | 7.4 | 7.4 | 6.9 | 8.6 | 0.13 |

(*) from the second plain run with fan-out timers (`n1000-plain-fan.json`);
the first run's `settled_ms` is 8794 / 9864 / 8509 / 11919 / 509. The two runs agree within run-to-run noise.

`call_ms` of the layer actions is 17 to 70 ms: the click returns at once.
The 9 s are all work that arrives afterwards.

### Fact 1. Every pipeline pass re-delivers every work piece as a new artifact

`IntentController._rebuild` rebuilds the node list for the whole document
on any `descendant_updated` / `descendant_added` / `descendant_removed`
(`intent_controller.py:305-308`). raygeo's `on_completed` fires for every
node. Whether the content changed was measured with the node's
`version_token` (a SHA-1 of geometry revision, step params and
transformer params, `intent_builder.py:19-30`), compared with the same
key's token in the pass before (hook on `_refresh_key_to_item_map`,
`n1000-plain-v3-primed.json`): layer_hide and layer_show 1000 same,
0 changed; layer_step_change 667 same, 333 changed (the last layer's
third of the shapes); undo_delete 1000 same. (The `intent-rebuild`
thread used 0.25 to 0.4 s CPU in total, so the compute itself is
cheap or cached; the tokens are what proves the content did not
change.) For each node `_on_completed`
(`intent_controller.py:484`) schedules `_reattach` on the main thread
(`:619`); for a work piece node that sends `workpiece_artifact_ready`;
`Pipeline._on_wp_output` (`pipeline.py:320-345`) always builds a new
`WorkPieceArtifact` and calls `store.put`, so the handle key is new every
time; `ViewManager.on_workpiece_artifact_ready` (`view_manager.py:397`)
compares handle keys (`_handles_represent_same_artifact`, `:372`) and
finds `same_artifact=False` for 1000 of 1000 (the "same artifact, skip"
branch at `:489-509` is never reached). So one layer toggle makes 1000
view renders, 1000 `source_artifact_ready` and 1000 `generation_finished`
signals. The output objects themselves are new Python objects each pass
(`output is previous` false 1000 of 1000, `.ops` as well), so an identity
test on the output cannot replace a cache-hit signal from raygeo.

Measured upper bound (experiment, not a fix; valid for hide/show, where
0 of 1000 tokens changed): with repeated
`workpiece:` keys dropped in `_reattach`, `layer_hide` / `layer_show`
settle in 1.9 s / 1.8 s instead of 9.1 s / 9.4 s (stall 1148 to 249 ms,
main-thread CPU 7.4 to 1.0 s, frames 354 to 35). (`n1000-plain-skip.json`;
the first action, `layer_step_change`, populated the set and ran as
before: 9.4 s. For the step change 333 of 1000 outputs do change, so there the
decision has to be made per node by token, and at most two thirds of the
events can be dropped: the fan-out, frame and per-event designs below are needed for it.) At N=300 the
same actions settle in 1.9 to 2.4 s, so most of what is left at 1.9 s is
floor (debounce 0.2 s, quiet window 0.4 s, job aggregate reattach 0.2 s,
job-preview text 0.25 s).

### Fact 2. One redraw per event: the frames

Each work piece event ends in `queue_draw`: `_on_source_artifact_ready_main_thread`
(`workpiece.py:1179`) and `_on_view_generation_finished` (`:623`) once
per piece: 2000 calls; undo adds `element.add` and `_apply_surface`
(5038). `Canvas.queue_draw` (`canvas.py:273`) bumps `_content_version`
every call, and `Canvas` draws the whole tree with cairo in Python
(`worldsurface.py:808` -> `surface.py:932 draw_frame` -> 1000 x
`WorkPieceElement.draw`, `workpiece.py:1205`). `_reattach` callbacks run
at idle priority below the redraw priority, so each frame is served as
soon as it is requested: 300 to 350 frames for 1000 events, each
10 to 14 ms (frame-clock before-paint to after-paint). Frames are the
largest single block: 3.1 to 4.8 s of the 7 to 9 s of main-thread CPU.
Both factors grow with N (events and the cost of a frame), hence k about
1.5 here and the quadratic look in the 1000 to 3000 range
(k_tail 1.75).

Experiment (`DIAG_THROTTLE_MS=200`, `Canvas.queue_draw` at most once per
200 ms): N=1000 settled 8.9 / 9.1 / 9.4 / 11.6 s -> 6.4 / 5.8 / 5.9 /
7.5 s (-29 to -36 %), frames 301 -> 175, paint 3.3 s -> 0.8 s, main CPU
7.4 -> 4.7 s. The remainder is causes 3 to 7 and the other widgets that
request frames (progress bar, status label): coalescing draws alone does
not fix the action.

### Fact 3. Quadratic fan-out to per-piece handlers

`WorkPieceElement.__init__` connects four of its methods to the
ViewManager's global signals (`workpiece.py:175-186`: `source_artifact_ready`,
`view_artifact_updated`, `view_artifact_created`, `generation_finished`).
Each send reaches all N receivers, and each receiver starts with
`if workpiece_uid != self.data.uid: return`
(`workpiece.py:560-640`). Measured (wall timer around `blinker.Signal.send`
for signals with 100 or more receivers): `source_artifact_ready`
1.0 to 1.15 s, `generation_finished` 1.3 to 1.4 s per action at N=1000;
0.10 s and 0.14 s at N=300: k = 1.89 and 1.85, 1.0 to 1.3 us per receiver
call (2 x 10^6 calls at N=1000). In cProfile this shows as 2 045 110
`inspect.iscoroutinefunction` calls per action (blinker checks each
receiver).

### Fact 6. `all_workpieces` rebuilt per event

`ViewManager.on_workpiece_artifact_ready` (`view_manager.py:433-445`)
checks `any(wp.uid == workpiece.uid for wp in doc.all_workpieces)` and
scans every layer's steps; `Doc.all_workpieces` (`doc.py:355`) builds a
new list each time. 2020 to 2066 calls, 186 to 216 ms at N=1000
(k = 1.7 to 1.9).

### Facts 4, 5, 7, 8, 9. Smaller per-event main-thread costs (wall timers, N=1000, `n1000-plain-v2.json`)

| | step change | hide | show | undo_delete |
|---|---|---|---|---|
| `MainWindow._update_actions_and_ui` (runs, ms) | 346, 607 | 339, 534 | 341, 541 | 342, 505 |
| `MainWindow._update_gcode_preview` (calls, ms) | 2, 396 | 1, 208 | 2, 413 | 2, 401 |
| `_update_rebuild_progress` (calls, ms) | 5034, 229 | 2037, 50 | 2037, 50 | 11037, 731 |
| `task_mgr.tasks_updated.send` (sends, ms) | 9004, 132 | 6040, 137 | 6040, 121 | 14946, 231 |
| `Doc.all_workpieces` getter (ms) | 188 | 216 | 186 | 213 |
| main-thread log records (ms) | 200 | 179 | 205 | 208 |
| settled ms of that run | 10088 | 8514 | 9853 | 11549 |

- `_on_tasks_changed_idle` (`mainwindow.py:1646`) coalesces the
  task updates into about 340 runs of `_update_actions_and_ui`
  (1.5 to 1.8 ms each: it re-evaluates the machine and action state for
  every render task that starts or ends).
- `_update_rebuild_progress` -> `status_message_for_key`
  (`status_messages.py:54`): its `_()` goes through `gettext.translation`
  -> `find` -> `os.path.exists` every call (the stalled-loop stack
  samples showed `exists` under `gettext` in 213 + 56 + 21 of the 336 +
  133 + 86 samples of undo_delete's three longest stalls; the sampler
  over-represents file-system calls, the 0.73 s timer is the figure to
  use).
- The session log is written at DEBUG to a file with a flush per record
  (`logging_setup.py:241`, app default, not a bench setting).
- The job preview calls `viewer.set_gcode` ->
  `highlighter._highlight_line` on the main thread: 0.2 to 0.4 s per
  action at N=1000, linear in N.
- `layer.updated` / `descendant_added` / `descendant_removed` receivers
  reached (counting receiver on each layer; `LayerElement.sync_with_model`
  is connected to the same three signals): hide and show 1 `updated`;
  undo_delete 3 `descendant_added`, redo_delete 3 `descendant_removed`
  (one per layer, the batch collapsed 1000 sends); step change none on
  the layer (the step's own `updated`: 1).

### Why undo_delete takes 11.6 s and redo_delete 0.45 s

Both run 1000 `add_child` / `remove_child` under one batch, so the
handler is the same shape (`call_ms` 446 vs 296; each has the quadratic
natural-size term, see below). The difference is what the pipeline does
afterwards. Redo removes work pieces: they have no nodes, so no result
arrives (0 `_reattach workpiece`, 17 frames, 0.13 s of main-thread
CPU, `settled` 453 ms). Undo puts 1000 work pieces back: the pipeline
produces 1000 results for them, each a new artifact (fact 1), each
fanned out (fact 3), each followed by redraws (fact 2); in addition
`LayerElement.sync_with_model` builds 1000 `WorkPieceElement`s
(`queue_draw` from `element.py:add` and `_apply_surface`: 2000 more
draws; the longest frame is 211 to 253 ms), the layer and groups columns
rebuild with 1600 rows, and 5038 draws in total. That is the 2.5 s
difference between undo (11.6 s) and layer_show (9.4 s). The same 1000
events are in the layer actions, where nothing needs to be re-rendered.

## Structure actions (delete_all, redo_delete, group_all, ungroup_all)

All of these are handler-bound (`call_ms` about equals `stall_ms`); the
pipeline has nothing to do for them (frames 15 to 18, main-thread CPU
0.1 to 0.5 s after the handler). Wall timers, N=300 -> 1000:

| | delete_all | redo_delete | group_all | ungroup_all |
|---|---|---|---|---|
| handler (stall) at 1000, ms | 314 (318) | 296 (298) | 357 (455) | 163 (185) |
| `DocItem._recalculate_natural_size` (1000 calls) | 120-127 ms, 38-40 % (k 1.94) | 121-126 ms, 41-42 % (k 1.97) | - | - |
| `LayerColumn._rebuild_workpiece_list` (3 calls) | 22-29 ms (k 0.65) | 18-25 ms | - | - |
| `GroupsColumn._rebuild` | 8-10 ms | 8-11 ms | 196-263 ms, 55-74 % (k 1.50) | 61-75 ms, 37-46 % (k 0.94) |
| `LayerColumn.update_row_selection` (9 calls) | - | - | 32-35 ms (k 1.72) | 33-36 ms (k 1.72) |
| `WorkSurface.update_from_doc` (4 calls) | 4 ms | 3-6 ms | 0.4 ms | 0.4 ms |
| selection handlers (3 x `_on_selection_changed`: `_sync_selection_state`, `item_properties.set_items`) | not separated | | about 32 % of the handler (cProfile share) | about 54 % (cProfile share) |
| rest | 1000 x `HistoryManager.execute` + `Doc.batch` context manager, 1000 `WorkPieceElement.remove`: about 45 % | the same | | |

- **delete / redo / undo: `item.py:572-602`** `add_child` and
  `remove_child` call `_recalculate_natural_size` (`item.py:398`) over
  *all* siblings for every child: 1000 calls x about 170 siblings x 4
  corners = 668 668 `Matrix.transform_point` calls. 11 ms at N=300,
  120 ms at N=1000, so about 1.1 s at 3000 (k 1.9 to 2.0). The bulk
  `add_children` / `remove_children` (`item.py:604-671`) recalculate once
  but are not on this path: `remove_items` (`edit_cmd.py:329`) builds one
  `ListItemCommand` per item, and the transaction's `Doc.batch` does not
  help because the recalculation is not a signal.
- **group_all** (one group of 1000): `GroupsColumn._add_member`
  (`groups_column.py:267`) builds a `WorkpieceRow` per member (1000 rows,
  about 0.19 ms each; `WorkpieceRow.__init__` makes 5 blinker connects)
  plus a drag source and badge. A full teardown and rebuild per
  `item_groups.changed` (`groups_column.py:191-217`), including all 200
  existing group nodes.
- **update_row_selection** (`layer_column.py:394`) rebuilds
  `{i.uid for i in self._ordered_items}` for every selected uid:
  O(selected x items); 9 calls at 1000 selected is 32-36 ms, k 1.72.
  Projected 0.2 s at 3000 per group/ungroup. It runs 3 times per layer
  because the selection changes 3 times per command.
- `ItemGroups._content` (`item_group.py:136`) is rebuilt per `members()`
  call: 80 to 240 calls, 7 to 23 ms at N=1000. Not a cause at this size
  (O(groups x N) would show at 10000).

## Ranking by action time saved at N=1000 (layer actions)

1. Cause 1 (skip or short-circuit unchanged work piece outputs): up to
   -7.2 s (-79 %) on hide/show; and removes 2, 3, 4, 6 for those actions.
2. Cause 3 (fan-out): -2.3 s (-26 %), also the quadratic term in the
   1000 to 3000 range, and applies to undo_delete and every pipeline
   pass that really changes outputs (job_ready, preview, etc.).
3. Cause 2 (frames): -2.5 to -3.3 s of paint (throttle experiment alone:
   -29 to -36 %); applies to undo_delete and every real update.
4. Cause 4 (`_update_actions_and_ui` per tasks idle): -0.5 s. Cause 5
   (G-code highlight): -0.2 to -0.4 s. Cause 6 (`all_workpieces`):
   -0.2 s. Cause 7 (log): -0.2 s. Cause 8 (progress text): -0.05 to
   -0.73 s. Cause 9: -0.12 to -0.23 s. Together these small ones are
   about 1.3 s (14 %) of layer_hide.
5. Structure: natural-size recompute -0.12 s per 1000 children (and
   quadratic beyond); `GroupsColumn` rebuild -0.2 s on a 1000-member
   group; `update_row_selection` -0.03 s.

## Fix designs (to compete in Package C)

**Cause 1: stop treating unchanged results as new.**

- A. Skip at the source: in `IntentController._on_completed`
  (`intent_controller.py:484`) drop a `workpiece:` result whose node was
  a cache hit (needs a flag from raygeo or a per-key input
  `version_token` kept in `_key_to_item`, compared to the last delivered
  one). Files: `intent_controller.py`, maybe the raygeo binding.
  Experiment bound: 9.1 s to 1.9 s. Risk: needs a trustworthy "did not
  change" signal; outputs are new Python objects, so identity does not
  work.
- B. Content-stable handles: in `Pipeline._on_wp_output`
  (`pipeline.py:320`) reuse the existing handle when
  (workpiece geometry revision, step revision, size) are unchanged, so
  `view_manager.py:470-509` takes its existing `same_artifact` path (no
  render, no signals, no redraw). Files: `pipeline.py` only. Leaves 1000
  cheap main-thread callbacks (about 0.2 s at 1000) and cause 6.
- C. Layer-scoped invalidation: visibility and step-only changes rebuild
  only the affected layer's nodes (hide needs none: a hidden layer's
  pieces are not drawn). Files: `intent_controller.py` `_on_doc_changed`
  and the node builder. Largest change; also saves the compute at real
  scale; riskiest for job correctness.
- Recommend to compete: A vs B (B is the smaller diff and reuses an
  existing branch; A also saves the main-thread callbacks).

**Cause 3: fan-out.**

- A. Per-sender dispatch: send with `sender=workpiece` and connect with
  `sender=self.data` (blinker looks up receivers by sender in O(1)).
  Files: `view_manager.py` (the four `.send` sites for these signals),
  `workpiece.py:175-186` and `:1059-1065`; other receivers keep working
  (connected to ANY sender).
- B. A registry in `ViewManager`: `uid -> element callbacks`, one
  method `notify(uid, ...)`; the four global signals stay for non-element
  listeners. More code, explicit lifetime.
- Recommend A: smallest diff, same semantics, expected -2.3 s at 1000
  and the N^2 term gone.

**Cause 2: frames.**

- A. Coalesce the artifact-driven redraws: a
  `queue_draw_coalesced()` (min interval 100 to 250 ms while the
  pipeline is busy) used by `workpiece.py:646`, `:1197`, `:295`;
  interaction draws stay immediate. Files: `canvas.py`, `workpiece.py`.
  Measured with a blunt version (all draws): -29 to -36 %.
- B. Drain the result queue per main-loop iteration: one idle callback
  that pops all ready `_reattach` items for up to about 8 ms and then
  calls `queue_draw` once, replacing 1000 separate idle sources. Files:
  `intent_controller.py` (`_on_completed`/`_reattach`), `manager.py`
  `schedule_on_main_thread`. Also cuts per-callback overhead.
- C. Cheaper frame: dirty rectangles or per-layer cached surfaces (not
  tested; larger change).
- Recommend A first (cheap, no semantics change), B as the competitor.

**Cause 6: `all_workpieces`.** A. a uid index built once per
generation (`IntentController._workpieces_by_uid` already exists:
expose and use it from the ViewManager); B. a per-event cache keyed on a
structure revision. Files: `view_manager.py` (+ `intent_controller.py`
for A). Recommend A.

**Causes 4, 5, 7, 8, 9 (cheap, per-event main-thread overhead):**
- 4 and 9: coalesce `tasks_updated` handling by time (one
  `_update_actions_and_ui` per 100 ms, not per idle) or skip it while
  only view-render tasks change; files: `mainwindow.py`, `manager.py`
  (`_emit_tasks_updated_unsafe`).
- 8: cache the gettext translation (an `lru_cache` around
  `translation(...)`, or resolve once at startup) and rate-limit
  `_update_rebuild_progress` to about 10 per second; files:
  `status_messages.py` or the i18n helper, `intent_controller.py`.
- 7: drop the per-record flush on the file handler or buffer it
  (`logging.handlers.MemoryHandler`); file: `logging_setup.py`.
- 5: highlight the G-code lazily (visible lines) or in idle slices;
  files: `highlighter.py`, `mainwindow.py:986`.

**Structure actions.**

- Natural size (`item.py`): A. in `add_child` / `remove_child`, mark
  `_natural_size` dirty and compute on first read, or recompute once at
  `Doc.batch` end; B. make `remove_items` / `ListItemCommand` group
  sibling removals per parent (`edit_cmd.py` is off limits for group
  logic, this is the removal path: use `remove_children` / `add_children`,
  which recalculate once). A needs no caller change and also fixes
  paste/array/import; B saves the 1000 commands as well.
- `GroupsColumn._rebuild`: A. incremental row diff (only changed groups
  and members); B. collapse groups by default and create member rows
  only when expanded; C. virtualize with `Gtk.ListView`. A or B for
  group_all; with B a 1000-member group costs one row.
- `update_row_selection`: hoist the uid set out of the loop (O(S + I));
  trivial, any design.
- `_content()`: cache per `changed`/structure revision (not needed below
  about 3000).

## Not verified, not done

- N=3000 was not run (66 s per layer action); k between 1000 and 3000
  is taken from the baseline. The component exponents above are from 300
  to 1000 and match the baseline's 1.75 (fan-out and `all_workpieces`
  are exactly quadratic; frames contribute N x frame cost).
- The 0.9 to 1.4 s longest main-loop gap was not isolated to one call.
  While the loop was blocked more than 150 ms the main thread was running
  (state R) with no Python frame in 45 % of samples (C code under the
  main loop: GTK/GSK/cairo), and otherwise in gettext `exists`, log
  `flush`, G-code highlighting, `progress_bar._on_tasks_updated`; GIL
  waits (futex) were about 10 %. It is a train of back-to-back
  callbacks, not one synchronous call: `call_ms` is 17 to 70 ms.
- The skip-reattach experiment was run for hide/show (0 of 1000 tokens
  changed). For the step change (333 changed) no skip experiment was run.
- `LayerElement.sync_with_model` could not be timed on its own (it is
  connected as a bound method before the patches), only counted by its
  signals; its handler share in `delete_all` is about 8 % of the
  profiled handler (80 of 950 ms, profiler-inflated), inside the "rest"
  row.
- The stack sampler only runs when the main thread releases the GIL and
  over-represents calls that block in the kernel (stat, write); counts
  from it are used only to name where a stall sits. Every share and
  second quoted in the tables is a wall timer, the frame clock or the
  per-thread CPU counter.
- Structure design B (use `remove_children` / `add_children` from
  `remove_items`) touches `edit_cmd.py`, a fenced file; it is the
  removal path, not group logic, but needs a decision before Package C
  edits it. Design A (`item.py` lazy natural size) does not.
- Idle priority arithmetic (redraw above `schedule_on_main_thread`'s
  idle callbacks) was read from the numbers (a frame per 1 to 3
  callbacks), not from the GLib source.
- Mac frame cost is not measured; the frame count and fan-out are
  machine independent, the per-frame cost is not.
