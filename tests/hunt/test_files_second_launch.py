"""A project opened from the file manager while SwiftCut is running."""

import os
import shutil
import socket
import subprocess
import sys
import threading

import pytest
from files_harness import ASSETS

# A launch with a guard port of its own: SwiftCut's is the same for all
# of this computer, and a test must not talk to a real window.
LAUNCH = """
import sys
from swiftcut import single_instance
single_instance.SingleInstanceGuard.__init__.__defaults__ = ({port},)
from swiftcut.app import main
sys.exit(main())
"""


@pytest.fixture
def running_swiftcut():
    """Holds a guard port as a running SwiftCut does; what it hears."""
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(60)
    heard = []

    def serve():
        try:
            connection, _address = listener.accept()
        except OSError:
            return
        with connection:
            connection.settimeout(10)
            while data := connection.recv(4096):
                heard.append(data)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    yield listener.getsockname()[1], thread, heard
    listener.close()


@pytest.mark.xfail(strict=True, reason="the second launch drops the path")
def test_a_project_double_clicked_meanwhile_reaches_the_running_app(
    running_swiftcut, tmp_path
):
    port, thread, heard = running_swiftcut
    project = tmp_path / "robot plate.ryp"
    shutil.copy(ASSETS / "contour.ryp", project)
    environment = os.environ | {
        "RAYFORGE_CONFIG_DIR": str(tmp_path / "config")
    }

    # What the installer registers for .ryp: "swiftcut.exe" "%1".
    second = subprocess.run(
        [sys.executable, "-c", LAUNCH.format(port=port), str(project)],
        env=environment,
        capture_output=True,
        timeout=90,
        check=False,
        text=True,
    )
    thread.join(15)

    assert heard, second.stderr[-2000:]
    assert "robot plate.ryp" in b"".join(heard).decode()
