# Auto Layout: designs tried for `shared.placement` (Package C)

Goal: make `arrange` (worker process of Auto Layout) faster and flatter in N
**without changing a placement**. Diagnosis: `docs/perf/diag-T4-pipeline-layout.md`
section 3 (63.8 % `_Search.classify`, 27.6 % `_Search.__init__`).

## Method

- Input: the pickled arguments of a real `arrange` call (840 pieces, from the
  N=1000 fixture; 252 from N=300; 84 from N=100), `scripts/perf/layout_equiv.py
  ARGS.pkl K save|check REF.pkl` runs `arrange` on the first K pieces and saves
  or compares `(angle, dx, dy, fits)` per piece by `==` (bit identical).
  References were saved from the unchanged code (commit `f96f74f9e`, a detached
  worktree) for K = 84, 100, 200, 252, 400, 840 and 1680. The 1680 case is the
  840 pieces twice (new ids), on the same 1400 x 900 bed; all 1680 fit.
- Every check below printed `identical=True`.
- Timings are single-process wall (CPU is within 1 %), on a shared 24-thread
  machine where other agents were running apps: expect +-10 % noise
  (the same run varied 13.8-16.7 s at 840). The old code was timed concurrently
  on a pinned core.

## Result (final design, commit list in the report)

| pieces | before | after (final) | speedup |
|---|---|---|---|
| 84 | 1.37 s | 0.87 s | 1.6x |
| 100 | 1.64 s | 0.77 s | 2.1x |
| 200 | 5.76 s | 1.78 s | 3.2x |
| 252 | 9.19 s | 2.69 s | 3.4x |
| 400 | 21.06 s | 4.20 s | 5.0x |
| 840 | 87.4 s (T4: 95.4 s) | 12.1 s | 7.2x |
| 1680 | 441.6 s | 35.1 s | 12.6x |

(final column measured after the last commit on a quieter machine; earlier
commits of the same design measured 0.90 / 1.95 / 2.98 / 4.85 / 14.0 / 42.3 s)

Growth exponent k (t ~ N^k): before 1.87 over 100-840 and 2.34 over 840-1680;
after 1.29 over 100-840 (1.17-1.20 up to 400, 1.5 from 400 to 840) and 1.54 over
840-1680. So the target "k <= 1.3 and a large constant factor" is met up to
about 800 pieces and **not beyond**: the remaining terms that grow with the
pile are listed under "What is left".

Real app (`scripts/perf/diag/run_t4.py N out auto_layout`, the instrumented
app, `settled_ms` of the Auto Layout action, one run each, other apps running).
Like with like: the T4 diagnosis run of the unchanged code (instrumented, same
fixture) against the same script on this branch:

| N | before | after | speedup |
|---|---|---|---|
| 100 | 2749 ms | 2293 ms | 1.2x (`arrange` is 1.6 s -> 0.9 s of it; the rest is worker start, applying the moves and the pipeline rebuild) |
| 300 | 12639 ms | 5874 ms | 2.2x |
| 1000 | 104032 ms | 25292 ms | 4.1x |

(The uninstrumented T4 baseline was 2102 / 11856 / 94952 ms.) Exponent over
N = 100..1000: 1.58 before, 1.04 after (flattened by the constant part, which
is the main-thread apply and the pipeline rebuild, not this package: offline
`arrange` of the 840 pieces is 14 s of the 25 s). End-to-end identity: the
argument pickles written by these runs are byte-identical to the T4 ones
(`cmp`), and `probe_pos_after` of the action is identical at all three N.

## The final design (A + B)

1. **Prepared obstacles (A)** `engine.Obstacles`: float points, box, convex
   hull, convexity, Minkowski edge list (start, edges, angles) and rectangles
   inside the hull are computed once when an outline is added; `arrange` keeps
   one `Obstacles` and adds each placed piece to it. `find_position` still
   takes a plain list (wrapped on entry).
2. **Only the cells that can matter (B)** `find_position` tries cells in key
   order and the first one known to be free ends the search, so only a prefix of
   that order needs classifying: the first 1024 cells (`_Order`: partition on the
   primary key, lexsort of the candidates with all ties), then twice as many
   (incrementally: only the new cells) until a free cell shows up. If none ever
   does, the whole grid is classified as before. Exact, because cells before the
   first free one are all inside the prefix, and cells after it are never
   reached by the loop.
3. **Blocked without a visit** (convex piece and convex obstacle only, i.e.
   exactly where the old code marks the whole no-fit polygon blocked): the no-fit
   polygon is the Minkowski sum of the obstacle hull and the reach hull, which
   contains the sum of any rectangle inside the first and any inside the second.
   Each hull gets 3 stacked and 3 side-by-side rectangles (staircases inside it,
   `_inner_rects`), all sums are rasterised with a difference array
   (`_covered`, shrunk by 1e-6 mm), and only obstacles that still touch a cell
   not yet blocked are visited (`_count`, a summed-area table of the cells still
   live, rebuilt after batches of 16, 32, ... visits). A skipped obstacle could
   only have set cells that are blocked already or lie outside the region, and
   blocked is a union, so the masks on the region equal the old ones.
4. Cheaper visit: the Minkowski sum merges precomputed edge/angle arrays
   (same floats, no `np.roll`/`arctan2` per call) and `_inside` is cropped to
   the live box (crossings left of the crop still count, so the parity is the
   same).

## Designs tried and their numbers

(times: `arrange`, pieces from the 840 argument tuple; visits = obstacle visits
in `classify` counted on the same input)

| design | 200 pieces | 400 pieces | visits (200) | kept? |
|---|---|---|---|---|
| baseline | 5.76 s | 21.06 s | 45.8 k | |
| A prepared obstacles only | 4.97 s (1.16x; at 100: 1.16 s vs 1.64) | - | 45.8 k | yes, part of final |
| B1 region = cells with key <= T (4096 cheapest), skip obstacles whose box holds no live cell (SAT) | 5.09 s | - | 44.1 k (96 %) | no: the cheapest cells are the plateau inside the pile, 78 % of them free, every obstacle's box holds one |
| B2 region = first k cells in true key order (64, x4), recomputed per try | 5.56 s | - | 57.7 k (942 tries / 354 calls) | no: repeats work |
| B3 = B2 made incremental (only new cells) | 6.00 s | - | 48.8 k | no alone: the cells before the first free one are in the pile, and each obstacle blocks some of them |
| B4 = B3 + one inscribed rectangle per hull, summed with one of the reach | 2.89 s | 11.0 s | 12.5 k | yes, the step that mattered (1.9x at 200) |
| B4 + Minkowski from prepared edges, no `np.roll` | 2.72 s | 7.65 s | 12.5 k | yes |
| first region (x4 growth, stage with one rectangle, 400 pieces) 16 / 64 / 256 / 1024 / 2048 / 4096 / 16384 cells | - | 7.1 / 6.7 / 6.3 / 5.7 / 5.4 / 5.8 / 6.7 s | - | bigger is better up to about 2048 |
| first region x growth at 840 pieces (final stage): 256x2 / 512x2 / 1024x2 / 2048x2 / 1024x4 / 2048x4 | - | - | - | 16.7 / 15.6 / 13.8 / 13.8 / 14.2 / 14.3 s: 1024 x 2 |
| 1 inscribed rect -> bands: 2 bands per axis (end bands have width 0 on a circle) | - | - | 116 k at 400 | no (worse than none) |
| bands 3 / 4 / 6 / 8 per axis (the first version, ends at the poles) | - | 4.9 / 5.0 / 5.5 / 6.9 s | 27 / 26 / 20 / 17 k at 400 | rectangle count costs more than the visits it saves beyond 3-4 |
| bands inset 7 % at the ends, 3 + 3 | - | 4.7-4.9 s | 22 k at 400 | **final** |
| reach bands 2 (obstacle bands 4..12) | - | 5.7-6.0 s | 50-55 k | no: the reach side needs resolution as much as the obstacle side |
| crop `_inside` to the shrinking live box after each batch | - | 4.84 s (vs 4.87) | - | no gain, removed |
| C raygeo batch call | - | - | - | none exists in raygeo 1.38.3: `point_in_polygon_numpy(point, polygon)` takes one point (not an array: "'ndarray' object is not an instance of 'tuple'"), there is no Minkowski sum or multi-polygon classify. One `_inside` of a 140-gon on a 32x32 grid costs 26 us; raygeo's call per point would be far slower and its boundary rule differs from the engine's even-odd scanline (identity risk). Not adopted, not timed beyond that probe. |

## Non-convex pieces

The 840-piece fixture is all convex (circles, rectangles, hexagons), so the
rectangle shortcut applies throughout. Pieces that are not convex (or have
several outlines) get no shortcut; the first version of the prefix design was
**slower** than the old code on them (200 pieces: 11.3-13.9 s old, 13.9 s with the prefix, 19.9 s
under cProfile) because every batch of
cells revisits the obstacles. Fixes that stayed: a piece that is not convex
skips the prefix and classifies the whole grid once (`_Search.convex`), and its
eight vertex-in-obstacle tests per visit are one `_inside_any` call (stacked
edges, same arithmetic) instead of eight `_inside` calls. Generated from the
test generator on the 1400 x 900 bed, clearance 0, flush 0.01, same bit-for-bit
placements (`layout_equiv.py check`):

| set | pieces | before | after |
|---|---|---|---|
| stars, combs, two-outline pieces | 200 | 13.9 s | 6.9 s |
| stars, combs, two-outline pieces | 400 | 44.0 s (cpu, 4 runs concurrent) | 24.5 s |
| convex, circle, star, comb, pair mixed | 200 | 10.8 s | 5.7 s |
| convex, circle, star, comb, pair mixed | 400 | 55.7 s (cpu, 4 runs concurrent) | 18.6 s |

With the prefix kept for non-convex pieces too the 200-piece stars set took
9.5 s: the gate is worth 1.4x. Not done: a rectangle shortcut for non-convex
obstacles (needs rectangles inside the outline itself, per sampled piece vertex).

## What is left (honest)

At 1680 pieces: obstacle visits are about 40 % of the time (74 visits per
`find_position`, growing like N^0.6), the rectangle raster and summed-area
tables about 15 %, `is_free`/exact tests 10 %, the key/cost arrays over the
whole 700 x 450 grid (about 4 ms per call) and sorting the prefix 10 %. The
prefix up to the first free cell grows with the pile (the nearest hole is
farther away), and every part that touches it or the obstacle arrays is linear
per call, so the total tends back to N^2 beyond about 1000 pieces. Ideas not
done: a spatial index over the obstacles so the per-call arrays only cover the
neighbourhood of the live cells; an exact batched point-in-NFP test for the
leftover cells (needs a guard band to stay bit-identical); batching the eight
vertex tests of non-convex pieces (no rectangle shortcut applies to them, only
the prefix and live-cell culling do).

## Risks

- The rectangle shortcut relies on the engine's NFP being the convex hull sum
  and on the 1e-6 mm shrink being larger than the float error of the Minkowski
  walk and of the scanline test (about 1e-12 mm at bed coordinates). A cell
  inside the shrunk rectangles must be inside the NFP by `_inside`; a mutation
  test (rectangles grown by 0.7 mm) is caught by 8 of the 15 equivalence tests.
- Degenerate outlines (a 2-point line, 3 collinear points, a point) as
  obstacles give the same placement as before (checked on the old code).
- A call where nothing fits (full bed of obstacles, 126 of them) is slower: the
  prefix doubles up to the whole grid and the exhaustive classify then runs
  again: 10 ms -> 17 ms per call. `arrange` makes such a call once per piece
  that fits nowhere.
- Equivalence is proven on the seeded random tests and on the real argument
  tuples above, all with clearance 0 (the app's) or 1 mm and flush tolerance
  0.01 or None; other shapes with huge reach or grids smaller than 1024 cells
  take the unchanged exhaustive path.
