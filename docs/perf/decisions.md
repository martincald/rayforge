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
