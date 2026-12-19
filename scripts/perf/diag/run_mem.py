"""Launches ui_diag_mem.py once for N (on the current display).

    scripts/with_xvfb.sh python scripts/perf/diag/run_mem.py N

Env: MEMDIAG_PHASES (see ui_diag_mem.py), MEMDIAG_TRACEMALLOC=1,
MEMDIAG_SCRIPT (another uiscript of this directory, such as
ui_diag_imports.py),
MEMDIAG_OUT (output dir, default build/perf/diagmem), MEMDIAG_TAG,
PERF_GUARD_PORT. Run it inside a memory cap (systemd-run --scope -p
MemoryMax=...) with DBUS_SESSION_BUS_ADDRESS=disabled:.
"""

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
    out_dir = Path(os.environ.get("MEMDIAG_OUT", ROOT / "build/perf/diagmem"))
    out_dir.mkdir(parents=True, exist_ok=True)
    scene = out_dir / f"n{n}.dxf"
    if not scene.exists():
        fixture.make_dxf(scene, n)
    tag = os.environ.get("MEMDIAG_TAG", f"n{n}")
    out = out_dir / f"{tag}.json"
    out.unlink(missing_ok=True)
    config = measure._fresh_config(out_dir, f"config-{tag}")
    env = measure._env(
        {
            "PERF_OUT": str(out),
            "PERF_SCENE": str(scene),
            "PERF_N": str(n),
            "PYTHONPATH": os.pathsep.join(
                [str(ROOT / "scripts" / "perf"), str(ROOT)]
            ),
        }
    )
    cap = float(os.environ.get("MEMDIAG_CAP_S", "1800"))
    proc = subprocess.Popen(
        measure._app_cmd(
            config,
            ROOT
            / "scripts/perf/diag"
            / os.environ.get("MEMDIAG_SCRIPT", "ui_diag_mem.py"),
        ),
        cwd=ROOT,
        env=env,
        start_new_session=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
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
    for line in log.decode("utf-8", "replace").splitlines():
        if (
            "[memdiag]" in line
            or "[diagimp]" in line
            or "Traceback" in line
            or "Error" in line
        ):
            print(
                line[line.find("[memdiag]") :] if "[memdiag]" in line else line
            )
    print(f"wall {time.monotonic() - t:.0f}s ->", out)


main()
