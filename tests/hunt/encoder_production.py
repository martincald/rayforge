"""The production path for the test_encoder_* files: the two bundled
machines, a document with one SVG per workpiece, its job ops, and a
RuidaDriver whose client writes to a list instead of a controller.

Not a test file.
"""

import copy
from pathlib import Path

from blinker import Signal
from raygeo.geo import Geometry
from raygeo.pipeline.execute import execute_stages

from swiftcut.core.doc import Doc
from swiftcut.core.source_asset import SourceAsset
from swiftcut.core.source_asset_segment import SourceAssetSegment
from swiftcut.core.step_registry import step_registry
from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.core.workpiece import WorkPiece
from swiftcut.image import SVG_RENDERER
from swiftcut.machine.driver.ruida.ruida_driver import RuidaDriver
from swiftcut.machine.models.default_profile import BUNDLED_PROFILES
from swiftcut.machine.models.machine import Machine
from swiftcut.pipeline.intent_builder import IntentBuilder
from swiftcut.shared.tasker import task_mgr

PROFILES = {p["machine"]["name"]: p for p in BUNDLED_PROFILES}

SVG = (
    b'<svg width="50mm" height="30mm" viewBox="0 0 50 30" '
    b'xmlns="http://www.w3.org/2000/svg">'
    b'<rect x="0" y="0" width="20" height="30" fill="#000000"/>'
    b'<circle cx="35" cy="15" r="14" fill="#777777"/></svg>'
)


def bundled_machine(context, name: str) -> Machine:
    """A shop machine as shipped, but never connecting.

    The controller builds its driver in a task-manager task, which is
    waited for: what a job looks like depends on the driver (the Ruida
    one overscans natively).
    """
    data = copy.deepcopy(PROFILES[name])
    data["machine"]["auto_connect"] = False
    machine = Machine.from_dict(data, context=context)
    context.machine_mgr.machines.clear()
    context.machine_mgr.add_machine(machine)
    context.config.set_machine(machine)
    machine.hydrate()
    assert machine.controller
    task_mgr.wait_until_settled(5000)
    assert isinstance(machine.driver, RuidaDriver)
    return machine


def document(context, *steps, workpieces: int = 1) -> Doc:
    """One layer of 50 x 30 mm artwork with these (name, values) steps."""
    doc = Doc()
    layer = doc.active_layer
    layer.workflow.set_steps([])
    for n in range(workpieces):
        workpiece = WorkPiece(name=f"art{n}.svg")
        source = SourceAsset(
            Path(workpiece.name), original_data=SVG, renderer=SVG_RENDERER
        )
        doc.add_asset(source)
        workpiece.source_segment = SourceAssetSegment(
            source_asset_uid=source.uid,
            pristine_geometry=Geometry(),
            vectorization_spec=PassthroughSpec(),
        )
        workpiece.set_size(50, 30)
        workpiece.pos = (100 + 60 * n, 200)
        layer.add_workpiece(workpiece)
    for name, values in steps:
        step = step_registry.get(name).create(context)
        for key, value in values.items():
            setter = getattr(step, f"set_{key}", None)
            if setter:
                setter(value)
            else:
                setattr(step, key, value)
        layer.workflow.add_step(step)
    return doc


def job_ops(doc: Doc, machine: Machine):
    """The ops a send hands to the driver, built by the real pipeline.

    That is the "job" node: Pipeline puts its ops in the JobArtifact.
    """
    done = []
    execute_stages(
        IntentBuilder(machine=machine, generation_id=1).build(doc),
        done.append,
    )
    result = next(c for c in done if c.key == "job")
    assert result.error is None, result.error
    return getattr(result.output, "ops", result.output)


class ClientSpy:
    """Stands in for RuidaClient: the head obeys, jobs are kept."""

    is_connected = False

    def __init__(self, head_um: tuple[int, int]):
        self.state_changed = Signal()
        self.position_updated = Signal()
        self.head = head_um
        self.blobs: list[bytes] = []

    async def disconnect(self):
        pass

    async def set_travel_speed(self, um_per_s):
        pass

    async def rapid_move_xy(self, x_um, y_um, light=False):
        self.head = (x_um, y_um)

    async def stop_process(self):
        pass

    async def read_position(self, timeout=2.0):
        return self.head

    async def send_job(self, blob, **kwargs):
        self.blobs.append(blob)
        return False  # "stopped": nothing to wait for afterwards

    async def stream_job(self, blob, **kwargs):
        return await self.send_job(blob)
