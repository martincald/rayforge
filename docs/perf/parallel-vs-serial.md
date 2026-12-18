# Parallel bench against the serial control (server)

Reference: docs/perf/server-serial-control.json (a second full serial run, 2026-12-17). Columns: the final parallel run (`server-parallel-final.json`), then two runs from before layout and canvas were moved first. `*` = outside the control's own min-max (3 samples, so a very tight band). Made with `python scripts/perf/compare.py`.

| metric | unit | reference median (min-max) | w | v1 | v2 |
| --- | --- | --- | --- | --- | --- |
| cold start to window | s | 0.494 (0.492-0.51) | 0.479 (-3 %) * | 0.521 (+5 %) * | 0.524 (+6 %) * |
| import small.svg | s | 0.00857 (0.00852-0.00872) | 0.00831 (-3 %) * | 0.00851 (-1 %) * | 0.00861 (+0 %) |
| import large.dxf | s | 0.2 (0.199-0.203) | 0.191 (-5 %) * | 0.201 (+0 %) | 0.204 (+2 %) * |
| import raster.png:decode | s | 0.0405 (0.0401-0.041) | 0.037 (-9 %) * | 0.0418 (+3 %) * | 0.0434 (+7 %) * |
| import raster.png:trace | s | 0.375 (0.368-0.377) | 0.362 (-4 %) * | 0.373 (-0 %) | 0.385 (+3 %) * |
| import forty.ryp | s | 0.00435 (0.00422-0.00441) | 0.00416 (-4 %) * | 0.00438 (+1 %) | 0.00428 (-2 %) |
| import two_layer.ryp | s | 0.00326 (0.00324-0.00331) | 0.00314 (-4 %) * | 0.00325 (-0 %) | 0.00331 (+1 %) |
| ops small.svg (cold) | ms | 209 (208-210) | 209 (-0 %) | 208 (-0 %) | 209 (-0 %) |
| encode small.svg | ms | 0.593 (0.587-0.656) | 0.6 (+1 %) | 0.6 (+1 %) | 0.595 (+0 %) |
| ops large.dxf (cold) | ms | 332 (331-334) | 334 (+1 %) * | 327 (-1 %) * | 333 (+0 %) |
| encode large.dxf | ms | 51.3 (50.4-52.2) | 49.6 (-3 %) * | 49.7 (-3 %) * | 48.7 (-5 %) * |
| ops raster.png (cold) | ms | 207 (206-207) | 205 (-1 %) * | 205 (-1 %) * | 205 (-1 %) * |
| encode raster.png | ms | 0.124 (0.12-0.133) | 0.124 (-0 %) | 0.125 (+1 %) | 0.124 (+0 %) |
| ops forty.ryp (cold) | ms | 287 (287-325) | 283 (-1 %) * | 288 (+0 %) | 286 (-0 %) * |
| encode forty.ryp | ms | 34.1 (34.1-34.2) | 34 (-0 %) * | 33.9 (-1 %) * | 34 (-0 %) * |
| ops two_layer.ryp (cold) | ms | 2.71e+03 (2.7e+03-2.74e+03) | 2.76e+03 (+2 %) * | 2.81e+03 (+4 %) * | 2.79e+03 (+3 %) * |
| encode two_layer.ryp | ms | 1.12e+03 (1.12e+03-1.13e+03) | 1.11e+03 (-1 %) * | 1.14e+03 (+2 %) * | 1.14e+03 (+2 %) * |
| canvas large.dxf pan p50 | ms | 4.82 (4.81-4.83) | 4.84 (+0 %) * | 4.96 (+3 %) * | 4.89 (+1 %) * |
| canvas large.dxf pan p95 | ms | 5.21 (5.16-5.21) | 5.07 (-3 %) * | 5.51 (+6 %) * | 6.07 (+16 %) * |
| canvas large.dxf zoom p50 | ms | 6.32 (6.3-6.4) | 6.48 (+3 %) * | 6.63 (+5 %) * | 7.07 (+12 %) * |
| canvas large.dxf zoom p95 | ms | 37.3 (37.1-38) | 37.8 (+2 %) | 38.1 (+2 %) * | 38.4 (+3 %) * |
| canvas large.dxf pan_zoomed p50 | ms | 4.94 (4.92-4.99) | 4.96 (+1 %) | 5.1 (+3 %) * | 5.01 (+1 %) * |
| canvas large.dxf pan_zoomed p95 | ms | 5.4 (5.33-5.42) | 5.51 (+2 %) * | 5.84 (+8 %) * | 6.15 (+14 %) * |
| canvas forty.ryp+selected pan p50 | ms | 5.91 (5.86-5.94) | 5.95 (+1 %) * | 6.13 (+4 %) * | 5.95 (+1 %) * |
| canvas forty.ryp+selected pan p95 | ms | 6.42 (6.42-6.51) | 6.3 (-2 %) * | 6.71 (+4 %) * | 6.99 (+9 %) * |
| canvas forty.ryp+selected zoom p50 | ms | 7.71 (7.63-7.85) | 7.49 (-3 %) * | 7.81 (+1 %) | 8.17 (+6 %) * |
| canvas forty.ryp+selected zoom p95 | ms | 39.6 (38.5-39.6) | 38.1 (-4 %) * | 39.7 (+0 %) * | 39.3 (-1 %) |
| canvas forty.ryp+selected pan_zoomed p50 | ms | 6.03 (6.01-6.04) | 6.03 (+0 %) | 6.21 (+3 %) * | 6.18 (+2 %) * |
| canvas forty.ryp+selected pan_zoomed p95 | ms | 6.64 (6.6-6.87) | 6.45 (-3 %) * | 7.05 (+6 %) * | 7.02 (+6 %) * |
| auto-layout time | s | 1.31 (1.3-1.32) | 1.45 (+11 %) * | 1.45 (+11 %) * | 1.5 (+15 %) * |
| auto-layout warm | s | 1.06 (1.05-1.08) | 1.05 (-1 %) | 1.08 (+2 %) | 1.08 (+2 %) |
| auto-layout stall | s | 0.007 (0.007-0.007) | 0.007 (+0 %) | 0.007 (+0 %) | 0.007 (+0 %) |
| preview ready | s | 0.0802 (0.0601-0.0829) | 0.0755 (-6 %) | 0.0834 (+4 %) * | 0.0804 (+0 %) |
| preview play p50 | ms | 6.15 (6.08-6.16) | 6.06 (-1 %) * | 5.93 (-4 %) * | 6.01 (-2 %) * |
| preview play p95 | ms | 6.53 (6.5-6.6) | 6.64 (+2 %) * | 6.57 (+0 %) | 6.61 (+1 %) * |
| preview scrub p50 | ms | 15.3 (15-15.5) | 15.1 (-1 %) | 15.1 (-2 %) | 15.4 (+0 %) |
| preview scrub p95 | ms | 26.1 (25.3-26.1) | 25.9 (-1 %) | 25.7 (-2 %) | 26.3 (+1 %) * |
| shapes many_shapes.dxf imported_s | s | 0.173 (0.17-0.242) | 0.167 (-3 %) * | 0.198 (+15 %) | 0.171 (-1 %) |
| shapes many_shapes.dxf settled_s | s | 1.98 (1.93-2.07) | 1.85 (-7 %) * | 1.74 (-12 %) * | 1.66 (-16 %) * |
| shapes many_shapes.dxf stall_ms | ms | 209 (208-224) | 182 (-13 %) * | 179 (-14 %) * | 177 (-15 %) * |
| shapes many_shapes.dxf pan p50 | ms | 4.83 (4.83-4.85) | 4.92 (+2 %) * | 4.64 (-4 %) * | 4.75 (-2 %) * |
| shapes many_shapes.dxf pan p95 | ms | 5.17 (5.15-5.18) | 5.65 (+9 %) * | 5.38 (+4 %) * | 5.51 (+7 %) * |
| shapes many_shapes.dxf pan_selected p50 | ms | 5.92 (5.9-6.05) | 6.13 (+4 %) * | 5.98 (+1 %) | 5.93 (+0 %) |
| shapes many_shapes.dxf pan_selected p95 | ms | 6.4 (6.26-6.65) | 7.13 (+11 %) * | 6.72 (+5 %) * | 6.66 (+4 %) * |
| shapes many_shapes.dxf zoom p50 | ms | 7.33 (7.33-7.45) | 7.41 (+1 %) | 7.17 (-2 %) * | 7.34 (+0 %) |
| shapes many_shapes.dxf zoom p95 | ms | 38.5 (37.3-38.7) | 39 (+1 %) * | 37.2 (-3 %) * | 38.4 (-0 %) |
| shapes many_shapes.dxf drag p50 | ms | 8.42 (8.23-8.63) | 8.76 (+4 %) * | 8.37 (-1 %) | 8.53 (+1 %) |
| shapes many_shapes.dxf drag p95 | ms | 8.8 (8.72-9.01) | 9.24 (+5 %) * | 8.72 (-1 %) | 9.1 (+3 %) * |
| shapes many_shapes.dxf motion_ms_p50 | ms | 0.244 (0.241-0.247) | 0.254 (+4 %) * | 0.264 (+8 %) * | 0.258 (+6 %) * |
| shapes many_shapes.dxf motion_ms_p95 | ms | 0.253 (0.247-0.255) | 0.259 (+3 %) * | 0.268 (+6 %) * | 0.263 (+4 %) * |
| shapes many_shapes.dxf idle CPU | % | 0 (0-0) | 0 | 0 | 0 |
| shapes large.dxf imported_s | s | 0.553 (0.544-0.689) | 0.553 (+0 %) | 0.554 (+0 %) | 0.559 (+1 %) |
| shapes large.dxf settled_s | s | 5.34 (5.19-5.85) | 4.92 (-8 %) * | 4.9 (-8 %) * | 4.96 (-7 %) * |
| shapes large.dxf stall_ms | ms | 698 (549-738) | 522 (-25 %) * | 620 (-11 %) | 561 (-20 %) |
| shapes large.dxf pan p50 | ms | 4.82 (4.7-4.82) | 4.79 (-0 %) | 4.63 (-4 %) * | 4.74 (-1 %) |
| shapes large.dxf pan p95 | ms | 5.13 (5.04-5.19) | 5.67 (+10 %) * | 5.28 (+3 %) * | 5.41 (+5 %) * |
| shapes large.dxf pan_selected p50 | ms | 5.93 (5.9-5.96) | 5.96 (+1 %) * | 5.94 (+0 %) | 5.89 (-1 %) * |
| shapes large.dxf pan_selected p95 | ms | 6.42 (6.42-6.47) | 8.2 (+28 %) * | 6.71 (+4 %) * | 6.62 (+3 %) * |
| shapes large.dxf zoom p50 | ms | 7.46 (7.37-7.49) | 7.47 (+0 %) | 7.38 (-1 %) | 7.52 (+1 %) * |
| shapes large.dxf zoom p95 | ms | 38.1 (37.4-38.5) | 38.4 (+1 %) | 37.4 (-2 %) | 38.6 (+1 %) * |
| shapes large.dxf drag p50 | ms | 10.1 (10-10.2) | 10.5 (+4 %) * | 10.4 (+3 %) * | 10.3 (+2 %) * |
| shapes large.dxf drag p95 | ms | 10.8 (10.6-10.9) | 11.1 (+3 %) * | 11 (+2 %) * | 10.7 (-1 %) |
| shapes large.dxf motion_ms_p50 | ms | 0.424 (0.422-0.445) | 0.431 (+2 %) | 0.446 (+5 %) * | 0.435 (+2 %) |
| shapes large.dxf motion_ms_p95 | ms | 0.437 (0.43-0.457) | 0.438 (+0 %) | 0.454 (+4 %) | 0.445 (+2 %) |
| shapes large.dxf idle CPU | % | 0 (0-0) | 0 | 0 | 0 |
| idle connected cpu_pct | % | 0.383 (0.383-0.4) | 0.383 (+0 %) | 0.383 (-0 %) * | 0.383 (+0 %) |
| idle connected footprint_mb | MB | 378 (375-378) | 380 (+1 %) * | 377 (-0 %) | 376 (-0 %) |
| idle disconnected cpu_pct | % | 0 (0-0) | 0 | 0 | 0 |
| idle disconnected footprint_mb | MB | 387 (384-389) | 382 (-1 %) * | 383 (-1 %) * | 383 (-1 %) * |
| idle hidden cpu_pct | % | 0.383 (0.383-0.383) | 0.4 (+4 %) * | 0.383 (+0 %) | 0.383 (+0 %) * |
| idle hidden footprint_mb | MB | 377 (377-380) | 384 (+2 %) * | 378 (+0 %) | 382 (+1 %) * |
| soak footprint_start_mb | MB | 389 (389-389) | 390 (+0 %) * | 375 (-4 %) * | 380 (-2 %) * |
| soak footprint_end_mb | MB | 389 (389-389) | 390 (+0 %) * | 375 (-4 %) * | 380 (-2 %) * |
| soak growth_mb | MB | 0.344 (0.344-0.344) | 0.402 (+17 %) * | 0.398 (+16 %) * | 0.406 (+18 %) * |

63 of 74 metrics outside the spread.
