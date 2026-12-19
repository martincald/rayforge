"""SWIFTCUT_DEBUG_THREADS reports widgets touched off the main thread.

Run in a child process: the guard patches GTK classes for good.
"""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]

CHILD = textwrap.dedent(
    """
    import threading
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gtk
    from swiftcut.shared.util import thread_guard as tg

    print("wrapped", tg.install() > 0)
    button = Gtk.Button()
    button.set_label("main thread is fine")
    assert not tg.violations

    def work():
        try:
            button.set_label("worker")
        except RuntimeError as e:
            print("raised", "off the main thread" in str(e))
        Adw.Toast.new("worker toast")
        Gtk.Label(label="worker label")

    t = threading.Thread(target=work)
    t.start()
    t.join()
    print("violations", sorted(v[1] for v in tg.violations))
    """
)


def _run(mode):
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    if mode is None:
        env.pop("SWIFTCUT_DEBUG_THREADS", None)
    else:
        env["SWIFTCUT_DEBUG_THREADS"] = mode
    return subprocess.run(
        [sys.executable, "-c", CHILD],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.mark.ui
def test_debug_mode_logs_widgets_used_off_the_main_thread():
    out = _run("1").stdout
    assert "wrapped True" in out
    assert (
        "violations ['Button.set_label', 'Label.__init__', 'Toast.new']" in out
    )


@pytest.mark.ui
def test_raise_mode_raises_at_the_call():
    assert "raised True" in _run("raise").stdout


@pytest.mark.ui
def test_the_mode_is_off_without_the_variable():
    res = _run(None)
    assert "wrapped False" in res.stdout
    assert "violations []" in res.stdout
