# Status (2026-12-17)

**Done:** workspace, tests, benchmark baseline, macOS guards, setup
report (`SERVER_SETUP_REPORT.md`, `docs/PERF_AUDIT_SERVER.md`), GitHub
Actions Mac build (E), faster tests (parallel by default, 281 s to 61 s)
and faster bench (1824 s to 827 s; open points in the report).

**Blocked:** nothing.

**Upstream ports (branch `feat/upstream-ports`): done**, see
`UPSTREAM_PORT_REPORT.md`: Illustrator `.ai` import and 11 ports
committed, ruida-pa decode tests, 1 s USB reconnect; path clean-up
deferred. Waiting on the owner: approve the two protected-path fixes
(dead Tab Power / Bidirectional Scan Offset controls; hidden layers
still cut), and a real `.ai` file test on a lab Mac.
