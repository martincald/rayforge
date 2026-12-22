"""Editors, documents and job bytes shared by the test_files_* files.

Not a test file.
"""

import asyncio
import copy
import json
import zipfile
from contextlib import contextmanager
from pathlib import Path

from raygeo.geo import Geometry, Matrix
from raygeo.pipeline.execute import execute_stages

from swiftcut.core.doc import Doc
from swiftcut.core.step_registry import step_registry
from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.editor import DocEditor
from swiftcut.machine.driver.ruida.ruida_encoder import build_rd_bytes
from swiftcut.machine.models.default_profile import BUNDLED_PROFILES
from swiftcut.machine.models.machine import Machine
from swiftcut.pipeline.intent_builder import IntentBuilder

ASSETS = Path(__file__).parent.parent / "assets"
SQUARE = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))


def lab_machine(context, name: str = "ilab-626") -> Machine:
    """A shop machine from its bundled profile, never connecting."""
    (profile,) = (p for p in BUNDLED_PROFILES if p["machine"]["name"] == name)
    data = copy.deepcopy(profile)
    data["machine"]["auto_connect"] = False
    machine = Machine.from_dict(data, context=context)
    context.machine_mgr.add_machine(machine)
    context.config.set_machine(machine)
    return machine


@contextmanager
def an_editor(task_mgr, context):
    """An editor that builds nothing by itself; its notices are kept."""
    editor = DocEditor(task_mgr, context)
    editor.pipeline.auto_pipeline = False
    said = []

    def on_notice(_sender, message="", **_kwargs):
        said.append(message)

    editor.notification_requested.connect(on_notice)
    editor.said = said  # type: ignore[attr-defined]
    try:
        yield editor
    finally:
        editor.cleanup()


async def job_built(editor) -> None:
    """
    Waits for the job of the project just opened. A large one is traced
    for seconds on a slow Mac, twice if its machine's driver only comes
    up meanwhile.
    """
    async with asyncio.timeout(60):
        while editor.pipeline.is_busy:
            await asyncio.sleep(0.01)


def polygon(points=SQUARE) -> Geometry:
    geo = Geometry()
    geo.move_to(*points[0])
    for x, y in points[1:]:
        geo.line_to(x, y)
    geo.close_path()
    return geo


def add_shape(parent, name="shape", x=20.0, y=30.0, w=40.0, h=50.0):
    workpiece = WorkPiece(name=name)
    workpiece._edited_boundaries = polygon()
    workpiece.matrix = Matrix.translation(x, y) @ Matrix.scale(w, h)
    parent.add_child(workpiece)
    return workpiece


def add_step(context, layer, kind="ContourStep", name=None):
    step = step_registry.get(kind).create(context, name=name or kind)
    layer.workflow.add_step(step)
    return step


def names(doc: Doc) -> list[str]:
    return [workpiece.name for workpiece in doc.all_workpieces]


def project_of(path: Path) -> dict:
    """The project.json of a file, read without SwiftCut."""
    with zipfile.ZipFile(path) as archive:
        return json.loads(archive.read("project.json"))


def write_ryp(path: Path, project: dict) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("project.json", json.dumps(project))
    return path


def job_bytes(doc: Doc, machine: Machine) -> bytes:
    """The bytes a send of the document makes, from an uncached build."""
    nodes = IntentBuilder(machine=machine, generation_id=1).build(doc)
    completed = []
    execute_stages(nodes, completed.append)
    result = next((c for c in completed if c.key == "job"), None)
    if result is None:
        return b""
    assert result.error is None, result.error
    ops = getattr(result.output, "ops", result.output)
    return build_rd_bytes(ops, machine, doc)
