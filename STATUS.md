# Status (2026-12-19)

**Done:** workspace, tests, benchmark baseline, macOS guards, setup
report (`SERVER_SETUP_REPORT.md`, `docs/PERF_AUDIT_SERVER.md`), GitHub
Actions Mac build (E), faster tests (parallel by default, 281 s to 61 s)
and faster bench (1824 s to 827 s; open points in the report).

**Blocked:** the 0.4.0 build. GitHub has switched off workflows on the
fork; only the owner can turn them back on (Actions tab). Then the steps
in `RELEASE_0.4.0_REPORT.md`.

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

**Smooth and lean (branch `fix/smooth-and-lean`): done, with misses**, see
`SMOOTH_AND_LEAN_REPORT.md`. Peak RSS in the bench: 465 MB at 300 shapes at
max zoom, 738 MB at 3000, 1450 MB at 10000 (before: 2.6 GB, 12.9 GB, OOM).
Group/ungroup/delete/redo under 100/250 ms at 1000/3000; drag at 3000 5-7x
faster; job bytes identical to the baseline; canvas stills identical; crash
recovery added; the five small bugs fixed. Missed, with numbers in the
report: File > New back to a fresh start (1.25x/1.83x), the monkey under
4 GB (33,024 steps on d4eed39ad, short of 50,000; 0 OOM kills, but memory
creeps to 2.4-3.5 GB in long sessions and stays near its peak; 10-30 s hangs
in the asset browser and the pipeline's stock rebuild, code from before this
branch), undo delete, array and Add Tabs stalls, nudge and rubber-band frame ratios,
open .ryp 542 ms; File > New became slower (109-248 ms). Reviewed by Codex,
Astra and a fresh Fable agent ("Astra vs Fable" section). Final code head
8d99cbfa4; nothing pushed. Nothing ran on a
Mac: the Mac checks are listed in order at the end of the report.

**Release 0.4.0: pushed and versioned, not built**, see
`RELEASE_0.4.0_REPORT.md`. `fix/ruida-driver` was fast-forwarded to the
smooth-and-lean head and pushed with the five work branches; VERSION 0.4.0
and its CHANGELOG entry are `c71cfa323`, one docs commit below the head;
the head is tagged `v0.4.0` on this server only. `release-pkg.yml` is now the one tag-triggered Mac build (tests, PKG,
bundle check, install check, artifacts); the other workflows skip `v*` tags.
No build ran: GitHub refuses runs on this fork until the owner re-enables
workflows. Then: a dry run on the branch, push the tag, check the
artifacts, the first five Mac checks on a lab Mac, then Tech.
