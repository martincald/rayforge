"""Isolated slots for running bench measurements side by side (Linux).

A slot is a set of pinned CPU cores with its own headless display,
D-Bus session, temp and log directories and network ports. A
measurement leases one; the thread that leases it pins itself, and
every process it starts inherits that.

There is one "timed" slot, so timed measurements never run side by
side (tried: it moved them by 20-80 %, see SERVER_SETUP_REPORT.md). The
long idle and soak windows run alongside, one physical core each, on
the other L3 cache than the timed slot (on the same one they moved the
timed frame tails by up to 50 %). The first core of each L3 is left to
the system. SMT siblings stay together.
"""

import contextlib
import os
import queue
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

_local = threading.local()

DISPLAY_ENV = {
    "GDK_BACKEND": "x11",
    "GDK_SCALE": "2",
    "GDK_DISABLE": "egl,vulkan",
    "GSK_RENDERER": "cairo",
}


@dataclass
class Slot:
    name: str
    index: int
    cpus: list[int]
    scratch: Path
    env: dict = field(default_factory=dict)

    @property
    def guard_port(self):
        return 52000 + self.index

    @property
    def sim_ports(self):
        return 50300 + 20 * self.index, 50307 + 20 * self.index


def current():
    """The slot leased by this thread; None in a serial run."""
    return getattr(_local, "slot", None)


def xvfb_path():
    found = shutil.which("Xvfb") or str(Path.home() / ".pixi/bin/Xvfb")
    return found if os.access(found, os.X_OK) else None


def _cpu_list(text):
    cpus = []
    for part in text.strip().split(","):
        first, _, last = part.partition("-")
        cpus.extend(range(int(first), int(last or first) + 1))
    return cpus


def _cores_by_l3():
    """[[core, ...], ...] per L3; a core is the tuple of its siblings."""
    groups = {}
    allowed = os.sched_getaffinity(0)
    for cpu in sorted(allowed):
        base = Path(f"/sys/devices/system/cpu/cpu{cpu}")
        siblings = _cpu_list(
            (base / "topology/thread_siblings_list").read_text()
        )
        l3 = base / "cache/index3/shared_cpu_list"
        key = l3.read_text().strip() if l3.exists() else "all"
        core = tuple(c for c in siblings if c in allowed)
        if core not in groups.setdefault(key, []):
            groups[key].append(core)
    return list(groups.values())


def layout():
    """(timed, light): the timed slot's CPUs, a CPU list per light one."""
    l3s = [cores for cores in _cores_by_l3() if len(cores) >= 3]
    if len(l3s) >= 2:
        timed = [cpu for core in l3s[0][1:] for cpu in core]
        light = [list(c) for cores in l3s[1:] for c in cores[1:]]
    else:  # one cache: the last core is the light slot
        timed = [cpu for core in l3s[0][1:-1] for cpu in core]
        light = [list(l3s[0][-1])]
    return sorted(timed), light


class Pool:
    """Starts the slots' displays and buses; leases slots to threads."""

    def __init__(self, scratch):
        self.scratch = scratch
        self.records = []
        self._procs = []
        self._queues = {"timed": queue.Queue(), "light": queue.Queue()}
        self._lock = threading.Lock()
        self.slots = []

    def __enter__(self):
        timed, light = layout()
        try:
            self._queues["timed"].put(self._start("timed", timed))
            for n, cpus in enumerate(light):
                self._queues["light"].put(self._start(f"light{n}", cpus))
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc):
        for proc in self._procs:
            proc.terminate()
        for proc in self._procs:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()

    def _spawn(self, argv, **kwargs):
        proc = subprocess.Popen(argv, **kwargs)
        self._procs.append(proc)
        return proc

    def _start(self, name, cpus):
        # The slot's display and bus inherit its cores.
        before = os.sched_getaffinity(0)
        os.sched_setaffinity(0, cpus)
        try:
            return self._start_pinned(name, cpus)
        finally:
            os.sched_setaffinity(0, before)

    def _start_pinned(self, name, cpus):
        index = len(self.slots)
        home = self.scratch / "slots" / name
        shutil.rmtree(home, ignore_errors=True)
        for sub in ("tmp", "state"):
            (home / sub).mkdir(parents=True)
        read, write = os.pipe()
        self._spawn(
            [
                xvfb_path(),
                *("-displayfd", str(write)),
                *("-screen", "0", "2560x1600x24"),
                *("-nolisten", "tcp"),
                *("-xkbdir", "/usr/share/X11/xkb"),
            ],
            pass_fds=(write,),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        os.close(write)
        with os.fdopen(read) as fh:
            number = fh.readline().strip()
        if not number:
            raise RuntimeError("Xvfb did not start")
        bus = self._spawn(
            ["dbus-daemon", "--session", "--nofork", "--print-address=1"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        assert bus.stdout is not None
        slot = Slot(name, index, cpus, home)
        address = bus.stdout.readline().strip()
        if not address:
            raise RuntimeError("dbus-daemon did not print an address")
        slot.env = DISPLAY_ENV | {
            "DISPLAY": f":{number}",
            "DBUS_SESSION_BUS_ADDRESS": address,
            "TMPDIR": str(home / "tmp"),
            "XDG_STATE_HOME": str(home / "state"),
            "PERF_GUARD_PORT": str(slot.guard_port),
        }
        self.slots.append(slot)
        return slot

    @contextlib.contextmanager
    def lease(self, kind, step):
        """Pins this thread to a free slot of the kind for the block."""
        slot = self._queues[kind].get()
        before = os.sched_getaffinity(0)
        try:
            os.sched_setaffinity(0, slot.cpus)
        except BaseException:
            self._queues[kind].put(slot)  # not lost to the others
            raise
        _local.slot = slot
        started = time.time()
        try:
            yield slot
        finally:
            _local.slot = None
            os.sched_setaffinity(0, before)
            with self._lock:
                self.records.append(
                    {
                        "step": step,
                        "slot": slot.name,
                        "cpus": slot.cpus,
                        "start": started,
                        "end": time.time(),
                    }
                )
            self._queues[kind].put(slot)

    def describe(self):
        return [
            {
                "name": s.name,
                "cpus": s.cpus,
                "guard_port": s.guard_port,
                "sim_ports": s.sim_ports,
            }
            for s in self.slots
        ]
