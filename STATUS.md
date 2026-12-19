# Status (2026-12-18)

**Done:** workspace, tests, benchmark baseline, macOS guards, setup
report (`SERVER_SETUP_REPORT.md`, `docs/PERF_AUDIT_SERVER.md`), GitHub
Actions Mac build (E), faster tests (parallel by default, 281 s to 61 s)
and faster bench (1824 s to 827 s; open points in the report).

**Blocked:** nothing.

**Reviews:** a Codex adversarial review ran on the atomic saves, the
Ruida USB retry and the bench scheduler; most findings are fixed, the rest
is listed under "Codex review" in `UPSTREAM_PORT_REPORT.md`.
Full suite at the end: 7286 passed, 0 failed.

**Bench caveat:** parallel mode still runs a few drifting metrics
(auto-layout, some shape p95 values) in parallel by default; use
`--serial` for those. `--no-soak` wall time is not re-measured.

**Upstream ports (branch `feat/upstream-ports`): done**, see
`UPSTREAM_PORT_REPORT.md`: Illustrator `.ai` import and 11 ports
committed, ruida-pa decode tests, 1 s USB reconnect; path clean-up
deferred. Waiting on the owner: approve the two protected-path fixes
(dead Tab Power / Bidirectional Scan Offset controls; hidden layers
still cut), and a real `.ai` file test on a lab Mac.

**Many-shapes performance (branch `perf/many-shapes`): done**, see
`PERF_MANY_SHAPES_REPORT.md` and `docs/perf/decisions.md`. At 3000 shapes
nudge 91 s to 1.8 s, layer hide/show 60 s to 1.7 s, import 84 s to 11 s
(10000: 39 s); job bytes identical at N=100..3000; peak RSS +2 %; full
suite 7449 passed. Not met: auto-layout (53 s at 3000), drag/rubber-band
frame p95 (needs the owner's cached-bitmap proxy decision), stalls of
import, delete, undo/redo delete, load .ryp, array, group (deferred list
in the report). Waiting on the owner: lab-Mac checks listed in the report.

**UI polish round (branch `fix/ui-polish`): done**, see `UI_POLISH_REPORT.md`.
Layer-move redesign (chip row in Item Properties), a 12-session Astra
playtest on `desk` (Xvfb + openbox, software Cairo; Windows not used) with
about 40 findings triaged, import dialog/alerts now parented to the main
window (full-screen import not reproducible on Linux, Mac steps in the
report), and a reliability pass (seeded monkey test, ~305 hostile files,
damaged config files, memory growth fixes, safety-net exception handler;
about 35,000 monkey steps). Full suite on the merged head: 7604 passed,
0 failed. Open: ghost selection frame after File > New, tour card over
dialogs, no autosave (proposed, 1 d), memory still high with 75+ shapes at
max zoom, ungroup into hundreds of pieces freezes. Waiting on the owner:
lab-Mac checks in the report, and the owner decisions listed there.
