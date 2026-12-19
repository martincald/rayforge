# Smooth and lean: report

Branch `fix/smooth-and-lean` (from `fix/ui-polish`), worktree
`~/projects/.worktrees/swiftcut/perf-shapes`. Nothing is pushed. A copy of this
report is in `~/projects/swiftcut`.
The final code head is 8d99cbfa4 (the last code commit; the commits after it are documentation, data and bench harness only).

All work ran on the server (24 threads, Linux, Xvfb at 2560x1600, device scale
2, GTK's cairo renderer). There was no laser: only the simulator and mocks. Nothing
ran on a Mac. The machine was shared with other agents and with the monkey
campaign, so frame and stall numbers vary 20 to 50% from run to run.
Before/after pairs were measured back to back. "Before" is the old code
(`fix/ui-polish` plus the new bench harness only, worktree `sl-base` at
8132e4254).

## Read this first
- **Final code head:** 8d99cbfa4. The commits after it are documentation,
  data and bench harness only. Nothing is pushed.

- **Memory (P1, the top priority): the three peak gates are met in the
  bench.** Peak RSS on the final code:

  | Shapes | Peak RSS (zoom sweep) | Target | Before |
  |---|---|---|---|
  | 300 (max zoom) | 465 MB | < 1000 MB | 2.6 GB |
  | 3000 | 738 MB | < 1500 MB | 12.9 GB |
  | 10000 | 1450 MB | < 2500 MB | OOM-killed at 28 GB |

- **Memory gates missed:**
  - **File > New** does not come back to a fresh start: 1.25× at 300,
    1.83× at 3000 and 2.95× at 10000 (target 1.10×).
  - Memory creeps from document to document: +48 to +51 MB resident and +22 MB of
    heap in use over 4 cycles of "import 3000, File > New". The known
    native part is a raygeo geometry leak; taking the raygeo upgrade is
    your decision.
  - **Monkey: MISSED.**
    - On d4eed39ad (the final code without 8d99cbfa4's small undo fix):
      33,024 steps over 14 seeds with 0 OOM kills, short of the 50,000 on
      one revision that the gate asks for. With the seeds run on 4f1768c82
      and b8ad56e81: 55,842.
    - Peaks: up to 3358 MB in the zoom seeds and 3480 MB in default
      seed 42.
    - Seed 14 stopped at step 2358 in a hostile file's import preview, as
      it does on the frozen head. I stopped it and wrote its result by
      hand. Its scope reached 4 GB while 13 GB of log was being written,
      and page cache counts toward the scope. The app's highest recorded
      use was 1480 MB.
    - Seeds 42, 45 and 65 had main-loop hangs of 10-30 s, in code from
      before this branch.
      - In 42 and 65 the main thread was in the asset browser's card
        sync. It runs as often as before for the five bulk actions
        counted (paste, group, ungroup, delete, undo, with one asset).
        The hangs came during other actions, with up to 88 assets, which
        were not counted.
      - In 45, 15 pipeline threads were rebuilding stock rectangles.
    - Long random sessions creep. In zoom seed 64 the lowest RSS climbed
      from 329 MB to 2.4 GB over 2,400 steps, with documents of 6 to 3,000
      shapes.
    - After about 2,300 steps a 3,000-shape document sat at 2.6-2.9 GB.
      The run ended at the monkey's 3.5 GB watchdog, at step 2,414.
    - The biggest jump followed an 18,000-shape document built with a
      held duplicate key. After it was cleared, memory stayed near its
      peak.
    - In a probe, clearing an undo history of 9,000 removed shapes freed
      their objects but only 7 MB of RSS. malloc_trim and renewing the
      thread pools then gave back 190 MB. So most of what stays is memory
      the allocators keep; which allocator holds the bulk is not
      established (Proof (f)).
    - Fixed on the way: a 4 GB OOM kill at step 148 of the same seed. The
      material test preview rasterized whole grids of gigapixels at deep
      zoom (b8ad56e81).

- **Stalls (P2) and drag/select (P3):**
  - Met at both sizes: group, ungroup, delete and redo, plus the release
    stall after a drag.
  - Met at 1000 only: paste 100 (3000 is too close to call).
  - Missed:
    - undo of delete: 127 / 286 ms;
    - array 5×5: 106-120 / 259-412 ms;
    - Add Cardinal Tabs: 0.5 / 1.4-1.6 s, down from 19 s and 189 s.
  - Frames:
    - Pan and zoom meet the 1.5× gate.
    - Drag: 3000 shapes is 5-7× faster than before, but the 1.5× ratio
      holds in some runs only.
    - Rubber band: 3× faster, but missed (3.2×).
    - Nudge repeat: missed. Its time between frames at 3000 is **worse than
      before** (46 → 66 ms, median of 2); the cause is not found.

- **Loading (P4):**
  - Progress and busy state are shown.
  - Import of 3000 shapes: 257-267 ms, about at the 250 ms limit.
  - Opening a 3000-shape .ryp still stalls 542 ms: missed.

- **P5** (the five small bugs) is met. **P6** (crash recovery) is met, except
  one exception at 41-51 ms for a single workpiece of 200k+ points.

- **Regression:** File > New's stall went from 37-44 ms to 109-146 ms at
  1000 shapes, and from 76-91 ms to 217-248 ms at 3000. This is the price of
  actually releasing the old document (memory beats speed).

- **No mistakes found in what was checked:**
  - The Ruida job bytes match the baseline at 100, 300, 1000 and 3000.
  - The job is also byte-identical to the old code's after each bulk action.
    The one exception is the undo of a partial delete. There the old
    code's job differs from its own job before the delete, and the new
    code gives that job back exactly.
  - Canvas stills are pixel-identical (24 of 24).
  - The full suite is green on the final head. 149 of 150 UI test files
    were green in one batch. The 150th, the memory gate file, failed one
    test there (cause not recorded) and was green alone (Proof (d)).

- **Nothing ran on a Mac.** The memory floor (`mallopt`, `malloc_trim`) is
  Linux-only. The Mac checks are listed at the end, in order.

## Gate table
"Before" is the old code (sl-base). "After" is the final code: memory on
a9cc1e987, the rest as noted. Stall and frame cells come from the serial
bench on 495119a79: one run per side, back to back. Where 2 more runs per
side exist, their median follows a slash. A verdict whose margin is inside
the 20-50% run-to-run noise is marked **unproven** instead of met.

### P1 memory (top priority)
| Gate | Target | Before | After | Verdict |
|---|---|---|---|---|
| Peak RSS, 3000 shapes, any zoom | < 1500 MB | 12851 MB (zoom sweep); Auto Layout, whole process tree, 2397 MB | 738 MB zoom sweep (tree 721); highest over the 29 bench actions 883 MB (495119a79); Auto Layout tree 871 MB | **MET** |
| Peak RSS, 300 shapes, max zoom | < 1000 MB | 2578 MB | 465 MB (tree 456) | **MET** |
| Peak RSS, 10000 shapes | < 2500 MB | OOM-killed at a 28 GB cap | 1450 MB (tree 1422) | **MET** |
| RSS after File > New vs a fresh start | <= 1.10× | 300: 6.4×; 3000: 33× | 300: 1.25×; 3000: 1.83×; 10000: 2.95× (fresh 302 MB) | **MISSED** |
| (lead's check) 4 × (import 3000 + New) | +12 MB resident, +4 MB heap in use | +90 MB, +26.3 MB (P1-N base) | +51 MB resident (499 → 550 MB), +22.0 MB in use (final head 8d99cbfa4; +48 MB and +22.4 MB on d4eed39ad) | **MISSED** |
| Monkey: saved seeds + zoom seeds, >= 50,000 steps, 4 GB, 0 OOM | 0 OOM, completed | seed 1 died at the 3.5 GB watchdog at step 386; seed 45 at step 642 | Not met. d4eed39ad (final code without 8d99cbfa4): 33,024 steps over 14 seeds, short of 50,000 on one revision; 0 OOM kills; peaks up to 3358 MB (zoom) and 3480 MB (default seed 42); seed 14 stopped at step 2358 in a hostile HPGL preview, as on the frozen head (its scope reached 4 GB while 13 GB of log was written); hangs of 10-30 s in seeds 42 and 65 (asset browser) and 45 (stock rebuild in the pipeline). Zoom seed 64 (b8ad56e81): 2414 steps, then the 3.5 GB watchdog. Frozen head 46190058f: seed 64 OOM-killed at step 148 (fixed, b8ad56e81). Details in Proof (f) | **MISSED** |

### P2 stalls (longest main-thread stall, ms; [undo steps])
| Action | 1000 before | 1000 after | 3000 before | 3000 after | Gate < 100 / < 250 |
|---|---|---|---|---|---|
| group all | 214 | 56 [1] | 631 | 129 [1] | met / met |
| ungroup all | 118 | 53 [1] | 346 | 139 [1] | met / met |
| delete all | 284 | 60 [1] | 1336 | 159 [1] | met / met |
| undo delete | 232 | 127 [1] | 553 | 286 [1] | **MISSED / MISSED** |
| redo delete | 230 | 61 [1] | 1358 | 150 [1] | met / met |
| paste 100 | 213 | 91 [1] | 531 | 226 [1] (P2-R's runs: 251) | met / **unproven** |
| array 5×5 | 1212 / 1141 | 106 / 120 [1] | 2397 / 2554 | 259 / 412 [1] | **MISSED / MISSED** |
| Add Cardinal Tabs (P2-R's runs) | 19.0-19.6 s | 471-545 [1] | 189 s | 1397-1593 [1] | **MISSED / MISSED** (call 0.25 / 0.75 s; the redraw of 4N handles is the rest) |

One undo step per action: **met** for every action measured ([1]). Two
merges that broke it were fixed with tests: a change made right after an
undo (72909e5bf) or a redo (8d99cbfa4) joined the step before it, so one undo
skipped a state.

Not gated, but they moved:
- File > New is a **regression**: 44 / 37 → 146 / 109 ms at 1000, and 76 / 91
  → 248 / 217 ms at 3000. This is the cost of releasing the old document
  (memory beats speed).
- Auto Layout: 114 / 119 → 227 / 122 ms at 1000, and 443 / 351 → 469 / 401 ms
  at 3000. That is about the same; the speed itself is out of scope.
- layer_step_change at 3000: 143 / 175 → 287 / 143 ms. The repeat runs show no
  regression.
- Other actions, before → after at 3000:
  - copy 37 → 49;
  - select all 122 → 126;
  - nudge 128 → 100;
  - layer hide 255 → 177;
  - layer show 211 → 209;
  - save 155 → 142.

### P3 drag and select (frame render p95 in ms, time between frames p95 in brackets; gate: 3000 within 1.5× of 100)
| Action | Before 100 → 3000 | After 100 → 3000 | After ratio (frame / between frames) | Verdict |
|---|---|---|---|---|
| drag all | 11.1 (17.2) → 59.7 (59.8) | 6.4 (17.2) → 8.6 (17.6); repeat at 3000: 11.9 | 1.33 / 1.03; P3-B's runs 1.39 / 1.45 / 1.90 | **not reliably met** by frame time; the 60 Hz cadence holds (1.03) |
| nudge repeat | 13.8 (17.4) → 29.5 (35.7) | 14.1 (17.5) → 33.0 (80.6); repeat at 3000: 28.4 (66.3) vs before 30.6 (45.7) | 2.34 / 4.61 | **MISSED**; time between frames is a **regression** (cause not found) |
| rubber band | 9.2 (17.4) → 60.2 (72.1) | 5.9 (17.4) → 19.0 (26.7); repeat 22.3 | 3.21 / 1.53 | **MISSED** (3× faster than before) |
| pan | 6.1 → 11.6 | 7.6 → 6.6 | 0.87 / 1.02 | **MET** |
| zoom | 6.8 → 9.4 | 7.3 → 9.6 | 1.31 / 1.01 | **MET** |
| release stall after a drag | 67 (1000) / 259 (3000) | 62 / 184; repeat 69 / 156 | < 100 / < 250 | **MET** |

- Limits of the fast drag path:
  - A selection spread over more than 3 runs of the drawing order draws
    directly, at the old speed: p95 69-105 ms at 3000.
  - Visible tab handles switch the fast path off (Fable review, F7).
- Mid-drag pixels: see Proof (b).

### P4 load and import (gate: no stall > 250 ms, progress shown)
| Action | 1000 before | 1000 after | 3000 before | 3000 after | Verdict |
|---|---|---|---|---|---|
| import (DXF) | 720 / 571 | 115 / 102 | 1929 / 2418 | 267 / 257 (P2-R: 227) | **MISSED** at 3000 by about 10 ms (unproven either way) |
| open .ryp | 975 | 317 | 2787 | 542 | **MISSED**: the document switch runs in one go on the main thread |
| progress / busy shown | no | yes (busy state, progress, window insensitive while loading) | | | **MET** |

### P5 five small bugs
**MET.** Each of the 7 tests fails on the old code and passes on the head. Shots
are in `docs/perf/smooth-lean/P5/`.

### P6 crash recovery
| Gate | After | Verdict |
|---|---|---|
| Off-thread atomic snapshot, at most every 60 s | written by a thread (temp + fsync + rename); throttled to 60 s | **MET** (tests) |
| Offered once after an unclean exit | offered once at start; Restore, Discard or later | **MET** (tests) |
| No stall > 50 ms | worst main-thread step 14.4 ms (3000), 15.4 ms (10000), 15.2 ms (96 MiB image) | **MET**, except a single workpiece of 200k-300k points: 41-51 ms in one native call |
| Removed on clean exit | removed when the app's run ends | **MET** (tests); see Fable F9 |
| (not gated) Restore itself | loads the snapshot synchronously: a freeze of the order of the open .ryp stall (not measured) | open |

## Changes per part (merge commit, then the package's commits)
Each part was built by one agent in its own worktree. The lead merged it into
`fix/smooth-and-lean` after checking it again: its new tests run against the
code without the change (they must fail), its numbers re-measured, and its
canvas stills compared.

### P1 memory
- **P1-B, render only what is drawn** (4844cb85c).
  - Each shape is rendered no larger than the view; past that it is drawn as
    tiles of a per-shape pyramid.
  - One byte-budgeted LRU (`shared/util/render_budget.py`) holds every render
    cache: view renders, tiles, workpiece renders and the renderers' vips
    operations.
  - Stale renders are dropped, and empty renders are announced instead of
    retried.
- **P1-F, the memory floor** (c0393c48f).
  - File > New and Open let go of the old document. It was kept alive by
    StepCmd, ActionManager, the selection, property and layer providers, the
    layers tab, workflow rows, the drag list and LayerElement children.
  - The old document and its views are taken apart in idle slices, then gc
    and malloc_trim run.
  - The render caches give way under memory pressure (cgroup-aware).
  - A pipeline output that lands after its workpiece left keeps nothing.
  - Added: memory gate tests and a 4 GB memory scope per monkey seed.
- **P1-N, memory a document held goes back** (71796beae).
  - Fixed glibc mmap and trim thresholds (`mallopt`, Linux only).
  - A closed import dialog is freed with its file and preview: 43 were alive
    after 30 imports.
  - A dropped asset card is freed.
  - The worker thread pools are renewed after a document is released (they
    kept allocator arenas).
  - Diagnostics: a raygeo polygon leak repro.
- **P1-L, Auto Layout in one worker process** (69b7fd000).
  - The process pool started one worker per core (23 idle workers × about
    29 MB) for one task at a time and kept them. Now it has one worker, let
    go when no task needs it.
  - Tab handles work out their transform only when its inputs change. Before,
    every pan frame with tabs shown was a full redraw.
- **Lead**: the memory gate test (46190058f) keeps the peaks as hard
  failures. It reports the owner's File > New and document-to-document gates
  as XFAIL with the number, and fails past a ceiling (1.45× / 2.0×; 72 / 32
  MB), so a regression cannot slip in behind a known miss.

### P2 stalls
- **P2-M, each bulk action is one command, O(N) on the model side**
  (30e2d7cb7).
  - Many children are added or removed in one pass, with their positions
    kept.
  - Delete, paste, array and split are each one command.
  - Ungroup of several containers is one move per parent.
  - ItemGroups changes once per action.
  - Per-uid view signals (KeyedSignal) forget a leaving receiver in O(1).
  - Parents listen to children by plain references.
  - Undo order is now exact. This fixes an old-code bug: the job after delete
    + undo differed from the job before at N=300.
- **P2-R, the remaining stalls** (9217377b9).
  - Add Cardinal Tabs and Convert to Stock are one undo step and linear:
    19 s → 0.25 s at 1000, 189 s → 0.75 s at 3000.
  - The main window follows a batch once, not once per item.
  - A selection marks only the rows that change.
  - Tab handles look up their theme colours once per frame.
  - The canvas render pool has two threads, not one per core. This was the
    largest single stall cause.
- **Lead**:
  - `Doc.in_batch` (6a3e0bbbc): a card syncs once per command again.
  - The window's deferred sync is dropped with its timer when the window
    goes (32b8361f5).
  - A layer removed by any path leaves a valid active layer (acb8c0fbc).
    This bug is pre-existing; monkey seeds 5 and 41 found it.

### P3 drag and select
- **P3-B, layered view tiles** (495119a79).
  - A drag splits the drawing order into still and moving runs. Each run is
    one layer of view tiles.
  - A drag step only composites the moving layers at the drag offset,
    rounded to the device pixel grid.
  - The release frame is drawn directly, so it is exact.
  - The rubber band reuses the content tiles and draws the overlays live; its
    hit test is vectorized and cached.
  - Fallback: rotated views, more than 3 moving runs, nested or mixed
    containers, edit modes and job preview draw directly, as before.
  - After a move, the ops come back with the release frame instead of an
    idle timer.
  - Tiles are recorded in widget pixels and played onto device pixels, the
    way GTK draws a cairo node. Text was 1 to 2 px off on the scale-2 path.

### P4 load and import
- **P2/P4-S** (18e593a00).
  - Canvas elements and layer rows are made in idle slices, in model order.
  - An opened project's document is built in a background task. Imports
    wait for it, and input is blocked meanwhile.
  - The app shows busy and progress while elements and rows are made.
  - Removed rows are freed in idle slices.
  - Task-manager main-thread callbacks run in budgeted slices
    (`idle_scheduler`).

### P5 the five small bugs
- **P5** (4d4f7a029):
  1. File > New leaves no selection frame behind.
  2. The tour hides while a dialog or file chooser is open (also behind the
     debug log's chooser, and a chooser that fails gives the tour back).
  3. Long subtitles no longer cut the import dropdown values.
  4. No empty Preview box without an estimate.
  5. Undo and redo of a layer move keep the items selected.

  Before and after shots are in `docs/perf/smooth-lean/P5/`.

### P6 crash recovery
- **P6** (7cc6af113).
  - Snapshots of unsaved work are captured in 6 ms idle slices (restarted on
    any change), at most every 60 s.
  - Each snapshot is written off the main thread into its file a MiB at a
    time and moved into place atomically. Imported files' bytes are kept by
    reference and base64-encoded on the writer.
  - After an unclean exit, the restore is offered once at start.
  - Snapshots are removed on a clean exit.
  - Worst main-thread step: 14.4 ms at 3000 shapes, 15.4 ms at 10000, 15.2
    ms with a 96 MiB image.
- **CX, the Codex wave-1 findings** (148eb88f2). Each was reproduced by a
  test that fails first:
  - recovery keeps a project path only if the file is unchanged since it was
    read or saved;
  - Restore goes on after Save As saves untitled work;
  - the first change after a save is its own undo step;
  - a failed view render lets go of its source and is tried at most twice
    more;
  - a removed step leaves the ops of grouped workpieces and its artifacts;
  - a render finishing after its element left applies nothing;
  - a group moved to another layer gives up its old steps.
- **Lead, from the Codex review of the final diff**:
  - 61bf6f2af: a change merged after an undo ends the redo branch. Before,
    redo could make an unsaved document look saved.
  - e970562a3: Restore waits for a project still loading.
- **Lead, from the later Codex reviews.** Each was confirmed by a test
  that failed first:
  - 72909e5bf: a change right after an undo is its own undo step.
  - d4eed39ad: Restore's answer about unsaved work applies only to the
    document it was asked about.
  - 8d99cbfa4: a change right after a redo is its own undo step.
- **Lead, from the Astra and Fable reviews** (see "Astra vs Fable"). Each was
  confirmed by a test that failed first:
  - 038b019ec: after waiting for a load, Restore asks again about unsaved
    work. Before, an edit made during the wait was replaced without asking
    (Astra).
  - 7855bbf8b: a `busy_changed` receiver that raises no longer stops the
    idle scheduler. Before, every later main-thread call and job was lost
    (Fable).
  - 0ea7ef67e: the drag and rubber-band caches let go of a replaced
    document's elements when the content changes (Fable).
  - 5b9083197: `SWIFTCUT_OWNER_GATES=1` makes a missed owner's memory gate
    fail instead of XFAIL (Astra).
- **Lead, from the monkey**:
  - b8ad56e81: the material test grid's canvas preview rasterizes at most
    16 Mpx and scales up past that.
    - Before, a deep-zoom tile made raygeo rasterize the whole grid at the
      full render size: 3.6 Gpx for one tile at 60000 px.
    - Zoom seed 64 was OOM-killed at 4 GB on step 148. With the fix it passes
      that step at 993 MB.
  - b83a56e07: no debug record per stock rectangle. Seed 45's 20-28 pipeline
    threads spent their time in the logging lock.
  - ab4fa57f0 and 4f1768c82 (harness): the monkey answers the
    unsaved-changes alert. Before, it closed it, which means Cancel, so no
    quit seed ever reached a clean exit.
  - a9cc1e987 (bench): `forward_job_bytes` hashes the job after each bulk
    action, for the old and new code alike.
  - 8ec4ab2dc and d24a1484d (bench): `delete_cycles` measures what stays
    after deletes, with live objects and their holders; `sync_cards_calls`
    counts the asset browser's grid rebuilds per bulk action.

## Designs tried and dropped

All numbers come from this server (24 threads, shared with other agents, Xvfb at
2560x1600, device scale 2). Benches use scripts/perf/scaling.py. "Stills" means
the standard canvas PNGs at N=300 and N=3000, 1x and 2x, compared with
scripts/perf/pixel_diff.py against docs/perf/smooth-lean/shots-before (taken on
the old code).

### P1 render memory: A (cull, one resolution per view) vs B (per-shape tile pyramid, one render budget)
- Both were built in full by competing agents in separate worktrees, from the
  same base.
- Memory, zoom_sweep peak MB at 300 / 3000 / 10000: A 549 / 883 / 1704; B 587 /
  889 / 1757. A tie: both are far under the gates (1000 / 1500 / 2500).
- A's culling left shapes that scroll into view at a stale resolution. Stills:
  4_mid_drag differs by 355 px and 6_mid_drag_all by 1233 px (max delta 60).
  A's drag was also about 10% slower.
- B: 24 of 24 stills identical (verified by the lead). Lead's zoom_sweep at
  3000: 895 MB, flat across zoom levels (755 to 792 MB); 10000: 1715 MB.
- Decision: B (correctness beats a tie on memory).
- The Codex review of A raised points that also apply to B. They were checked
  on B and carried over: launch tokens per view render, superseding queued
  requests, try/finally in when_done, empty-render loops, drops from other
  threads hopping to the main thread, the whole-workpiece render cache (A
  dropped it, saving 180 MB at 10000; B keeps it inside the budget).

### Signals: SenderSignal (P1-F) vs KeyedSignal (P2-M)
- Two packages solved the same O(N) fan-out of blinker signals. KeyedSignal was
  kept: it was already used by the model-side bulk commands, and blinker is
  pinned at ==1.9.0.

### P3 drag and select: A (cached bitmap per z-order run) vs B (layered GPU textures on the view tiles)
- Both drafts were measured side by side by the lead, against the merged head
  under the same load, with PERF_SCALING_RUNS=2. Frame p95 in ms, N=100 → 3000:
  - head: drag 10.0 → 70.3, rubber band 10.9 → 54.7, release stall 22 / 217.
  - A: drag 10.5 → 8.9, nudge 16.0 → 24.8, rubber band 11.6 → 59.6 (not
    started), release 15 / 266. Stills: 6_mid_drag_all differs by 31633 px
    (max delta 123), so not antialiasing-only.
  - B: drag 4.7 → 9.6, rubber band 5.0 → 19.2, release 11 / 135. Stills: 12 of
    12 identical.
- Decision: B. A was dropped (mid-drag still not exact, worse release stall,
  no rubber band). Following the owner's instruction, A was not run to
  completion.
- Inside B, not done: "draw only the extra stretches directly" when a selection
  spans more than 3 z-order runs. Past 3 runs, the whole drag frame is drawn
  directly. That is exact, but only as fast as the old code (p95 69 to 105 ms
  at 3000 with every other shape selected).

### P1-N, memory after File > New: allocator options tried and not shipped
- The shipped fix: glibc mallopt thresholds (Linux only); ImportDialog and
  asset cards freed; worker pools renewed after a document is released.
  File > New ratio: 300 1.42 → 1.32, 3000 2.05 → 1.83 (gate 1.10, missed).
- Tried and dropped, with the ratio at 3000 where measured:
  - PYTHONMALLOC=malloc: 1.54, and it can only be set in the environment.
  - mimalloc for Python: worse.
  - MALLOC_ARENA_MAX=2.
  - MIMALLOC_PURGE_DELAY=0.
  - A 1 MiB mmap threshold.
  None of these helped enough to ship.
- Remaining at 3000 (+244 MB):
  - pymalloc fragmentation about 131 MB (133 arenas, 2.3 MB live);
  - raygeo's mimalloc 51 MB (rayon's 21 threads);
  - the glibc main arena 29 MB;
  - thread arenas 19 MB.
- Document to document creep (4 × import 3000 + New): +48 MB resident, +22.9 MB
  in use (gates 12 / 4, missed). The cause is a native leak in raygeo 1.x
  clean_polygon (the Clipper path is never freed): 144 B per call. raygeo
  1.38.3, 1.39.0 and 1.49.0 leak; 2.9.5 does not. Upgrading was not done: it
  is a major version change and job bytes would have to be re-verified, so it
  is an owner decision. The repro is scripts/perf/diag/raygeo_polygon_leak.py.

### P1-L, Auto Layout memory
- Chosen: one worker process, let go when idle. Tree peak at 3000: 1564 → 862
  MB. Placements are identical (exact floats).
- Not chosen: keeping cpu_count workers but trimming them. The pool held 23
  idle workers × about 28.7 MB.

### P3-B text in tiles
- Recording pan/zoom tiles in widget pixels (record=True) would fix a text
  offset that already exists in the old code: labels sit 1 to 2 px off a
  direct frame at scale 2. It was not shipped because it changes 1_fit
  against shots-before, which breaks the "canvas at rest pixel-identical"
  proof. The defect is documented by a strict xfail.

### P6 crash recovery capture
- A linear capture on the main thread was rejected: at 10000 shapes it would
  stall more than 50 ms.
- Chosen: capture in 6 ms idle slices that restart on any document or history
  change (at most 3 restarts, then wait for the next tick); base64 encoding
  and the zip are written off the main thread. In-app worst stall: 14.4 ms
  at 3000, 15.4 ms at 10000.

### P2-R render pool
- The canvas element render pool was capped at 2 threads, down from 22 (one
  per core). It was the single largest stall cause: import at 1000 went from
  560 to 104 ms in single runs. Risk, not measured on a Mac: on raster-heavy
  documents, visible tiles can wait behind slow base renders.

## Proof
All of (a), (b) and (d) ran on the final code head 8d99cbfa4. The memory runs
ran on a9cc1e987. The three code commits after it change only undo coalescing
(two) and the recovery dialog; none touches memory or rendering. Where an older
revision was used, it is named.

**Protected paths** (worktree CLAUDE.md, section 7):
- `git diff --stat fix/ui-polish..HEAD` shows nothing under these paths:
  - `swiftcut/machine/driver/ruida`;
  - `docs/design`;
  - `MOTION_AUDIT.md`;
  - `swiftcut/pipeline/intent_builder.py` and `intent_controller.py`.
- The layer/step system is protected too, and files of it did change
  (`git diff --name-only fix/ui-polish..HEAD -- swiftcut | grep -iE
  "layer|step|jog"`). These change how its views and bulk operations work
  (speed, memory), not what they do:
  - `core/layer.py`: 44c05d203 adds or removes many children in one pass,
    positions kept (P2). 069c1ed6a serializes its children through the
    shared helper (P6 snapshots).
  - `doceditor/step_cmd.py`: f50471f18, 6 lines (P1 memory). Before, it
    kept the document it was made with. After File > New that held the
    old document alive, and step edits went to it. It now reads the
    editor's current document.
  - `ui_gtk/doceditor/layer_column.py`, `layers_tab.py` and
    `property_providers/layer.py` (the layers panel): b3e61c6ee, 6a3e0bbbc,
    b2de2fd92, 4ab429cd3, cd5820189, 7826b745c, 3e5f2acb3, 18e593a00 and
    f50471f18. Only rows that change are updated, one row sync per
    command, rows are made in idle slices, and the old document is let go.
  - `ui_gtk/canvas2d/elements/layer.py` (the canvas layer element):
    484ec3c5a, 30b3a1d26, 18e593a00, 8a30637e7, 248bea13a, 9cc3da2d5,
    f50471f18 and 02e7b6004. Elements are made in idle slices, and a
    removed step also leaves the ops of grouped workpieces.
  - Name matches only: `ui_gtk/canvas/move_layers.py` (f2b207286, the P3
    drag layers) and an addon test under `tests/steps/` (b8ad56e81).
- What shows the layer/step behaviour unchanged: the job bytes after the
  baseline's layer actions (step change, hide, show) are identical (a), the
  stills are identical (b), and the suite passes (d). The jog panel has no
  file in the diff.

**(a) Ruida job bytes.**
- With the baseline's own action sequence (import, drag, nudge, pan, zoom,
  rubber band, layer changes, then encode), `rd_sha256` on the final head is
  identical to `docs/perf/many-shapes-baseline.json` at every size:

  | Shapes | rd_sha256 |
  |---|---|
  | 100 | 7167d9570a7dc451 |
  | 300 | 31b867e348f3b37f |
  | 1000 | 5cc37154314d6827 |
  | 3000 | 70b727a9de0fd4c2 |

  On the final head the encode, `undo_job_bytes` and `forward_job_bytes`
  ran in one launch per size. They hash different states, each checked
  against its own reference:
  - The encode hashes the job after the baseline's action sequence. It is
    compared with the baseline file (table above).
  - `undo_job_bytes` and `forward_job_bytes` start from the job as
    imported (at 100: a357682f…), which the baseline file does not hold.
  - `undo_job_bytes` checks that each undo gives back that start.
  - `forward_job_bytes` checks that the undo of "delete 100" gives back
    the job before it and the redo the job after it. Its per-step hashes
    were compared with the old code's at 300 and 1000.
- `undo_job_bytes`: after delete-all + undo, and after group + ungroup + two
  undos, the job is byte for byte the job before, at all four sizes.
- **New: `forward_job_bytes`**, run on the old code and the new at 300 and
  1000.
  - The bytes are identical after paste 100, array 5×5, group all, ungroup,
    delete 100 and redo.
  - After the undo of "delete 100" they differ. The new code's job is byte
    for byte its job before the delete. The old code's job after the undo
    differs from its own job before the delete: the old undo did not give
    back the same job bytes. 2e64db3c4 ("undo keeps order") changed this on
    purpose.

**(b) Canvas at rest.**
- 24 standard stills compared with the old code's
  (`docs/perf/smooth-lean/shots-before`): 300 and 3000 shapes, 1× and 2×, at
  rest, selected, zoomed and mid-drag drawn directly.
- Final head: 24 of 24 identical (0 pixels differ, max delta 0).
- What this does not cover:
  - the per-shape tile pyramid (shapes larger than the view);
  - raster images;
  - text-heavy documents;
  - the 64 MB pressure limit;
  - the layered mid-drag frame. The P3-B frame tests compare it with direct
    drawing to within 2 levels; it is shifted by whole device pixels during
    a drag and exact on release.
- **A deliberate change at rest** (b8ad56e81).
  - When the material test grid's whole render is larger than 16 Mpx
    (4096×4096), its preview is rasterized at that size and scaled up.
  - For the default 73 mm grid this starts above 56 device pixels per mm,
    when the grid is wider than about 4096 device pixels on screen.
  - Below that the pixels are those of before (tested).

**(c) A test per fix that fails before and passes after.**
- Every merged package's new tests were run by the lead against the code
  without the change. They fail there, except two "fails before" probes for
  P3-B (test_move_layers, test_layered_drag_frame) that fail only because
  the new structure does not exist yet. For P3-B the behavioural evidence is
  test_drag_keeps_others_visible (1 failed before) and its frame-equality
  tests.
- This session's fixes, each with a test seen failing first:

  | Commit | Fix | Test failure before |
  |---|---|---|
  | 61bf6f2af | redo branch | redo made an unsaved document look saved |
  | 72909e5bf | undo across an undo | A at 0, not 1 |
  | e970562a3, 038b019ec | Restore and loads | `{'rescued'}` instead of `{'late'}` |
  | d4eed39ad | answer bound to its document | `{'rescued'}` instead of `{'theirs'}` |
  | 8d99cbfa4 | change after a redo | A at 0, not 1 |
  | 7855bbf8b | idle scheduler | a later call never ran |
  | 0ea7ef67e | drag/band caches | elements alive after removal |
  | b83a56e07 | stock debug record | a record per call |
  | b8ad56e81 | material test preview | 3.6 Gpx asked for one tile |

- The two monkey harness fixes (ab4fa57f0, 4f1768c82) were checked by
  running. Quit seeds 32 and 33 now reach a clean exit (exit 0). Before, no
  quit seed did.

**(d) Full suite and every UI file on the final head.**

- `pixi run test`: 7895 passed, 12 skipped, 5 xfailed (exit 0).
- Every `tests/ui_gtk` file was run on its own display, 6 at a time, with
  the hash bench running alongside.
  - 149 of 150 were green.
  - The 150th, `perf/test_memory_gates.py`, failed one test there
    (`test_no_growth_from_document_to_document`). Its bench record of
    `new_cycles` had no growth figure, which is how the bench records a
    timeout or an error in an action. That record was not kept, so which
    of the two it was is not known.
  - Run alone right after, on port 53741: exit 0, with 2 passed and
    3 XFAIL. The XFAILs are the owner's gates it records as missed:
    - File > New 1.26× and 1.80×;
    - document to document +51 MB resident and +22.0 MB in use.
  - On d4eed39ad the same file also failed in its batch, for a different
    reason: I had started a second copy alongside it, and the two
    collided on its ports. Alone it gave the same 2 passed and 3 XFAIL.
    Treat this file as reliable only when run alone.
- On d4eed39ad the suite gave 7894 passed. On 4f1768c82 all 150 UI files
  were green in one batch.
- Raw output: `docs/perf/smooth-lean/after/final-head-8d99cbfa4/`.

**(e) Serial scaling bench, before and after.**
- Run back to back on the same machine, old code first.
- Single runs, plus 2 more runs per side for the near-miss and regressed
  actions. The numbers are in the gate table.
- Raw JSON: `docs/perf/smooth-lean/before/` and `docs/perf/smooth-lean/after/`.

**(f) The monkey under 4 GB.**

**MISSED.** Every seed ran under a 4 GB memory scope with the simulator.
Seeds start from the live worktree, so each is listed with the commit on disk
when it started.

| Revision | Seeds × steps | Peak (scope) | OOM kills | Notes |
|---|---|---|---|---|
| d4eed39ad (final code without 8d99cbfa4) | zoom 61: 2500, 62: 2500, 63: 2500, 65: 964; default 4: 3000, 12: 3000, 13: 3000, 14: 2358, 15: 3000, 42: 3000, 43: 3000, 45: 3000; quit 31: 601, 34: 601 | 884-4096 MB | 0 | Quit 31 and 34 exited cleanly. Seed 65: exit 70 at step 964 (hang, hang-stacks); seed 14: stopped at step 2358 (draw-failures); seed 42: hang, hang-stacks; seed 45: hang, hang-stacks |
| b8ad56e81 (= d4eed39ad without two fixes: undo after an undo, which the monkey exercises, and the recovery dialog's document check, which it never reaches) | default 11, 41, 44 × 3000; zoom 64: 2414 | default 1487-1701 MB; seed 64: 4096 MB | 0 | Seed 64 ended at the 3.5 GB resident watchdog (step 2413), after two 11 s hangs (rapid_shortcut) |
| 4f1768c82 (no preview cap) | default 1, 3, 5 × 3000; quit 31-34 × 601 | 1505-1927 MB | 0 | Quit 32 and 33 exited cleanly; 31 and 34 ran out of the run's 12-minute budget at their quit step |
| 46190058f (frozen, 27 commits earlier) | default 1, 3, 4, 5, 11-15, 41-45 (36,000 + 2,358 + 1,730); zoom 61-63 × 2500, 64: 149, 65: 964 | default 1974-2590 MB; zoom up to 4028 MB | **1** (seed 64) | Seed 64's OOM is fixed by b8ad56e81. The IndexError in seeds 5, 41 and 63 is fixed by acb8c0fbc. Seed 45: 30 s hang in undo_all. Seed 14: drawing failures from hostile HPGL previews |

Steps on d4eed39ad: 33,024. With the steps on b8ad56e81
(11,414) and 4f1768c82 (11,404), the release-candidate line has
55,842 steps. The 50,000-step gate on one revision was
not reached on one revision.

**The creep.** Seed 64's lowest RSS per 150 steps climbed:
329 → 690 → 912 → 1104 → 1293 → 1577 → 1788 → 2420 MB.

The biggest jump has a measured trigger:
- At steps 1914 and 1921, a held duplicate key (`rapid_shortcut`) took the
  document to 7,200 and then 18,000 shapes, nearly twice the 10,000-shape
  scenario. RSS reached 2709 MB.
- The monkey then cleared the document with `clear_all_items` (its rule past
  4,000 shapes). That is an undoable command, so the shapes go into the undo
  history.
- RSS stayed at 2.4 GB with 0 to 6 shapes left.
- At step 2377 there were 14,186 WorkPiece objects alive against 3,016 in
  the document, and 6,998 undo list commands. The undo history has no bound.

What the history holds, measured (`delete_cycles`, 4 cycles of "import
3000, delete all" in one document, final code):
- The history then held the 12,000 deleted shapes (undo depth 7).
- Alive: 12,000 WorkPiece and 12,000 WorkPieceArtifact objects, with none
  in the document.
- Clearing the history freed 9,000 of each. Python's allocated blocks fell
  from 2.13 to 1.18 million, and glibc's heap in use by 19 MB. RSS fell by
  only 7 MB (853 → 846).
- The other 3,000 are the last selection. The properties panel's layer and
  transform providers keep it after the shapes are deleted; the old code
  does the same, and it is one selection's worth. The layer column's
  range anchor keeps one more.
- malloc_trim then gave back 135 MB, and renewing the thread pools another
  56 MB.
- Over the 4 cycles RSS rose by 240 MB while glibc's heap in use rose by
  38 MB.

Seed 64 had 14,186 WorkPieces and 11,088 WorkPieceArtifacts alive at
step 2377. In the probe every live WorkPiece kept its artifact; why seed
64 had fewer artifacts than WorkPieces was not looked into. Its 4,135
canvas elements against 3,016 shapes are not explained either. Its two 11 s hangs (`rapid_shortcut`) were not classified.

The default profile creeps too, without huge documents. In seed 42
(documents of at most 150 shapes) the lowest RSS climbed:
329 → 638 → 788 → 844 → 940 → 1181 → 1449 → 1600 MB over 3,000 steps,
with a peak of 3480 MB.

Every import adds an asset that the document keeps after its shapes are
deleted: seed 64 had 88 assets at step 2377. Whether that asset library is
part of the creep was not measured.

So most of what stays is memory the allocators keep after a peak, not
live objects. glibc's heap in use does not count pymalloc's arenas, and
which allocator holds the bulk (glibc, pymalloc, or raygeo's mimalloc, as
P1-N found for File > New) is not established.

Seed 14 on d4eed39ad: I stopped it after step 2358 made no progress for
10 minutes. The runner was still scanning its 13 GB log, so I wrote its
`result.json` by hand from its own files (`NOTE.txt` beside it). The
frozen head stopped at the same step the same way.

**(g) Independent adversarial reviews.**
1. **Codex CLI** (read-only, model gpt-6.3-astra, the Codex default here)
   reviewed the whole diff at 495119a79. It found 4 issues: 2 fixed, 2
   recorded as general or pre-existing.
2. **Codex** reviewed the changes after that: 2 findings, both fixed (72909e5bf
   and d4eed39ad).
3. **Codex** reviewed those two fixes (`a9cc1e987..d4eed39ad`, read-only,
   gpt-6.3-astra). It had 2 findings:
   - A change after an undo and a redo still merged into the redone step.
     Confirmed by a failing test; fixed in 8d99cbfa4.
   - Save As writes whatever document is current when its chooser returns.
     Save As did this before this branch; Restore now reaches it. It needs
     the document replaced while the modal chooser is open. Not reproduced
     and not fixed; listed under Risks.
   - A fourth pass on 8d99cbfa4 alone (`reviews/codex-delta3.txt`)
     confirmed that held-key nudges still merge after a redo. It found one
     point: if an undo or redo raises after popping its command, the new
     marker keeps that one command alive until the next step, redo or
     clear. The history is already inconsistent on that path, on the old
     code too. Not changed; listed under Risks.
4. **Astra** (GPT 6.3 astra through Codex) and **Fable** (a fresh Claude agent
   on the Fable model) each reviewed the work and the process blind; see the
   next section.

All review texts are in `docs/perf/smooth-lean/reviews/`. Earlier review
rounds also ran on single packages: Codex wave 1, P1-L and P2-R.

## Astra vs Fable
**Who reviewed:**
- **Astra**: GPT 6.3 astra through Codex: `codex exec -m gpt-6.3-astra -s
  read-only`; the model is confirmed in its output header.
- **Fable**: a fresh Claude agent on the Fable model. It was not the advisor,
  whose view of the process is not blind.

**What they got:** the same brief and material.
- The diff against `fix/ui-polish`.
- The gate table with raw numbers.
- The dropped designs.
- How each fix was verified.
- The lead's notes.

Each worked on its own copy of the material. Neither saw the other's answer.
Both answered Q1 (the work) and Q2 (the process). Their full texts are in
`docs/perf/smooth-lean/reviews/astra-review.txt` and `fable-review.txt`.

**How each point was handled:**
- A point both raised was fixed, or the report says why not.
- A point only one raised was checked by a test or a measurement before
  anything changed.

**Overall:** both reach the same verdict. The branch delivers large, measured
improvements and no confirmed wrong-cut defect, but it does not meet the whole
request and is not proven on the Mac. Astra: "I would not sign off on this
branch as meeting the complete owner request". Fable: "not ready to rely on
for the 8 GB Mac".

| # | Point | Astra | Fable | Agreement | Decision and what changed |
|---|---|---|---|---|---|
| 1 | Monkey seed 45 blocks the main loop > 30 s in undo_all (campaign on 46190058f; the reviewed head was e970562a3) | Q1 high | F1 high | agree | **Investigated, mitigated, open.** The monkey's undo_all drains the whole stack in one main-loop callback (Astra's qualification). Stack dumps: 20-28 executor threads rebuild every stock rectangle for every workpiece stage, with a debug record per call, while the main thread waits inside the asset browser's card sync. Both are code from before this branch. The old code cannot reach that step: it passes the monkey's 3.5 GB watchdog at step 642. Changed: b83a56e07 drops the per-call debug record. The replay now finishes, with blocks of 11 and 12 s left. Not changed: the per-stage rebuild, because a shared geometry could be transformed in place by the crop transformer (job-byte risk). Fable's alternative cause (a full window sync per undo) is plausible, but the stacks point to the asset browser plus the pipeline threads. Zoom seed 65 hangs in the same `_sync_cards` on d4eed39ad. It rebuilds every card per stock change, which `fix/ui-polish` does too; recorded under Risks with a suggested fix. |
| 2 | Monkey gate not met; campaign ran on an earlier head; quit and zoom seeds unresolved | Q2 high | F2 high | agree | **Fixed what could be, reported the rest.** The quit profile never reached a clean exit: the monkey closed the unsaved-changes alert unanswered, which means Cancel. Harness fixed in ab4fa57f0 and 4f1768c82. Monkey runs were added on later code: 4f1768c82, b8ad56e81 and d4eed39ad (default, zoom, saved and quit seeds), each mapped to its commit (Proof (f)). None ran on 8d99cbfa4. The verdict is MISSED. |
| 3 | Monkey runs skip crash recovery (`app.py:417`) | — | F2 | Fable only | **Verified by reading the code: true.** Not changed in the frozen candidate. Listed under risks: the autosaver has not run under random flows. |
| 4 | Nothing measured on the Mac (mallopt Linux-only, GPU renderer, memory-pressure path) | Q2 medium | F3 high | agree | **Not fixable here.** It is the first block of NEEDS-OWNER checks. |
| 5 | File > New retained memory misses and grows with N; known native leak | Q1 high | F4 | agree | **Reported as MISSED.** The raygeo upgrade or backport is an owner decision. Astra's sub-point was added: with `SWIFTCUT_OWNER_GATES=1` the gate test fails on a miss instead of XFAIL (5b9083197, checked failing). |
| 6 | Verdicts on single runs inside the noise (paste 3000, drag ratio, import 3000) | Q2 medium | F4, P3 high-medium | agree | **Re-measured.** 2 more runs per side for the near-miss and regressed actions. Verdicts inside the noise are now "unproven" or "not reliably met" in the gate table. |
| 7 | Time between frames during nudge repeat at 3000 got worse | Q1 medium | F4 | agree | **Confirmed as a regression:** 35.7 → 80.6 ms (single run) and 45.7 → 66.3 ms (median of 2); frame cost unchanged. Cause not found in the time available. Not fixed; reported. |
| 8 | Pixel proof narrower than it reads | Q2 high | P1 high | agree | **Wording corrected.** The 24 stills are 16 at rest plus 8 mid-drag, all drawn directly. Not covered: the tile pyramid (shapes larger than the view), rasters, text-heavy and large-shape documents, the 64 MB pressure limit. The stepped mid-drag difference is now called what it is: the drag offset rounded to whole device pixels (0.19 px) during the drag, exact on release. Astra rated it low, Fable high. Decision: reported plainly; whether it counts as "looks the same apart from antialiasing" is the owner's call. |
| 9 | Job hashes do not cover the rewritten forward bulk actions | Q2 high | P2 high | agree | **Fixed.** New opt-in bench action `forward_job_bytes`, added to both the old and new harness: it hashes the job after paste 100, array 5×5, group all, ungroup, delete 100, undo and redo. Result: old and new give identical bytes at 300 and 1000 after paste, array, group, ungroup, delete 100 and redo. After the undo of delete 100 they differ: the new code's job is byte for byte its job before the delete, while the old code's differs from its own (2e64db3c4, "undo keeps order", changed this on purpose). On the final head the new code's undo restores the job exactly at 100/300/1000/3000 (Proof (a)). |
| 10 | Proof gathered across revisions | Q2 high | P4 medium | agree | **Fixed.** The suite, every UI file, the hashes and the stills were repeated on the final code head 8d99cbfa4. Monkey seeds are listed with the commit each ran on (Proof). |
| 11 | Restore loads the snapshot synchronously (multi-second freeze at 3000) | Q1 medium | F10h low | agree | **Not changed.** It happens once, after a crash, when the user asks for it. Moving it to the background load path touches the adoption order that both reviewers found correct. Listed as open. |
| 12 | "Fails before" probes that fail by construction (new attributes, a module that does not exist) | Q2 medium | P5 medium | agree | **Relabelled.** test_move_layers and test_layered_drag_frame prove the new structure exists. The behavioural evidence for P3-B is its frame-equality tests and test_drag_keeps_others_visible (1 failed before). |
| 13 | Restore race after waiting for a load: an edit made meanwhile was replaced unasked | Q1 high | — | Astra only | **Verified by a test that failed** ({'rescued'} instead of {'late'}). Fixed in 038b019ec: the wait now comes before the question about unsaved work. |
| 14 | One raising busy receiver stops every main-thread callback for good | — | F5 medium | Fable only | **Verified by a test that failed** (a later call never ran). Fixed in 7855bbf8b: receivers are called one by one, and a slice that raises re-arms. |
| 15 | Drag and band caches keep a replaced document's elements alive | — | F8 medium-low | Fable only | **Verified by a test that failed** (elements alive after removal). Fixed in 0ea7ef67e: dropped when the content changes. |
| 16 | Tab handles switch the fast drag path off | — | F7 medium | Fable only | **Confirmed:** P3-B's own notes say the same. Not fixed; reported as a limit of P3. |
| 17 | Interleaved selections (> 3 runs) fall back to the old drag speed | Q1 medium | — | Astra only | **Known and measured:** p95 69-105 ms at 3000. Reported as a limit. |
| 18 | Render budget can evict what is on screen at the 64 MB pressure limit | — | F6 medium, plausible | Fable only | **Not verified:** no large-shape or raster fixture at the pressure limit exists. Listed as a risk and a Mac check. |
| 19 | "Clean exit" means the app's run returned, so the snapshot can go on an exit that skipped the question | — | F9 medium-low, plausible | Fable only | **Not verified:** Fable found no such path in normal Mac use, and neither did the lead. Listed as a risk. |
| 20 | Recovery can fall behind under sustained editing (captures restart) | Q1 medium | — | Astra only | **Confirmed by reading the code:** a capture is abandoned after 3 restarts and retried on the next tick. Not measured. Listed as a limit. |
| 21 | Recovery's 50 ms bound has an exception (one huge workpiece) | Q1 medium | — | Astra only | **Already measured** (41-51 ms in one native call). In the gate table. |
| 22 | Restore's file-stamp check ends at restore; a later Save can overwrite another instance's save | Q1 medium | — (calls the stamp check sound) | Astra only (also the Codex final review) | **Agreed that it is general Save behaviour, not a regression.** Listed as a risk. |
| 23 | The old code always ran first in the bench | Q2 medium | — | Astra only | **True.** Not re-run in alternating order. Listed as a measurement limit. |
| 24 | Two-thread render pool adopted on single-run numbers | — | P7 low | Fable only | **True.** The raster risk is a Mac check (also raised by the Codex P2-R review). |
| 25 | The raygeo leak explains the +22 MB in use, not all of the +61 MB resident (+48 to +51 MB on the final code) | — | P7 low | Fable only | **Agreed.** The rest is allocator fragmentation, measured by P1-N (pymalloc arenas, mimalloc, glibc arenas). |
| 26 | Smaller items: retry limit on failed view renders, z-order of slice-made elements for a few frames, a possible busy spin, redo of an import not restoring the active layer, per-uid budget keys, cgroup fraction 0.0, an unbounded wait in a docstring | — | F10 a-g low | Fable only | **Not changed.** Each is listed in Risks. None reproduced: a) is CX's intended limit, b) is cosmetic, c) has no trigger found, d)-g) are low. |
| 27 | Competing designs: P1 sound; P3 comparison asymmetric because A was incomplete | Q2 low | P7 low | agree | No change. Dropping P3-A followed the owner's instruction, given its mid-drag pixel error. |

**A second Codex review** of the changes made after the first final review
(`git diff 495119a79..a9cc1e987`, Codex CLI read-only, gpt-6.3-astra) found
two more points. Both were confirmed by a failing test and fixed:
- 72909e5bf: a change made right after an undo was still merged into the
  step below, so one undo skipped a state.
- d4eed39ad: the answer to the unsaved-work question could apply to a
  document that had replaced the one it was asked about.

Its text is in `reviews/codex-delta.txt`.

**A third Codex review**, of those two fixes, found two more points
(`reviews/codex-delta2.txt`):
- 8d99cbfa4: a change made right after an undo and a redo still merged into
  the redone step. Confirmed by a failing test and fixed.
- Save As writes whatever document is current when its chooser returns.
  This is Save As behaviour from before this branch, which Restore's
  "Save" answer reaches. Not reproduced and not fixed; listed under Risks.

**Disagreements and decisions:**
- **Mid-drag rounding** (#8): Astra rated it low, Fable high. Reported as
  sub-pixel rounding during the drag, exact on release; the owner decides.
- **Cause of seed 45** (#1): Fable suspects a full window sync per undo; the
  lead's stack dumps show the asset browser's card sync and the pipeline
  threads. Both may add up. It stays open with the numbers.
- **The file-stamp check** (#22): Astra calls it a limit; Fable calls the
  restore path sound. These are about different moments (at restore vs a
  later Save), so they do not contradict. Reported as general Save behaviour.

## Risks
- **Mac memory is unmeasured.** The P1 floor (`malloc_trim`, `mallopt`) is
  Linux-only. On macOS the code calls `malloc_zone_pressure_relief` and reads
  `kern.memorystatus_level`, but neither ever ran. The RSS numbers above are
  glibc numbers.
- **File > New memory:**
  - It does not return to a fresh start: 1.25× at 300 and 1.83× at 3000
    (bench); 1.26× and 1.77-1.80× in the gate test.
  - It creeps across documents: +48 to +51 MB resident and +22 MB in use over
    4 cycles.
  - The known native part is the raygeo geometry leak. The fix is the
    upstream upgrade, an owner decision.
- **Memory creeps in long sessions** (the monkey gate miss).
  - After a peak (an 18,000-shape document in seed 64), RSS stays near that
    peak once the document is cleared.
  - The undo history has no bound and keeps removed shapes with their
    artifacts: 9,000 of them held about 950,000 Python allocations.
  - The properties panel keeps the last selection alive after it is deleted
    (as the old code does; one selection's worth).
  - Most of what stays is allocator memory. malloc_trim returns some of it;
    the rest is not attributed.
  - See Proof (f).
- **Material test preview past 16 Mpx:** it is scaled up there, and every
  tile of a deep-zoom view rasterizes the whole capped grid (slow there).
- **Monkey limits:**
  - Seed 45: in a replay of the frozen head's run with b83a56e07, the
    1730-step undo-all still blocks the main loop for 11-12 s. On d4eed39ad
    its only hang was 12 s at step 1693 (rapid_shortcut, the pipeline's
    stock rebuild). Both are code paths from before this branch.
  - Seed 14 shows the import preview of a hostile file running out of drawing
    memory (pre-existing).
  - The monkey never runs crash recovery: scripted runs skip it
    (`app.py:417`).
- **Drag fast path:** it is off when tab handles show and for selections spread
  over more than 3 runs of the drawing order; the old speed applies then.
- **Mid-drag image:** the moving layer is shifted by whole device pixels during
  the drag (at most 0.5 device px off). It is exact on release.
- **Render budget at the 64 MB pressure limit:** an entry on screen can be
  evicted and re-rendered, which may flicker. This was not tested with large
  shapes or rasters (Fable F6).
- **Two-thread render pool:** chosen on single runs. Documents heavy in
  rasters may render more slowly.
- **Crash recovery:**
  - Restore loads in one go, with a freeze about as long as opening the
    project.
  - A capture is abandoned after 3 restarts under sustained editing.
  - A single workpiece of 200k+ points can take 41-51 ms of main-thread time.
  - The snapshot is removed whenever the app's run returns (Fable F9).
  - A Save after Restore can overwrite another instance's save, as any Save
    can.
  - If the document were replaced while Restore's Save As chooser is open,
    Save As would write the new document to the chosen file. General Save
    As does the same, on the old code too (third Codex review). No way to
    replace the document under the modal chooser was found, on Linux: a
    second launch only brings the window to the front, the menu bar is
    inside the window, and the only app-wide shortcuts are Quit and
    Preferences. Not checked on a Mac (check 13).
- **Main-loop hangs of 10-30 s in long sessions** (code from before this
  branch):
  - In the asset browser's card sync (main thread in
    `asset_browser._sync_cards`):
    - seed 65, empty_doc_ops, on d4eed39ad as on the frozen head;
    - seed 42, an import adding an asset, on d4eed39ad;
    - seed 45's undo_all replays on the frozen head, with pipeline threads
      busy as well.
  - In the pipeline: seed 45 on d4eed39ad, 12 s during rapid_shortcut. 15
    of its 34 threads were in `stock.get_world_rect_geometry`, the
    per-stage stock rectangle rebuild found earlier for seed 45. The main
    thread was caught in a debug log call.
  - Cause: `_sync_cards` takes every asset card out of the grid and puts
    it back on each stock-related document change. A composite undo or a
    paste of thousands of shapes calls it many times. `fix/ui-polish` has
    the same loop; this branch only made each pass cheaper (thumbnails are
    kept).
  - Call counts (`sync_cards_calls`, 1000 shapes, one asset) are the same
    on the old code and the new: paste 100: 1; group all and ungroup: 0;
    delete 100 and its undo: 1 each; delete all and its undo: 3 each.
  - The hangs came during other actions (held-key duplicates, an import,
    empty-document operations) and with up to 88 assets. Those were not
    counted.
  - Seed 64's two 11 s hangs (`rapid_shortcut`) were not classified.
  - Suggested fix, not done: one idle sync per main-loop turn, and grid
    updates by difference.
- **Undo marker on an error path** (fourth Codex review): if an undo or
  redo raises after popping its command, the redo marker keeps that one
  command alive until the next step, redo or clear.
- **Pre-existing, recorded, not fixed:**
  - the shutdown/run_process race (Codex final);
  - the Ruida encoder's "bytes must be in range(0, 256)" seen once in a
    monkey quit seed (the encoder is out of scope);
  - the GskCairoNode out-of-memory messages from hostile HPGL previews;
  - when the app is killed (OOM or a watchdog exit), its multiprocessing
    workers live on as orphans of about 25 MB each. 81 were left by this
    session's killed monkey runs, from the old code and the new alike. On a
    Mac, a crash would leave them using memory until logout.
- **Small items from the Fable review** (not changed, low):
  - view renders are given up after 3 failures;
  - elements made in slices can be in the wrong z-order for a few frames;
  - a possible spin in `_sync_due_rows`;
  - redo of an import does not restore the active layer;
  - render-budget keys are per uid;
  - a cgroup memory fraction of 0.0 and OSError cases;
  - an unbounded wait in `recycle_threads`.
- **Measurement limits:**
  - one or two runs per side on a shared machine, old code always first;
  - Linux, Xvfb and cairo only;
  - the pixel and hash proofs cover what is listed under Proof, nothing more.

## NEEDS-OWNER: checks on a Mac, in this order
1. **Memory on the 8 GB M1 Air.**
   - Import the 3000-shape DXF.
   - Zoom to max and back three times.
   - Drag all, then ungroup and undo.
   - Watch Activity Monitor's "Memory" column for SwiftCut: the target is
     under 1.5 GB.
   - Repeat with 10000 shapes (target under 2.5 GB).
2. **File > New after that.**
   - Note the memory, then compare it with a fresh start (the target is
     within 10%; on Linux it is 1.8×).
   - Then do import + New four times and note the creep.
   - Decide whether to take the raygeo upgrade (the known leak).
3. **Memory pressure.**
   - Fill memory (another big app) until macOS reports pressure.
   - Check that SwiftCut's render caches give way without flicker or blank
     shapes, with a large raster and a large shape on screen.
4. **A long session.** Work for an hour on a 3000-shape document: import,
   delete, undo, zoom. Watch whether SwiftCut's memory keeps climbing; on
   Linux it climbed past 2.5 GB.
5. **Drag feel at 3000 shapes:**
   - a whole selection;
   - a selection spread across the drawing order (expected: old speed);
   - with Cardinal Tabs added (expected: old speed);
   - check that the shapes look right mid-drag and land exactly on release.
6. **Nudge repeat at 3000** (hold an arrow key). On Linux, the time between
   frames got worse (46 → 66 ms, median of 2). Say whether it feels worse
   than before.
7. **Rubber band and pan/zoom at 3000:** smoothness compared with 100 shapes.
8. **Open a 3000-shape .ryp:** the window greys out while loading, and the
   longest freeze (Linux: about 0.5 s).
9. **A raster-heavy document** (several large images): render speed with the
   two-thread pool.
10. **Crash recovery.**
   - Edit, then force-quit SwiftCut (Activity Monitor > Force Quit).
   - Restart: the offer comes once.
   - Restore at 3000 shapes and time the freeze.
   - Quit normally and check that no snapshot is offered next time.
11. **Save As** to a new name after a Restore, with another SwiftCut window
    open on the same file: the known hole.
12. **A material test grid at deep zoom:** its preview is scaled up past
    4096 device pixels. Say whether it looks acceptable.
13. **Restore's Save As chooser:** while it is open, try New, Open and a
    recent file (menu and shortcuts). None should act until it closes.

## Reproducing
- Bench: `PERF_SCALING_N=100,300,1000,3000 PERF_SCALING_OUT=out.json
  scripts/with_xvfb.sh pixi run python scripts/perf/scaling.py` (each app
  launch needs `DBUS_SESSION_BUS_ADDRESS=disabled:` and its own
  `PERF_GUARD_PORT`). Add `PERF_MEMORY=1` for the zoom sweep and File > New.
- Stills: `PERF_SHOT_DIR=dir` on the bench, then `python
  scripts/perf/pixel_diff.py docs/perf/smooth-lean/shots-before/n300 dir`.
- Memory gates: `scripts/with_xvfb.sh pixi run uitest
  tests/ui_gtk/perf/test_memory_gates.py -m "ui or not ui" -n 0 -rxX`.
- Monkey: `MONKEY_PYTHON=$PWD/.pixi/envs/default/bin/python pixi run python
  scripts/monkey/run --memory-max 4G --sim --seeds 1,3-5 --steps 3000`.
  - Add `--profile zoom --seeds 61-65 --steps 2500` for the zoom seeds.
  - `MONKEY_PORT_BASE` must keep 52000 + base + seed under 65536.
- Job bytes after bulk actions: `PERF_ACTIONS=forward_job_bytes` on both the
  old code and the new. The old-code run used `sl-base` with this harness
  action added.
- The creep split: `PERF_ACTIONS=delete_cycles PERF_SCALING_N=3000`.
- Raw data: `docs/perf/smooth-lean/after/` (final head) and
  `docs/perf/smooth-lean/before/`. The lead's running log is
  `docs/perf/smooth-lean/LEAD_NOTES.md`, and the Codex reviews are in
  `docs/perf/smooth-lean/reviews/`.
