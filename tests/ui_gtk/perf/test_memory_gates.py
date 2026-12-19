"""
Hard memory gates for the 8 GB Mac (smooth-and-lean, P1-F).

Each test runs scripts/perf/scaling.py at one size with the memory
actions (zoom_sweep: fit to the deepest zoom and back; file_new: File >
New after it) inside a systemd memory scope a little above its gate,
swap off, so a run that would go past the gate is killed rather than
let the machine swap: a kill fails the gate.

Gates, per number of shapes:
- zoom_sweep peak resident set (main process or the whole process
  tree, whichever is larger): under 1000 MB at 300, 1500 at 3000 and
  2500 at 10000;
- File > New: the resident set 3 s after it within 10 % of the fresh
  start's, at 300 and 3000;
- import and File > New four times at 3000 (new_cycles): the resident
  set and glibc's heap in use after the last New within a few MB of
  after the first (what each document leaves behind adds up);
- Auto Layout at 3000: the peak of the app and its worker processes
  under 1500 MB.

The File > New and document-to-document gates are not met yet (see
SMOOTH_AND_LEAN_REPORT.md: allocator fragmentation and a native leak in
raygeo 1.x). Their tests fail hard only past a ceiling just above what
was measured when they were written, so that a regression is caught;
between the ceiling and the owner's gate they report the miss, with the
number, as an expected failure (XFAIL), and they pass once the gate is
met. With SWIFTCUT_OWNER_GATES=1 a miss of the owner's gate fails
instead (the release check: a green development run is not a met gate).

They need a display (run them under scripts/with_xvfb.sh, one file at
a time, like the other UI tests) and take minutes; pixi run test leaves
tests/ui_gtk out.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCALING = ROOT / "scripts" / "perf" / "scaling.py"

#: Shapes: (zoom_sweep peak gate in MB, File > New gate or None).
GATES = {
    300: (1000, 1.10),
    3000: (1500, 1.10),
    10000: (2500, None),
}
#: File > New against the fresh start: a regression past these fails.
#: Measured on fix/smooth-and-lean (P1-N): 1.32 x at 300, 1.83 x at 3000.
NEW_RATIO_CEILING = {300: 1.45, 3000: 2.0}

#: SWIFTCUT_OWNER_GATES=1: the owner's gates fail when missed, no XFAIL.
OWNER_GATES = os.environ.get("SWIFTCUT_OWNER_GATES") == "1"


def _owner_gate_missed(message: str) -> None:
    if OWNER_GATES:
        pytest.fail(message)
    pytest.xfail(message)


#: The scope's limit over the zoom gate: room to see a miss by how much,
#: not to swap.
CAP_FACTOR = 1.2
#: Guard ports of their own, away from the monkey's (52000 + seed) and
#: the bench's default ($MEMORY_GATES_PORT moves them, for two runs at
#: once).
_PORT = int(os.environ.get("MEMORY_GATES_PORT", "52731"))
GUARD_PORT = {300: _PORT, 3000: _PORT + 1, 10000: _PORT + 2}

# Runs in the scope around the bench: when it ends, for any reason (an
# OOM kill of the app too, with OOMPolicy=continue), writes the scope's
# memory.peak and memory.events before the scope is gone.
SCOPE_WRAPPER = r"""
"$@"; rc=$?
cg=/sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup)
{ echo "peak $(cat "$cg/memory.peak")"; cat "$cg/memory.events"; } \
    > "$SCOPE_FILE"
exit $rc
"""

pytestmark = [
    pytest.mark.ui,
    pytest.mark.skipif(
        sys.platform != "linux" or shutil.which("systemd-run") is None,
        reason="needs a systemd user session (memory scopes)",
    ),
]


def _run(n, tmp_path, actions="zoom_sweep,file_new", port=None):
    gate_mb = GATES[n][0]
    cap_mb = int(gate_mb * CAP_FACTOR)
    out = tmp_path / f"scaling-{n}.json"
    env = dict(os.environ)
    env.update(
        {
            # A second app on the session bus would find the first and
            # exit ("No window created").
            "DBUS_SESSION_BUS_ADDRESS": "disabled:",
            "PERF_GUARD_PORT": str(port or GUARD_PORT[n]),
            "PERF_MEMORY": "1",
            "PERF_ACTIONS": actions,
            "PERF_SCALING_N": str(n),
            "PERF_SCALING_OUT": str(out),
        }
    )
    scope_file = tmp_path / f"scope-{n}.txt"
    env["SCOPE_FILE"] = str(scope_file)
    props = [f"MemoryMax={cap_mb}M", "MemorySwapMax=0", "OOMPolicy=continue"]
    cmd = [
        *("systemd-run", "--user", "--scope", "-q"),
        *(arg for prop in props for arg in ("-p", prop)),
        *("sh", "-c", SCOPE_WRAPPER, "sh", sys.executable, str(SCALING)),
    ]
    proc = subprocess.run(
        cmd,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=3600,
        check=False,
    )
    tail = (proc.stdout + proc.stderr)[-3000:]
    scope = _read_scope(scope_file)
    run = None
    if out.exists():
        run = json.loads(out.read_text())["by_n"][str(n)]["runs"][0]
    doing = (run or {}).get("in_progress", {}).get("action", "?")
    if scope.get("oom_kill"):
        pytest.fail(
            f"N={n}: killed by the memory scope during {doing} "
            f"(MemoryMax={cap_mb} MB, gate {gate_mb} MB; scope peak "
            f"{scope.get('peak', 0) >> 20} MB, {scope['oom_kill']} OOM "
            f"kill(s)): the app went past {cap_mb} MB.\n{tail}"
        )
    if run is None or run.get("in_progress"):
        pytest.fail(
            f"N={n}: no result, or {doing} never finished, without an "
            f"OOM kill (exit {proc.returncode}; scope peak "
            f"{scope.get('peak', 0) >> 20} MB).\n{tail}"
        )
    assert proc.returncode == 0, tail
    return run


def _read_scope(path):
    fields = {}
    if path.exists():
        for line in path.read_text().splitlines():
            key, _, value = line.partition(" ")
            if value.strip().isdigit():
                fields[key] = int(value)
    return fields


@pytest.mark.parametrize("n", sorted(GATES))
def test_memory_gates(n, tmp_path):
    run = _run(n, tmp_path)
    actions = run["actions"]
    gate_mb, new_ratio = GATES[n]
    zoom = actions["zoom_sweep"]
    peak = max(zoom["rss_peak_mb"], zoom.get("rss_tree_peak_mb") or 0)
    misses = []
    if peak >= gate_mb:
        misses.append(
            f"zoom_sweep peak {peak:.0f} MB, gate {gate_mb} MB "
            f"(main {zoom['rss_peak_mb']:.0f}, "
            f"tree {zoom.get('rss_tree_peak_mb') or 0:.0f})"
        )
    if new_ratio is not None:
        new = actions["file_new"]
        after, fresh = new["rss_mb_after_new"], new["fresh_rss_mb"]
        ratio = after / fresh
        text = (
            f"after File > New {after:.0f} MB, fresh {fresh:.0f} MB: "
            f"{ratio:.2f} x, gate {new_ratio:.2f} x"
        )
        if ratio > NEW_RATIO_CEILING[n]:
            misses.append(f"{text}, past the ceiling {NEW_RATIO_CEILING[n]}")
        elif ratio > new_ratio and not misses:
            _owner_gate_missed(f"N={n}: owner's gate missed: {text}")
    assert not misses, f"N={n}: " + "; ".join(misses)


#: new_cycles: growth from after the first New to after the fourth,
#: in MB, of the resident set and of glibc's heap in use.
CYCLES_GROWTH_MB = {"rss": 12, "in_use": 4}
#: A regression past these fails. Measured (P1-N): +48 MB resident,
#: +22.9 MB in use (raygeo 1.x clean_polygon leaks its Clipper path).
CYCLES_CEILING_MB = {"rss": 72, "in_use": 32}


def test_no_growth_from_document_to_document(tmp_path):
    run = _run(3000, tmp_path, actions="new_cycles", port=_PORT + 3)
    cycles = run["actions"]["new_cycles"]
    misses, over_ceiling = [], []
    in_use = cycles["in_use_growth_mb"]
    measured = {"rss": cycles["growth_mb"], "in_use": in_use}
    texts = {
        "rss": f"resident set after each New {cycles['rss_mb_after_new']} "
        f"MB: +{cycles['growth_mb']:.0f} MB",
        "in_use": "glibc heap in use after each New "
        f"{[round(v, 1) for v in cycles['glibc_in_use_mb_after_new']]}"
        f" MB: +{(in_use or 0):.1f} MB",
    }
    for key, value in measured.items():
        if value is None:
            continue
        if value > CYCLES_CEILING_MB[key]:
            over_ceiling.append(
                f"{texts[key]}, past the ceiling {CYCLES_CEILING_MB[key]} MB"
            )
        elif value > CYCLES_GROWTH_MB[key]:
            misses.append(f"{texts[key]}, gate {CYCLES_GROWTH_MB[key]} MB")
    head = "3000 shapes, 4 x import and New: "
    assert not over_ceiling, head + "; ".join(over_ceiling)
    if misses:
        _owner_gate_missed(head + "owner's gate missed: " + "; ".join(misses))


def test_auto_layout_tree_peak(tmp_path):
    """Auto Layout on 3000 shapes: the app and its worker processes
    under the 1500 MB gate (P1-L: 1564 MB with one worker per core)."""
    run = _run(3000, tmp_path, actions="auto_layout", port=_PORT + 4)
    layout = run["actions"]["auto_layout"]
    assert "cancelled_at_s" not in layout, layout
    peak = max(layout["rss_peak_mb"], layout.get("rss_tree_peak_mb") or 0)
    assert peak < GATES[3000][0], (
        f"auto_layout at 3000: tree peak {peak:.0f} MB, gate "
        f"{GATES[3000][0]} MB"
    )
