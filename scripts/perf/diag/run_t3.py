"""Launches ui_diag_t3.py once for N (serial, on the current display).

    scripts/with_xvfb.sh python scripts/perf/diag/run_t3.py N [--profile]

Env: T3_OUT (output dir, default build/perf/diagT3), T3_GUARD_PORT.
"""

import json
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


def main():
    n = int(sys.argv[1])
    profile = "--profile" in sys.argv
    sample = "--sample" in sys.argv
    yap = "--yappi" in sys.argv
    out_dir = Path(os.environ.get("T3_OUT", ROOT / "build/perf/diagT3"))
    out_dir.mkdir(parents=True, exist_ok=True)
    scene = out_dir / f"n{n}.dxf"
    if not scene.exists():
        fixture.make_dxf(scene, n)
    tag = f"n{n}{'-prof' if profile else ''}{'-samp' if sample else ''}{'-yappi' if yap else ''}"
    out = out_dir / f"{tag}.json"
    out.unlink(missing_ok=True)
    config = measure._fresh_config(out_dir, f"config-{tag}")
    env = measure._env(
        {
            "PERF_OUT": str(out),
            "PERF_SCENE": str(scene),
            "PERF_N": str(n),
            "PERF_PROF_DIR": str(out_dir),
            "PERF_PROFILE": "1" if profile else "0",
            "PERF_SAMPLE": "1" if sample else "0",
            "PERF_YAPPI": "1" if yap else "0",
            "PYTHONPATH": os.pathsep.join(filter(None, [os.environ.get("T3_PYLIB", ""), measure._env().get("PYTHONPATH", "")])),
            "PERF_GUARD_PORT": os.environ.get("T3_GUARD_PORT", "52317"),
        }
    )
    cap = float(os.environ.get("T3_CAP_S", "1500"))
    proc = subprocess.Popen(
        measure._app_cmd(config, ROOT / "scripts/perf/diag/ui_diag_t3.py"),
        cwd=ROOT, env=env, start_new_session=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    t = time.monotonic()
    try:
        log, _ = proc.communicate(timeout=cap)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        log, _ = proc.communicate()
        print("killed at cap")
    (out_dir / f"{tag}.log").write_bytes(log)
    shutil.rmtree(config, ignore_errors=True)
    print(f"wall {time.monotonic() - t:.0f}s ->", out)
    if out.exists():
        for k, v in json.loads(out.read_text())["actions"].items():
            print(k, round(v.get("settled_ms", -1)), v.get("error", ""))


main()
