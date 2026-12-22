"""
The first switch to the other lab laser with an engraving open.

The machine's driver is built in a task while the pipeline already works
the drawing out for it. Until then the machine has a NoDeviceDriver,
which does not overscan by itself, so the app adds its own run-up to
every row. The Ruida driver adds one too: once it is there, the rows must
be worked out again without the app's (driver_native_overscan is in no
compute token).
"""

import asyncio
import copy

import pytest
from pipeline_harness import (
    BUNDLED_PROFILES,
    F_SHAPE,
    add_shape,
    add_step,
    cold_ops,
    empty_doc,
    place,
    sent_ops,
)

from swiftcut.doceditor.editor import DocEditor
from swiftcut.machine.driver.ruida.ruida_driver import RuidaDriver
from swiftcut.machine.driver.ruida.ruida_encoder import build_rd_bytes
from swiftcut.machine.models.controller import MachineController
from swiftcut.machine.models.machine import Machine


def _lab_machines(context) -> dict[str, Machine]:
    """Both shop machines as shipped, but never connecting."""
    manager = context.machine_mgr
    result = {}
    for profile in BUNDLED_PROFILES:
        data = copy.deepcopy(profile)
        data["machine"]["auto_connect"] = False
        machine = Machine.from_dict(data, context=context)
        for old in list(manager.machines.values()):
            if old.name == machine.name:
                del manager.machines[old.id]
        manager.add_machine(machine)
        result[machine.name] = machine
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("depth_mode", ["CONSTANT_POWER", "POWER_MODULATION"])
async def test_an_engraving_after_a_machine_switch(
    task_mgr, context_initializer, monkeypatch, depth_mode
):
    context = context_initializer
    machines = _lab_machines(context)
    first, second = machines["ilab-626"], machines["ilab-614"]
    context.config.set_machine(first)
    doc = empty_doc()
    editor = DocEditor(task_mgr, context, doc=doc)
    pipeline = editor.pipeline
    add_shape(doc.active_layer, F_SHAPE, place(300, 300, 40, 50))
    add_step(context, doc.active_layer, "EngraveStep", depth_mode=depth_mode)

    async def settled():
        await asyncio.sleep(0.6)
        for _ in range(1000):
            await asyncio.sleep(0.01)
            if not pipeline.is_busy:
                return
        raise RuntimeError("the build does not end")

    await settled()
    # The order both take is a race; a driver that needs a moment (a
    # library to load, a slow disk) decides it here.
    build_driver = MachineController.rebuild_driver

    async def slowly(controller, *args, **kwargs):
        await asyncio.sleep(1.0)
        return await build_driver(controller, *args, **kwargs)

    monkeypatch.setattr(MachineController, "rebuild_driver", slowly)
    assert context.machine_mgr.set_active_machine(second)
    await settled()
    await asyncio.sleep(1.0)
    await settled()
    if not isinstance(second.driver, RuidaDriver):
        raise RuntimeError("the driver was never built")  # noqa: TRY004

    sent, right = await sent_ops(pipeline), cold_ops(doc, second)
    assert sent.rect() == pytest.approx(right.rect(), abs=0.01), (
        "the job's box, which is laid at the head, is not the drawing's"
    )
    assert build_rd_bytes(sent, second, doc) == build_rd_bytes(
        right, second, doc
    )
    editor.cleanup()
