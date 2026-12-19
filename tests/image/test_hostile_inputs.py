"""
Hostile files never crash or hang the app: every importer, given an
empty, truncated, random, wrong-extension, malformed, deeply nested or
large input, ends with items or with a message to the user.

By default a representative sample runs; HOSTILE_FULL=1 runs every
generated file (about 300; scripts/monkey/hostile.py writes them; run it with -n 0:
xdist cannot carry the gi deprecation warnings some files raise).
"""

import asyncio
import atexit
import faulthandler
import mimetypes
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import pytest

from swiftcut.core.vectorization_spec import PassthroughSpec, TraceSpec

sys.path.insert(0, str(Path(__file__).parents[2] / "scripts" / "monkey"))
import hostile

FULL = bool(os.environ.get("HOSTILE_FULL"))
BITMAPS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".webp"}
TIME_LIMIT_S = 60.0

# One directory per process: parallel workers each collect the tests.
_dir = Path(tempfile.mkdtemp(prefix="swiftcut-hostile-"))
atexit.register(shutil.rmtree, _dir, ignore_errors=True)
_files = hostile.make_all(_dir, small=True)
SAMPLE_MARKERS = (
    "-empty",
    "-trunc50",
    "-random",
    "nested",
    "laughs",
    "external-entity",
    "huge",
    "not-xml",
    "bad-",
    "wrongext-svg-as-dxf",
    "wrongext-png-as-svg",
    "dir.svg",
    "dangling",
    "svgz-bomb",
    "zero",
)
PARAMS = [
    p
    for p in sorted(_files, key=lambda p: p.name)
    if FULL or any(m in p.name for m in SAMPLE_MARKERS)
]


async def _wait(editor, task_mgr):
    deadline = time.monotonic() + TIME_LIMIT_S
    while task_mgr.has_tasks():
        assert time.monotonic() < deadline, "the import never finished"
        await asyncio.sleep(0.01)
    await editor.wait_until_settled()
    # notices are scheduled on the main loop
    await asyncio.sleep(0.3)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PARAMS, ids=lambda p: p.name)
async def test_a_hostile_file_ends_in_items_or_a_message(
    path, doc_editor, task_mgr, test_machine_and_config
):
    notices = []
    doc_editor.notification_requested.connect(
        lambda sender, **kw: notices.append(kw.get("message")), weak=False
    )
    mime = mimetypes.guess_type(str(path))[0]
    spec = TraceSpec() if path.suffix in BITMAPS else PassthroughSpec()
    faulthandler.dump_traceback_later(TIME_LIMIT_S + 30, exit=False)
    try:
        if path.is_file():
            data = path.read_bytes()
            # what the import dialog does first: it must not raise
            doc_editor.file.scan_import_file(data, path, mime)
        if path.is_file() or path.is_dir() or path.is_symlink():
            if doc_editor.file.get_importer_info(path, mime)[0] is None:
                pytest.skip("no importer: the handler says so")
            if not path.is_file():
                pytest.skip("not a file: import_handler says so")
        doc_editor.file.load_file_from_path(path, mime, spec)
        await _wait(doc_editor, task_mgr)
    finally:
        faulthandler.cancel_dump_traceback_later()

    imported = len(doc_editor.doc.all_workpieces)
    assert imported > 0 or notices, (
        f"{path.name}: nothing imported and the user was told nothing"
    )
