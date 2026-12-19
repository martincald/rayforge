# Monkey test

A seeded random driver over the real app: it launches SwiftCut on a private
headless display (Xvfb) with private config and XDG directories, then drives
it from a `--uiscript` with thousands of random actions. Nothing is mocked
except the laser: with `--sim` the machine is a Ruida simulator on UDP.

A finding is any of: a Python exception, a Gtk/GLib/Adwaita CRITICAL or
WARNING, an assertion, a log line "Unhandled exception", a use of GTK off the
main thread (`SWIFTCUT_DEBUG_THREADS`, on by default here), a step that takes
over 10 s (the main loop did not run), a process that exits, or memory over
`MONKEY_MAX_RSS_MB` (default 40000).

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
| `--only a,b` | only these actions (`import_good,undo_spam,wait`, ...) |
| `--corrupt REL:KIND` | damage a config file first (see `startup_sweep`) |
| `--no-threads` | turn the off-main-thread GTK guard off |
| `--max-minutes N` | wall-clock limit per seed (default 30) |
| `--out DIR` | where the runs go |

Keep to at most 3 seeds in parallel: each app takes up to several GB.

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
