# Agent reference: commands, timings, traps

Details behind [CLAUDE.md](../../CLAUDE.md), which holds the rules. Times are
from this Linux server (24 threads, 91 GB, AlmaLinux x86_64), the primary
development machine. It is shared with other sessions, so they vary.

`pixi` is `~/.pixi/bin/pixi`. Add that folder at the **end** of PATH: it also
holds an Xvfb that `desk` cannot use. A new worktree needs `pixi install
--locked` once (seconds, from the cache).

## Tests

| What | Command | Time |
|---|---|---|
| One file or folder | `pixi run test -n 0 tests/test_single_sites.py` | seconds |
| Whole backend suite, parallel | `pixi run test --dist worksteal` | about 90 s |
| The same without work stealing | `pixi run test` | 3 to 6 min |
| Whole backend suite, serial | `pixi run test -n 0` | not timed lately; expect 10 min or more |
| One UI file | `DBUS_SESSION_BUS_ADDRESS=disabled: scripts/with_xvfb.sh pixi run uitest <file> -m "ui or not ui"` | seconds |
| Memory gates | `DBUS_SESSION_BUS_ADDRESS=disabled: scripts/with_xvfb.sh pixi run uitest tests/ui_gtk/perf/test_memory_gates.py -m "ui or not ui" -n 0 -rxX` | alone, nothing beside it |

- Parallel means pytest-xdist with `-n auto`: one worker per core, at most one
  per 3 GB of RAM and at most 12 (`conftest.py`). With `--dist worksteal`
  idle workers take over waiting tests. Without it, one worker is left with the
  30 slow tests of `test_keyed_signal.py` at the end: slow, not hung.
- Expected at 0.4.0: 7,896 passed, 12 skipped, 5 xfailed, 0 failed. On Windows
  one timing failure (MOT-14) was accepted; it has not been checked since.
- UI files run one per process, up to 6 at a time. All of `tests/ui_gtk` in one
  process hangs in `test_select_menu.py`. Without `-m "ui or not ui"` the 570
  tests there that lack the `ui` mark are skipped by both tasks.
- `with_xvfb.sh` needs `pixi global install xorg-xvfb-server` once.
- The memory gates record three owner targets as XFAIL (File > New at 300 and
  3000, growth between documents). `SWIFTCUT_OWNER_GATES=1` makes them fail.

## Lint and format

- `pixi run lint` (alias `lint-check`) reads only: ruff format --check, ruff
  check, flake8, pyflakes, pyright. It is red on 0.4.0 and stops at the first
  tool that fails (85 files not formatted), so it never reaches the others.
- Findings on 0.4.0, one tool at a time: ruff-check 193, flake-check 26,
  pyflakes-check 6, pyright-check 759. Fix the ones your change adds, on the
  files you touched, and leave the old ones.
- These tasks run `format` first and rewrite the tree, protected paths
  included: `lint-fix`, `format`, `ruff`, `flake`, `pyflakes`, `pyright`. Don't
  run them on a tree with other work in it.
- One tool, read-only: the `*-check` tasks for the whole tree, or `pixi run
  python -m ruff check <files>` (also `flake8`, `pyright`) for your own files.
- `pixi run lint-imports` checks the package layers (docs/architecture.md).
- Translations: `pixi run print-untranslated list` lists languages with
  untranslated strings, `pixi run print-untranslated <lang>` prints them.

## Job bytes against the baseline

    DBUS_SESSION_BUS_ADDRESS=disabled: PERF_GUARD_PORT=52871 \
    PERF_SCALING_N=100,300 PERF_SCALING_OUT=/tmp/scaling.json \
    scripts/with_xvfb.sh pixi run python scripts/perf/scaling.py

Compare `rd_sha256` with docs/perf/many-shapes-baseline.json. About 100 s for
N=100, 220 s for N=3000; use 100,300,1000,3000 for a final check.

- Always set `PERF_SCALING_OUT`: the default is the baseline file itself.
- Run the default action sequence. With `PERF_ACTIONS=ruida_encode` alone the
  job is a different one, and so is its hash.
- `PERF_ACTIONS=undo_job_bytes` and `forward_job_bytes` check undo, redo and
  bulk edits; run the second on the old code and the new.

## Bench

- `pixi run bench`: everything, about 14 min. It makes its own displays; the
  60 s idle windows and the 10 min soak run beside the timed steps.
- `pixi run bench --no-soak`: about 10 to 12 min.
- `scripts/with_xvfb.sh pixi run bench --serial`: one run at a time, about 30
  min, the way docs/PERF_AUDIT_SERVER.md was made. Use it when a number looks
  wrong, and for auto-layout and the p95 tails, which drift in parallel runs.
- `python scripts/perf/compare.py ref.json run.json` lists the metrics outside
  the reference's spread. Compare a parallel run with
  docs/perf/server-parallel-final.json, not with the serial baseline.
- Many shapes: `scripts/perf/scaling.py` (above); `PERF_MEMORY=1` adds the zoom
  sweep and File > New. Results: docs/perf/, choices: docs/perf/decisions.md.

## The real app on a virtual desktop

`desk` gives each agent its own screen. Name it and stop only your own; other
sessions have theirs open.

    desk -n mine start 1600x1000
    eval "$(desk -n mine env)"
    export GDK_BACKEND=x11 GDK_DISABLE=egl,vulkan GSK_RENDERER=cairo
    export DBUS_SESSION_BUS_ADDRESS=disabled: PERF_GUARD_PORT=52872
    export XDG_STATE_HOME=/tmp/mine/state XDG_CACHE_HOME=/tmp/mine/cache
    desk -n mine run pixi run scripts/with_gdk.sh python \
        scripts/perf/launch.py --config /tmp/mine/config
    desk -n mine shot shot.png       # also click, type, key, record
    desk -n mine stop

- Each running app needs its own `PERF_GUARD_PORT`; on a used port a second
  instance exits without a message.
- Rendering here is software Cairo. GPU, HiDPI, the macOS menu bar and the
  native file chooser are NEEDS-OWNER.
- For a machine, use the simulator
  (`tests/machine/driver/ruida/simulator_app.py`, UDP on 127.0.0.1). The
  scripts in docs/usb-spike/ talk to real hardware: the owner runs those.
- Standard screenshots: `pixi run screenshot`.

## Monkey test

scripts/monkey/README.md has the options, the saved seeds and how to replay a
run. A smoke run:

    export MONKEY_PYTHON=$PWD/.pixi/envs/default/bin/python
    pixi run python scripts/monkey/run --seed 7 --steps 600 --sim \
        --memory-max 4G --out /tmp/monkey

At most 3 seeds at a time: each app can take several GB.

## Mac packages and releases

- Only GitHub Actions builds them: `.github/workflows/release-pkg.yml`, on a
  pushed `v*` tag or by hand (`gh workflow run release-pkg.yml -R
  martincald/rayforge --ref <branch>`, a dry run). The task has to ask for
  either one. `build-mac.yml` is manual only.
- `pixi run release`, `build-mac` and `build-pkg` stop with an error on Linux.
- A published tag never moves. The next fix is the next version.
- The release line is `fix/ruida-driver`; `main` is not SwiftCut. Steps and
  history: RELEASE_0.4.0_REPORT.md.
- USB link, GPU, the .app and the PKG install are NEEDS-OWNER on a lab Mac.

## Windows

pixi does not solve win-64; use a separate win-64 environment (conda-forge
pyvips). Start: `run.bat app` (console) or `run.bat app-gui`. Build:
`run.bat build`, which makes dist/SwiftCut/SwiftCut.exe.

## Raygeo (Rust/PyO3 geometry library)

Inherited rule: we own Raygeo, so when the root cause of an issue is in Raygeo,
fix it there instead of building a workaround. Source:
https://github.com/barebaric/raygeo. In practice SwiftCut pins raygeo 1.38.3,
and moving the pin is an open owner decision (below), so describe the Raygeo fix
in the report.

`scripts/pixi-raygeo.sh` wraps any pixi command to use a local checkout. The
real `pixi.toml` and `pixi.lock` are not permanently modified.

    ln -s /path/to/raygeo external/raygeo   # once; external/ is gitignored
    scripts/pixi-raygeo.sh run test         # or run swiftcut, shell
    scripts/rebuild-raygeo.sh               # after editing raygeo's source

Plain `pixi run` uses the PyPI version again.

## Open owner decisions

Don't settle these in a task that does not name them. A proposal is welcome. This
is a summary made on 2026-12-21; the reports are the record, so an item that is
missing here is not free to change.

| Item | Where |
|---|---|
| Hidden layers are still cut (F-03). `test_hidden_layer_is_still_in_the_job_until_owner_approves_exclusion` pins today's behaviour; the fix is in intent_builder (protected) | docs/release/REVIEW-0.1.1.md |
| Tab Power and Bidirectional Scan Offset controls reach nothing; the fix is in intent_builder (protected) | UPSTREAM_PORT_REPORT.md, Deferred 1 |
| A job past the bed edge only warns (PT-03) | UI_POLISH_REPORT.md |
| Newer raygeo version (also the known native memory leak) | SMOOTH_AND_LEAN_REPORT.md, UPSTREAM_PORT_REPORT.md |
| Groups column: collapsed or lazy member rows | PERF_MANY_SHAPES_REPORT.md, Deferred 6 |
| Move the head to a clicked point or typed X/Y; frame at 0 % power | UPSTREAM_PORT_REPORT.md, Deferred 5 and 6 |
| Units on the X/Y readout; Frame / Go Scale and "Move Layer Above/Below" wording; author credit in the tour | UI_POLISH_REPORT.md |
