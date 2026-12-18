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
