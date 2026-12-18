# Diagnosis T3: import, load .ryp, paste 100, array 5 x 5 at many shapes

Package B, branch `perf/many-shapes`. Diagnosis only: no app code under
`swiftcut/` was changed. All instrumentation is monkeypatching inside
`scripts/perf/diag/ui_diag_t3.py`. Raw data: `docs/perf/diag-T3-data/`.
Baseline numbers (N = 100/300/1000/3000) are in
`docs/perf/many-shapes-baseline.md`; the runs here reproduce them
(import 3.3 / 11.7 / 98 s at N = 300 / 1000 / 3000 against the baseline's
2.9 / 11.7 / 84 s; the machine was shared with other diagnosis runs, so
3000 reads about 15 % high).

## Summary (read this first)

**The "static-read" suspects named in the brief are not where the time goes.**
Model build (`add_child` / `_recalculate_natural_size`), per-item element
creation, row building and `Doc.from_dict` together are about 2 to 3 % of
the settle time at N = 3000 (import: 0.74 + 0.36 + 0.15 + 0.56 + 0.65 s of
98 s). `add_child` is called 1010 times (not 3000) in the import, 100 times
in the paste. What costs time is the **reaction to the pipeline's results**,
on the main thread, which is O(N) per result and has N results per action:

1. **Every pipeline generation delivers all N workpieces again, and each
   delivery costs O(N).** Paste of 100 shapes into a 3000-shape document
   causes 3105 `_reattach` calls (not 100). Per delivery the ViewManager
   sends two blinker signals that every `WorkPieceElement` is connected to
   (N receivers each, each receiver filters on uid and returns). Measured
   cost of one such send: 1.2 µs per receiver, 3.7 ms at N = 3000. This and
   its two companions (the `all_workpieces` scan, the second signal) are
   **38.6 s of 98 s (import), 33.6 s of 79 s (paste), 42.2 s of 105 s
   (array), 81.6 s of 132 s (load)** at N = 3000.
2. **The canvas is redrawn about 20 times per second the whole time the
   pipeline settles, and one canvas draw is O(N) in Python**:
   24.6 s of 98 s (import), 19.7 s (paste), 25.9 s (array), 23.3 s (load).
3. **Native GTK/cairo frame time** is a further ~18 s at N = 3000 import
   (about 9 to 14 ms per frame, nearly independent of N; not Python, not
   attributed further).
4. **Smaller but superlinear: `_update_actions_and_ui` (8 s), group panel
   rebuilds on every group change (5.2 s of the array's 6 s synchronous
   call), `all_workpieces` scans (3.5 s), progress callbacks (2 s).**
5. **The multi-second freezes** (`stall_ms` 10 to 40 s at N = 3000) are
   bursts of queued main-thread callbacks that run back to back with no
   frame and no timer tick in between (472 `_reattach` calls inside one
   1.8 s gap at N = 1000).
6. **load_ryp: the old document's elements are still connected while the
   new document settles** (receivers = 2 x N until the cyclic GC runs), so
   fan-out costs double: why load is the worst of the four at 3000.

Cost is quadratic because (events per action = N) x (cost per event =
O(N)), and the frame count (itself proportional to the action's duration)
multiplies an O(N) frame. Everything fits k about 2 between N = 1000 and
3000.

## Method

Harness: `scripts/perf/diag/ui_diag_t3.py` (a uiscript), driver
`scripts/perf/diag/run_t3.py`. One app launch per N on the
`scripts/perf/scaling_fixture.py` document (same fixture, groups installed
the same way as `ui_scaling.py`), actions in the same order and driven
through the same calls as the baseline (`import`, `paste_100` after a
`copy`, `array_5x5` of the 20-shape group unit, `save` then `load_ryp`),
each waited to "settled" with the same rule as the baseline (editor and
task manager quiet, process CPU under 15 %). Own private D-Bus session
(`dbus-run-session`: the app is a `GApplication` and exits when another
instance owns the name on the session bus), own guard port, own scratch.

Instruments, in the order of how much the numbers are trusted:

- **Counters** (`wrap` / `count`): calls and cumulative wall and thread-CPU
  seconds of the outermost call, patched on the class. Time is taken only
  on low-frequency entry points (the per-event callbacks, thousands of
  calls). The per-receiver handlers (`_on_view_generation_finished`, ...),
  `get_descendants` and `Layer.all_workpieces` are **counted only**:
  timing them inflated the callbacks that contain them by about 2.5x in the
  first runs (1.2 million wrapper calls at about 2.5 µs each). The tables
  below are from the "light" runs (`counters-n*.json`).
- **Micro-costs** (`micro()`): on the settled document, with nothing
  patched around them: one `doc.all_workpieces`, the existence scan, one
  send of each ViewManager signal with a uid that matches nobody, and the
  model's `add_child` loop against `add_children` on a scratch layer.
- **Frame probe** (`frame_probe()`): 40 forced frames (`queue_draw` per
  frame clock tick) on the idle document, before-paint to after-paint,
  with everything visible, with the layer lists hidden, with the canvas
  hidden.
- **Frame gaps** (`AFTER_PAINT_T` against `REATTACH_T`): the longest times
  between two paints and how many `_reattach` calls ran inside.
- **Receiver counts** of `view_manager.generation_finished` before and
  after `gc.collect()`.
- **A 2 ms sampler thread** (`--sample`, `folded_report.py`,
  `entry_report.py`) and **yappi** (`--yappi`, CPU clock, main thread
  only, third-party package installed outside the project env). Both are
  context only: the sampler only runs when the main thread releases the
  GIL or at the 5 ms switch, so absolute seconds are wrong (its sample
  interval is about 3.3 ms, not 2) and it under-attributes long C calls;
  yappi slows the app 4 to 5x. Their shares agree with the counters
  (canvas draw 35 to 39 %, callbacks 20 to 30 %, native main loop 31 to
  38 %), but no number below is taken from them except where it says so.
- cProfile was tried first and dropped: on Python 3.14 it profiles every
  thread, including the harness's own.

## Measured: settle time and the share of the main thread

Settled time (s), light runs (`counters-n*.json`; N = 100 from a separate
light run). `main-blocked` is the watchdog's total of gaps over 50 ms.

| action | 100 | 300 | 1000 | 3000 | k (1000 to 3000) | stall at 3000 |
|---|---|---|---|---|---|---|
| import | 1.2 | 3.3 | 11.7 | 98.0 | 1.95 | 17.1 s |
| paste_100 | 1.7 | 3.8 | 12.6 | 79.5 | 1.68 | 11.6 s |
| array_5x5 | 7.7 | 10.3 | 23.0 | 105.4 | 1.39 | 10.1 s |
| load_ryp | 1.0 | 3.4 | 17.2 | 131.8 | 1.86 | 40.0 s |

Cumulative seconds of the main-thread callbacks inside those settles, and
how often they ran (`calls` = 300 / 1000 / 3000):

**import**

| callback | calls | s at 300 | s at 1000 | s at 3000 | k |
|---|---|---|---|---|---|
| `IntentController._reattach` | 305 / 1005 / 3005 | 0.53 | 2.72 | 21.27 | 1.87 |
| `ViewManager._on_render_complete` | 300 / 1000 / 3000 | 0.14 | 1.47 | 17.34 | 2.25 |
| canvas draw (`Canvas.draw_content`) | 59 / 159 / 981 | 0.29 | 1.59 | 24.55 | 2.49 |
| `MainWindow._update_actions_and_ui` | 116 / 362 / 1038 | 0.14 | 0.95 | 7.98 | 1.94 |
| `Doc.all_workpieces` (walks) | 653 / 2091 / 6119 | 0.04 | 0.34 | 3.53 | 2.13 |
| `_update_rebuild_progress` | 3337 / 11037 / 33037 | 0.22 | 0.56 | 1.98 | 1.15 |
| `add_child` | 110 / 344 / 1010 | 0.03 | 0.10 | 0.74 | 1.87 |
| `_recalculate_natural_size` | 114 / 348 / 1014 | 0.00 | 0.04 | 0.36 | 1.96 |
| layer list rebuild (6 times) | 6 / 6 / 6 | 0.03 | 0.08 | 0.65 | 1.94 |
| `WorkpieceRow.__init__` | 600 / 2000 / 6000 | 0.02 | 0.05 | 0.56 | 2.15 |
| `WorkPieceElement.__init__` | 300 / 1000 / 3000 | 0.01 | 0.12 | 0.15 | 0.23 |
| frames painted / of them canvas draws | 98 / 329 / 1976 | | | | |

The other three actions have the same two big rows plus their own:

| N = 3000 | `_reattach` | `_on_render_complete` | canvas draw | `_update_actions_and_ui` | `GroupsColumn._rebuild` | `add_child` | other |
|---|---|---|---|---|---|---|---|
| paste_100 (79.5 s) | 16.76 (3105 calls) | 16.88 | 19.72 | 5.34 | 0.91 (5 calls) | 0.08 (100) | `all_workpieces` 3.32 |
| array_5x5 (105.4 s) | 20.82 (3485) | 21.42 | 25.89 | 7.12 | 5.24 (25 calls) | 0.46 (480) | `WorkpieceRow.__init__` 1.31 (24940 rows) |
| load_ryp (131.8 s) | 39.69 (3005) | 41.92 | 23.29 | 5.12 | 0.30 | 0 | `from_dict` 0.83, `Element.__init__` 0.67 |

Share of the settle at N = 3000, import: `_reattach` + `_on_render_complete`
39 %, canvas draw 25 %, `_update_actions_and_ui` 8 %, progress 2 %, model
and rows 2 %, and the remaining 25 % is frame time outside the Python
draw (native) and gaps (1976 frames, 42.9 s of before-paint to after-paint
of which 24.6 s are the Python draw).

Process CPU minus main-thread CPU (the pipeline workers and other threads)
was 16 of 122 s for the import at 3000 in the sampler run; the main thread
is saturated (main CPU 106 s of a 117 s settle). The pipeline's own work
is not the bottleneck at these sizes.

## Causes, as facts, ranked

Cumulative seconds are at N = 3000 from `counters-n3000.json`; "est." marks
a number built from micro-costs times counts.

### C1. Per-delivery work that is O(N), N times per generation (39 to 62 % of the settle)

**Fact C1a: every generation re-delivers every workpiece node, as a new
artifact.** `IntentController._reattach` (`pipeline/intent_controller.py:619`)
ran 3105 times for the paste of 100 shapes into 3000, 3485 times for the
array's 480 copies, and 3005 times for the load: once per node of the
document, not per changed node. `Pipeline._on_wp_output`
(`pipeline/pipeline.py:320`, `store.put` at 337) puts every output into the
store under a new key (`pipeline/artifact/store.py:55`,
`uuid.uuid4()`), and `ViewManager.on_workpiece_artifact_ready`
(`pipeline/view/view_manager.py:459`, `_handles_represent_same_artifact`
compares `.key`) can therefore never find "the same artifact". Each
delivery releases and retains handles, requests a view render
(`request_view_render` is called 1100 times for the paste at N = 1000),
and emits `source_artifact_ready` (line 485); each completed render emits
`generation_finished` (`view_manager.py:763`, from `_on_render_complete`,
1100 calls). So one edit costs a full redo of the document's view layer.
This is why paste of 100 grows with the existing document: 79.5 s at 3000
for an edit whose own synchronous part is `call_ms` = 1.2 s. The outputs
are new Python objects each generation (`reattach: output is a new object`
405 of 405 at N = 300); whether the worker recomputed the ops or hit its
cache is not visible from the callback (`CompletedNode` carries no
cache-hit flag, `raygeo/pipeline/completed/__init__.pyi`), but process CPU
outside the main thread in the paste (1.5 s of 12.6 s at N = 1000) says it
is mostly cache hits.

**Fact C1b: each delivery costs O(N) through blinker fan-out.**
`WorkPieceElement.__init__` connects four ViewManager signals per element
(`ui_gtk/canvas2d/elements/workpiece.py:174-187`; disconnected in
`remove`, lines 1053-1062). Only these elements receive them (grep: no other
`connect` to those four signals). Every `send` iterates all N receivers
and, in blinker 1.9's `Signal.send` (`blinker/base.py:242-249`), calls
`inspect.iscoroutinefunction(receiver)` on each before calling it; the
handler then returns at its uid guard (`workpiece.py:588, 613, 636, 1168,
1190`). Measured on the settled document, nothing patched, nothing
matching:

| N | one send (any of the four signals) | per receiver | `doc.all_workpieces` | existence scan |
|---|---|---|---|---|
| 300 | 0.33 ms | 1.1 µs | 0.043 ms | 0.048 ms |
| 1000 | 1.2 ms | 1.2 µs | 0.14 ms | 0.16 ms |
| 3000 | 3.6 to 3.9 ms | 1.2 to 1.3 µs | 0.42 ms | 0.48 ms |

Per delivery two signals are sent (`source_artifact_ready`,
`generation_finished`; `view_artifact_created/updated` were never sent in
these runs, handler counts 0). Handler invocations counted: import
9.0 million (3000 x 3000) at N = 3000, 1.0 million at 1000, 90 000 at 300;
paste 9.6 million. Est. at N = 3000: 2 sends x 3000 deliveries x 3.7 ms =
22 s of the 38.6 s that `_reattach` and `_on_render_complete` cost; the rest
is C1d (scans) and the work that is O(1) per delivery (store put, handle
retain/release, ops-cache update of the matching element, debug
logging with file flush).

**Fact C1c: an O(N) scan per delivery.**
`view_manager.py:433` `any(wp.uid == workpiece.uid for wp in doc.all_workpieces)`
walks the whole tree (`core/doc.py:355`, `core/layer.py:156`,
`core/item.py:736-756`; `all_workpieces` is called 6119 times in the
import at N = 3000, 2.0 times per delivery, 3.53 s in all). Doc-level
cost grows with N per call, N calls: k = 2.1.

**Fact C1d: load_ryp doubles the receivers.** After `load_ryp`,
`view_manager.generation_finished.receivers` held 600 (N = 300) and 6000
(N = 3000) entries, and 300 and 3000 after `gc.collect()`
(`receivers-n300.json`; N = 3000 in the stall run). The old document's
elements stay connected (blinker holds weak method references, and a
dead-but-uncollected element is still a receiver) until the cyclic
collector runs, so for the whole settle every send has 2 x N receivers.
Load is 39.7 + 41.9 = 81.6 s against 38.6 s for the same number of
deliveries in the import. Note `WorkPieceElement.__init__` also ran 1200
times at N = 1000 (not 1000) in the load.

### C2. Canvas redraw, 20 frames per second, each O(N) in Python (18 to 25 %)

**Fact:** during every settle the main thread paints about 20 frames per
second (1976 frames in 98 s at N = 3000; 329 in 11.7 s at 1000) and about
half of them run the canvas's Python draw (`Canvas.draw_content`,
`ui_gtk/canvas/canvas.py:360`, called from `do_snapshot`; 981 calls, 24.55 s
at N = 3000). Per-frame Python draw measured on the idle document with
forced frames: 3.2 ms at N = 300, 11.6 ms at N = 1000 (about 10.7 and
11.6 µs per element: linear in N); 25 ms per call inside the busy settle at
3000. The element handlers that ask for a redraw
(`workpiece.py:592, 618/621, 646, 1197`, `self.canvas.queue_draw()`) are called
per delivery, so the frame rate stays high as long as results arrive, and
the frame count grows with the action's duration, which grows with C1:
(frames ~ duration) x (cost per frame ~ N). Frame probe (idle, 40 forced
frames, `frame-probe-n*.json`):

| | N = 300 | N = 1000 |
|---|---|---|
| frame, everything visible | 11.7 ms | 25.2 ms |
| of it the Python canvas draw | 3.2 ms | 11.6 ms |
| frame with the layer lists hidden | 12.2 ms | 20.7 ms |
| frame with the canvas hidden | 0.09 ms | 0.06 ms |

So the whole frame cost belongs to the canvas; the layer lists add about
4.5 ms at N = 1000 (the `GtkListBox`es hold N rows: 334 + 333 + 333 for the
three layers, plus 240 in the groups column).

### C3. Native frame work not in a Python frame (about 18 % of the import at 3000)

Frame time (before-paint to after-paint) minus the Python draw: 42.9 s -
24.6 s = 18.3 s at N = 3000 for 1976 frames (9 ms per frame) in the import.
At idle, a forced frame minus its Python draw is 8.4 ms at N = 300 and
13.6 ms at N = 1000 (4.5 ms of that is the list rows). It is the software
renderer drawing the 2560 x 1600 window plus the Xvfb round trip; not
analysed further (no native profiler on this host). On the Mac with a GPU
renderer this share will differ; the Python draw (C2) and C1 will not.

### C4. `MainWindow._update_actions_and_ui` per task update (4 to 8 %)

`_on_tasks_changed_idle` (`ui_gtk/mainwindow.py:1646`) runs once per
coalesced task update and calls `_update_actions_and_ui` (line 1669); the
number of calls follows N (116 / 362 / 1038 in the import), and each call
costs more as N grows (1.2 ms at 300, 2.6 ms at 1000, 7.7 ms at 3000:
selection and group queries over the items, lines 1841-1870). 7.98 s of
98 s; k = 1.94.

### C5. Group panel rebuilt in full on every group change (array: 5.2 of 6.0 s of its synchronous call)

`GroupsColumn._rebuild` (`ui_gtk/doceditor/groups_column.py:200`) removes
and rebuilds every row on every change (`_on_doc_changed`, line 191). The
array's copies make 24 groups: 25 rebuilds, 5.24 s at N = 3000 (210 ms
each; 24940 `WorkpieceRow` instances built, 1.3 s of it), 2.12 s at 1000.
The paste's 5 rebuilds are 0.91 s of its 1.2 s synchronous call at 3000.
Depends on the number of groups in the document (the fixture has one per
25 shapes, 120 at N = 3000).

### C6. Progress callbacks, gettext per message (2 % at 3000, linear)

Each node produces 11 progress messages (11037 `_update_rebuild_progress`
calls at N = 1000), each a main-thread idle callback
(`intent_controller.py:549-600`) that formats a translated status string
(`pipeline/status_messages.py:84-110`). `gettext.find` does
`os.path.exists` per `_()` call (the stall tracer caught 33 of the stalled
samples inside it). 1.98 s at 3000, k = 1.15: linear, small, but cheap to
remove.

### C7. The freezes are bursts of queued callbacks

`stall_ms` (longest main-loop silence) at N = 3000: import 17 s, paste
12 s, array 10 s, load 40 s (the baseline's 10 / 8 / 13 / 30 s, same
order). The longest paint-to-paint gaps at N = 1000: 1.78 s with 472
`_reattach` calls inside, 1.14 s with 492; paste 1.41 s with 760 calls
(`frame-gaps-n1000.json`). The longest single frame is 420 ms (N = 3000
import), so the freezes are not slow frames. Mechanism (inference, not
separately measured): `_on_completed` runs on a rayon worker and calls
`task_manager.schedule_on_main_thread` per node
(`intent_controller.py:545`), which is one `GLib.idle_add` per
callback at the default idle priority (`shared/util/glib.py:42-46`);
all ready idle sources in a GLib iteration are dispatched back to back,
so a burst of finished nodes runs to the end before the next paint or timer.

### C8. What is not the problem (the brief's static-read suspects)

- `DocItem.add_child` / `_recalculate_natural_size`
  (`core/item.py:572, 398`): import 1010 calls, 0.74 s; paste 100 calls,
  0.08 s at 3000 (0.05 s at 1000); array 480 calls, 0.46 s. The import
  already goes through the bulk `add_children` for most items (2 bulk
  calls, 1010 single). The loop is quadratic in the number of children
  of the layer (micro, scratch layer, 1000 copies: 579 ms with `add_child`
  per item against 12.5 ms with one `add_children`; at N = 300, 38 ms
  against 3.4 ms), so it would matter if a bulk operation looped per item
  over a big layer, but the three actions here do not. (The same micro at
  N = 3000 in `micro-n3000.json` is noisy: run beside other work; not
  used.)
- Element creation, five connections each (`workpiece.py:172-215`):
  3000 elements 0.15 s in the import, 0.67 s at load. Connecting is cheap;
  having N receivers is what costs (C1b).
- Rows per item in `layer_column.py` (`_rebuild_workpiece_list`, 371-392):
  6 rebuilds in the import, 0.65 s at 3000; 2 in the paste and the array.
  `WorkpieceRow.__init__` 6000 calls, 0.56 s.
- `Doc.from_dict`: 0.21 s at 1000, 0.83 s at 3000 (load).
  `FileCmd._commit_items_to_document`: about 0.5 s at 3000 (sampler).
- `item_group.py` `_content()` and the new `copy_groups` helper: not
  visible in any entry-point profile; the paste's whole synchronous call
  is 1.2 s at 3000 and 1.1 s of it is the group panel (5 rebuilds, 0.91 s),
  layer list rebuild (0.12 s) and `add_child` (0.08 s). `copy_groups`
  (`core/item_group.py:252`) therefore costs under about 0.1 s at N = 3000.
- G-code preview text (`_update_gcode_preview` and its highlighter):
  0.2 s per generation at 1000 and 3000 (it did not grow: the document
  produces a bounded preview).
- Intent rebuild on the worker (`IntentBuilder.build`, key map): the
  worker thread's CPU is 16 s of 122 s at 3000; `_refresh_key_to_item_map`
  is one call, 0.001 s at 1000.

## Split of the time (import at N = 1000 and 3000)

| part | N = 1000 (11.7 s) | N = 3000 (98.0 s) |
|---|---|---|
| model build (add_child, natural size, rows, element init, list rebuild) | 0.4 s | 2.1 s |
| canvas elements' Python draw | 1.6 s | 24.6 s |
| pipeline-result callbacks (`_reattach` + `_on_render_complete`) | 4.2 s | 38.6 s |
| panels / actions (`_update_actions_and_ui`) | 1.0 s | 8.0 s |
| progress callbacks | 0.6 s | 2.0 s |
| native frame time and gaps (remainder) | 3 to 4 s | about 25 s |
| pipeline worker (not main thread) | overlapped (about 20 % of main) | overlapped |

## Designs to compete in Package C

The causes are independent enough to combine; each design lists what it
removes (against the table above), files, and what it risks.

### For C1b (fan-out): three designs

- **A. ViewManager dispatch table.** `ViewManager` keeps
  `dict[uid, list[listener]]`; elements register `(uid, listener)` with it
  once and unregister in `remove`; the ViewManager looks the uid up and
  calls only those, keeping the four `Signal`s for any non-element
  observer. Per delivery O(1) (blinker with 10 000 receivers: 12.4 ms per
  send against 0.0014 ms with a per-sender receiver, `scripts/perf/diag/blinker_fanout.py`;
  the dict lookup is of the same order). Files:
  `pipeline/view/view_manager.py` (the four `send` sites 485, 747, 763
  and the registry), `ui_gtk/canvas2d/elements/workpiece.py` (174-187,
  1053-1062, drop the four guards). Removes about 22 s at 3000 import,
  and the uid guards.
- **B. blinker per-sender dispatch.** The elements connect with
  `sender=<their WorkPiece>`, the ViewManager sends with the workpiece as
  sender (needs a uid-to-workpiece map for `generation_finished`, which only
  carries uids). Same effect (the micro above), 2 files, smaller diff, but
  it changes the meaning of `sender` for every signal receiver and for
  tests that send these signals, and relies on blinker's weak sender
  table; uid keys are safer than object identity.
- **C. Pull instead of push.** The elements stop connecting; the ViewManager
  bumps a per-(workpiece, step) version and the element compares it in its
  next `draw`/`_rebuild_composited_surface` (it already rebuilds lazily).
  Removes the signals entirely and the redraw requests per delivery
  (helps C2 too), but touches more files (workpiece.py draw path, surface,
  tests) and moves work into the frame. Highest risk, highest ceiling.

### For C1a (a generation re-delivers everything)

- **D. Do not re-deliver an unchanged node.** In `_on_wp_output` keep the
  old handle when the node's inputs did not change (the DocItems already
  carry `geometry_revision` and `transform_revision`, `core/item.py:79-95`),
  or have raygeo flag cached completions (`CompletedNode` has no such field
  today; a change in the `raygeo` package). Skip `_reattach` for them in
  `intent_controller._on_completed` (line 524 area). A paste of 100 into
  3000 then costs 100 deliveries, not 3100: removes C1 for paste, array
  (480 + changed) and for every edit; does nothing for import and load
  (all nodes are new). Files: `pipeline/pipeline.py:320`,
  `pipeline/view/view_manager.py:397-490`, `pipeline/intent_controller.py`.
  Risk: stale view if the revision key misses an input (step settings,
  machine, render context): needs the `_is_view_stale` rules kept.
- **E. Same-artifact by content, not by key.** Make
  `_handles_represent_same_artifact` (`view_manager.py:372`) succeed for a
  re-put of identical data (compare generation size, dimensions and a
  content token), so the render and the `source_artifact_ready` send are
  skipped while the store churn remains. Smaller, but leaves the 3100
  `_reattach` calls and the scan.

### For C1c (the scan) and C1d (the doubled receivers)

- **F. A uid index.** Replace `any(...)` at `view_manager.py:433` (and the
  second `all_workpieces` per delivery) with the `uid -> WorkPiece` dict
  that `IntentController._refresh_key_to_item_map` already builds
  (`_workpieces_by_uid`, `intent_controller.py:697`) or a `Doc`-level index
  kept by the descendant added/removed signals. Removes 3.5 s at 3000
  (k = 2.1 to 1); `core/doc.py`, `view_manager.py`. Trivial, do it
  whatever else is chosen.
- **G. Tear down the old elements when the document is replaced** (call
  `remove()` on every element of the old document from the surface's
  document-changed handler; today they wait for the cyclic GC). Removes
  C1d (about half of load's fan-out, roughly 35 to 40 s of the 132 s at
  3000). Stopgap: `gc.collect()` at the start of `set_doc`
  (`doceditor/editor.py:436`). Files: `ui_gtk/canvas2d/surface.py`,
  `workpiece.py`.

### For C2/C3 (frames)

- **H. Throttle redraws while the pipeline is settling.** One coalesced
  `queue_draw` at most every 200 ms from the artifact handlers
  (`workpiece.py:592, 618/621, 646, 1197`) and from the view manager's deliveries,
  instead of one per delivery. Cuts frames from about 20 to 5 per second
  during a settle; about 75 % of the 24.6 s and a similar part of the 18 s
  native share (est. 30 to 40 s of 98). Costs: the picture updates in
  steps while generating. Files: `workpiece.py`, `ui_gtk/canvas/canvas.py`
  (a `queue_draw_throttled`).
- **I. Make a frame cheaper than O(N).** Cull elements outside the clip
  and below a pixel in `CanvasElement.render`
  (`ui_gtk/canvas/element.py:918`, `draw_content` loop, `canvas.py:360`),
  and keep a flattened bitmap of the idle scene that dirty elements patch
  (`buffered=True` exists per element, but the compositing loop still
  visits all N). Helps every gesture too (the drag, pan and zoom targets
  of the other packages), not only these four actions. Highest ceiling for
  C2, largest change.

### For the freezes (C7), C4, C5, C6

- **J. Drain results from a queue with a time budget.** `_on_completed`
  appends `(key, item, output)` to a `deque` and schedules one drain
  callback; the drain runs `_reattach` until about 8 ms are used, then
  reschedules itself at a priority below the redraw priority
  (`GLib.PRIORITY_DEFAULT_IDLE`+ a step) so paint and input run in between.
  Do the same for the progress messages (keep only the newest per tick; the
  C6 gettext call disappears with it). Does not reduce total CPU much (it
  removes 33 000 idle sources at 3000) but turns the 10 to 40 s freezes
  into a pipeline that finishes while the UI stays at about 20 fps. Files:
  `pipeline/intent_controller.py:484-619`, `shared/tasker/manager.py`.
- **K. One panel rebuild per history transaction.** Defer
  `GroupsColumn._rebuild` and `LayerColumn._rebuild_workpiece_list` to one
  idle callback per change burst (or update rows incrementally). Removes
  about 4.5 s of the array's 6 s call at 3000 and the layer list's
  4.5 ms/frame share. Files: `ui_gtk/doceditor/groups_column.py:191-215`,
  `layer_column.py:474-486`. (Does not touch the group logic in
  `edit_cmd.py` / `array_cmd.py`; the cost they trigger is in these
  panels, one `AddItemGroupCommand` per copied group.)
- **L. `_update_actions_and_ui` only when its inputs changed.** Skip it for
  task-progress updates (it is driven by `tasks_changed`, but depends on
  selection, machine and document state); 8 s at 3000. Files:
  `ui_gtk/mainwindow.py:1646-1700`.

### What I recommend to compete

1. **Fan-out + index + teardown**: A (or B) + F + G. Removes about 22 + 3.5 +
   about 38 (load only) seconds; fixes the doubled load; small, safe,
   independent of everything else. Est. at 3000: import 98 to about 70 s,
   load 132 to about 70 s, paste 79 to about 55 s, array 105 to about 75 s
   (these are projections from the counters; the remaining share is C2).
2. **Stop redoing the world, and stop redrawing it**: D (or E) + H. Takes the
   paste/array scaling from "cost grows with the document" to "cost grows
   with the edit": paste 100 into 3000 becomes about 100 deliveries plus
   the O(N) tail of one rebuild. H attacks C2 and C3 for every action. This
   is the design with the largest effect on the owner's complaint (paste
   and array are the cases where only a few shapes change), and the one
   with the most risk (view staleness).
3. **Do not freeze while it settles**: J (+ K for the group panel). This
   does not make anything faster in total, it removes the 10 to 40 s
   freezes; it should be a package of its own with the frame gap
   (`longest_gaps_between_frames`) and `stall_ms` as the acceptance
   numbers. Combine with 1 or 2 for throughput.

Designs 1 and 2 touch different files except `workpiece.py` and
`view_manager.py`: if they compete, run them from the same base commit
and compare against the table at the top of this page.

## Not measured / limits

- One run per N and per instrument. The light runs of N = 3000 ran while
  other diagnosis agents used the machine; absolute seconds read 10 to
  20 % high against the baseline, shares and counts are not affected.
- Native frame work (C3) is a remainder, not a measurement.
- C7's mechanism is an inference from the GLib dispatch rules and the
  frame-gap counts; no test of J was run.
- N = 10000 was not run (the baseline's 979 s import is what these
  numbers predict: 98 s x (10000/3000)^2 = 1090 s).
- Nothing was checked on the Mac (software cairo renderer on Xvfb here);
  C1 is pure Python and applies, C2/C3 will differ in absolute terms.
- `item_group.py` `_content()` per call and `copy_groups` were not
  profiled separately; they do not show in any entry-point total.

## Reproduce

```
export PIXI_NO_TELEMETRY=1 T3_OUT=/some/dir T3_GUARD_PORT=53000
scripts/with_xvfb.sh dbus-run-session -- ~/.pixi/bin/pixi run \
    python scripts/perf/diag/run_t3.py 1000 [--sample] [--yappi]
PERF_ACTIONS=import,paste_100 ...        # subset (import always needed)
python scripts/perf/diag/blinker_fanout.py   # fan-out micro, no app
```

`--yappi` needs `yappi` importable (`T3_PYLIB=<dir with yappi>`); it is not a
project dependency. Data in `docs/perf/diag-T3-data/`:
`counters-n{300,1000,3000}.json` (the tables), `micro-n*.json`,
`frame-probe-n{300,1000}.json`, `frame-gaps-n1000.json`,
`receivers-n300.json`, `sampler-n{1000,3000}.json` (GIL-biased, see Method).
