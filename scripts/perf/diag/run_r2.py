"""scripts/with_xvfb.sh python scripts/perf/diag/run_r2.py N [tag]  (env: R2_OUT, R2_CAP_S, PERF_GC, PERF_PROFILE)"""

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts" / "perf"))
import measure  # noqa: E402
import scaling_fixture as fixture  # noqa: E402

n = int(sys.argv[1])
tag = sys.argv[2] if len(sys.argv) > 2 else f"n{n}"
out_dir = Path(os.environ.get("R2_OUT", ROOT / "build/perf/diagR2"))
out_dir.mkdir(parents=True, exist_ok=True)
scene = out_dir / f"n{n}.dxf"
if not scene.exists():
    fixture.make_dxf(scene, n)
out = out_dir / f"{tag}.json"
out.unlink(missing_ok=True)
config = measure._fresh_config(out_dir, f"config-{tag}")
env = measure._env(
    {
        "PERF_OUT": str(out),
        "PERF_SCENE": str(scene),
        "PERF_N": str(n),
        "PERF_GUARD_PORT": os.environ.get("R2_PORT", "52421"),
        "PERF_GC": os.environ.get("PERF_GC", ""),
        **{
            k: v
            for k, v in os.environ.items()
            if k.startswith("PERF_")
            and k not in ("PERF_OUT", "PERF_SCENE", "PERF_N")
        },
        "PERF_PROFILE": os.environ.get("PERF_PROFILE", "0"),
    }
)
proc = subprocess.Popen(
    measure._app_cmd(config, ROOT / "scripts/perf/diag/ui_diag_r2.py"),
    cwd=ROOT,
    env=env,
    start_new_session=True,
    stdout=subprocess.PIPE,
    stderr=subprocess.STDOUT,
)
t = time.monotonic()
try:
    log, _ = proc.communicate(
        timeout=float(os.environ.get("R2_CAP_S", "1500"))
    )
except subprocess.TimeoutExpired:
    os.killpg(proc.pid, signal.SIGKILL)
    log, _ = proc.communicate()
    print("killed at cap")
(out_dir / f"{tag}.log").write_bytes(log)
shutil.rmtree(config, ignore_errors=True)
print(f"wall {time.monotonic() - t:.0f}s ->", out, out.exists())
