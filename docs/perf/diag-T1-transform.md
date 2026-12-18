# Diagnosis T1: transforms of many selected shapes (nudge, drag release, undo/redo)

Diagnosis only: no app code changed. Tooling: `scripts/perf/diag/diag_t1.py`
(uiscript; counters and fix prototypes are monkeypatches made there) and
`scripts/perf/diag/run_t1.py` (launcher with its own scratch dir and guard
port). Raw numbers: `docs/perf/diag-T1-transform.json` (one entry per run;
`profiled: true` runs carry cProfile overhead of about 2.3 x and are
marked "(p)" below). Same machine and fixture as
`many-shapes-baseline.md` (scaling fixture, the document's shapes all
selected, real app under Xvfb). Reproduce:

    scripts/with_xvfb.sh pixi run python scripts/perf/diag/run_t1.py 1000 /tmp/out 1 [base|nopanel|coalesce]

The harness does what ui_scaling.py does: `Right` key through
`WorkSurface.on_key_pressed`; drag = press, 10 `on_mouse_drag` steps,
`on_drag_end`; undo/redo through `HistoryManager.undo/redo`. Counters
are installed before the import (patching a method after receivers were
connected to the original would double the counts; the first
`n300_noprof` and `n1000_noprof` runs did that: their timings are valid,
their `_update_ui` counts show 2 per item instead of 1).
py-spy is not installed; cProfile on the main thread was used.

## Result in one line

One cause carries the whole stall: **every selected item's signal makes
the properties panel recompute the whole selection's bounding box, twice,
so a move of N shapes is O(N^2)**. 97 % of the nudge, the drag release,
undo and redo at N=1000 (cProfile cumulative). Nothing else in the move
path is above 3 % at N=1000; once it is gone, N=3000 takes 0.2 to 0.3 s
instead of 19 s.

## Unprofiled times of one action (ms, call on the main thread)

| action | N=300 | N=1000 | N=3000 |
|---|---|---|---|
| nudge, all selected (one transaction) | 272 | 3019 | 18938 |
| undo of it | 261 | 2289 | 19126 |
| redo | 274 | 2225 | 19072 |
| drag release (one transform commit) | 267 | 2362 | 18782 |
| undo / redo of the drag | 261 / 277 | 2308 / 2313 | 19314 / 18378 |
| drag press | 2 | 6 | 14 |
| 10 drag steps (first one = transform begin) | 12 | 91 | 804 |
| select_all | 8 | 33 | 388 |

(N=300 and 1000 from the clean repeat runs `n300_base_np2`, `n1000_base_np2`;
the first 1000 run, shared with another job, read 4.5 s; N=3000 is
`n3000_base`. Fit: k = 1.97 from 300 to 1000, 1.9 from 1000 to 3000
(a two-point slope, floors included); the harness's baseline `stall_ms`
for the nudge, 2293 at 1000 and 19123 at 3000, is this same time.)
Extrapolation to N=10000 (not run; one import of 10000 settles in
minutes): 2 N bounding-box passes of N items at about 1.1 us per
item-visit = about 220 s per history step (nudge, release, undo, redo).
The baseline's hang is in this path (undo of the drag, per the stack
dump); a single undo at 10000 is minutes, not hours, so the 3.5 h wait
needs more than one such step (the harness undoes, redoes and drags in
sequence, each about this long). That part is not verified.

## Counts per user action (N=1000, one nudge; undo, redo and release identical)

Measured by wrappers (`n1000_base_np2`/`n1000_prof` counts):

| counter | count |
|---|---|
| `Item.matrix` setter -> `transform_changed.send` | 1000 (one per item) |
| receivers reached per send | 3: `DocItemPropertiesWidget._on_item_data_changed`, `WorkPieceElement._on_transform_changed`, the parent's bubbling handler |
| `DocItemPropertiesWidget._update_ui` | 1001 (1000 + 1 for the selection sync) |
| `TransformCmd.group_bbox_world` | 2006 (each over all 1000 items) |
| `item.updated.send` | 0 |
| `WorkPieceElement._on_transform_changed` | 1000 (cum 0.01 s) |
| `Canvas.queue_draw` | 1015 (cum under 0.01 s: GTK coalesces) |
| `CanvasElement.mark_dirty` | 3017 (cheap) |
| `canvas.selection_changed.send` | 1 (from `_on_history_changed`) |
| `IntentController._schedule_rebuild` | 3 (the `Doc.batch` already coalesces the model-level signals; `_rebuild` itself only after the debounce) |
| history | 1 transaction, 1000 `ChangePropertyCommand`s in one `CompositeCommand`; undo and redo are 1 history call |
| `Canvas.get_selected_elements` | 21 to 23 (one tree walk each, linear) |

During the 10 drag steps themselves: `queue_draw` 6006, `mark_dirty`
18000, no panel update and no history. The drag is cheap per frame; its
cost is at release.

## Causes, ranked by share (N=1000, cProfile cumulative; whole action = 10.4 s profiled = 100 %)

### 1. Properties panel recomputes the group bounding box once per item signal: 97 %

Facts:

- `swiftcut/ui_gtk/doceditor/item_properties.py:183-185`: `set_items`
  connects `item.updated` and `item.transform_changed` of every selected
  item to `_on_item_data_changed`.
- `item_properties.py:189-199` `_on_item_data_changed` calls `_update_ui`
  immediately, once per item. `_update_ui` (201-231) calls every provider's
  `update_widgets(editor, items)` with all selected items.
- `swiftcut/ui_gtk/doceditor/property_providers/transform.py:48`
  `update_widgets` calls `TransformCmd.get_position_group(items)` and
  `get_size_group(items)` for a multi-selection
  (`swiftcut/doceditor/transform_cmd.py:801`, `:821`), each of which calls
  `group_bbox_world(items)` (`transform_cmd.py:130`): a Python loop over
  all items, `get_world_transform()` and four `transform_point` calls
  each (6.0 M `get_world_transform`, 8.0 M `transform_point`, 16 M
  `min`/`max` calls per action at N=1000).
- So per action: N signals x 2 bbox passes x N items. Counts above.
- `_update_ui` cum 10.16 s of 10.48 s (97 %); `group_bbox_world` cum
  9.32 s (89 %); `get_world_transform` inside it 3.1 s (30 %).
  The rest of `update_widgets` (gettext, unit spin rows, machine panel)
  is 0.2 s (2 %): `transform.py:302` `_update_row_visibility_and_details`
  is also O(N) per call (a generator over the items, 1.0 M iterations).
  N=300: same shares (95 %, `group_bbox_world` 78 %).
- The same cause explains undo, redo and the drag release: the
  `Item.matrix` setter fires per item whatever drives it (the baseline
  stack: `history.undo` -> `CompositeCommand.undo` ->
  `ChangePropertyCommand.undo` -> `Item.matrix` -> signal ->
  `item_properties._update_ui`).

Prototype measurements (monkeypatches in `diag_t1.py`, unprofiled, N=1000
/ 3000; panel behaviour changed only):

| variant | nudge | undo | redo | release |
|---|---|---|---|---|
| base, 1000 | 3019 | 2289 | 2225 | 2362 |
| `nopanel` (signals ignored), 1000 | 157 | 49 | 154 | 56 |
| `coalesce` (dirty flag, one `_update_ui` after), 1000 | 62 | 54 | 155 | 63 |
| base, 3000 | 18938 | 19126 | 19072 | 18782 |
| `coalesce`, 3000 | 500 (first, cold) | 237 | 229 | 282 |

(`coalesce` flush runs inside the measured call here, so these include
the one panel update. The second `redo` outliers, 155 ms, are repaints
landing in the call.)

### 2. The selection sync after every history step: about 45 % of what is left after fix 1

Measured with the panel's signals off (`nopanel`, N=3000, cProfile,
nudge 0.58 s profiled, undo 0.50 s):

- `surface.py:462` `_on_history_changed` -> `canvas.py:1671`
  `_sync_selection_state` -> `mainwindow.py:1506` `_on_selection_changed`:
  0.255 s (44 %). Inside it:
  - `item_properties.py:159` `set_items`: 0.09 s: it disconnects and
    reconnects `updated` and `transform_changed` of every selected item
    (6000 blinker connect/disconnect at N=3000) and runs one more
    `_update_ui` (one O(N) bbox pass);
  - `swiftcut/ui_gtk/doceditor/layer_column.py:394` `update_row_selection`
    (3 calls, 0.083 s, tottime 0.081): the comprehension
    `{... if uid in {i.uid for i in self._ordered_items}}` rebuilds the
    uid set of the whole layer for every selected uid, so it is
    O(rows^2) per layer: about 3 x 1000 x 1000 = 3 M iterations at
    N=3000 (extrapolated: about 3 x 3333^2 = 33 M, roughly 1 s per call,
    at 10000). Not hit by the baseline numbers yet only because cause 1
    dwarfs it. **One-line fix: build the set once outside the comprehension.**
  - `mainwindow.py:1669` `_update_actions_and_ui`: 0.05 s.
- Share of the full nudge at N=3000 after fix 1: the selection sync is
  about 0.25 of 0.58 s (profiled).

### 3. Per-item command/transaction/signal work: about 40 % of what is left, linear

`history.py:33/69` `execute` x N, `property_cmd.py:37` `_set_property` ->
`item.py:857` `matrix` -> `item.py:55` `send` -> `Doc.send_bubbled`
(`core/doc.py:323`, N + N batch calls, 0.05 s at 3000). 0.11 s of 0.58 s
at N=3000 (19 %) for the commands, 0.05 for bubbling; about 35 to 40 us
per item. Linear; at 10000 it is about 0.4 s per action. Not a target
unless the owner wants < 100 ms stalls at 10000.

### 4. Drag begin: `find_by_data` per workpiece, O(N^2), once per gesture

`swiftcut/ui_gtk/canvas2d/surface.py:611` (in `_on_any_transform_begin`,
557-621) calls `self.find_by_data(wp)` (`canvas.py:208`) for each affected
workpiece; `canvas/element.py:681` `find_by_data` is a recursive tree
search from the root, no index. N=1000: 512 498 element visits (cum
0.20 s profiled, 86 % of the first drag steps); N=3000: 4 537 500
visits (0.93 s profiled, 804 ms unprofiled, k = 1.95); extrapolated about 9
s at 10000. It is paid once at the start of a gesture (the first drag
step), not per frame, so it does not show in the release or undo numbers.
Fix: use the `elements` list the handler already receives, or build a
`{data: element}` dict once per call.

### Ruled out by measurement (N=1000, cum share of the action)

- `WorkPieceElement._on_transform_changed` (`canvas2d/elements/workpiece.py:1119`):
  1000 calls, 0.01 s (0.1 %).
- `Canvas.queue_draw` / `mark_dirty`: 1015 / 3017 calls, under 0.01 s.
- `IntentController._schedule_rebuild` / pipeline invalidation: 3 per
  action, ~0 s. `Doc.batch` (via `HistoryManager.batch`, used by
  transactions, undo and redo) already coalesces the doc-level signals;
  only the per-item `item.updated`/`transform_changed` receivers (the
  panel and the work-piece element) are not batched.
- `get_selected_elements`: 21 to 23 linear walks, small.
- `render_selection_frame`, GTK redraw: not in the synchronous call
  (a frame after the call is not measured here; the baseline's
  `settled_ms` includes it).

## Fix designs for Package C

All for cause 1 unless stated.

**A. Dirty flag, one refresh on idle (`item_properties.py` only).**
`_on_item_data_changed` sets `self._dirty = True` and, if not already
scheduled, `GLib.idle_add(self._flush, priority=GLib.PRIORITY_HIGH_IDLE)`;
`_flush` calls `_update_ui` once. `set_items` stays synchronous. Measured
prototype (`coalesce`): N=1000 nudge 3019 -> 62 ms, N=3000 18938 -> 230
to 280 ms (steady) incl. the one refresh. Panel is stale until idle (one
loop iteration); typed-in values read the model, not the widgets, so
nothing depends on the panel being current inside the call (check
`update_widgets` re-entrancy while the user types: the existing guards
stay). Constant-time in N for the signal part; the single refresh stays
O(N).

**B. Refresh once per batch from the doc-level batched signal
(`item_properties.py`, maybe `core/doc.py` untouched).** Subscribe the
panel to `doc.descendant_transform_changed` / `descendant_updated`
(which `Doc.batch` already delivers once per transaction, undo and redo,
with `origins`) and drop the 2N per-item connections; refresh when any
origin is in `self.items`. Same speed as A for batched history paths and
removes the 6000 connect/disconnect per selection change (part of cause
2); outside a batch it still fires per change (one item edited: fine).
Needs the doc reference in the widget (it has `self.editor`). Risk:
changes which signal the panel listens to, so a unit test per signal
kind (matrix, name, geometry) is needed.

**C. Make one refresh cheaper (`transform.py`, `transform_cmd.py`).**
Compute position and size from one `group_bbox_world` pass (halves the
constant), cache the bbox keyed on the selected items' `transform_revision`
sums, drop the per-call generator in `_update_row_visibility_and_details`.
Alone it stays O(N^2) (2x), so only as a complement to A or B.

**D. Guard inside `_update_ui`**: skip while `doc._batch_depth > 0` and
refresh at batch end. Equivalent to B with less change but reaches into a
private field; not recommended.

Recommended to compete: **A** (smallest, measured) and **B** (removes the
per-item connections too). Both with **E** for cause 2 (a few lines each:
`layer_column.py:394` hoist the uid set; `set_items` skip the
disconnect/reconnect when the selection list is unchanged) and **F** for
cause 4 (`surface.py:611` element dict built once).

## What was not measured

- N=10000 itself (extrapolated above), because one import there takes
  minutes and the harness needs it settled between actions.
- Frames after the synchronous call (repaint of N shapes at 3000/10000)
  and `settled_ms` after the fixes: the baseline's `settled_ms` for the
  nudge is larger than the call (9568 vs about 2300 at N=1000), so after
  the panel fix the remaining settle (pipeline rebuild, canvas redraw,
  surface re-render) will be the next measurement.
- Behaviour of the properties panel under A/B with typed input and group
  edit mode (prototype only changed timing).
