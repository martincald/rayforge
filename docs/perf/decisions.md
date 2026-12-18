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
