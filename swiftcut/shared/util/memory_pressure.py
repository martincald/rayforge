"""
Lowers the render caches' byte budget while the system is short of
memory, and gives it back once memory has recovered.

Two sources: GLib's low-memory warning (Gio.MemoryMonitor, where GLib
has a backend for the system), and a poll every few seconds of the
memory available (Linux: MemAvailable, or what is left of the cgroup's
memory limit if that is less; macOS: the kernel's memorystatus level).
Between the two thresholds the state does not change.
"""

import ctypes
import logging
import sys
import time
from pathlib import Path

from .memory import trim_allocator
from .render_budget import budget as render_budget

logger = logging.getLogger(__name__)

POLL_S = 5
#: Available memory as a fraction: under LOW memory is short, over HIGH
#: it has recovered.
LOW, HIGH = 0.10, 0.20
#: The render caches' budget while memory is short.
PRESSURE_LIMIT_BYTES = 64 * 1024 * 1024
#: How long a low-memory warning keeps the budget down by itself.
WARNING_HOLD_S = 30.0


def decide(available: float | None, short: bool, warned: bool) -> bool:
    """Whether memory is short from now on: available is the fraction
    available (None: unknown), short the state so far, warned whether a
    low-memory warning came within WARNING_HOLD_S."""
    if warned:
        return True
    if available is None:
        return False
    return available < (HIGH if short else LOW)


def cgroup_fraction(cg: Path) -> float | None:
    """The share of a cgroup v2 memory limit (a container, a systemd
    scope) not in use, droppable page cache aside; None: no limit."""
    limit = cg / "memory.max"
    if not limit.exists() or limit.read_text().strip() == "max":
        return None
    lines = (cg / "memory.stat").read_text().splitlines()
    stat = {k: int(v) for k, v in (ln.split() for ln in lines)}
    used = int((cg / "memory.current").read_text()) - stat["inactive_file"]
    return 1.0 - used / int(limit.read_text())


def available_fraction() -> float | None:
    """The fraction of memory available, or None where unknown."""
    try:
        if sys.platform.startswith("linux"):
            info = {}
            for line in Path("/proc/meminfo").read_text().splitlines():
                key, _, rest = line.partition(":")
                info[key] = int(rest.split()[0])
            fraction = info["MemAvailable"] / info["MemTotal"]
            for line in Path("/proc/self/cgroup").read_text().splitlines():
                if line.startswith("0::"):
                    cg = Path("/sys/fs/cgroup" + line[3:])
                    fraction = min(fraction, cgroup_fraction(cg) or 1.0)
            return fraction
        if sys.platform == "darwin":
            libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
            level = ctypes.c_int(0)
            size = ctypes.c_size_t(ctypes.sizeof(level))
            name = b"kern.memorystatus_level"
            failed = libc.sysctlbyname(
                name, ctypes.byref(level), ctypes.byref(size), None, 0
            )
            return None if failed else level.value / 100.0
    except (OSError, KeyError, ValueError, ZeroDivisionError):
        pass
    return None


class MemoryPressure:
    """Watches the memory available and sets the render budget."""

    def __init__(self, budget=render_budget, read=available_fraction):
        self._budget = budget
        self._read = read
        self._warned_at = None
        self._monitor = None
        self.short = False

    def start(self) -> None:
        from gi.repository import Gio, GLib

        if hasattr(Gio, "MemoryMonitor"):
            self._monitor = Gio.MemoryMonitor.dup_default()
            self._monitor.connect("low-memory-warning", self._on_warning)
        GLib.timeout_add_seconds(POLL_S, self._poll)

    def _on_warning(self, _monitor, level) -> None:
        logger.info(f"Low-memory warning from the system: {level}")
        self._warned_at = time.monotonic()
        self.update()

    def _poll(self) -> bool:
        self.update()
        return True  # GLib.SOURCE_CONTINUE

    def update(self) -> None:
        warned = (
            self._warned_at is not None
            and time.monotonic() - self._warned_at < WARNING_HOLD_S
        )
        short = decide(self._read(), self.short, warned)
        if short == self.short:
            return
        self.short = short
        if short:
            logger.info("Memory is short: render caches cut back")
            self._budget.set_limit(PRESSURE_LIMIT_BYTES)
            trim_allocator()
        else:
            logger.info("Memory has recovered: render caches restored")
            self._budget.reset_limit()


pressure = MemoryPressure()
