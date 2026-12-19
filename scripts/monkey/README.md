# Monkey test

A seeded random driver over the real app: it launches SwiftCut on a private
headless display (Xvfb) with private config and XDG directories, then drives
it from a `--uiscript` with thousands of random actions. Nothing is mocked
except the laser: with `--sim` the machine is a Ruida simulator on UDP.

A finding is any of: a Python exception, a Gtk/GLib/Adwaita CRITICAL or
WARNING, an assertion, a log line "Unhandled exception", a use of GTK off the
main thread (`SWIFTCUT_DEBUG_THREADS`, on by default here), a step that takes
over 10 s (the main loop did not run), a process that exits, memory over
`MONKEY_MAX_RSS_MB` (default 3500: the 8 GB Mac), or, with `--memory-max`,
an OOM kill by the seed's memory scope.

## Run it

Always through pixi, so the app's Python runs:

    export PIXI_NO_TELEMETRY=1 MONKEY_PYTHON=$PWD/.pixi/envs/default/bin/python
    pixi run python scripts/monkey/run --seed 7 --steps 3000 --sim
    pixi run python scripts/monkey/run --seeds 11-15 --steps 4000 --jobs 3 --sim

Useful options:

| option | meaning |
| --- | --- |
| `--sim` | the machine is a Ruida simulator (real driver, UDP) |
| `--quit` | end with quit-while-working instead of a clean settle |
| `--memory-max 4G` | each seed in a systemd user scope, `MemoryMax=4G`, no swap: an OOM kill is a finding |
| `--profile zoom` | zoom-heavy: deepest zoom and pans, imports of 300-3000 shapes, big groups ungrouped, documents up to 3000 shapes |
| `--only a,b` | only these actions (`import_good,undo_spam,wait`, ...) |
| `--corrupt REL:KIND` | damage a config file first (see `startup_sweep`) |
| `--no-threads` | turn the off-main-thread GTK guard off |
| `--max-minutes N` | wall-clock limit per seed (default 120) |
| `--out DIR` | where the runs go |

Keep to at most 3 seeds in parallel: each app takes up to several GB.

## Memory: the 8 GB Mac

`--memory-max 4G` runs each seed in
`systemd-run --user --scope -p MemoryMax=4G -p MemorySwapMax=0
-p OOMPolicy=continue` (the app, its workers and Xvfb). When the app
ends, for any reason, a wrapper inside the scope writes the scope's
`memory.max`, `memory.peak` and `memory.events` to `scope-memory.txt`;
`result.json` has them under `scope` (`memory_peak_mb`, `oom_kill`), and
an `oom_kill` above 0 is an `oom-kill` finding. The watchdog's own limit,
`MONKEY_MAX_RSS_MB` (3500), comes first when the main process alone
grows: a `memory` finding with `memory-diagnosis.txt` and stacks.

## Saved seeds

Seeds that found something, kept as regression runs. Replay one with
the same options (`replay <out>` does it from a run's `result.json`).

| seeds | what they found | options |
| --- | --- | --- |
| 1, 3, 4, 5 | RecursionError in the view render queue (PT-02) | defaults |
| 11-15 | memory growth to OOM at 66-83 GB (11, 13, 15): removed shapes and New/Open kept artifacts and views | defaults |
| 31-34 | quit during work | `--quit --steps 600` |
| 41-45 | ops-cache eviction loop (41); ungroup into hundreds of pieces hangs (44, step 1589); OOM at 33 GB (44) and the memory cap (45) | defaults |

Zoom-heavy seeds (`--profile zoom`): **61-65**. The profile weighs
`zoom_deep` (to the deepest zoom on a shape, then pans), `zoom_pan`,
`import_bulk` and `ungroup_big` up, and lets a document grow to 4000
shapes (`MONKEY_MAX_ITEMS`) before it is cleared. `import_bulk` imports
the many-shapes bench's DXF (300, 1000 or 3000 shapes), answers "Larger
Than the Bed" with Scale to fit, and waits until the shapes are in the
document. `ungroup_big` selects up to 500 items and runs the user's
actions: Group then Ungroup, Combine (one shape of many paths), or
Ungroup (which splits such a shape into hundreds of pieces, what seed 44
hung in). Outside the profile the three new actions have weight 0, so
the saved seeds choose the same actions as before they were added.

The final campaign, at least 50,000 steps under 4 GB, three seeds at a
time (3000 steps each for 14 seeds, 600 for the quit seeds, 2500 for
the zoom seeds):

    export PIXI_NO_TELEMETRY=1 MONKEY_PYTHON=$PWD/.pixi/envs/default/bin/python
    pixi run python scripts/monkey/run --memory-max 4G --jobs 3 \
        --seeds 1,3,4,5,11-15,41-45 --steps 3000 --max-minutes 240 --out /tmp/monkey-final
    pixi run python scripts/monkey/run --memory-max 4G --jobs 3 --quit \
        --seeds 31-34 --steps 600 --out /tmp/monkey-final
    pixi run python scripts/monkey/run --memory-max 4G --jobs 3 --profile zoom \
        --seeds 61-65 --steps 2500 --max-minutes 240 --out /tmp/monkey-final

That is 14 x 3000 + 4 x 600 + 5 x 2500 = 56,900 steps. Afterwards,
every `result.json` has `scope.oom_kill == 0` and its `memory_peak_mb`
is the seed's high-water mark under the cap:

    jq -r '[.seed, .steps, .status, .scope.memory_peak_mb, .scope.oom_kill,
        (.findings | length)] | @tsv' /tmp/monkey-final/*/result.json

## What a run leaves

`<out>/seed<N>-<time>/`

* `result.json` seed, steps done, hours, status, options and the findings
* `last50.jsonl` the last 50 actions of the run
* `actions.jsonl` every action, with RSS, artifact-store size, orphan count
* `app.log` the app's whole output; findings point to the step marker in it
* `hang-stacks.txt` Python stacks of every thread when a step hung
* `growth-stacks.txt` stacks when the process grew 800 MB in a second
* `memory-diagnosis.txt` what holds memory, once, past `MONKEY_DIAG_MB`
* `crash-stacks.txt` faulthandler output after a native crash

## Replay

The actions come from `Random(f"{seed}:{step}")`, so the same seed with the
same options does the same things in the same order:

    pixi run python scripts/monkey/replay <out>/seed11-203803

(`--steps N` stops early.) Async work makes a replay approximate, not exact:
a hang or leak usually comes back, a one-in-a-thousand race may not. Native
crashes: add `--gdb $(pixi exec -s gdb which gdb)` to `run` to get every
thread's backtrace.

## The other tools

* `hostile.py` writes about 300 hostile files (truncated, empty, huge,
  wrong extension, nested, bombs) for every importer; the `import_hostile`
  action uses them and `tests/image/test_hostile_inputs.py` runs them
  (`HOSTILE_FULL=1 pytest -n 0 tests/image/test_hostile_inputs.py` for all).
* `startup_sweep` starts the app on config trees with one file damaged
  (config, machine, dialect, recipe, material; six kinds of damage) and
  reports the ones that do not come up.
* `pool.py` the good files the random imports use.

Dialogs: the harness never closes a GTK file chooser younger than 2 s
(closing it while it is still opening crashes GTK itself, not the app).
