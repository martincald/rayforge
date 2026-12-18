# Diagnosis R2: import at 3000 and 10000 shapes

Branch `perf/R2` (from `perf/many-shapes` 1112091d3). Harness:
`scripts/perf/diag/ui_diag_r2.py` + `run_r2.py` (a sampler thread reads the
main thread's stack every 10 ms, per-second bins with counters, RSS, gc time,
thread CPU; frame clock and `draw_frame` timing; every idle/timeout callback
timed). Raw data: `docs/perf/diag-R2-data/`. The machine was shared with
other agents the whole time, so **wall times vary by up to 2x between
identical runs** (10000: 104 s quiet, 164 to 175 s loaded). Counters and
CPU seconds are the evidence; wall times are indicative.

## Summary

1. **N = 10000 import does finish.** In the scaling harness it hit the 120 s
   action cap, it did not hang: with a 1400 s cap it settles in 104 s (quiet
   machine) to 175 s (loaded). Per shape: 3000 -> 5.1 ms, 10000 -> 10.4 ms
   (quiet): growth exponent 1.59 between the two.
2. The import has three phases. A and B are linear in N; **C is the
   superlinear one**:

   | phase | what | 3000 | 10000 | per shape |
   |---|---|---|---|---|
   | A  0 .. commit | `_commit_import` (one 1.3 s / 5.0 s main-thread callback), element creation, rows | ~3.5 s | ~12 s | 1.2 ms (linear) |
   | B  results delivered | 3005 / 10005 `_on_completed` + 33k / 110k progress callbacks + 45k / 149k `tasks_updated` callbacks | 6 s | 22 s | 2.0 / 2.2 ms (linear) |
   | C  views rendered | 3000 / 10000 view renders, each result waits for the main thread | ~5 s | ~68 s (to 140 s loaded) | 1.7 / 6.8 ms (**x4**) |

3. **Phase C is frame-bound.** From the first view result on, the main thread
   spends 80 to 90 % of its time in frames (10000: 4.0 to 4.5 s of every 5 s;
   45 to 70 frames per 5 s, 90 ms average, 300 ms worst), so the callbacks
   that accept the 10000 view results get 10 to 20 %. A frame costs O(N), the
   number of results is N, the share left per result shrinks with N: O(N^2).
   Of those frames only ~17 per 5 s are canvas frames (`draw_frame`, 85 ms
   each at 10000, 27 ms at 3000, about 1/3 Python and 2/3 native cairo replay);
   the other ~30 per 5 s are non-canvas frames of ~85 ms (11 ms at 3000), 60 %
   of all main-thread samples in phase C have no Python frame on the stack.
4. The rest of the import is dominated by work that is O(N) with a big constant:
   per element a pyvips render in the thread pool (15 s of the 22 s process CPU
   at 3000 is in other threads; the main thread has 6 to 8 s), 23 log records
   per shape, 11 progress callbacks per shape, 15 `tasks_updated` callbacks
   per shape, and the garbage collector.

## Facts (N = 3000 unless stated; share = of settle wall time or process CPU)

| # | fact | where | measured |
|---|---|---|---|
| F1 | The default gc thresholds (2000, 10, 10) collect 1410 young / 128 mid / 9 full times during the import | CPython default, `swiftcut/app.py` set nothing | gc 1.75 to 1.85 s of 16.4 s (11 %); 7.9 to 8.6 s at 10000. With (100000, 20, 20): 0.33 to 0.46 s |
| F2 | 36 056 main-thread callbacks via `TaskManager.schedule_on_main_thread`, 33 037 of them `IntentController._update_rebuild_progress` | `pipeline/intent_controller.py:643` (`_on_batch_progress`), 11 per shape; 3005 are `_on_completed` (`:610`) | progress callbacks 0.7 to 1.0 s; `_on_completed` 3005 x 1.3 ms = 4 s (25 %). At 10000: 120 047 callbacks, 21 s |
| F3 | 44 692 `tasks_updated` lambdas, 15 per shape | `shared/tasker/manager.py:882-889` (`_emit_tasks_updated_unsafe`), receivers `ui_gtk/shared/progress_bar.py:35`, `mainwindow.py:1662` | 0.7 s of callbacks at 3000; 149k and 3.4 s + `_on_tasks_changed_idle` 7 s at 10000 |
| F4 | One main-thread callback holds the main loop for 1.3 s (10000: 5.0 s): the import commit | `doceditor/file_cmd.py:760 _commit_import` -> `doc.batch` exit -> `_on_descendant_added` (44 %): `ui_gtk/canvas2d/surface.py:1176 update_from_doc/_create_and_add_layer_element` 27 %, `ui_gtk/doceditor/layers_tab.py:144 _rebuild` 17 %, `layer_column.py:385 _rebuild_workpiece_list` 6 %, `layer.py:221 sync_with_model` 7 %; `add_default_steps_for_layers` 19 % | this is the import's stall: `stall_ms` 3193 at 3000 = this callback plus the burst after it |
| F5 | 23 log records per shape (DEBUG, session file, flushed per record; 1 WARNING per shape from `image/util/vips.py:189`), 70 000 at 3000 | `view_manager.py:472,488,541,594`, `canvas2d/elements/workpiece.py:1188`, `core/workpiece` render path, `shared/tasker/task.py:72-117` and others | all logging off: -0.7 s (4 %); no flush per record: within noise. The 25 % of main-thread samples inside `logging.Handler.handle` are lock waits behind worker threads, not CPU |
| F6 | Phase C frames, see summary 3 | `canvas.py:do_snapshot` -> `surface.py:937 draw_frame`; coalescing `canvas.py:295 queue_draw_coalesced` (200 ms) | with `COALESCE_MS = 1000` at 10000: main-thread CPU 130 to 140 s -> 67 s (wall 104..175 -> 101 s, loaded). With the layers panel hidden (`bottom_panel.layers_tab.set_visible(False)`): main CPU 56 s, wall 92.7 s; at 3000 the non-canvas frames cost 5 instead of 9 ms |
| F7 | Elements: 3000 `WorkPieceElement.__init__` -> `invalidate_and_rerender` -> a pyvips render per element in the pool | `canvas2d/elements/workpiece.py:232,248`; `core/workpiece.py:1201 render_to_surface` | other threads 15 s CPU of 22 s process CPU at 3000 |

## Not causes (looked at, measured)

* `TaskManager.get_overall_progress_unsafe` (O(map) per update): the map has at
  most 17 entries during the import, `_emit_tasks_updated_unsafe` costs 0.31 s in
  total at 3000.
* `get_descendants`, `all_workpieces`, `find_by_data`, `children.index`: none is
  in the top of any profile; `add_child` is called 1010 times, not 3000.
* `_pending_render_queue.pop(0)`: O(queue), but 10000 pops of a 10000 list are
  tens of ms.
* RSS: 0.95 GB at 3000, 2.2 GB at 10000 (linear; ~0.2 MB per shape).
* The view renders themselves: `view_render_run` counts 3 for the first 30 s
  (phase B) then 750 to 1000 per second at 3000; at 10000 150 per second, the
  difference is main-thread time (F6), not render time.

## Competing designs for the biggest share

Phase C (65 % of the 10000 import): the frame share. A) pace the coalesced
redraw window by the last frame's draw time (`max(200 ms, 4 x draw)`), B) hide
or virtualise the 10000 list rows of the layers panel, C) cheaper frames
(R1's culling). Only the evidence above exists; A needs `canvas.py`
(`queue_draw_coalesced`, `do_snapshot`), which belongs to R1's area, so it
was not edited here (see the hand-off in the final report).

## Result of the one change made (gc thresholds), scaling harness, settled ms (after / before)

Same machine state is not guaranteed (shared), `PERF_GC_DEFAULT=1` is the "before". Job bytes (`ruida_encode` rd_sha256) equal
`many-shapes-baseline.json` at 300, 1000 and 3000 in both modes.

| N | import | array_5x5 | undo_delete | load_ryp | paste_100 |
|---|---|---|---|---|---|
| 1000 | 4681 / 5069 | 4101 / 4443 | 3469 / 4017 | 4161 / 4304 | 1516 / 1717 |
| 3000 | 13840 / 16275 | 6931 / 7617 | 11135 / 12314 | 12613 / 12803 | 6343 / 3364 (noise: the 3000 paste varies 3.4 to 6.3 s run to run) |
