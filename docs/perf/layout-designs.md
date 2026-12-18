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

## Round 2 (R4): beyond 800 pieces

Same rule: not one placement may change. Evidence at the end of this section.

### What was found

Per-call time of `find_position` (one run of `arrange`, ms per call, mean of
each eighth of the calls; pieces go largest first; `n` = obstacles at the time):

| run | 1st | 2nd | 3rd | 4th | 5th | 6th | 7th | 8th |
|---|---|---|---|---|---|---|---|---|
| 2520 pieces, before | 22.6 | 9.6 | 9.8 | 10.8 | 11.1 | 12.4 | 12.6 | 11.8 |
| 2520 pieces, after | 21.0 | 6.8 | 7.2 | 8.5 | 9.1 | 10.0 | 10.2 | 9.6 |
| 1600 single-outline pieces, before | 5.0 | 6.3 | 7.4 | 8.6 | 9.6 | 9.6 | 10.1 | 10.0 |
| 1600 single-outline pieces, after | 3.0 | 3.4 | 4.1 | 5.3 | 6.4 | 6.6 | 7.0 | 6.6 |

- **The one real N^2 term is the first eighth** (the largest pieces: in the
  fixture the 5 % that have five outlines, so the piece is not convex). A
  piece that is not convex gets no rectangle shortcut and no culling (blocked
  cells only come from piece vertices inside an obstacle, so every obstacle
  whose sum touches a cell has to be visited): about 80 visits per call, each
  ~90 us (`_inside_any` of 8 outlines of 180-240 points 39 us, `_inside` of the
  sum 21, the sum 14), so it grows with the number of obstacles placed before
  it. 12 s of the 47 s in `find_position` at 2520 pieces, 1.6 s at 840.
  Unchanged by this round (see losers).
- Everything else is flat in `n` after the first few hundred pieces and grows
  only by the prefix: one more batch of cells per doubling of the pile (2.8 ->
  3.9 `classify` calls per `find_position` between 840 and 1680 pieces at the
  same size rank, visits 30 -> 55-60).
- Full-grid arrays were a fixed ~2 ms of a ~7 ms call: the cost over the whole
  700 x 450 grid (0.65 ms), the partition and `first <= limit` of `_Order` (0.4
  + 0.4 ms, 1.5 times per call), the `(first)` masks per batch.

### What changed (all exact)

1. **Cells ranked by axis.** The pile cost is a function of a width that
   depends on x only and a height that depends on y only, not falling with
   either (`layout._PileCost.axes`; the plain distance is the same with
   `off_x**2`, `off_y**2`). `_AxisOrder` takes the `a * b >= size` cells
   with the smallest width and height as a rectangle of the sorted columns and
   rows, so the cost of its corner bounds the `size`-th smallest cost; a
   binary search per row finds the cells that cost no more; those are sorted
   with all the keys. The set is a prefix of the whole order (any bound at or
   above the `size`-th smallest gives one), so the cells tried are the same.
   No array over the grid is made. A cost without `axes` (the tests'
   lambdas) takes the old path. The unit test caught a real bug (a grid of
   one row: the rectangle was too small), which the 84..2520 pieces runs did
   not, because their grids are far larger than the prefix.
2. **Each cell classified once, kept by position in the order**, in arrays the
   size of the crop (the bounding box of the new cells) instead of the grid;
   the first free cell is `argmax` of the cleared flags, and only the unknown
   cells before it get exact tests (still at most `max_tests`). The old masks
   per batch (`cells & ~region`, `blocked |= b`, `~blocked & ~unknown & region`,
   `todo`, `np.nonzero(todo)`, `lexsort(todo)`) are gone from this path; the
   full-grid path (non-convex piece, prefix exhausted) is unchanged.
3. **Convex pairs visited in batches** (`_nfps`, `_inside_windows`): the sums of
   up to 64 obstacles are made as one padded array (a stable argsort per row
   merges the edges, the padding sorts last and the polygon ends in copies of
   its first vertex, so every edge that counts has the same floats), and every
   edge against every row of each polygon's own box is one nonzero /
   bincount / cumsum over a ragged layout. Per visit (profile) 59 us -> 33 us.
4. **`is_free` looks at the obstacles near the last position only**
   (`_refocus`: boxes within a piece's size, kept while the next calls stay
   inside), as plain Python on the few boxes (the numpy calls on 6-20 rows cost
   more than the loop). Slides and refinements make 60 calls per search.
5. Per search, once: the reach hull, its edges and rectangles, the samples.
6. `_REGION_CELLS` 1024 -> 2048, `_SORT_CELLS` 2048 -> 4096: three runs each of
   four settings at 840 pieces gave 8.5-8.9 / 8.5-9.0 / 8.3-8.6 / 8.9-9.3 s for
   1024-2048 / 1024-4096 / 2048-4096 / 2048-8192, i.e. within noise (2048-4096
   is best by 2-3 %).

### Numbers

`arrange` alone, CPU seconds, one process (two runs side by side on a machine
with other agents' apps; another full set gave 12.4 / 36.8 before and 8.3 / 26.9
after at 840 / 1680): `scripts/perf/layout_equiv.py` inputs, identical
placements everywhere.

| pieces | before | after | |
|---|---|---|---|
| 252 | 3.09 | 2.28 | 1.36x |
| 840 | 12.15 | 8.24 | 1.47x |
| 1680 | 39.85 | 29.19 | 1.37x |
| 2520 (the 3000-shape fixture) | 58.4 | 51.3 | 1.14x |

Exponent (t ~ N^k): 252-840: 1.14 -> 1.07; 840-1680: 1.71 -> 1.82; 840-2520:
1.43 -> 1.66. **The exponent above 800 pieces did not go down; it went up**,
because what was made faster is the flat part, and the term left (the large
non-convex pieces, 5 % of the pieces and 25 % of the time at 2520) grows like N^2.

Work counters (840 / 1680 pieces; `find_position` calls and `is_free` calls are
identical before and after): obstacle visits 57,842 / 207,063 before; after
59,569 / 207,158, of which 43,921 / 143,766 in batches (the rest are non-convex
pieces and obstacles, visited one by one); `classify` calls 3,613 / 9,981 ->
2,259 / 7,124; `is_free` 90,853 / 188,795.

Real app, `PERF_ACTIONS=auto_layout`, `settled_ms`, one run each, other apps
running on the machine: N = 300 / 1000 / 3000: 4369 / 15714 / 64254 ms before,
3636 / 11234 / 54879 ms after (1.2x / 1.4x / 1.2x); stall 144 / 283 / 1171 ms
before, 143 / 361 / 1129 ms after (the main-thread part is not the problem:
`call_ms` 10 / 29 / 93 ms, `main_cb` 2 per piece); `probe_pos_after` identical
at all three N. `arrange` of the 2520 pieces is 51-58 s of the 55-64 s.

### Equivalence evidence

- `layout_equiv.py check` against references saved from the unchanged code:
  K = 84, 100, 200, 252, 400, 840, 1680, 2520 (the real argument tuples of the
  N = 100, 300, 1000, 3000 runs) and the generated sets of non-convex pieces
  (200 and 400 pieces, with and without convex ones): `identical=True` for
  every one, `(angle, dx, dy, fits)` by `==`, after every commit.
- Tests added to `tests/shared/test_placement_equivalence.py`: batches of 7 to
  500 cells and `max_tests` of 0, 1, 6 and 1000 against the exhaustive path
  (with and without a cost); `classify_cells` against the plain loop;
  `is_free` with the near obstacles against all of them (runs of nearby
  positions with jumps between); a cost by axis against the same function
  without `axes`, at three batch sizes; `_AxisOrder` against the whole order
  on grids of 1x1, 1x9, 9x1, 30x17, 64x64 with many ties; `_nfps` against the
  plain Minkowski sum; `_inside_windows` against `_inside`. The plain
  `_minkowski`, `_span`, `_inside`, `_inside_any` live in the test file now.
- Mutation checks (the tests fail): a focus window wider than its obstacle
  list, the obstacle index in `is_free` not mapped back, the first free
  cell's index off by one, a rectangle grown by 0.7 mm, a batch's `seen` off by
  one, the exact tests skipped. A mutation that survived was no mutation (an
  empty `is_free` window only costs time; masking `unknown` with `~blocked` is
  redundant), and was simplified.

### Losers and what was not done

| tried | result | why not |
|---|---|---|
| cache the rectangles' cell ranges per obstacle for the whole search (3 batches repeat them) | 11.4-11.7 s vs 11.4-11.6 s at 840 | the clips and gathers cost what the four searchsorted did |
| `_pile_costs` in place (fewer temporaries) | 11.3-11.65 vs 11.5-11.6 s | none |
| `_covered` with one bincount of signed corners | 0.509 vs 0.512 ms per call | none |
| searchsorted by arithmetic (estimate + check) | not built: 8 passes of 16k numbers ~ the 4 searchsorted | |
| start the prefix at half the last call's final size (global hint) | 30.7 vs 32.5 s at 1680 (5 %) | global state for 5 %; noise-level |
| 2048/4096 vs 1024/2048 | see above, 2-3 % | kept, marginal |
| `_BANDS`/`_REACH_BANDS` 2-5, `_CULL_BATCH` 2-32 | 10.9-12.4 s at 840, best (2,2) 10.87 vs (3,3) 11.1 | flat; kept 3, 3, 16 |
| occupancy raster (pixels fully inside obstacle rectangles) to block cells without a visit | probe on the real run: 57 % of the cells killed (of 89 % blocked) with 30 sample points of the piece at 1 mm pixels, no false kill; at 2 mm the raster was empty (the inscribed bands are narrower than a pixel) | the cells left still need the rectangles and visits; gain under 20 % for a structure to keep exact |
| spatial index over the obstacles | not built: the per-call arrays over all obstacles are ~0.3 ms of a 5-8 ms call (`_classify_crop` own time at 1600 obstacles), the cull 0.5 s of 12 s at 840 | would not move the exponent |
| the non-convex first eighth: one batched call per 16 obstacles for the 8 shifted outlines (`_inside_windows`) | 8.76 -> 16.5 s at 840 | the ragged per-cell index arrays (about 15 passes per cell) cost more than the numpy calls saved: the work there is per cell, not per call; reverted |
| prefix loop also for non-convex pieces (the compact path makes it cheap) | 9.9 vs 10.1 s on the 450 largest pieces | the crop is the pile's centre, every obstacle's sum touches it: the same visits |
| angles in parallel | not done | the pool's workers are `daemon=True` (no children) and the GIL is on; at most 1.8 turns per piece anyway |
| main thread | nothing to do | stall 1.1 s at 3000 (was 2.4 s at 1000 in the baseline, 0.28 s now), `call_ms` 93 ms |

### What is left

1. The large non-convex pieces: N^2 by construction of the classification
   (every obstacle is visited, 8 outline-in-outline scans each). A change
   would have to produce the same blocked and unknown cells with fewer
   scans: bounding which of the 8 samples can be inside an obstacle by their
   boxes (exact, since an outside box means an outside vertex), or a batched
   scan that does not need an index per cell (a per-obstacle regular layout
   instead of the ragged one).
2. `_covered` (4 searchsorted over 13-16k rectangles per batch) is 25 % of the
   convex path at 1600 pieces, and the prefix needs more batches as the pile
   grows.
3. `scripts/perf/diag/layout_t4.py` and `layout_cull_t4.py` patch
   `_Search.classify`, which the convex path no longer calls (it calls
   `classify_cells`); they were diagnostics of the old code.

### Risks

- `cost.axes` is a contract: the cost must be `combine(gx[col], gy[row])` for
  non-negative numbers and a `combine` that does not fall with either (floats
  round monotonically for sums and products of non-negative numbers). If it
  is not, `_AxisOrder` could miss cells the plain order tries first. Only
  `_PileCost` has it, and the by-axis test compares it with the plain path.
- `is_free` takes the near obstacles from boxes with the same strict
  comparisons as before, in Python floats (`float(x - centre)`): identical
  values, checked against all obstacles by a test.
- The batched sums rely on the stable sort giving the same merge for a row with
  padding as for the plain list, and on the cumulative sum being sequential per
  row (both tested against `_minkowski`, bit for bit).
