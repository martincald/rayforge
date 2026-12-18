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
