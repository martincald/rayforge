"""The many-shapes scaling scenario: N = 100 ... 10000 separate shapes.

    scripts/with_xvfb.sh pixi run bench scaling --serial
    scripts/with_xvfb.sh python scripts/perf/scaling.py          # same

For each N it writes the fixture (scripts/perf/scaling_fixture.py) and
launches the app once with the uiscript scripts/perf/ui_scaling.py,
which imports the document and drives the user actions on it, one
record per action (see that file). The app is its own process group:
on a timeout the group is killed, and what the run had written so far
is kept, the actions after the last one recorded marked "missing".

Everything is serial (one app at a time, on the current display): it
does not use the bench's parallel slots.

Options (environment):
    PERF_SCALING_N          comma list, default 100,300,1000,3000,10000
    PERF_ACTIONS            comma list of actions (ui_scaling.py)
    PERF_SCALING_RUNS       launches per N, default 1; with more, each
                            numeric field is the median over the runs
    PERF_SCALING_TIMEOUT_S  cap for one launch, default 900 (15 min)
    PERF_ACTION_TIMEOUT_S   cap for waiting on one action, default 120
    PERF_FRAMES             frames per gesture, default 60
    PERF_SCALING_IDLE_S     the idle CPU window, default 10
    PERF_SCALING_OUT        the JSON, default
                            docs/perf/many-shapes-baseline.json
    PERF_SCALING_MERGE=1    keep the actions of an earlier JSON that this
                            launch did not record (a rerun of the ones
                            that timed out, with PERF_ACTIONS)

The JSON keeps every launch's records; scripts/perf/scaling_fit.py
fits and ranks them.
"""

import json
import os
import platform
import shutil
import signal
import statistics
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scaling_fixture as fixture

ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_OUT = ROOT / "docs" / "perf" / "many-shapes-baseline.json"
LAUNCH_TIMEOUT_S = {}
#: The order ui_scaling.py runs them in; the ones a launch lacks are
#: marked missing.
ACTIONS = (
    "import",
    "idle_cpu",
    "select_all",
    "drag_all",
    "nudge",
    "nudge_repeat",
    "pan_selected",
    "pan",
    "zoom",
    "zoom_sweep",
    "pan_zoomed",
    "rubber_band",
    "layer_step_change",
    "layer_hide",
    "layer_show",
    "job_ready_recalculate",
    "job_ready_after_edit",
    "ruida_encode",
    "preview_ready",
    "group_all",
    "ungroup_all",
    "copy_100",
    "paste_100",
    "array_5x5",
    "delete_all",
    "undo_delete",
    "redo_delete",
    "undo_job_bytes",
    "forward_job_bytes",
    "sync_cards_calls",
    "delete_cycles",
    "add_tabs_cardinal",
    "pan_tabs",
    "idle_tabs",
    "save_ryp",
    "load_ryp",
    "auto_layout",
    "file_new",
)


def _env_list(name, default, cast=str):
    raw = os.environ.get(name, "")
    return [cast(v) for v in raw.split(",") if v.strip()] or default


def machine_info():
    cpu = "?"
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    return {
        "cpu": cpu,
        "threads": os.cpu_count(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "display": "Xvfb, GTK Cairo software renderer, GDK_SCALE=2",
    }


def launch(helpers, scratch, n, run_index):
    """One app launch on the N-shape fixture; the uiscript's records."""
    scene = scratch / f"n{n}.dxf"
    if not scene.exists():
        fixture.make_dxf(scene, n)
    out = scratch / f"n{n}-run{run_index}.json"
    if out.exists():
        out.unlink()
    config = helpers._fresh_config(scratch, f"config-{n}")
    env = helpers._env(
        {
            "PERF_OUT": str(out),
            "PERF_SCENE": str(scene),
            "PERF_N": str(n),
            "PERF_STACKS": str(scratch / f"n{n}-run{run_index}.stacks"),
            "PERF_FRAMES": os.environ.get("PERF_FRAMES", "60"),
            "PERF_ACTION_TIMEOUT_S": os.environ.get(
                "PERF_ACTION_TIMEOUT_S", "120"
            ),
        }
    )
    cap = float(
        os.environ.get("PERF_SCALING_TIMEOUT_S")
        or LAUNCH_TIMEOUT_S.get(n, 900)
    )
    started = time.monotonic()
    proc = subprocess.Popen(
        helpers._app_cmd(config, helpers.SCRIPTS / "ui_scaling.py"),
        cwd=ROOT,
        env=env,
        start_new_session=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    killed = False
    stacks = scratch / f"n{n}-run{run_index}.stacks"
    stacks.unlink(missing_ok=True)
    try:
        log, _ = proc.communicate(timeout=cap)
    except subprocess.TimeoutExpired:
        killed = True
        # Where it stands: every thread's stack, then the kill.
        os.kill(proc.pid, signal.SIGUSR1)
        time.sleep(2)
        # Only the group this launch started.
        os.killpg(proc.pid, signal.SIGKILL)
        log, _ = proc.communicate()
    wall = time.monotonic() - started
    (scratch / f"n{n}-run{run_index}.log").write_bytes(log)
    shutil.rmtree(config, ignore_errors=True)
    if not out.exists():
        tail = log.decode("utf-8", "replace")[-2000:]
        raise RuntimeError(f"N={n}: the uiscript wrote no result:\n{tail}")
    record = json.loads(out.read_text(encoding="utf-8"))
    record["wall_s"] = wall
    record["killed_at_s"] = cap if killed else None
    if killed and stacks.exists():
        record["stuck_stacks_tail"] = stacks.read_text(errors="replace")[:6000]
    return record


def _median_records(runs):
    """One record per action, the median of every numeric field."""
    merged = {}
    for name in ACTIONS:
        recs = [r["actions"][name] for r in runs if name in r["actions"]]
        if not recs:
            merged[name] = {"missing": True}
            continue
        out = {}
        for key in recs[0]:
            values = [r.get(key) for r in recs]
            if all(
                isinstance(v, (int, float)) and not isinstance(v, bool)
                for v in values
            ):
                out[key] = statistics.median(values)
            else:
                out[key] = values[0]
        out["runs"] = len(recs)
        merged[name] = out
    return merged


def run(helpers, scratch):
    """The scenario; returns what is written to the JSON."""
    sizes = _env_list("PERF_SCALING_N", list(fixture.SIZES), int)
    runs_per_n = int(os.environ.get("PERF_SCALING_RUNS", "1"))
    scratch = scratch / "scaling"
    scratch.mkdir(parents=True, exist_ok=True)
    result = {
        "machine": machine_info(),
        "measured_at": time.strftime("%Y-%m-%d %H:%M"),
        "frames_per_gesture": int(os.environ.get("PERF_FRAMES", "60")),
        "sizes": sizes,
        "by_n": {},
    }
    out_path = Path(os.environ.get("PERF_SCALING_OUT", DEFAULT_OUT))
    merge = os.environ.get("PERF_SCALING_MERGE") == "1" and out_path.exists()
    if merge:
        previous = json.loads(out_path.read_text(encoding="utf-8"))
        result["by_n"] = previous["by_n"]
        result["sizes"] = sorted({*previous["sizes"], *sizes})
    for n in sizes:
        print(f"--- scaling N={n} ---", flush=True)
        runs = [launch(helpers, scratch, n, i) for i in range(runs_per_n)]
        records = _median_records(runs)
        if merge and str(n) in result["by_n"]:
            kept = result["by_n"][str(n)]["actions"]
            records = {
                name: kept[name]
                if rec.get("missing") and name in kept
                else rec
                for name, rec in records.items()
            }
        result["by_n"][str(n)] = {
            "actions": records,
            "structure": runs[0].get("structure"),
            "renderer": runs[0].get("renderer"),
            "wall_s": [r["wall_s"] for r in runs],
            "killed_at_s": [r["killed_at_s"] for r in runs],
            "project_json_kb": runs[0].get("project_json_kb"),
            "runs": runs,
        }
        # Written after every N: an interrupted run keeps what it has.
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, indent=1), encoding="utf-8")
        # The 10000-shape DXF is large; the others are cheap to remake.
        (scratch / f"n{n}.dxf").unlink(missing_ok=True)
    result["out"] = str(out_path)
    return result


def main():
    sys.path.insert(0, str(ROOT / "scripts" / "perf"))
    import measure

    scratch = ROOT / "build" / "perf"
    scratch.mkdir(parents=True, exist_ok=True)
    result = run(measure, scratch)
    print("wrote", result["out"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
