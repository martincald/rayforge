"""SwiftCut starts on a computer that is not quite as expected.

A full disk, a used up quota on a school's network home and a folder
that belongs to somebody else (after one run as administrator) all come
down to an OSError on the first write. The single-instance port is the
same for everybody on the computer. The app is started for real, on its
own settings folder and its own port.
"""

import json
import os
import socket
import subprocess
import sys

import pytest

pytestmark = pytest.mark.ui

LAUNCH = """
import sys
from swiftcut import single_instance
single_instance.SingleInstanceGuard.__init__.__defaults__ = ({port},)
from swiftcut.app import main
{before}
sys.exit(main())
"""
UP = "the window is up"
# Runs once the window is on screen.
WINDOW_IS_UP = """
import os
from gi.repository import GLib
print("the window is up", flush=True)
GLib.timeout_add(100, os._exit, 0)
"""
# In the packaged app the program is the interpreter, so sys.argv[0] is
# sys.executable; execv is where the app hands over to its next start.
PACKAGED = """
import json, os
sys.argv[0] = sys.executable
def execv(path, argv):
    print("next start:", json.dumps(argv), flush=True)
    os._exit(0)
os.execv = execv
"""
RESTART = """
from gi.repository import GLib
from swiftcut.uiscript import app
GLib.idle_add(app.request_restart)
"""


@pytest.fixture
def start(tmp_path):
    """Starts SwiftCut with a script and returns what it printed."""
    script = tmp_path / "script.py"
    environment = os.environ | {
        "RAYFORGE_CONFIG_DIR": str(tmp_path / "config"),
        "XDG_STATE_HOME": str(tmp_path / "state"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
    }

    def run(what=WINDOW_IS_UP, port=None, before="") -> str:
        script.write_text(what)
        if port is None:
            with socket.create_server(("127.0.0.1", 0)) as free:
                port = free.getsockname()[1]
        code = LAUNCH.format(port=port, before=before)
        try:
            done = subprocess.run(
                [sys.executable, "-c", code, "--uiscript", str(script)],
                env=environment,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return "still running after 10 s"
        return done.stdout

    return run


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs folders it cannot write",
)
@pytest.mark.skipif(sys.platform == "darwin", reason="logs elsewhere")
@pytest.mark.parametrize(
    "folder",
    [
        "cache",
        pytest.param(
            "config",
            marks=pytest.mark.xfail(
                strict=True, reason="building the window saves the settings"
            ),
        ),
        pytest.param(
            "state/swiftcut/log",
            marks=pytest.mark.xfail(
                strict=True, reason="no log file, no start"
            ),
        ),
    ],
)
def test_the_window_opens_when_a_folder_cannot_be_written(
    start, tmp_path, folder
):
    assert UP in start()  # the first start makes the folders
    locked = tmp_path / folder
    locked.mkdir(parents=True, exist_ok=True)
    locked.chmod(0o500)
    try:
        assert UP in start()
    finally:
        locked.chmod(0o700)


@pytest.mark.xfail(strict=True, reason="whoever has the port is SwiftCut")
def test_the_window_opens_when_someone_else_has_the_port(start):
    """Another program, or the SwiftCut of another user of this Mac who
    is still logged in: neither can show this student a window."""
    with socket.create_server(("127.0.0.1", 0)) as someone_else:
        assert UP in start(port=someone_else.getsockname()[1])


@pytest.mark.xfail(strict=True, reason="the program is passed as a file")
def test_a_restart_of_the_packaged_app_opens_no_extra_file(start, tmp_path):
    """Settings > language > Restart."""
    said = start(RESTART, before=PACKAGED)

    (line,) = (li for li in said.splitlines() if "next start:" in li)
    _program, *arguments = json.loads(line.split("next start:")[1])
    assert arguments == ["--uiscript", str(tmp_path / "script.py")]
