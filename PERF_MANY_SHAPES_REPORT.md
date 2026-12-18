# PERF_MANY_SHAPES_REPORT

Branch `perf/many-shapes` (from `feat/upstream-ports`), worktree `~/projects/.worktrees/swiftcut/perf-shapes`. Nothing pushed.
Final measurement: serial, nothing else running, `docs/perf/many-shapes-final.json` (N=100/300/1000/3000, 523 s) and
`docs/perf/many-shapes-final-10000.json` (one pass at 10000, 300 s per action, 753 s). Baseline: `docs/perf/many-shapes-baseline.json`.
Full suite (`pixi run test`) on the final head: **7449 passed, 3 skipped, 3 xfailed, 0 failed** (65 s). The flaky USB test
(`test_a_stop_mid_stream_ends_it_within_a_chunk_with_one_stop`) failed once earlier under load and passed here; it is timing-dependent
and no USB code was touched.

## Summary
- Import at 3000: 84 s → 11 s (7.6x). At 10000: 39 s (it did not settle in 979 s at baseline). Growth exponent of import over 3000→10000 is about 1.0.
- Per-action time at 3000: nudge 91 s → 1.8 s (52x), layer hide/show 59–66 s → 1.7 s (35–39x), step change 67 s → 2.7 s (25x), paste 75 s → 4.8 s (16x),
  array 97 s → 5.1 s (19x), load .ryp 117 s → 9.2 s (13x), undo delete 69 s → 7.7 s (9x), job recalculate 14 s → 0.8 s (17x).
- The 100x was not reached everywhere (it was a goal, not a gate): **auto_layout at 3000 is 52.7 s** (baseline did not finish in 180 s), and several stalls are still over target (below).
- **Job bytes are identical** to the baseline (Ruida encode SHA-256) at N=100, 300, 1000, 3000. At N=10000 there is no baseline hash (it timed out); the new hash is `58f0e122c708…`.
- **Memory:** peak RSS over all actions, baseline → final: 629 → 627 MB (100), 765 → 735 (300), 941 → 926 (1000), 1571 → 1602 (3000, +2%, limit +25%). 10000: 3.9 GB.
- Tests and visuals: one undo step per user action kept; canvas pixel diff 0 at N=300 in the states checked (F4, R1, R5). The G-code dock now highlights in idle slices (same tags as the one-shot pass, tested).

## Targets
| Target | Result |
|---|---|
| Longest stall < 100 ms at N=1000 | **Met:** nudge 46, step change 41, hide/show 68, recalculate 49, after_edit 44, select_all 40, pan/zoom/rubber_band ≤ 30, copy 17. **Not met:** import 828, drag_all 111 (just over), array 1095, delete_all 293, group_all 189, ungroup_all 103, paste 191, undo_delete 248, redo_delete 238, load_ryp 1585 |
| Longest stall < 250 ms at N=3000 | **Met:** nudge 144, step change 171, hide/show 194, recalculate 160, after_edit 238, select_all 108, pan/zoom/rubber_band ≤ 68, copy 35. **Not met:** import 2596, drag_all 280, array 2453, delete_all 1347, group_all 602, ungroup_all 332, paste 516, undo_delete 644, redo_delete 1285, load_ryp 4758, auto_layout 1173 |
| Growth exponent ≤ ~1.1 (k_tail, N ≥ 1000) | **Met** for every action but two (import 0.87, paste 0.79, layer actions 0.5, job 0.85–1.08, encode 0.94). **Not met:** auto_layout 1.52 (and above 800 pieces up to 1.66 in R4's CPU measurement), save_ryp 1.16 (147 ms at 3000, small) |
| Pan/zoom frame p95 at 3000 within 1.5x of N=100 | **Met:** pan 6→5, pan_selected 7→7, zoom 7→8 ms |
| Drag / rubber-band frame p95 at 3000 within 1.5x of N=100 | **Not met:** drag_all 8 → 48 ms, rubber_band 9 → 62 ms (was 50 and 131). Per-frame cost is the canvas redraw of all N shapes (software Cairo here). Needs the cached-bitmap drag proxy (owner decision) |
| Import, job generation, encode linear | **Met:** import k_tail 0.87, recalculate 1.08, encode 0.94 |
| Peak RSS at 3000 ≤ +25 % | **Met:** +2 % |
| N=10000 (goal, not gate) | Import 39 s, nothing crashes; slow at 10000: auto_layout > 300 s (cancelled), undo_delete 32 s, load_ryp 34 s, paste_100 22 s, delete/redo 14 s with one 13.5 s main-thread call, array 15 s, drag_all p95 165 ms, rubber_band p95 233 ms |

Note on the fit: `select_all` jumps from 13 ms (N=100) to about 620 ms from N=300 on in both baseline and final; this is a settle floor of the harness (debounced
pipeline settle), not select cost (its stall is 40 ms at 1000). Small N cells of the settled columns are dominated by the ~620 ms debounce floor.

## Before / after (final serial run vs baseline; ms)
Cells are `baseline → final`. Speed-up = baseline / final. The baseline `auto_layout` at 3000 is the 180 s cap (did not finish), so its speed-up is a lower bound.

### Hash check (ruida_encode rd_sha256, final vs baseline)
- N=100: baseline 7167d9570a7d final 7167d9570a7d -> IDENTICAL
- N=300: baseline 31b867e348f3 final 31b867e348f3 -> IDENTICAL
- N=1000: baseline 5cc37154314d final 5cc37154314d -> IDENTICAL
- N=3000: baseline 70b727a9de0f final 70b727a9de0f -> IDENTICAL
- N=10000: baseline None final 58f0e122c708 -> no baseline (timed out)

### Cost (ms): baseline -> final, speed-up
| action | metric | N=100 | N=300 | N=1000 | N=3000 | speed-up @1000 | speed-up @3000 | final @10000 |
|---|---|---|---|---|---|---|---|---|
| import | settled_ms | 1337 → 1349 | 2923 → 2053 | 11710 → 4229 | 84345 → 11031 | 2.8x | 7.6x | 38991 |
| select_all | settled_ms | 16 → 13 | 28 → 614 | 646 → 627 | 806 → 662 | 1.0x | 1.2x | 886 |
| drag_all | frame_ms_p95 | 8 → 8 | 11 → 10 | 21 → 21 | 50 → 48 | 1.0x | 1.0x | 165 |
| nudge | settled_ms | 985 → 627 | 2313 → 964 | 9568 → 1273 | 90951 → 1753 | 7.5x | 51.9x | 39 |
| pan_selected | frame_ms_p95 | 8 → 7 | 7 → 6 | 6 → 6 | 7 → 7 | 1.0x | 1.0x | 7 |
| pan | frame_ms_p95 | 6 → 6 | 6 → 7 | 5 → 5 | 6 → 5 | 1.0x | 1.0x | 6 |
| zoom | frame_ms_p95 | 7 → 7 | 6 → 6 | 7 → 7 | 8 → 8 | 1.0x | 1.1x | 12 |
| rubber_band | frame_ms_p95 | 11 → 9 | 17 → 11 | 40 → 19 | 131 → 62 | 2.1x | 2.1x | 233 |
| layer_step_change | settled_ms | 948 → 624 | 2192 → 927 | 9866 → 1551 | 67411 → 2678 | 6.4x | 25.2x | 8906 |
| layer_hide | settled_ms | 941 → 623 | 1884 → 636 | 8791 → 960 | 58841 → 1701 | 9.2x | 34.6x | 6361 |
| layer_show | settled_ms | 934 → 623 | 2134 → 622 | 9499 → 971 | 66059 → 1699 | 9.8x | 38.9x | 6264 |
| job_ready_recalculate | job_ready_ms | 71 → 33 | 231 → 75 | 1492 → 252 | 14135 → 828 | 5.9x | 17.1x | 4848 |
| job_ready_after_edit | job_ready_ms | 292 → 255 | 474 → 320 | 1931 → 614 | 14549 → 1568 | 3.1x | 9.3x | 6462 |
| ruida_encode | encode_ms | 8 → 8 | 24 → 24 | 80 → 78 | 229 → 219 | 1.0x | 1.0x | 826 |
| preview_ready | preview_ready_ms | 3 → 2 | 5 → 4 | 7 → 6 | 8 → 7 | 1.1x | 1.2x | 10 |
| group_all | settled_ms | 25 → 24 | 656 → 648 | 771 → 716 | 1645 → 1031 | 1.1x | 1.6x | 2875 |
| ungroup_all | settled_ms | 15 → 15 | 39 → 33 | 755 → 703 | 1229 → 893 | 1.1x | 1.4x | 1925 |
| copy_100 | call_ms | 2 → 2 | 58 → 2 | 3 → 3 | 6 → 5 | 1.1x | 1.1x | 14 |
| paste_100 | settled_ms | 1385 → 1022 | 2763 → 1335 | 9754 → 2029 | 75250 → 4847 | 4.8x | 15.5x | 21907 |
| array_5x5 | settled_ms | 6522 → 2549 | 9596 → 2687 | 17843 → 3375 | 97269 → 5131 | 5.3x | 19.0x | 14759 |
| delete_all | settled_ms | 236 → 241 | 272 → 255 | 928 → 898 | 2390 → 1963 | 1.0x | 1.2x | 14115 |
| undo_delete | settled_ms | 1010 → 958 | 2169 → 1330 | 11043 → 2997 | 69365 → 7722 | 3.7x | 9.0x | 32044 |
| redo_delete | settled_ms | 231 → 235 | 261 → 269 | 436 → 399 | 1777 → 1301 | 1.1x | 1.4x | 14629 |
| save_ryp | call_ms | 7 → 7 | 16 → 37 | 45 → 41 | 140 → 147 | 1.1x | 1.0x | 465 |
| load_ryp | settled_ms | 1069 → 696 | 2585 → 1152 | 14916 → 3150 | 117096 → 9192 | 4.7x | 12.7x | 34015 |
| auto_layout | settled_ms | 2102 → 1333 | 11856 → 2938 | 94952 → 9970 | 182387 → 52689 | 9.5x | 3.5x | 306682 |

### Longest stall (ms) base -> final
| action | N=1000 | N=3000 | N=10000 |
|---|---|---|---|
| import | 1602 → 828 | 10331 → 2596 | 7412 |
| select_all | 41 → 40 | 152 → 108 | 387 |
| drag_all | 2246 → 111 | 19146 → 280 | 693 |
| nudge | 2293 → 46 | 19123 → 144 | 28 |
| pan_selected | 23 → 23 | 58 → 52 | 178 |
| pan | 21 → 20 | 43 → 43 | 139 |
| zoom | 17 → 30 | 255 → 60 | 125 |
| rubber_band | 43 → 30 | 327 → 68 | 240 |
| layer_step_change | 889 → 41 | 9937 → 171 | 545 |
| layer_hide | 1223 → 68 | 13088 → 194 | 713 |
| layer_show | 1260 → 67 | 13284 → 194 | 706 |
| job_ready_recalculate | 1079 → 49 | 12800 → 160 | 515 |
| job_ready_after_edit | 1015 → 44 | 8774 → 238 | 482 |
| ruida_encode | 83 → 81 | 233 → 223 | 827 |
| preview_ready | 16 → 22 | 36 → 36 | 114 |
| group_all | 244 → 189 | 1210 → 602 | 2127 |
| ungroup_all | 154 → 103 | 683 → 332 | 1291 |
| copy_100 | 17 → 17 | 38 → 35 | 124 |
| paste_100 | 957 → 191 | 7874 → 516 | 2005 |
| array_5x5 | 2099 → 1095 | 12732 → 2453 | 7823 |
| delete_all | 321 → 293 | 1775 → 1347 | 13498 |
| undo_delete | 1312 → 248 | 11031 → 644 | 2207 |
| redo_delete | 250 → 238 | 1616 → 1285 | 14016 |
| save_ryp | 47 → 43 | 144 → 150 | 466 |
| load_ryp | 2911 → 1585 | 30476 → 4758 | 16031 |
| auto_layout | 2367 → 345 | 1118 → 1173 | 4277 |

### Peak RSS MB base -> final (max over actions)
- N=100: 629 -> 627 MB (-0%)
- N=300: 765 -> 735 MB (-4%)
- N=1000: 941 -> 926 MB (-2%)
- N=3000: 1571 -> 1602 MB (+2%)
- N=10000 final: 3925.37890625

## What was changed (merged into perf/many-shapes, all with tests; details in `docs/perf/decisions.md`)
| Fix | Cause found | Change |
|---|---|---|
| F1 | One document change fanned N pipeline results × N canvas elements (18 M receiver calls per action at 3000) | Per-workpiece blinker dispatch (sender = workpiece uid) + O(1) existence check. Receiver calls ~3k per signal |
| T1 | Properties panel refreshed once per selected item (N+1 `_update_ui`) | Dirty flag + one high-priority idle refresh; one uid set/dict hoisted. nudge/undo/redo at 3000: 19 s → 0.1 s |
| F3 | Pipeline re-delivered unchanged results (3000 reattaches + 3000 renders for a hide) | `IntentController` skips delivery for unchanged nodes (version token, layer/laser uid, same WorkPiece). Also fixed a latent ViewManager bug |
| F4 | Every artifact drew the canvas; status text translated per message | `Canvas.queue_draw_coalesced`, translation cache, throttled action refresh |
| F5 | Natural size full pass per add/remove; groups column rebuilt per row | Exact per-child extent cache (randomized oracle test), one uid map per rebuild |
| Layout | Auto-layout placement engine | Prepared obstacles, doubling prefix, stacked inscribed rectangles; placements bit-identical (equivalence tests) |
| R1 | drag_all re-rendered all N bitmaps at the same 1–2 px scale; rubber band hit-tested exact geometry | `_rendered_view_scale` skip; box overlap test; selection reported at most every 100 ms |
| R2 | gc: 8–9 % of the import | `gc_tuning.py` thresholds (100000, 20, 20) |
| R3 | G-code dock refreshed twice per action and highlighted 3× per set_text (the ~150 ms stall floor); rebuild progress flood | One highlight in 8 ms idle slices, skipped for identical text; progress messages folded into one drain |
| R4 | `arrange` | Cells ranked by axis, batched convex visits, cheaper `is_free`; 1.1–1.5× faster, bit-identical |
| R5 | Import quadratic phase at 10000: fixed 200 ms coalesce window while frames took 85 ms; layout phase 15–25 ms per frame because the Layers page measured every row | Adaptive window `max(200 ms, 4 × last draw)`; `_RowsScroller` fixed 4096 px natural height above 4096 px of rows. 10000 import: 126 s → 38 s |
| Group copies | (separate bug, `feat/upstream-ports` `d38a20a2e`) | Copies of a group arrive as a new group each (paste, duplicate, Array) |

## Tried and lost
| Candidate | Result | Why not |
|---|---|---|
| F1 B: uid registry + Doc index (`perf/F1b`, +113 lines) | Same counts and times as A | Bigger, adds an index that can go stale |
| T1 B: panel on doc-level batched signals (`perf/T1b`) | `_update_ui` 4/action vs 1 | Stale receivers when selection items are added/removed; unbatched item `updated` sends |
| F3 B: reuse handles in `Pipeline._on_wp_output` (`perf/F3b`) | Reattach stays N+5; paste unchanged (21 s) | Does not remove the main cost |
| Natural size lazy flag | Not built | Natural size is a snapshot at the last add/remove, lazy would change results |
| Heaps of the four extremes for natural size | Not built | More state for no gain without interleaved reads |
| Static layer cache for drag | Not built | Changes z-order drawing |
| Moving-set proxy bitmap | Not built | Changes mid-drag pixels: owner decision |
| Culling, micro-optimisations in draw | Ceiling 15–25 % | Not worth it |
| Highlight only visible G-code lines | Not built | More state for the same stall as the idle slices |
| Logging off / no flush per record | −0.7 s of 16 s (4 %) | Not worth losing session-log detail |
| gc disabled | −0.05 s extra vs 100000 | Garbage cycles live too long |
| `COALESCE_MS` fixed 1000 | Helps 10000 | Hurts small N, no frame-share rule |
| Hide/virtualise layers rows, collapsed groups column members | Fixes hide/show at 3000 and layout | Changes what the user sees (card is expanded by default) |
| `vexpand(True)` for long row lists | Pixel diff caught: card shrank to one row | Reverted |

## Deferred items, ranked by expected gain
1. **Chunked import with pull-on-create** (import stall 2.6 s at 3000, 7.4 s at 10000; also load_ryp stall 4.8 s / 16 s, paste, undo_delete). The commit callback is linear (1.2 ms/shape) but runs in one block. Needs elements created in idle slices plus a pull path in `WorkPieceElement` so an element created late still gets the artifact and view the pipeline sent earlier. Expected: stalls under 250 ms at 3000. Medium size, medium risk (touches the F3 delivery contract).
2. **`edit_cmd.py` delete history** (delete_all stall 1.3 s at 3000, 13.5 s at 10000; redo_delete the same). The delete builds one history command per item (`ListItemCommand`, `Doc.batch`, gettext per item). Not done because `edit_cmd.py` group logic was out of bounds for this task. Expected: delete/redo under 250 ms at 3000.
3. **Cached-bitmap drag proxy** (OWNER DECISION): drag_all p95 48 ms and rubber_band 62 ms at 3000 against a 12–16 ms target. Draw the moving set as one bitmap during a drag. It would change what is drawn mid-drag (the shapes show as a bitmap until release). Expected: p95 near the 100-shape value.
4. **Auto-layout, two remaining ideas:** (a) bound sample vertices by boxes, (b) batched scan with a regular per-obstacle layout. Auto-layout at 3000 is 52.7 s with k_tail 1.52; the 5 % large non-convex pieces get no shortcut. Expected 2–3× on top of R4.
5. **Pipeline handle leak:** `Pipeline._wp_handles` entries of deleted workpieces are never released (pre-existing, unchanged by F3 A). Small memory growth per delete/undo cycle; fix is small, but it touches the pipeline job path (protected), so it needs the byte-identical check.
6. **Lazy/collapsed groups-column member rows:** layer hide/show stall 194 ms at 3000 (under target here) but 700 ms at 10000. Owner decision (changes the default view).
7. R5 leftovers: why the Gtk measure repeats every frame (py-spy native fails, no perf/gdb); `FILL_PX` assumes no dock taller than 4096 px; `do_snapshot` timing under-counts the native Cairo replay.
8. group_all/ungroup_all rebuild nearly every groups-column row (about 0.08 ms per row of widgets); an incremental row diff would help (stall 602/332 ms at 3000).

## Risks
- **F3:** a cancelled or failed view render is no longer retried by the next rebuild (only on a real change, removal or `recalculate(force=True)`). Correctness rests on the version token being complete, exactly as raygeo's cache does.
- **F1:** an empty blinker bucket per uid seen; `has_workpiece` walks the tree when there is none.
- **R5:** `_RowsScroller` asks a fixed 4096 px natural height above 4096 px of rows; the card looks the same as before only if no dock is taller. The coalesce window is up to 4× a frame (at 10000 about 340 ms), so background artifact redraws lag that much.
- **Layer-view skip (R1):** a view update is skipped unless its scale is higher than the rendered one; tested, but a bug here would show as a stale bitmap after zoom.
- **gc thresholds:** garbage cycles live longer; RSS at 3000 +2 % (within noise).
- The USB test is timing-dependent under full-suite load (see above).
- Wall times were measured on a quiet server with software Cairo; agent runs earlier shared the machine (±20 %), counters were primary there.

## NEEDS-OWNER (lab Mac, in this order)
1. Open a project with 1000+ shapes (the generator `scripts/perf/scaling_fixture.py` writes DXF files): import, then drag all, rubber-band, pan and zoom. Frame rate with the real GPU renderer was not seen here (software Cairo, no GPU); drag/rubber-band frame times are the open item.
2. Layers panel with a long layer (1000+ rows): the card must look the same as before R5 (`_RowsScroller`; checked by pixel diff on Linux only). Scroll it, collapse and expand the layer.
3. Layer hide/show, step change, recalculate: the G-code dock must still show the right text (idle-slice highlight, no flicker) and the highlighting must complete.
4. Copy/paste, duplicate and Array of a group: each copy arrives as its own new group (the group-copy fix).
5. Undo/redo after nudge, delete, import: one undo step per action.
6. Resize the window while a large import is running: the canvas should still draw (adaptive coalesce).
7. Job output: export an `.rd` on the Mac and compare with the one from before (byte-identical job check was done on Linux).

## Decisions made
F1 A, T1 A, F3 A; natural size = exact cache (B+) not lazy; no lazy/collapsed groups rows; no chunked import; cached-bitmap proxy left to the owner; hide/virtualised rows rejected; hidden-layer and protected paths untouched; pipeline handle leak deferred; N=10000 treated as a goal, not a gate.
