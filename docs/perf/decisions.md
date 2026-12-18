# Package C decisions

## F1: per-workpiece ViewManager signal fan-out (2026-12-18)
Competing designs, same base: A = blinker per-sender dispatch (perf/F1a, 46c5e7d82, ~33 product lines);
B = uid registry + Doc uid index (perf/F1b, 0940f6ec4, ~113 product lines).
Both: receiver calls per action 18M -> ~84-130k at N=3000 (A: N per signal), job bytes identical at N=300/1000/3000,
job_ready_recalculate at 3000 about 1.6-1.7 s for both (agent runs shared the machine: differences are noise).
Chosen: A (simplest, no index to go stale). Loser B: bigger diff, adds a lazily invalidated Doc index.
Known residue of A: an empty blinker bucket per uid seen; has_workpiece walks the tree when there is none.

## T1: properties panel refresh per selected item (nudge, drag release, undo, redo)
A = dirty flag + one HIGH_IDLE refresh (perf/T1a, 271f157b9, ~70 product lines, `_update_ui` N+1 -> 1);
B = panel subscribes to doc-level batched signals (perf/T1b, a4ba28a15, ~61 product lines, `_update_ui` -> 4 per action).
Both: nudge/undo/redo/release at N=3000 about 19 s -> 0.1 s, N=1000 2.3 s -> 30-50 ms.
Chosen: A (fewer behaviour risks). B's residue: a selected item removed from / added to the doc later has stale or missing receivers; item `updated` sends outside a transaction are still unbatched.
Both include the same two secondary fixes (layer_column uid set, surface drag-start element dict).

## F3: re-delivery of unchanged pipeline results
A = skip delivery in IntentController by token (perf/F3a, 1a3a277f7, +145 product lines, also fixes a latent ViewManager bug: artifacts that arrived before the first render context never got views);
B = reuse the old handle in Pipeline._on_wp_output (perf/F3b, 8ab287180, +51 product lines).
Counters at N=3000: A: `_reattach` 3005 -> 5, view renders 3000 -> 0 for hide/show/recalculate; B: new handles 3001 -> 1 and renders 3000 -> 0 but `_reattach` stays N+5.
Settled at N=3000 (noisy, shared machine): layer_hide A 16.1 -> 2.5 s vs B 14.5 -> 3.3 s; paste_100 A 22.3 -> 3.7 s, B unchanged (21.4 s); array_5x5 A 36.8 -> 12.1 s, B 35.7 -> 13.8 s.
Chosen: A. Residue: a cancelled/failed view render is no longer retried by the next rebuild (only on a real change, removal or recalculate(force=True)); correctness rests on the token completeness exactly as raygeo's cache does.
Loser B also leaves existing leak: _wp_handles of deleted workpieces are never released (unchanged by A).
## F5: structure actions (natural size, groups column)
Natural size (`DocItem._recalculate_natural_size`, one full pass over all siblings per `add_child` / `remove_child`):
the value is a *snapshot* ("as of the last structural change"), not a live bound, so a lazy "recompute on first read" (A) would
change results whenever a child moved between the change and the read. Chosen: B+ = a per-child extent cache, kept exact:
`add_child` unions the child's extent into the cached bounds; `remove_child` pops it, and if the extent touches the bounds the
aggregate is rebuilt lazily, once, from the cached extents (they are still the snapshot values) on the next read or child change.
Anything that can change a child's bbox (child `updated` / `transform_changed`, a child group's own size change, bubbled
descendant signals) marks the cache stale, and the next structural change does the old full pass. A randomized test
(`tests/core/test_natural_size_equivalence.py`, 80 runs, nested boxes, reads inside `Doc.batch`) compares against the old full
recalculation as oracle, bit for bit; it fails if the stale flag, the strict-inside test or the parent notification is removed.
Loser A (lazy dirty flag only): wrong for the snapshot semantics unless every transform flushes first. Not built, reasoned.
Loser: heaps of the four extremes (exact, O(log n) remove): more state for a gain only when removals are interleaved with reads.
Result at N=1000: `_recalculate_natural_size` full passes in delete_all 1000 -> 2.
GroupsColumn: one uid map per rebuild (`ItemGroups.content()`, `members(group, content)`); `_layer_chip` class per colour cached.
Not done: collapsed-by-default or lazy member rows (the card is expanded by default, so it would change what the user sees),
and an incremental row diff (group_all / ungroup_all change nearly every row; the floor is ~0.08 ms per row of widgets).

## R3: main-thread stall floor of the pipeline-driven actions (2026-12-18)
Diagnosis tools (scripts/perf/ui_scaling.py): `PERF_SAMPLER=<file>` (main-thread stack every 10 ms, other threads, the stall window of
each action, slow calls of the builder / run_intent / Intent.update, slow frames with their phases), `PERF_STALLDUMP`, `PERF_SWITCH_INTERVAL`,
counters `main_cb` by callback name, `gcode_*`, `tasks_updated_emit`, `update_actions_ui`.

Facts at N=300 (layer_hide/show, recalculate, step change, after_edit: stall 150-185 ms, not growing with N):
1. The G-code dock refresh. `MainWindow.refresh_previews` ran twice per action (`_on_job_generation_finished_for_preview` mainwindow.py:1498 and
   `_on_document_settled` :1505), each `GcodeViewer.set_gcode` -> `GcodeEditor.set_text` (editor.py:159) highlighted the whole buffer three times
   (Gtk `set_text` emits "changed" for the delete and for the insert, and `set_text` highlighted again): 6 `highlight` passes per action, ~25 ms each at N=300.
   Share: 100 % of the 150 ms stall at N=300 (stall 149 -> 33 ms after commit 1, `gcode_highlight` 6 -> 0 for unchanged text).
2. Progress flood: `IntentController._update_rebuild_progress` was 99 % of the `main_cb` count (3337 of 3647 at N=300 import, 11037 of 12047 at 1000):
   one callback, one gettext catalog lookup (`gettext.find` stat), one `Task.update` and one `tasks_updated` fan-out per message, ~15 messages per computed node.

Designs and results:
- G-code highlight: A = skip identical text + one highlight per set_text (commit bfada46a4): stall 150 -> 33-47 ms at N=300 when the text is unchanged, 89-103 when it changes (one full pass left).
  B = on top of A, highlight in 8 ms idle slices (55b6fa506; tags equal the one-shot pass, tested): the pass no longer holds the loop; `layer_step_change`/`after_edit` stall at N=1000 166/134 -> 80/58 (quiet machine).
  Loser C (not built): highlight only the visible lines and on scroll: more state (scroll handler, tag invalidation) for the same stall; slices are enough.
  Not done: the Gtk text layout of the new buffer (GtkTextView validates line heights in its own idle; it showed up as no more than one 40-50 ms frame).
- Progress: A = worker threads append to a locked list and arm ONE main-thread drain; the drain folds the messages in arrival order, translates only the <= 3 shown statuses, updates the task and `progress_changed` once (22fa02afd).
  B = a 50-100 ms timer window (as T4 P4 design A): not built. Under load the drain already folds everything that arrived while the loop was busy, and when the loop is idle a drain per message is cheap now (no translation per message); a timer would delay the "start" status of a long node and needs a forced flush on done/cancel.
  `main_cb` N=1000: import 12047 -> 1012, step change 5374 -> ~390, hide/show/recalculate 2044 -> ~380; N=3000 step change 16044 -> ~1150, hide 6044 -> 630-1030.
  Behaviour kept: final window equals one message at a time (randomized test against that oracle), final tick clears, completion marker removes, nothing lost across 8 threads, `progress_changed` once per drain (no listener outside the controller).

Job bytes: `ruida_encode` rd_sha256 after layer_step_change, layer_hide, layer_show, recalculate, after_edit equals docs/perf/many-shapes-baseline.json at N=300, 1000, 3000 (both trees, 2 runs each).

Remaining stall (not fixed): layer_hide/layer_show at N=3000 (270-530 ms; call_ms 150-250 ms). The synchronous `set_layer_visibility` handler (property_cmd -> `Layer.set_visible` -> `_on_child_updated`, history signals) plus
`DockLayout.do_measure` (dock_layout.py:169, GTK measure of the N rows of the groups column, F5's documented floor of ~0.08 ms per row) and the builder thread's Python (`IntentBuilder.build` 260-690 ms at N=3000, shares the GIL with the main thread).
The 3000 stall of the other four actions is 135-200 ms in 3 of 4 runs (after_edit once 325 under load).
## R1: stalls and per-frame cost of drag_all / rubber_band / select_all / nudge (2026-12-18)
Method: `scripts/perf/ui_scaling.py` gained opt-in diagnosis switches (all off by default): `PERF_STALL_STACKS=<file>` (a thread samples the
main thread's stack, its kernel state and every running thread while the main loop has not ticked for `PERF_STALL_MS`, default 80),
`PERF_PROFILE_ACTIONS=<dir>` (cProfile per action), `PERF_EXPERIMENT=` (switch a part off), counters for element renders, and a `draw_bench`
action (draw_frame into an image surface, no GTK). Counters first, profile second.
Causes of the stalls, N=1000 (stall before -> after, medians of 3 launches, shared machine):
1. drag_all 1.0 s: NOT the handlers (press 5 ms, release 43 ms) and not the frames (<= 26 ms). The main thread was asleep (state S, 60 ms CPU in 740 ms)
   waiting for the GIL: after the release `WorkSurface._restore_ops` (surface.py:323) called `WorkPieceElement.trigger_view_update` (workpiece.py:263)
   for every element; `_rendered_ppm` is 0 after the first render (`CanvasElement._start_update` never recorded it), so all 1000 bitmaps were
   re-rendered at the resolution they already had (counters: `elem_render` 1000, `elem_view_update` 1000 in drag_all; the 1-2 px surfaces were
   already right), in `CanvasElementWorker` threads running pyvips `normalize_to_rgba` under the GIL. Share: ~0.55 s of the 1.08 s.
   Fix: record the view scale a render is made for (`_rendered_view_scale`, element.py `_start_update`) and skip a view update that is not higher.
2. drag_all/nudge ~0.2-0.5 s: `MainWindow._update_gcode_preview` -> `GcodeEditor.set_text` highlighted the (up to 20000-line) program twice,
   synchronously (the buffer's `changed` handler, then an explicit call), each ~0.2 s at N=1000; ~0.55 s of the remaining drag stall and 190 of the 237 ms
   nudge stall (`PERF_EXPERIMENT=no_highlight`: 237 -> 65 ms). Fix: block the handler, highlight once in 8 ms idle slices
   (`GcodeHighlighter.replace_text`), same tags as the synchronous pass (test compares them).
3. rubber_band at 3000 (frame p95 95 ms, one frame 344 ms): per motion the gesture handler cost as much as the draw. 35% was
   `obb_intersects_aabb` on boxes that are axis-aligned by construction (replaced by a plain overlap test, randomized equivalence test with
   ties and empty boxes), 47 ms avg a `selection_changed` fan-out per frame (properties panel connecting 2 receivers per selected item,
   layer cards): now reported at most every 100 ms during the gesture (the flags, handles and the release are exact), and the panel
   reconnects only items that joined or left.
Numbers (stall ms; frame p95 ms), before -> after, medians of 3 launches:
| action | N=300 | N=1000 | N=3000 |
|---|---|---|---|
| drag_all stall | 267 -> 32 | 704 -> 112 | 1596 -> 338 |
| drag_all frame p95 | 11 -> 12 | 23 -> 23 | 51 -> 51 |
| nudge stall | 147 -> 26 | 208 -> 145 | 310 -> 192 |
| rubber_band stall | 18 -> 17 | 38 -> 27 | 339 -> 70 |
| rubber_band frame p95 | 16 -> 12 | 36 -> 22 | 95 -> 64 |
| select_all stall | 17 -> 19 | 43 -> 46 | 118 -> 114 |
Targets met (stall < 100 ms at 1000, < 250 ms at 3000): select_all and rubber_band at both sizes; nudge at 3000 (192). NOT met:
drag_all stall 112 ms at 1000 and 338 at 3000, nudge 145 ms at 1000 (it runs after drag_all's undo, so that rebuild is still going: an
`intent_controller._worker` thread, pure Python, holds the GIL; R2/R3 own it), and the frame p95 targets (drag 51 ms vs 12; rubber band 64 ms vs 16 at 3000).
Frame cost, measured: at N=3000 `draw_frame` is 29 ms with everything selected, 19-24 ms with nothing selected (draw_bench), on top of ~8 ms of GTK
(N=100 frame). `PERF_EXPERIMENT`: no `_draw_ops` 17.5 / 9.3 ms, no base-image paint 19.5 / 11.7 ms, so about 4-5 us per element for each of the two
Cairo paints on 1-2 px surfaces plus ~2 us of Python transform/clip per element: the O(N) frame is per-element Python+Cairo calls, not one hot spot.
Designs for it, none kept:
- A) static layer cache (bitmap of what does not move, redraw only moving and selected on top): helps "drag a few of many" and rubber band, but
  not drag_all (everything moves), and drawing moving items above a bitmap of the others changes z-order against overlapping shapes, so it
  is not pixel-identical in general. Not built.
- A') moving-set proxy for a rigid drag (one bitmap of the selection, painted at the offset): O(1) frames, but a fractional offset resamples the
  bitmap, so the mid-drag frame differs from today's pixels (needs an owner decision; not built).
- B) cull by clip box before `draw`: invisible at fit (the harness views the whole bed; a culling test costs ~2 us per element and would slow it), helps zoomed in,
  but WorkPieceElement is `clip=False` (ops composites and margins draw outside its box), so a safe bound needs the composite's box. Not built.
- C) cheaper per-element draw (hoist `layer` walk, `data.size`, one composed matrix for the ops composite, cache `for_cairo`): measured upper bound from the
  experiments is 15-25% of the 29 ms, nowhere near 3x, and a single composed matrix risks pixel differences. Not built.
- Thread switch interval 0.5 ms (to cut the GIL wait of the main thread): no clear effect against the noise of a shared machine. Dropped.
Pixel check, N=300, canvas PNGs before/after (fit, 40 selected, selected+panned+zoomed 2x, mid-drag): 0 differing pixels in all four.
Residue: `set_items` still connects every selected item on a first selection (select_all at 3000: ~60-320 ms call, noisy); a release moves N items in
one command (126-156 ms at 3000).
## R2: import at 3000 / 10000 shapes (docs/perf/diag-R2-import.md)
Finding: the 10000 import is not stuck, it is quadratic in its last phase (the main thread spends 80 to 90 % of phase C in
frames that cost O(N) each, so the callbacks that accept the N view results get 10 to 20 %). 10000 settles in 104 s (quiet) to
175 s (loaded); 3000 in 14 to 16 s.
Done: gc thresholds (young 2000 -> 100000), `swiftcut/shared/util/gc_tuning.py`, called from `app.main()`.
Candidates measured at N=3000, gc seconds (3 runs of the default, 2 of each other): default 1.75 to 1.85; (20000,10,10) 0.68 to 0.78;
(100000,20,20) 0.33 to 0.46; (200000,50,100) 0.23 to 0.42; disabled 0.05. Chosen 100000: 8 to 9 % of the settle time back, the
rest of the gain (0.1 s) is not worth a longer wait between young collections (garbage cycles live longer); disabling is out.
Losers, measured and not done:
* Logging (23 DEBUG records per shape): all debug off -0.7 s of 16 s (4 %); no flush per record within noise (3 runs each).
  Not worth removing the session log's detail.
* Larger coalesce window for background redraws (`COALESCE_MS` 200 -> 1000, diagnosis only): 10000 main CPU 130..140 s -> 67 s.
  The right form is a window of `max(200 ms, 4 x last draw time)`; it needs `canvas.py` (R1's area): handed over, not edited.
* Hiding the layers panel (10000 rows of `Gtk.ListBox`): main CPU 130..140 s -> 56 s: the panel's row widgets are the biggest single
  contributor to the native frame cost, but not through a plain relayout (a panel relayout probe costs 0.4 to 0.6 ms at 3000). Not
  changed: the card is expanded by default and shows every row (see F5).
* Chunking the import commit (element creation, layers tab, rows in idle slices): not done. An element that is created later misses
  the artifact and view signals the pipeline sends meanwhile (the F3 note: artifacts arriving before a consumer exists never got views),
  so it needs a pull-on-create path in `WorkPieceElement`; the stall is 1.3 s at 3000 / 5.0 s at 10000, linear.
## R5: import at 10000, frame share (2026-12-18)
Before (perf/many-shapes 1e6332bc5), scaling harness, `PERF_ACTIONS=import`, caps 900 / 1500 s, shared machine (counters first, wall times +-20 %):
settled 12.6 s at 3000, **126.4 s at 10000** (k = 1.92), stall 2.5 / 8.8 s, paint frames 163 / 895 (paint 2.5 / 86.3 s), main_cb 3013 / 10018.
Two causes of the quadratic phase, both measured, both fixed:
1. Canvas frames: the coalesce window was a fixed 200 ms while a frame takes 85 ms at 10000. Done: window = max(`COALESCE_MS`, `COALESCE_FRAME_SHARE` (4) x last
   `do_snapshot` time), re-armed at each window end (`Canvas.coalesce_window_ms`). At small N the window stays 200 ms (frames < 50 ms); user draws stay immediate;
   the last state is always drawn (tests in `test_queue_draw_coalesced.py`). 10000: 126.4 -> 57.6 s, paint 86 -> 24.5 s, frames 895 -> 494.
2. Non-canvas frames were not the layers rows being redrawn: the **layout phase** (frame clock phases measured, `phases_5s` in the diag data) cost 8.7 s of 16 s at
   10000 (6000: 4.0 s), 15 to 25 ms in EVERY frame, while paint was the canvas. Hiding the layers tab: layout 0.23 s; hiding only the row lists
   (`PERF_HIDE_LISTBOX`): 0.18 s; hiding the groups column: no change. `Gtk.Stack` of the dock measures every page, also the hidden Layers page, and each
   layer's `ScrolledWindow.set_propagate_natural_height(True)` asks for the natural height of all its rows. `propagate_natural_height(False)`: 6000 layout
   4.0 -> 0.4 s. Not causes (each measured at 6000, layout phase unchanged): `WorkpieceRow` label updates (6000 `_update_ui` calls; `noupd`, `samelabel`),
   label ellipsize, per-row drag sources. Why the measure repeats every frame was not found (py-spy `--native` fails with UNW_EBADREG here, no perf/gdb).
   Done: `_RowsScroller` (layer_column.py): below 4096 px of rows (at `ROW_MIN_HEIGHT_COMPACT`) it is the old scroller (natural height propagated);
   above, it asks for a fixed natural height of 4096 px (more than any dock) with its minimum unchanged: the card still takes all the dock height the
   old natural height took, without measuring every row. Tests: `test_rows_scroller.py`.
   Pixel check (N=300, N=3000, Layers tab shown, whole 2560x1600 screen, before/after): 0 differing pixels at 300; at 3000 only a 30 x 1 px strip at
   (1907,1360), the same strip that differs between two runs of the same code (a clock/animation in the machine panel, not the layers).
   (An earlier try, `vexpand(True)` + no propagation for long lists, shrank the card to one row: reverted, pixel diff caught it.)
After (all three commits), import only:
| N | settled s | stall s | paint frames | paint s | main_cb |
|---|---|---|---|---|---|
| 3000 before / canvas only / after | 12.6 / 11.4 / 11.4 | 2.5 / 4.0 / 2.6 | 163 / 148 / 150 | 2.5 / 1.9 / 1.5 | 3013 / 3012 / 3013 |
| 10000 before / canvas only / after | 126.4 / 57.6 / **37.6** | 8.8 / 7.4 / 7.2 | 895 / 494 / 414 | 86.3 / 24.5 / 6.5 | 10018 / 10023 / 10020 |
Growth 3000 -> 10000: k 1.92 -> 1.35 (canvas only) -> **0.99** (both). Target (under ~60 s, k <= 1.2) reached.
What remains at 10000 (37.6 s, linear): phase A+B (commit callback 5 s stall, element creation, 10000 `_on_completed`, pyvips renders in the pool).
Job bytes (`ruida_encode` rd_sha256) equal `many-shapes-baseline.json` at N=300, 1000, 3000 (full standard sequence, this branch).
Losers: A) hide / virtualise the rows (changes what the user sees); `COALESCE_MS` 1000 fixed (hurts small N, no 4x rule); vexpand variant above.
Residue: the 4 x share rule uses the python time of `do_snapshot` (the cairo replay happens after it), so it under-counts the frame at the largest N;
the measured result is enough (paint 6.5 s of 37.6 s). Risk: `FILL_PX` 4096 assumes no dock taller than 4096 px.
Full sequence at N=10000 on this branch (caps 300 s; nothing timed out except the last): see the table in the R5 report: slow ones are
auto_layout (cancelled at 300 s, R4), undo_delete 31.5 s, load_ryp 31.5 s, paste_100 24.8 s, drag_all p95 161 ms, rubber_band p95 236 ms,
delete_all / redo_delete 14 s (single 13.4 s main-thread call), array_5x5 14.9 s (7.6 s call), zoom 15.2 s, import 35.4 s.
