# Performance baseline on the server

The working baseline since 2026-12-17: future performance work compares
this server before a change against this server after it. The M1 table
of docs/PERF_AUDIT_M1.md is a historical reference only.

## Machine and method

| | |
| --- | --- |
| Machine | AMD Ryzen 9 9900X (12 cores, 24 threads), 91 GB, governor `performance` |
| OS | AlmaLinux 9.9, kernel 5.14.0-741.36.1.el9_9 |
| Python | 3.14.6 conda-forge, from the pixi env (`pixi.lock`) |
| GTK / libadwaita | 4.22.4 / 1.9.3, PyGObject 3.56.3, cairo 1.18.4 |
| numpy / scipy / libvips | 2.5.2 / 1.18.0 / 8.18.5 |
| Display | Xvfb 2560 x 1600, GDK_SCALE=2, canvas 1130 x 359 points |
| Renderer | GskCairoRenderer (software; no GPU, see below) |
| Load | 1-min 0.33 at the start, 0.70 at the end; other idle Claude sessions |
| Tree | `b1cf593c1` |
| Duration | 1821.8 s (30.4 min), serial |

Command:

    scripts/with_xvfb.sh pixi run bench

Raw results: docs/perf/server-serial-reference.json. The spread table:
`python scripts/perf/spread.py docs/perf/server-serial-reference.json`.

Frame times are software rendering and are not comparable with the Mac's
GPU numbers. GL is unavailable here: with EGL on, GTK segfaults
realizing a window on Xvfb, and without EGL it has no GL.

Not measured on Linux: splash (macOS only), idle wakeups and energy
(macOS counters), Mach-O arch scan, .app size and start. "hidden" idle
minimizes without a window manager, so it may not differ from
"connected". Memory is RSS here and phys_footprint on the Mac.

## The table

| metric | median | note |
| --- | --- | --- |
| a) cold start, spawn -> window mapped | 0.49 s |  |
| a) cold start, spawn -> splash up | - s |  |
| b) import small.svg | 0.009 s | footprint 180 MB |
| b) import large.dxf | 0.196 s | footprint 197 MB |
| b) import raster.png:decode | 0.040 s | footprint 207 MB |
| b) import raster.png:trace | 0.374 s | footprint 280 MB |
| b) import forty.ryp | 0.004 s | footprint 214 MB |
| b) import two_layer.ryp | 0.003 s | footprint 216 MB |
| c) ops small.svg (cold) | 210 ms |  |
| c) Ruida encode small.svg | 0.6 ms | 240 ops, 1611 B |
| c) ops large.dxf (cold) | 318 ms |  |
| c) Ruida encode large.dxf | 49.2 ms | 21510 ops, 106001 B |
| c) ops raster.png (cold) | 207 ms |  |
| c) Ruida encode raster.png | 0.1 ms | 17 ops, 556 B |
| c) ops forty.ryp (cold) | 287 ms |  |
| c) Ruida encode forty.ryp | 33.7 ms | 439 ops, 120728 B |
| c) ops two_layer.ryp (cold) | 2726 ms |  |
| c) Ruida encode two_layer.ryp | 1117.0 ms | 181810 ops, 2333908 B |
| d) large.dxf pan | p50 4.8 / p95 5.2 ms | CairoRenderer x2, 0 missed of 717 |
| d) large.dxf zoom | p50 6.4 / p95 37.2 ms | CairoRenderer x2, 204 missed of 717 |
| d) large.dxf pan_zoomed | p50 4.9 / p95 5.6 ms | CairoRenderer x2, 0 missed of 717 |
| d) forty.ryp+selected pan | p50 6.0 / p95 6.5 ms | CairoRenderer x2, 0 missed of 717 |
| d) forty.ryp+selected zoom | p50 7.9 / p95 39.4 ms | CairoRenderer x2, 204 missed of 717 |
| d) forty.ryp+selected pan_zoomed | p50 6.1 / p95 7.1 ms | CairoRenderer x2, 0 missed of 717 |
| e) auto-layout 40 pieces | 1.31 s | warm 1.08 s, longest stall 7 ms |
| f) preview ready | 0.07 s |  |
| f) preview play | p50 6.0 / p95 6.5 ms | 5 missed of 720 |
| f) preview scrub | p50 15.1 / p95 25.8 ms | 67 missed of 717 |
| j) import many_shapes.dxf (300 pieces) | 0.17 s | settled 1.93 s, longest stall 227 ms |
| j) many_shapes.dxf pan | p50 4.9 / p95 5.2 ms | CairoRenderer x2, 0 missed of 717 |
| j) many_shapes.dxf pan_selected | p50 6.0 / p95 6.6 ms | CairoRenderer x2, 0 missed of 717 |
| j) many_shapes.dxf zoom | p50 7.2 / p95 38.0 ms | CairoRenderer x2, 204 missed of 717 |
| j) many_shapes.dxf drag | p50 8.5 / p95 8.9 ms | CairoRenderer x2, 0 missed of 717 |
| j) many_shapes.dxf hit test per motion | p50 0.25 / p95 0.26 ms | fine tests mean 0, max 2 |
| j) many_shapes.dxf idle | 0.00 % CPU |  |
| j) import large.dxf (500 pieces) | 0.68 s | settled 5.37 s, longest stall 721 ms |
| j) large.dxf pan | p50 4.9 / p95 5.9 ms | CairoRenderer x2, 0 missed of 717 |
| j) large.dxf pan_selected | p50 6.0 / p95 6.8 ms | CairoRenderer x2, 0 missed of 717 |
| j) large.dxf zoom | p50 7.4 / p95 38.7 ms | CairoRenderer x2, 211 missed of 717 |
| j) large.dxf drag | p50 10.4 / p95 11.3 ms | CairoRenderer x2, 0 missed of 717 |
| j) large.dxf hit test per motion | p50 0.43 / p95 0.45 ms | fine tests mean 0, max 3 |
| j) large.dxf idle | 0.00 % CPU |  |
| g) idle connected | 0.35 % CPU | - wakeups/s, energy - |
| g) idle disconnected | 0.00 % CPU | - wakeups/s, energy - |
| g) idle hidden | 0.38 % CPU | - wakeups/s, energy - |
| h) footprint over idle soak | 329 -> 329 MB | growth +0.4 MB |

## Run-to-run spread

"reported" is what `pixi run bench` prints. The soak is one run
(`PERF_SOAK_RUNS=1`, the default).

| metric | unit | reported | min | median | max | n |
| --- | --- | --- | --- | --- | --- | --- |
| cold start to window | s | 0.491 | 0.478 | 0.491 | 0.506 | 3 |
| import small.svg | s | 0.00884 | 0.00856 | 0.00884 | 0.00886 | 3 |
| import large.dxf | s | 0.196 | 0.192 | 0.196 | 0.201 | 3 |
| import raster.png:decode | s | 0.0403 | 0.0401 | 0.0403 | 0.0405 | 3 |
| import raster.png:trace | s | 0.374 | 0.369 | 0.374 | 0.384 | 3 |
| import forty.ryp | s | 0.0044 | 0.00439 | 0.0044 | 0.00444 | 3 |
| import two_layer.ryp | s | 0.00329 | 0.00327 | 0.00329 | 0.00333 | 3 |
| ops small.svg (cold) | ms | 210 | 208 | 210 | 210 | 3 |
| encode small.svg | ms | 0.61 | 0.587 | 0.61 | 0.64 | 3 |
| ops large.dxf (cold) | ms | 318 | 318 | 318 | 318 | 3 |
| encode large.dxf | ms | 49.2 | 49.1 | 49.2 | 52 | 3 |
| ops raster.png (cold) | ms | 207 | 206 | 207 | 207 | 3 |
| encode raster.png | ms | 0.126 | 0.124 | 0.126 | 0.13 | 3 |
| ops forty.ryp (cold) | ms | 287 | 286 | 287 | 291 | 3 |
| encode forty.ryp | ms | 33.7 | 33 | 33.7 | 34.4 | 3 |
| ops two_layer.ryp (cold) | ms | 2.73e+03 | 2.71e+03 | 2.73e+03 | 2.76e+03 | 3 |
| encode two_layer.ryp | ms | 1.12e+03 | 1.11e+03 | 1.12e+03 | 1.16e+03 | 3 |
| canvas large.dxf pan p50 | ms | 4.8 | 4.75 | 4.79 | 4.88 | 3 |
| canvas large.dxf pan p95 | ms | 5.22 | 5.13 | 5.23 | 5.23 | 3 |
| canvas large.dxf zoom p50 | ms | 6.38 | 6.36 | 6.38 | 6.44 | 3 |
| canvas large.dxf zoom p95 | ms | 37.2 | 36.8 | 37.3 | 37.5 | 3 |
| canvas large.dxf pan_zoomed p50 | ms | 4.9 | 4.82 | 4.91 | 4.97 | 3 |
| canvas large.dxf pan_zoomed p95 | ms | 5.55 | 5.53 | 5.53 | 5.58 | 3 |
| canvas forty.ryp+selected pan p50 | ms | 5.97 | 5.89 | 6.03 | 6.1 | 3 |
| canvas forty.ryp+selected pan p95 | ms | 6.53 | 6.3 | 6.53 | 6.54 | 3 |
| canvas forty.ryp+selected zoom p50 | ms | 7.85 | 7.77 | 7.85 | 8.54 | 3 |
| canvas forty.ryp+selected zoom p95 | ms | 39.4 | 38.9 | 39.5 | 40 | 3 |
| canvas forty.ryp+selected pan_zoomed p50 | ms | 6.11 | 6.02 | 6.11 | 6.2 | 3 |
| canvas forty.ryp+selected pan_zoomed p95 | ms | 7.12 | 6.71 | 7.07 | 7.21 | 3 |
| auto-layout time | s | 1.31 | 1.25 | 1.31 | 1.32 | 3 |
| auto-layout warm | s | 1.08 | 1.07 | 1.08 | 1.08 | 3 |
| auto-layout stall | s | 0.007 | 0.007 | 0.007 | 0.007 | 3 |
| preview ready | s | 0.0721 | 0.0471 | 0.0721 | 0.0801 | 3 |
| preview play p50 | ms | 5.99 | 5.86 | 5.98 | 6.13 | 3 |
| preview play p95 | ms | 6.53 | 6.32 | 6.53 | 6.63 | 3 |
| preview scrub p50 | ms | 15.1 | 15 | 15 | 15.3 | 3 |
| preview scrub p95 | ms | 25.8 | 25.5 | 25.9 | 25.9 | 3 |
| shapes many_shapes.dxf imported_s | s | 0.167 | 0.166 | 0.167 | 0.167 | 3 |
| shapes many_shapes.dxf settled_s | s | 1.93 | 1.93 | 1.93 | 2.05 | 3 |
| shapes many_shapes.dxf stall_ms | ms | 227 | 217 | 227 | 267 | 3 |
| shapes many_shapes.dxf pan p50 | ms | 4.86 | 4.84 | 4.86 | 4.87 | 3 |
| shapes many_shapes.dxf pan p95 | ms | 5.2 | 5.19 | 5.19 | 5.91 | 3 |
| shapes many_shapes.dxf pan_selected p50 | ms | 6.02 | 6.01 | 6.01 | 6.04 | 3 |
| shapes many_shapes.dxf pan_selected p95 | ms | 6.56 | 6.39 | 6.64 | 6.75 | 3 |
| shapes many_shapes.dxf zoom p50 | ms | 7.24 | 7.2 | 7.44 | 7.44 | 3 |
| shapes many_shapes.dxf zoom p95 | ms | 38 | 37.4 | 38 | 38.5 | 3 |
| shapes many_shapes.dxf drag p50 | ms | 8.48 | 8.34 | 8.48 | 8.62 | 3 |
| shapes many_shapes.dxf drag p95 | ms | 8.93 | 8.73 | 8.91 | 9.04 | 3 |
| shapes many_shapes.dxf motion_ms_p50 | ms | 0.251 | 0.241 | 0.251 | 0.255 | 3 |
| shapes many_shapes.dxf motion_ms_p95 | ms | 0.255 | 0.246 | 0.255 | 0.269 | 3 |
| shapes many_shapes.dxf idle CPU | % | 0 | 0 | 0 | 0 | 3 |
| shapes large.dxf imported_s | s | 0.677 | 0.548 | 0.677 | 0.781 | 3 |
| shapes large.dxf settled_s | s | 5.37 | 5.13 | 5.37 | 5.43 | 3 |
| shapes large.dxf stall_ms | ms | 721 | 681 | 721 | 736 | 3 |
| shapes large.dxf pan p50 | ms | 4.89 | 4.74 | 4.93 | 5 | 3 |
| shapes large.dxf pan p95 | ms | 5.94 | 5.07 | 5.23 | 6.01 | 3 |
| shapes large.dxf pan_selected p50 | ms | 5.97 | 5.94 | 5.95 | 6.01 | 3 |
| shapes large.dxf pan_selected p95 | ms | 6.78 | 6.35 | 6.46 | 7.92 | 3 |
| shapes large.dxf zoom p50 | ms | 7.45 | 7.24 | 7.5 | 7.57 | 3 |
| shapes large.dxf zoom p95 | ms | 38.7 | 38.4 | 38.8 | 38.9 | 3 |
| shapes large.dxf drag p50 | ms | 10.4 | 10.4 | 10.4 | 10.4 | 3 |
| shapes large.dxf drag p95 | ms | 11.3 | 10.7 | 11.4 | 11.5 | 3 |
| shapes large.dxf motion_ms_p50 | ms | 0.434 | 0.424 | 0.434 | 0.449 | 3 |
| shapes large.dxf motion_ms_p95 | ms | 0.452 | 0.436 | 0.452 | 0.458 | 3 |
| shapes large.dxf idle CPU | % | 0 | 0 | 0 | 0 | 3 |
| idle connected cpu_pct | % | 0.35 | 0.333 | 0.35 | 0.367 | 3 |
| idle connected footprint_mb | MB | 329 | 326 | 329 | 336 | 3 |
| idle disconnected cpu_pct | % | 0 | 0 | 0 | 0 | 3 |
| idle disconnected footprint_mb | MB | 338 | 332 | 338 | 340 | 3 |
| idle hidden cpu_pct | % | 0.383 | 0.367 | 0.383 | 0.4 | 3 |
| idle hidden footprint_mb | MB | 329 | 327 | 329 | 332 | 3 |
| soak footprint_start_mb | MB | 329 | 329 | 329 | 329 | 1 |
| soak footprint_end_mb | MB | 329 | 329 | 329 | 329 | 1 |
| soak growth_mb | MB | 0.359 | 0.359 | 0.359 | 0.359 | 1 |
