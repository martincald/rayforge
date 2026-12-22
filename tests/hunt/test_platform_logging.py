"""The session log: there when a teacher asks for it, and not endless."""

import logging
import os
import time

import pytest

from swiftcut import logging_setup


@pytest.fixture
def log_dir(tmp_path, monkeypatch):
    """A scratch LOG_DIR; the root logger's handlers come back after."""
    monkeypatch.setattr(logging_setup, "LOG_DIR", tmp_path)
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield tmp_path
    for handler in root.handlers:
        if handler not in handlers:
            handler.close()
    root.handlers[:] = handlers
    root.setLevel(level)


@pytest.mark.xfail(strict=True, reason="the oldest by date is this session's")
def test_a_session_keeps_its_log_when_the_clock_was_ahead(log_dir):
    """A Mac whose battery ran flat, or a clock put right since."""
    next_week = time.time() + 7 * 24 * 3600
    for n in range(logging_setup.LOG_FILES_TO_KEEP):
        path = log_dir / f"session-2027-01-0{n + 1}_00-00-00.log"
        path.write_text("from when the clock was ahead\n")
        os.utime(path, (next_week + n, next_week + n))

    logging_setup.setup_logging("INFO")
    logging.getLogger("swiftcut").error("what went wrong")

    log = logging_setup.get_current_log_file()
    assert log is not None
    assert log.exists()


@pytest.mark.xfail(strict=True, reason="a session's log has no limit")
def test_a_session_log_stops_growing(log_dir):
    """An error in a callback that runs 60 times a second writes 3 MB a
    minute, a photo sent over USB 7 MB. The limit here is generous."""
    limit = 50_000_000
    logging_setup.setup_logging("INFO")
    log = logging.getLogger("swiftcut.test")

    for _ in range(60):
        log.debug("x" * 1_000_000)

    assert sum(p.stat().st_size for p in log_dir.iterdir()) <= limit
