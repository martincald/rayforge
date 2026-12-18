"""Launches scripts/perf/diag/diag_t1.py on the N-shape fixture (own
scratch dir, own guard port, so it can run beside other diagnoses).

    scripts/with_xvfb.sh python scripts/perf/diag/run_t1.py N [outdir] [profile 0/1] [base|nopanel|coalesce]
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
out = Path(sys.argv[2] if len(sys.argv) > 2 else f"/tmp/diag_t1_{n}")
profile = sys.argv[3] if len(sys.argv) > 3 else "1"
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
        "PERF_GUARD_PORT": os.environ.get("PERF_GUARD_PORT", "53871"),
        "PERF_ACTION_TIMEOUT_S": "300",
        "DIAG_DIR": str(out),
        "DIAG_PROFILE": profile,
        "DIAG_VARIANT": sys.argv[4] if len(sys.argv) > 4 else "base",
    }
)
proc = subprocess.run(
    measure._app_cmd(config, ROOT / "scripts" / "perf" / "diag" / "diag_t1.py"),
    cwd=ROOT, env=env, capture_output=True, timeout=1500, check=False,
)
(out / "log.txt").write_bytes(proc.stdout + proc.stderr)
print("rc", proc.returncode, "log", out / "log.txt")
