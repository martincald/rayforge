"""Isolated slots for running bench measurements side by side (Linux).

A slot is a set of pinned CPU cores with its own headless display,
D-Bus session, temp and log directories and network ports, so two
measured apps share nothing. A measurement leases one slot; the thread
that leases it pins itself, and every process it starts inherits that.

"work" slots are two physical cores each, "light" slots (the idle and
soak windows) one. SMT siblings stay together, a slot never spans two
L3 caches, and the first core of each L3 is left to the system.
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
    """(work, light): lists of CPU lists."""
    work, light = [], []
    for cores in _cores_by_l3():
        free = cores[1:]
        while len(free) >= 2:
            pair, free = free[:2], free[2:]
            work.append([c for core in pair for c in core])
        light.extend(list(core) for core in free)
    return work, light or work[-1:]


class Pool:
    """Starts the slots' displays and buses; leases slots to threads."""

    def __init__(self, scratch):
        self.scratch = scratch
        self.work_cpus, self.light_cpus = layout()
        self.records = []
        self._procs = []
        self._queues = {"work": queue.Queue(), "light": queue.Queue()}
        self._gate = threading.Condition()
        self._leases = 0
        self._exclusive = False
        self._lock = threading.Lock()
        self.slots = []

    def __enter__(self):
        try:
            for kind, groups in (
                ("work", self.work_cpus),
                ("light", self.light_cpus),
            ):
                for n, cpus in enumerate(groups):
                    slot = self._start(f"{kind}{n}", cpus)
                    self._queues[kind].put(slot)
            self.whole = self._start("exclusive", sorted(self._all_cpus()))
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

    def _all_cpus(self):
        return os.sched_getaffinity(0)

    def _spawn(self, argv, **kwargs):
        proc = subprocess.Popen(argv, **kwargs)
        self._procs.append(proc)
        return proc

    def _start(self, name, cpus):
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
        slot.env = DISPLAY_ENV | {
            "DISPLAY": f":{number}",
            "DBUS_SESSION_BUS_ADDRESS": bus.stdout.readline().strip(),
            "TMPDIR": str(home / "tmp"),
            "XDG_STATE_HOME": str(home / "state"),
            "PERF_GUARD_PORT": str(slot.guard_port),
        }
        self.slots.append(slot)
        return slot

    @contextlib.contextmanager
    def lease(self, kind, step, exclusive=False):
        """
        Pins this thread to a slot of the kind for the block. An
        exclusive lease waits for every other one to end and has the
        whole machine, unpinned.
        """
        with self._gate:
            if exclusive:
                self._gate.wait_for(lambda: not self._exclusive)
                self._exclusive = True
                self._gate.wait_for(lambda: self._leases == 0)
            else:
                self._gate.wait_for(lambda: not self._exclusive)
                self._leases += 1
        slot = self.whole if exclusive else self._queues[kind].get()
        before = os.sched_getaffinity(0)
        os.sched_setaffinity(0, slot.cpus)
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
            if not exclusive:
                self._queues[kind].put(slot)
            with self._gate:
                if exclusive:
                    self._exclusive = False
                else:
                    self._leases -= 1
                self._gate.notify_all()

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
