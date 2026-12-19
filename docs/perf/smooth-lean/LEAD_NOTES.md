# Lead notes (smooth-and-lean), running log for the report

## Before (old code = fix/ui-polish ec97040a3 + harness)
- Memory (docs/perf/smooth-lean/before/): fresh start 323 MB.
  - N=300: import 502 MB; zoom_sweep peak 2578 MB at max zoom 265;
    after File > New 2064 MB (6.4x fresh).
  - N=3000: import 968 MB; zoom_sweep peak 12851 MB; after New 10833 MB
    (33x fresh).
  - N=10000: OOM-killed at a 28 GB cgroup cap during the sweep.
  - Old bench peaks at fit: 3000 auto_layout 1602 MB (tree 2382),
    load_ryp 1487; 10000 auto_layout 3925, load_ryp 3727.
- Hash: rd_sha256 identical to many-shapes-baseline.json at N=100, 300
  with the new harness (hash-control.json).
- Old code bug proven by the new opt-in `undo_job_bytes` action
  (N=300): job bytes after delete-all + undo differ from before
  (bfbf1e12... -> 3572d1f9...). P2-M fixes it (all three equal).
- UI tests: 132 files, all green, one file at a time.
- Shots: six scenes x {1x, 2x} at N=300/3000, deterministic (0 px).

## Decisions
- Wave plan from the advisor: P1-A vs P1-B (render memory), P1-F floor,
  P2-M model, P2/P4-S UI slicing (fenced off P1 files except a
  pull-on-create hook), P5, P6; P3 waits for the P1 merge.
- Every app launch: DBUS_SESSION_BUS_ADDRESS=disabled: and its own
  PERF_GUARD_PORT (otherwise a second instance exits silently).
- Hazard found by P6: `pixi run pyright` chains `format` (rewrites the
  repo incl. ruida). Agents warned; no git stash (shared).
- P5 accepted after round 2 (debug-log chooser, chooser that raises).
  All 7 new tests fail on base (lead-verified); 132 UI files green on
  its head (lead-run).
- P2-M accepted: KeyedSignal (blinker pinned ==1.9.0), bulk children
  commands, ItemGroups incremental, plain parent references. 276 tests
  pass (lead-run). Undo order now exact (intended behaviour change).
- P6 round 2 asked: size-independent main-thread capture (10000 shapes
  would miss 50 ms with a linear capture), base64 off the main thread,
  unreachable checkpoint in core for mark_as_unsaved.
- P2/P4-S accepted in principle; gates checked after the merges.
  Notes: insensitive window during background load (check visually),
  click mid-import flushes all remaining elements (~270 ms at 3000),
  `_forget_view_receivers` is dead code once KeyedSignal is in (remove
  at merge), per-item debug logs in hot paths (session log is DEBUG,
  flushed per record) to remove after the P1 merge.

## Trial merge P2-M + P2/P4-S (sl/trial-p2, shared machine, 2 runs)
stall_ms 1000 / 3000:
import 85-114 / 274-338; group 43-46 / 145-163; ungroup 46-48 / 153-174;
paste 81-95 / 295-331; array 138-158 / 245-298; delete 93-97 / 216-224;
undo 73-99 / 261-283; redo 53-54 / 152-186; drag release 89-112 /
277-365; save 47-50 / 128-182; load_ryp 167-174 / 411-563.
undo_job_bytes: equal at 1000 and 3000.

## P6 round 2 (accepted; round 3 = stress marker for wall-clock gates)
- Sliced capture (6 ms idle slices, restart on any doc/history/outside-
  history change, max 3 restarts then next tick), core hook
  reused_dicts/dicts_of with a golden save hash (90a39b3e...) at 3000
  rich doc; image bytes by reference, base64 + streaming zip on the
  writer; HistoryManager.set_unreachable_checkpoint for mark_as_unsaved.
- In-app worst stall: 3000 14.4 ms (was 22.6-42.5, one 62.4); 10000
  15.4 ms (was 98-129); 96 MiB image + 3000 15.2 ms (was 93-115).
  Write memory peak 96 MiB image: 4.5 MiB (was 462.7).
- Missed: a single workpiece of >= ~200k-300k points (raygeo native
  Geometry.to_dict is one GIL call: 41-51 ms at 300k); a normal save
  pays the same. Out of scope (raygeo).
- Known limits: direct asset setter outside a command not seen;
  lazy _resolved_text_cache window; HistoryManager.clear() still makes
  the current state saved (nothing calls it in the app).
- Pre-existing found: step_cmd.py:28 keeps the old doc alive after
  set_doc (forwarded to P1-F).

## P1-B hand-back (tile pyramid), agent numbers
- zoom_sweep peak: 300 587 MB (gate 1000), 3000 889 (1500), 10000 1757
  (2500). After New: 582/858/1584 (fresh 325) -> File > New gate needs
  P1-F. 12/12 shots identical; rd_sha256 300 identical.
- Frames at 3000 vs base: medians within 10%, pairwise spread wider.
  pan_zoomed at 3000 (180 frames): p95 19-20 vs base 28-30 ms, settle
  4.8 vs 10.3 s, peak 785 vs 1287 MB.

## P1-F hand-back (floor)
- Old Doc fully released on New/Open (holders: StepCmd, ActionManager,
  selection, properties providers, layer providers, layers tab, workflow
  rows, draglist, LayerElement children). Idle-slice teardown + gc +
  malloc_trim. Pipeline late-output leak fixed.
- File > New ratio: 300 1.19 (was 1.54 at fit), 3000 1.79-1.83 (was
  2.93) -> gate 1.10 MISSED so far; allocator retention (pymalloc 179 vs
  84 MB arenas, mimalloc/raygeo mappings) + native growth ~8 MB per
  New cycle at 3000.
- auto_layout tree peak 2185 MB at 3000 (workers) -> over 1.5 GB.
- Monkey smoke: seed 11 ok (peak 2783); seed 61 zoom profile: hang at
  add-tabs-cardinal on 1000 shapes (history -> selection ->
  _update_actions_and_ui per change, O(N^2)); seed 1 OOM at undo_spam
  with 12 concurrent full-size vips renders (render caches).
- SenderSignal duplicates P2-M's KeyedSignal: keep KeyedSignal.
