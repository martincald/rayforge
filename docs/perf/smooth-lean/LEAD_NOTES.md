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

## Merge of wave 1 into fix/smooth-and-lean (lead)
- Order: P1-B (4844cb85c), P1-F (c0393c48f), registry tests ported to
  the budget (49045ec2f), P2-M (30e2d7cb7, KeyedSignal kept over
  SenderSignal), P2/P4-S (18e593a00), P5 (4d4f7a029), P6 (7cc6af113),
  dead blinker clean-up removed (30b3a1d26), card sync once per command
  (6a3e0bbbc: Doc.in_batch; test_a_command_syncs_each_card_once failed
  (3,1,1) on the merged head).
- P1 decision: B over A. Memory tie (A 549/883/1704, B 587/889/1757);
  A's culling left off-screen shapes at stale resolution: 4_mid_drag 355
  px / 6_mid_drag_all 1233 px differ (max delta 60), drag +10 %. B:
  24/24 identical (lead-verified), lead zoom_sweep 3000 895 MB flat
  across zoom levels (755-792), 10000 1715 MB.
- P1-A Codex findings worth checking on B: launch tokens per view render,
  queued-request supersede, try/finally in when_done, empty-render loops,
  drops from other threads hop to main + identity tokens, WorkPiece
  whole-render cache (A dropped it: -180 MB at 10000; B budgets it).
- Merged head 30b3a1d26: pixi run test 7861 passed, 12 skipped, 5
  xfailed; UI files 141: two red: test_layers_ungroup_many (fixed in
  6a3e0bbbc) and test_memory_gates (File > New ratio 1.41x at 300,
  2.07x at 3000 after the zoom sweep; peaks pass).
- Wave 2 launched: P3-A, P3-B from 30b3a1d26; P1-N (File > New memory,
  auto_layout tree peak) and P2-R (P2/P4 stalls, add-tabs-cardinal
  hang) from 6a3e0bbbc.

## Merged head 6a3e0bbbc measurements (lead, shared machine with 4 agents)
- rd_sha256 at 100/300/1000/3000 identical to many-shapes-baseline.json
  (7167d957 / 31b867e3 / 5cc37154 / 70b727a9). undo_job_bytes equal at
  all four N (delete+undo, group+ungroup+undo).
- Memory scenario (zoom_sweep, file_new), cgroup 6G:
  300: zoom peak 505 MB (before 2578), after New 446 vs fresh 321 = 1.39x
  3000: zoom peak 790 MB (before 12851), after New 656 vs 323 = 2.03x
  10000: zoom peak 1603 MB (before OOM at 28 GB), after New 1125 = 3.48x
  Peaks met; File > New ratio missed (P1-N).
- Monkey smoke under 4G (--sim): seed 44 done 600 steps, peak 2738 MB,
  oom 0; seed 1 stopped by the monkey's 3500 MB watchdog at step 386
  (peak 3594, oom 0): creep 384 -> 1941 MB over 360 steps with <= 82
  shapes, import_many of 772 shapes +1076 MB that stays after the doc
  empties (sent to P1-N). Seed 61 zoom 400 steps done, peak 2434, oom 0,
  one hang: add-tabs-cardinal at 1000 shapes, 11 s (sent to P2-R).

## Codex adversarial review of the wave-1 merge (lead launched)
- `codex exec -s read-only` (default Codex model, not Astra) on
  `git diff fix/ui-polish..37cf2b47d -- swiftcut`; 8 findings, saved in
  docs/perf/smooth-lean/reviews/codex-wave1.txt: 4 HIGH (recovery restores
  a stale path and a later Save overwrites a newer file; coalescing into
  the save checkpoint hides a change from dirty tracking and recovery
  (pre-existing); failed view render leaks its handle and blocks retries;
  removing a step leaves ops on grouped workpieces (pre-existing)), 4
  MEDIUM (deleted step's artifacts kept outside the budget; late base
  render after detach re-registers under the uid; Restore lost after Save
  As on an untitled doc; moved group keeps old (wp, step) handles).
- Sent to package CX (sl/cx from 37cf2b47d): reproduce each with a test,
  fix the confirmed ones; lead decisions on 1, 2, 7 in brief_cx.md.

## PAUSED 2026-12-19 04:15 EST: account usage limit (resets 05:30 EST)
All wave-2 agents stopped by the lead mid-work. Their worktrees keep
their work; none of it is reviewed or merged:
- sl-p3a (P3-A run bitmaps): 0 commits, 5 dirty files (MIN_UNITS step).
- sl-p3b (P3-B layered textures): 0 commits, 5 dirty (canvas tests next).
- sl-p1n (P1-N memory after New): 1 diag commit 56dfba3f6, 4 dirty
  (release-on-close in ImportDialog in progress).
- sl-p2r (P2-R stalls): 3 commits (tabs one undo step 18c46f560, rows
  marked by change b3e61c6ee, tab lookup c7ef7e6ec), 2 dirty;
  add-tabs-cardinal 19.2 s -> 3.0 s at 1000 but 26.6 s at 3000: another
  quadratic term left.
- sl-cx (Codex findings): 0 commits, nothing written yet.
Next: resume each agent (or redo in its worktree), merge P3 winner,
P1-N, P2-R, CX; full suite + all UI files; serial before/after bench;
monkey campaign >= 50k steps under 4G; Codex review of the final diff;
Astra vs Fable review; SMOOTH_AND_LEAN_REPORT.md + STATUS.md.

## RESUMED 05:52 EST; P3 decision (lead measurement of both drafts)
Resumed P1-N, CX, P2-R (3 agents max). Killed 27 orphaned multiprocessing
workers of the lead's perf-shapes env (from an earlier run, 19:22).
P3 drafts measured as left at the pause (uncommitted), side by side with
the merged head, same load (3 agents running), PERF_SCALING_RUNS=2,
frame_ms_p95 (interval_ms_p95), N=100 -> 3000:
- head : drag_all 10.0 -> 70.3 (17.3 -> 70.4); nudge_repeat 15.5 -> 18.0
  (17.6 -> 44.2); rubber_band 10.9 -> 54.7 (17.4 -> 74.5); pan 7.2 ->
  12.0; zoom 8.2 -> 9.5; release 22 / 217 ms.
- P3-A: drag_all 10.5 -> 8.9 (17.2 -> 17.4); nudge 16.0 -> 24.8 (18.1 ->
  55.7); rubber 11.6 -> 59.6; release 15 / 266 ms. Stills at N=300:
  6_mid_drag_all differs 31633 px max delta 123 (2x: 14530 px, 100):
  not antialiasing-only.
- P3-B: drag_all 4.7 -> 9.6 (17.3 -> 17.3); nudge 14.2 -> 34.4 (17.4 ->
  57.4); rubber 5.0 -> 19.2 (17.2 -> 32.8); release 11 / 135 ms. Stills
  at N=300: 12/12 IDENTICAL to shots-before, mid-drag included.
Decision: B. A dropped (inexact mid-drag still, worse release, rubber
band not started). B still has to fix nudge_repeat and rubber band and
add its tests. Note on the gate's ratio: B's drag frame cost at 100 fell
to 4.7 ms, so 9.6 at 3000 is 2.0x by frame time although both hold the
60 Hz cadence (interval p95 17.3 both); the report gives both.

## CX accepted (lead verification)
- 12 commits on sl/cx (37cf2b47d..8edf1adfc). Findings 1-8 reproduced
  (3 by a failed-task mock) and fixed; P1-A item e reproduced and fixed;
  c, f ruled out by code; a ruled out except a one-render flash.
- Lead re-ran CX's new tests against the unfixed code (perf-shapes head,
  same code as 37cf2b47d) as probe copies: non-UI 8/8 failed; UI step
  removal file 8/8 failed; recovery offer 4 new failed (4 old passed).
- CX's own gates on b45981e48: rd_sha256 100/300 identical,
  undo_job_bytes equal, shots 12/12 identical at N=300.
- Open, pre-existing: New / Open / Open Recent / open-copy / window
  close drop their operation after Save As on an untitled document (the
  user repeats it; nothing lost). Finding 1 makes recovered-and-changed
  documents untitled, so they now meet it. The new `then` callback makes
  each a few lines. Cost of finding 8's cleanup (O(wp x steps) per layer/
  group removal batch) not measured at 3000+.

## P2-R accepted and merged (9217377b9)
- Add Cardinal Tabs (all selected): base 19.0-19.6 s at 1000 (189 s at
  3000, quadratic, 1 undo step per shape) -> call 248-255 ms, stall
  471-520 ms at 1000; 712-777 / 1413-1593 ms at 3000; 1 undo step. The
  rest is canvas frames drawing 4N tab handles (update_transform matrix
  inversion + path per handle per frame): repeats on every frame while
  handles are visible. Seed 61 zoom profile: base 2 hang findings, head
  0 (agent run).
- Stall table (agent, shared machine, median of 2, base 6a3e0bbbc vs
  branch, back to back): import 472/559 -> 125/227; group 90/176 ->
  41/144; ungroup 66/248 -> 55/148; paste_100 72/245 -> 83/251; array
  291/609 -> 140/302; delete 59/177 -> 58/191; undo 347/596 -> 101/236;
  redo 61/161 -> 54/158; load_ryp 261/581 -> 258/517 (1000/3000).
  Missed: array 1000 and 3000, paste 3000 (251), undo 1000 (101),
  load_ryp 3000. Attribution: canvas frame in do_snapshot over all
  elements (P3 files), pipeline threads holding the GIL, load = doc
  switch in one go on the main thread (surface.update_from_doc).
- Pool cap 22 -> 2 threads: largest single cause (import 560 -> 104 at
  1000 in agent single runs). Risk: raster-heavy docs; tiles share pool.
- Lead verification: new tests on the integration head (without P2-R):
  test_add_tabs_many 4 failed; test_render_pool 1 failed;
  test_tab_handle_colors 1 failed (1 pixel test passes, as it should);
  test_row_selection_marks 1 failed (12 equivalence tests pass).
- Codex review of P2-R started by the lead (thread cap, deferred sync).
- Codex review of P2-R (docs/perf/smooth-lean/reviews/codex-p2r.txt): no
  defect in the sync/selection/weakref/theme paths. Medium, plausible,
  not fixed: visible tiles can wait behind slow base renders in the 2-
  thread pool on raster-heavy docs (NEEDS-OWNER Mac check). Low,
  confirmed: the 50 ms re-check timer outlived the window: fixed by the
  lead (cancel on unrealize; test failed before, passes after).

## P1-N accepted and merged (71796beae)
- Monkey seed 1 (600 steps, --sim, 4G): base watchdog exit 71 at step
  387, cgroup peak 3708 MB -> done, peak 1827 MB; big import (step 363)
  +1212 MB -> 756 MB with 811 workpieces. Causes fixed: glibc dynamic
  mmap threshold (mallopt 128 KiB, Linux only), ImportDialog never freed
  (43 alive after 30 imports), asset cards never freed, worker threads
  keeping allocator memory (pools renewed after a document release).
- File > New (agent, 8G scope): 300 1.42 -> 1.32 (fresh 324 -> 302), 3000
  2.05 -> 1.83. MISSED (1.10). Rest at 3000 (+244 MB): pymalloc
  fragmentation ~131 MB (133 arenas, 2.3 MB live), raygeo mimalloc 51
  (rayon's 21 threads), glibc main 29, thread arenas 19. Tried and not
  shipped: PYTHONMALLOC=malloc 1.54 (env only), mimalloc worse,
  MALLOC_ARENA_MAX=2, MIMALLOC_PURGE_DELAY=0, 1 MiB threshold.
- Document to document (4 x import 3000 + New): +90 -> +48 MB resident,
  +26.3 -> +22.9 MB in use: MISSED (12 / 4). Cause: native leak in
  raygeo 1.x clean_polygon (Clipper path never freed): 144 B per call,
  from import placement (outline per existing workpiece per import) and
  to_part (job path). raygeo 1.38.3, 1.39.0, 1.49.0 leak; 2.9.5 does not.
  Repro scripts/perf/diag/raygeo_polygon_leak.py. Needs an owner decision
  (major upgrade, job bytes to re-verify) or an upstream fix.
- auto_layout tree peak at 3000: 1640 -> 1562 MB alone (gate 1500):
  MISSED, not worked on.
- Lead checks: probes on the head failed before (freed 16 MB block kept;
  3 of 3 dialogs alive). Pools: canvas pool renewed on the main thread
  (idle slice) keeping P2-R's 2-thread cap; asyncio pool swapped on the
  loop thread; tiles and elements read the pool at submit time.
- Lead: test_memory_gates.py: peaks hard; File > New and cycles report
  the owner's gate as XFAIL with the number, fail past a ceiling (1.45 /
  2.0 x; 72 / 32 MB) (46190058f).
- Monkey campaign started on a frozen worktree sl-monkey at 46190058f
  (before P3): seeds 1,3,4,5,11-15,41-45 x 3000, quit 31-34 x 600, zoom
  61-65 x 2500 = 56900 steps, 4G, --sim.

## Monkey campaign findings (frozen head 46190058f), lead triage
- Memory gate test on the merged head (lead run, 46190058f): peaks pass
  (hard); File > New 1.27 x (300, 384/302 MB) and 1.79 x (3000,
  539/302): XFAIL; 4 x import+New: +56 MB resident, +22.0 MB in use: XFAIL.
- First 7 seeds x 3000 steps: done, peaks 1882-2221 MB, 0 OOM kills.
- New finding, seed 5 step 1128 undo_all: IndexError in
  doc.active_layer, document broken afterwards. Lead replay with an undo
  probe: the undo of CompositeCommand 'Import illustrator_two_layers.svg'
  removed the added (active) layer with remove_child, which never moved
  the active index (only remove_layer did): index 1 of 1 layers.
  PRE-EXISTING (the new test fails the same way on the old code sl-base).
  Fixed in acb8c0fbc (remove_child moves the index before the removal is
  announced); tests failed before (3), pass after; core + doceditor 1905
  passed.
- Other findings: ConnectionError "Not connected" (no machine; base has
  it), hostile-file import errors (expected), GTK warning "snapshot
  without a current allocation" during a window resize (libadwaita).
- Lead replay of seed 5 to step 1200 on acb8c0fbc: done, no exception
  (step 1128 undo_all clean), 2 known log findings.

## P1-L accepted and merged
- Auto Layout tree peak at 3000: 1564/1560 -> 862 MB (gate 1500, MET);
  300: 1172 -> 524. Cause: the process pool started cpu_count workers
  (23 idle x ~28.7 MB) for one task at a time and kept them; now 1
  worker, retired when no task needs it. Placements identical (exact
  floats) at 300 and 3000; layout 57.8/56.4 -> 57.4 s.
- Tab handles: pan with tabs p95 200.7 -> 8.7 ms (1000), 602.9 -> 10.9
  (3000): each handle's set_transform in render bumped the canvas
  content version, so every pan frame was a full redraw. Missed: a full
  redraw still draws 4N handles: ~540 ms at 3000 (add_tabs_cardinal
  stall 1574 -> 1397 at 3000, 530 -> 545 at 1000). Tab shots 16/16 and
  standard shots 12/12 identical; rd_sha256 100/300 identical.
- Lead probes on the head: pool test 5 failed / 2 guards passed;
  tab frames 4 failed / 5 invalidation guards passed.
- Contract for P3: handles cache the view scale per view_transform
  object (the canvas assigns a new one on zoom/pan/resize).

## P3-B accepted and merged
- Drag (selection in <= 3 z-order runs): frame p95 at 3000 6-10 ms vs
  base 59-70 (back to back); at 100 ~5 vs ~9. Ratio 3000/100: 1.39
  (02b407cd7), 1.45 (A/B on HEAD), 1.90 (final run, heavier load): not
  reliably within 1.5x although the 3000 value is 6-9x faster than base
  and the interval p95 holds 60 Hz. Release stall max 67 ms at 1000, 206
  at 3000: MET. Rubber band 3000/100 4.3 (base 5.9): MISSED (main-window
  selection handlers 25-45 ms every 0.1 s). Nudge 1.6-2.4 (base 2.5):
  MISSED (GIL with the pipeline rebuild, O(N) walks per press).
  Interleaved past 3 runs: direct, p95 69-105 ms (base speed), exact.
  zoom_sweep 3000 773 MB. rd_sha256 300 identical.
- Stills: 24/24 default identical (drawn directly). Stepped (layered
  path): 4_mid_drag identical; 6_mid_drag_all_2x N=300 12472 px, max 96,
  edges only (offset 16.19 -> 16 device px); lead looked at a 3x crop
  (docs/perf/smooth-lean/p3b-middrag-crop.png): same positions, edge
  antialiasing only; a 1 px shift explains far less (53-56k px differ vs
  5k). Accepted as antialiasing-only per the owner's terms.
- Pre-existing, documented by a strict xfail: pan/zoom tile frames lay
  text out 1-2 px off a direct frame at scale 2 (old code too: shots-
  before have it); fixing it changes 1_fit vs shots-before.
- Lead probe: test_move_layers 10 failed / 2 guards passed on the head;
  test_drag_keeps_others_visible 1 failed / 7 passed.

## 2026-12-19, after the reviews (lead)
- Fixed from the reviews, each with a failing test first: 038b019ec (Astra),
  7855bbf8b and 0ea7ef67e (Fable), 72909e5bf and d4eed39ad (Codex review of
  the delta 495119a79..a9cc1e987). Strict owner gates: 5b9083197.
- Monkey: zoom seed 64 OOM at step 148 = material test preview rasterizing the
  whole grid at deep zoom (3.6 Gpx per tile); fixed b8ad56e81 (16 Mpx cap,
  scaled up past it). The harness answered no AlertDialog (quit seeds never
  exited): ab4fa57f0 + 4f1768c82.
- Final head d4eed39ad: suite 7894 passed; UI files 149/150 in the batch (the
  memory-gates file collided with a second copy I ran; re-run alone on port
  53741); rd_sha256 = baseline at 100/300/1000/3000 with the baseline's action
  sequence; stills 24/24; forward_job_bytes identical old/new except undo of a
  partial delete (old code's undo did not restore its own job; 2e64db3c4).
- Still open: the monkey creep (seed 64's floor 329 MB -> 2.4 GB over 2400
  steps; 14,186 WorkPieces alive vs 3,016 in the doc at step 2377; probe:
  4 x import/delete +250 MB RSS, +36 MB in use; history clear -8 MB, trim
  -144 MB, pools -58 MB). Cause not established.
