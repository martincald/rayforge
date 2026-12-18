"""Launches scripts/perf/diag/diag_t4.py (pipeline + auto-layout
diagnosis) on the N-shape fixture, own scratch dir and guard port.

    XDG_STATE_HOME=/some/private/dir PERF_GUARD_PORT=<free port> \
      [DIAG_CPROFILE=1] [DIAG_FASTFANOUT=1] \
      dbus-run-session -- scripts/with_xvfb.sh pixi run python \
      scripts/perf/diag/run_t4.py N [outdir] [actions]

The private session bus (dbus-run-session) and state dir are required when
another SwiftCut is running: otherwise the app exits with "No window created
(another instance is likely running)" and rc 0. Results: outdir/diag.json,
outdir/result.json, layout_args_<pieces>.pkl (the arguments of an Auto
Layout `arrange`, for layout_t4.py / layout_proto_t4.py / layout_cull_t4.py;
produced by running the `auto_layout` action).

actions: comma list of ui_scaling actions to run (default
job_ready_recalculate,job_ready_after_edit,ruida_encode,auto_layout).
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts" / "perf"))
import measure  # noqa: E402
import scaling_fixture as fixture  # noqa: E402

n = int(sys.argv[1])
out = Path(sys.argv[2] if len(sys.argv) > 2 else f"/tmp/diag_t4_{n}")
actions = (
    sys.argv[3]
    if len(sys.argv) > 3
    else "job_ready_recalculate,job_ready_after_edit,ruida_encode,auto_layout"
)
out.mkdir(parents=True, exist_ok=True)
scene = out / f"n{n}.dxf"
if not scene.exists():
    fixture.make_dxf(scene, n)
config = measure._fresh_config(out, "config")
env = measure._env(
    {
        "PERF_OUT": str(out / "result.json"),
        "PERF_SCENE": str(scene),
        "PERF_N": str(n),
        "PERF_GUARD_PORT": os.environ.get("PERF_GUARD_PORT", "53911"),
        "PERF_ACTION_TIMEOUT_S": os.environ.get("PERF_ACTION_TIMEOUT_S", "240"),
        "PERF_ACTIONS": actions,
        "DIAG_DIR": str(out),
    }
)
proc = subprocess.run(
    measure._app_cmd(config, ROOT / "scripts" / "perf" / "diag" / "diag_t4.py"),
    cwd=ROOT, env=env, capture_output=True, timeout=2400, check=False,
)
(out / "log.txt").write_bytes(proc.stdout + proc.stderr)
print("rc", proc.returncode, "log", out / "log.txt")
