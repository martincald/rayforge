"""Known questions for the owner, with what each does to a part.

Nothing here is to be fixed without the owner's word. Each test says
what a student who trusts the screen expects, so each fails today.
"""

from unittest.mock import MagicMock

import pytest
from encoder_production import bundled_machine, document, job_ops
from encoder_rd_decode import read_job
from files_harness import add_shape, add_step, job_bytes, lab_machine
from raygeo.ops import Ops

from swiftcut.core.doc import Doc
from swiftcut.core.layer import Layer
from swiftcut.core.tab import Tab
from swiftcut.machine.cmd import MachineCmd
from swiftcut.machine.driver.ruida.ruida_encoder import build_rd_bytes
from swiftcut.machine.models.machine import Machine


def owner(what):
    return pytest.mark.xfail(strict=True, reason=f"owner decision: {what}")


@owner("a hidden layer is cut")
def test_what_is_not_on_screen_is_not_cut(context_initializer):
    """A student hides the layer with last week's part and presses Start."""
    machine = lab_machine(context_initializer)
    doc = Doc()
    old = Layer("last week")
    doc.add_layer(old)
    for layer, x in ((doc.active_layer, 20.0), (old, 200.0)):
        layer.workflow.set_steps([])
        add_step(context_initializer, layer)
        add_shape(layer, x=x)
    both = len(read_job(job_bytes(doc, machine)).cuts)

    old.set_visible(False)

    assert len(read_job(job_bytes(doc, machine)).cuts) == both / 2


@owner("Tab Power does nothing")
def test_tab_power_is_the_power_in_the_tabs(context_initializer):
    """A student sets 10 % so that the tabs are scored and break off
    cleanly. The laser stays off there, as with 0 %."""
    machine = lab_machine(context_initializer)
    jobs = []
    for power in (0.0, 0.1):
        doc = Doc()
        layer = doc.active_layer
        layer.workflow.set_steps([])
        step = add_step(context_initializer, layer)
        step.set_tab_power(power)
        shape = add_shape(layer)
        shape.tabs = [Tab(3.0, 1, 0.5)]
        shape.tabs_enabled = True
        jobs.append(job_bytes(doc, machine))

    assert jobs[0] != jobs[1]


@owner("Bidirectional Scan Offset does nothing")
def test_the_scan_offset_moves_every_other_row(context_initializer):
    """A student whose engraved letters have a comb edge types in the
    offset measured on a test card. The next engraving is the same."""
    machine = bundled_machine(context_initializer, "ilab-626")
    jobs = []
    for offset in (0.0, 0.5):
        doc = document(
            context_initializer,
            (
                "EngraveStep",
                {"line_interval_mm": 1.0, "bidir_x_offset_mm": offset},
            ),
        )
        jobs.append(build_rd_bytes(job_ops(doc, machine), machine, doc))

    assert jobs[0] != jobs[1]


@owner("a job past the bed is only warned about")
@pytest.mark.asyncio
async def test_a_job_that_leaves_the_bed_does_not_start(
    doc_editor, context_initializer, monkeypatch
):
    """The head stands in the corner and the part is 200 mm wider than
    the bed. The notice and the first move come together, so the head
    drives into the end of the axis with the laser on."""
    machine = lab_machine(context_initializer)
    width, _height = machine.axis_extents
    cut = Ops()
    cut.move_to(0, 0, 0)
    cut.line_to(width + 200, 10, 0)
    cmd = MachineCmd(doc_editor)
    said, sent = [], []

    def on_notice(_sender, message="", **_kwargs):
        said.append(message)

    class Driver:
        native_overscan = True

        async def run(self, encoded, doc, ops, on_command_done=None):
            sent.append(ops)

    doc_editor.notification_requested.connect(on_notice)
    monkeypatch.setattr(Machine, "driver", Driver())

    await cmd._execute_monitored_job(cut, machine, encoded=MagicMock())

    assert any("past the bed" in message for message in said)
    assert not sent
