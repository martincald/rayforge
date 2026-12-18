"""Launcher for ui_diag_t2.py: python scripts/perf/diag/run_t2.py N MODE OUTDIR"""
import os, subprocess, sys, json, shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts" / "perf"))
import measure
import scaling_fixture as fixture

n, mode, outdir = int(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
outdir.mkdir(parents=True, exist_ok=True)
scene = outdir / f"n{n}.dxf"
if not scene.exists():
    fixture.make_dxf(scene, n)
config = measure._fresh_config(outdir, f"config-{n}-{mode}")
tag = os.environ.get("DIAG_TAG", "")
out = outdir / f"n{n}-{mode}{tag}.json"
env = measure._env({
    "PERF_OUT": str(out), "PERF_SCENE": str(scene), "PERF_N": str(n),
    "PERF_ACTION_TIMEOUT_S": os.environ.get("PERF_ACTION_TIMEOUT_S", "240"),
    "DIAG_MODE": mode, "DIAG_DIR": str(outdir / f"prof-n{n}{tag}"),
})
(outdir / f"prof-n{n}{tag}").mkdir(exist_ok=True)
proc = subprocess.Popen(
    measure._app_cmd(config, ROOT / "scripts/perf/diag/ui_diag_t2.py"),
    cwd=ROOT, env=env, start_new_session=True,
    stdout=open(outdir / f"n{n}-{mode}{tag}.log", "wb"), stderr=subprocess.STDOUT)
print("pid", proc.pid, flush=True)
try:
    proc.wait(timeout=float(os.environ.get("DIAG_TIMEOUT_S", "900")))
except subprocess.TimeoutExpired:
    os.killpg(proc.pid, 9)
shutil.rmtree(config, ignore_errors=True)
print("done", out)
