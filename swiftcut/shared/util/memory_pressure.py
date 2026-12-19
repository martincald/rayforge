"""
Lowers the render caches' byte budget while the system is short of
memory, and gives it back once memory has recovered.

Two sources: GLib's low-memory warning (Gio.MemoryMonitor, where GLib
has a backend for the system), and a poll every few seconds of the
memory the system has available (Linux: MemAvailable; macOS: the
kernel's memorystatus level). Between the two thresholds the state
does not change, so a level near one does not flip the budget back
and forth.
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
#: Available memory, as a fraction of the total: under LOW the system
#: is short of memory; over HIGH it has recovered.
LOW = 0.10
HIGH = 0.20
#: The render caches' budget while memory is short.
PRESSURE_LIMIT_BYTES = 64 * 1024 * 1024
#: How long a low-memory warning keeps the budget down by itself.
WARNING_HOLD_S = 30.0


def decide(available: float | None, short: bool, warned: bool) -> bool:
    """
    Whether memory counts as short from now on: available is the
    fraction of memory the system has available (None when it cannot
    tell), short the state so far, warned whether a low-memory warning
    came within WARNING_HOLD_S.
    """
    if warned:
        return True
    if available is None:
        return False
    return available < (HIGH if short else LOW)


def available_fraction() -> float | None:
    """The fraction of memory available, or None where unknown."""
    try:
        if sys.platform.startswith("linux"):
            info = {}
            for line in Path("/proc/meminfo").read_text().splitlines():
                key, _, rest = line.partition(":")
                info[key] = int(rest.split()[0])
            return info["MemAvailable"] / info["MemTotal"]
        if sys.platform == "darwin":
            libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
            level = ctypes.c_int(0)
            size = ctypes.c_size_t(ctypes.sizeof(level))
            if libc.sysctlbyname(
                b"kern.memorystatus_level",
                ctypes.byref(level),
                ctypes.byref(size),
                None,
                ctypes.c_size_t(0),
            ):
                return None
            return level.value / 100.0
    except (OSError, KeyError, ValueError, ZeroDivisionError):
        pass
    return None


class MemoryPressure:
    """Watches the system's memory and sets the render budget."""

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
        return True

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
