"""Projects of the versions before SwiftCut 0.1, from tests/assets."""

import asyncio

import pytest
from files_harness import ASSETS, an_editor, lab_machine


def _step_types(doc) -> list[str]:
    return [
        type(step).__name__ for layer in doc.layers for step in layer.workflow
    ]


@pytest.mark.parametrize(
    ("name", "types"),
    [
        ("twolayer", ["EngraveStep", "ContourStep"]),
        (
            "allsteps-v1.0.2",
            [
                "ContourStep",  # "Contour"
                "EngraveStep",  # "Engrave (Raster)"
                "EngraveStep",  # "Engrave (Depth-Aware)"
                "EngraveStep",  # "Engrave (Dither)"
                "ContourStep",  # "Shrink Wrap", which is no longer there
                "FrameStep",  # "Frame Outline"
            ],
        ),
    ],
)
@pytest.mark.asyncio
async def test_an_old_engraving_opens_as_an_engraving(
    context_initializer, task_mgr, name, types
):
    lab_machine(context_initializer)
    with an_editor(task_mgr, context_initializer) as editor:
        assert editor.file.load_project_from_path(ASSETS / f"{name}.ryp")
        assert _step_types(editor.doc) == types
        for layer in editor.doc.layers:
            for step in layer.workflow:
                assert step.power == 1.0
                assert getattr(step, "max_power_level", 1.0) == 1.0
        # Its job: seconds of tracing on a slow Mac.
        assert await asyncio.to_thread(task_mgr.wait_until_settled, 60_000)
