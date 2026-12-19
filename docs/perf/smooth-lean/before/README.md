# Before oracles (old code: fix/ui-polish ec97040a3 + harness only, 2dbd05a34)

- `mem2-before-300.json`, `mem2-before-3000.json`: `PERF_MEMORY=1
  PERF_ACTIONS=zoom_sweep,file_new` (fresh start RSS in the run record).
- `mem-before-10000-oom.*`: the same at N=10000 was OOM-killed by a
  28 GB cgroup cap during the zoom sweep (earlier sweep without the
  shape-centred stops).
- `hash-control.json`: the full default sequence at N=100 and 300 with
  the new harness: `ruida_encode` rd_sha256 identical to
  `docs/perf/many-shapes-baseline.json` at both.
- `ui_gtk-per-file.tsv`: every tests/ui_gtk file run alone on its own
  Xvfb (exit, seconds, file, pytest summary): 132 files, all green.
- `../shots-before/n300`, `n3000`: the six standard scenes, logical and
  `_2x` device pixels; two runs of the old code are pixel-identical.
