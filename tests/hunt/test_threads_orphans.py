"""
No process may outlive the app: not after a crash, not after a quit.

A helper process runs the real task manager with a real worker pool, as
the app does for Auto Layout, and is then killed or quits. On a school
Mac nothing else ends what stays behind until the student logs out.
"""

import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# time.sleep takes the worker's context for its seconds, hence busy().
APP = """
    import multiprocessing, sys, time
    from swiftcut.shared.tasker.manager import TaskManager
    from swiftcut.worker_init import initialize_worker

    def busy(context, seconds):
        time.sleep(seconds)

    if __name__ == "__main__":
        done = []
        manager = TaskManager(
            lambda f, *a, **k: f(*a, **k),
            worker_initializer=initialize_worker,
        )
        seconds = float(sys.argv[1])
        manager.run_process(busy, seconds, when_done=done.append)
        if len(sys.argv) > 2:
            time.sleep(float(sys.argv[2]))
        else:
            while manager._pool is None:
                time.sleep(0.02)
            time.sleep(0.5)
        children = multiprocessing.active_children()
        print(*(f"{c.pid}={c.name}" for c in children), flush=True)
        if len(sys.argv) > 2:
            manager.shutdown()
        else:
            time.sleep(60)
"""


@pytest.fixture
def app(tmp_path):
    script = tmp_path / "app.py"
    script.write_text(textwrap.dedent(APP), encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    started = []

    def start(*args):
        process = subprocess.Popen(
            [sys.executable, str(script), *map(str, args)],
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        started.append(process)
        return process

    yield start
    for process in started:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.communicate()


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return not Path("/proc").is_dir()
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


def _left_after(children: dict[int, str], seconds: float) -> list[str]:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not any(map(_alive, children)):
            break
        time.sleep(0.05)
    return sorted(name for pid, name in children.items() if _alive(pid))


def _children(process) -> dict[int, str]:
    pairs = (word.split("=") for word in process.stdout.readline().split())
    return {int(pid): name for pid, name in pairs}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="workers and managers outlive a killed app",
)
@pytest.mark.parametrize("work", [60, 2])
def test_a_killed_app_leaves_no_process_behind(app, work):
    """
    Killed (Force Quit, out of memory, a native crash) while its worker
    is busy for `work` seconds: 10 s later nothing may be left.
    """
    process = app(work)
    children = _children(process)
    if len(children) < 2:
        raise RuntimeError(f"no worker pool was running: {children}")
    process.kill()
    process.wait(10)
    left = _left_after(children, 10)
    assert not left


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
@pytest.mark.parametrize("quit_after", [0, 0.1, 0.3, 1.5])
def test_a_quit_during_auto_layout_leaves_nothing(app, quit_after):
    """
    Quit just as Auto Layout starts its worker, while the worker comes
    up, and while it works: the process ends and takes them all along.
    """
    process = app(60, quit_after)
    children = _children(process)
    assert process.wait(15) == 0
    assert not _left_after(children, 2)
