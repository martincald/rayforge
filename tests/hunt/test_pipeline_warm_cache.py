"""
A job never remembers an older document.

The pipeline keeps finished work and only redoes what changed. These
tests edit a document in a real editor the way the panels do and
compare what Start would send with the same document built from
nothing.
"""

import asyncio
from pathlib import Path

import pytest
from pipeline_harness import (
    F_SHAPE,
    add_shape,
    add_step,
    add_svg,
    cold_ops,
    empty_doc,
    job_strokes,
    lab_machine,
    place,
    polygon,
    sent_ops,
    strokes,
)

from swiftcut.core.group import Group
from swiftcut.core.layer import Layer
from swiftcut.core.undo import ChangePropertyCommand
from swiftcut.doceditor.editor import DocEditor
from swiftcut.image.dither import DitherAlgorithm
from swiftcut.image.svg.importer import SvgImporter
from swiftcut.machine.driver.ruida.ruida_encoder import build_rd_bytes
from swiftcut.machine.models.laser import Laser

# A dark-to-light ramp over a solid shape: every tone setting shows.
GREY_ART = b"""\
<svg width="40mm" height="30mm" viewBox="0 0 40 30"
 xmlns="http://www.w3.org/2000/svg">
<defs><linearGradient id="g"><stop offset="0" stop-color="#111"/>
<stop offset="1" stop-color="#eee"/></linearGradient></defs>
<rect width="40" height="15" fill="url(#g)"/>
<path fill="#000" d="M0 15 H32 V21 H8 V24 H24 V27 H8 V30 H0 Z"/>
<rect x="12" y="24" width="28" height="6" fill="#999"/></svg>"""

DARK_AND_LIGHT = b"""\
<svg width="60mm" height="30mm" viewBox="0 0 60 30"
 xmlns="http://www.w3.org/2000/svg">
<path fill="#fff" d="M0 0 H60 V30 H0 Z"/>
<path fill="#000" d="M5 5 H20 V25 H5 Z"/>
<path fill="#bbb" d="M30 5 H55 V25 H30 Z"/></svg>"""


@pytest.fixture(autouse=True)
def _no_debounce(zero_debounce_delay):
    pass


class Bench:
    """One editor, and the two ways to get its document's job."""

    def __init__(self, task_mgr, context):
        self.context = context
        self.machine = lab_machine(context, "ilab-614")
        self.doc = empty_doc()
        self.editor = DocEditor(task_mgr, context, doc=self.doc)

    @property
    def layer(self):
        return self.doc.active_layer

    async def driver_ready(self):
        """Until its driver is there, a machine's rows have a run-up."""
        for _ in range(500):
            if self.machine.driver.native_overscan:
                return
            await asyncio.sleep(0.01)
        raise RuntimeError("the machine has no driver")

    def switch_machine(self, name):
        self.machine = lab_machine(self.context, name)
        if self.editor.pipeline._machine is not self.machine:
            raise RuntimeError("the pipeline has not switched")

    async def sent(self) -> bytes:
        ops = await sent_ops(self.editor.pipeline)
        return build_rd_bytes(ops, self.machine, self.editor.doc)

    def fresh(self) -> bytes:
        doc = self.editor.doc
        return build_rd_bytes(cold_ops(doc, self.machine), self.machine, doc)

    def change(self, step, key, value):
        """What a row of the step's settings does."""
        setter = getattr(step, f"set_{key}", None)
        self.editor.history_manager.execute(
            ChangePropertyCommand(
                target=step,
                property_name=key,
                new_value=value,
                setter_method_name=f"set_{key}" if setter else None,
                name=key,
                on_change_callback=(
                    None if setter else lambda: step.updated.send(step)
                ),
            )
        )

    async def check_change(self, change) -> None:
        """Make a change that alters the job, and see it sent."""
        before = await self.sent()
        # Not an assert: an xfail must not hide a broken set-up.
        if before != self.fresh():
            raise RuntimeError("already different before the change")
        change()
        fresh = self.fresh()
        if fresh == before:
            raise RuntimeError("the change does not matter here")
        self.compare(await self.sent(), fresh)

    @staticmethod
    def compare(sent: bytes, fresh: bytes) -> None:
        # Not a plain assert on the two: pytest would print both files.
        same = sent == fresh
        assert same, f"{len(sent)} bytes sent, {len(fresh)} for a new start"


@pytest.fixture
def bench(task_mgr, context_initializer):
    made = Bench(task_mgr, context_initializer)
    yield made
    task_mgr.wait_until_settled(5000)
    made.editor.cleanup()


def _add_plate_with_hole(parent):
    outline = polygon(F_SHAPE)
    outline.extend(
        polygon(((0.05, 0.05), (0.15, 0.05), (0.15, 0.15), (0.05, 0.15)))
    )
    part = add_shape(parent, F_SHAPE, place(20, 30, 40, 50))
    part._edited_boundaries = outline
    return part


def _turn_on(step, transformer: str) -> None:
    for item in (
        step.per_workpiece_transformers_dicts
        + step.per_step_transformers_dicts
    ):
        if item["name"] == transformer:
            item["enabled"] = True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key, value, given",
    [
        ("invert", True, {}),
        ("auto_levels", False, {}),
        ("black_point", 60, {"auto_levels": False}),
        ("white_point", 150, {"auto_levels": False}),
        ("threshold", 60, {"depth_mode": "CONSTANT_POWER"}),
        (
            "dither_algorithm",
            DitherAlgorithm.BAYER4,
            {"depth_mode": "DITHER"},
        ),
    ],
    ids=[
        "invert",
        "auto_levels",
        "black_point",
        "white_point",
        "threshold",
        "dither_algorithm",
    ],
)
async def test_an_engraving_tone_setting_reaches_the_job(
    bench, key, value, given
):
    step = add_step(
        bench.context, bench.layer, "EngraveStep", line_interval_mm=0.5
    )
    for name, setting in given.items():
        bench.change(step, name, setting)
    add_svg(bench.doc, bench.layer, GREY_ART, place(20, 20, 40, 30))

    await bench.check_change(lambda: bench.change(step, key, value))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key, value, given",
    [
        ("override_threshold", True, {}),
        ("threshold", 0.9, {"override_threshold": True}),
    ],
    ids=["switch", "threshold"],
)
async def test_rescan_content_reaches_the_cut(bench, key, value, given):
    """Rescan Content: cut what is dark in the picture, not every line."""
    step = add_step(bench.context, bench.layer, "ContourStep")
    for name, setting in given.items():
        bench.change(step, name, setting)
    result = SvgImporter(DARK_AND_LIGHT, Path("a.svg")).get_doc_items()
    assert result is not None and result.payload is not None
    bench.doc.add_asset(result.payload.source)
    for item in result.payload.items:
        bench.layer.add_child(item)

    await bench.check_change(lambda: bench.change(step, key, value))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind, changes",
    [
        (
            "ContourStep",
            {
                "power": 0.33,
                "min_power": 0.07,
                "cut_speed": 700,
                "air_assist": True,
                "overcut": 2.0,
                "cut_side": "OUTSIDE",
                "remove_inner_paths": True,
            },
        ),
        (
            "EngraveStep",
            {
                "power": 0.33,
                "cut_speed": 90,
                "scan_angle": 30.0,
                "depth_mode": "CONSTANT_POWER",
                "line_interval_mm": 0.8,
                "cross_hatch": True,
            },
        ),
    ],
    ids=["cut", "engrave"],
)
async def test_every_other_setting_reaches_the_job(bench, kind, changes):
    await bench.driver_ready()
    step = add_step(bench.context, bench.layer, kind)
    if kind == "ContourStep":
        _add_plate_with_hole(bench.layer)
    else:
        add_svg(bench.doc, bench.layer, GREY_ART, place(20, 20, 40, 30))

    for key, value in changes.items():
        before = bench.fresh()
        await bench.check_change(
            lambda key=key, value=value: bench.change(step, key, value)
        )
        bench.editor.history_manager.undo()
        bench.compare(await bench.sent(), before)


@pytest.mark.asyncio
async def test_a_new_scan_mode_reaches_the_job(bench):
    """Not in Power Modulation, which always sweeps the whole row."""
    step = add_step(
        bench.context, bench.layer, "EngraveStep", depth_mode="CONSTANT_POWER"
    )
    add_svg(bench.doc, bench.layer, GREY_ART, place(20, 20, 40, 30))
    await bench.check_change(
        lambda: bench.change(step, "scan_mode", "FULL_SWEEP")
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("spot", [(0.15, 0.1), (0.1, 0.15)])
async def test_a_new_spot_size_reaches_the_engraving(bench, spot):
    """Machine settings > Head: the dots are as wide as the spot."""
    head = bench.machine.heads[0]
    head.set_spot_size(0.1, 0.1)
    add_step(
        bench.context,
        bench.layer,
        "EngraveStep",
        line_interval_mm=0.5,
        depth_mode="DITHER",
    )
    add_svg(bench.doc, bench.layer, GREY_ART, place(20, 20, 40, 30))

    await bench.check_change(lambda: head.set_spot_size(*spot))


@pytest.mark.asyncio
async def test_the_layers_are_cut_in_the_order_they_are_listed(bench):
    """Drag the second layer above the first in the Layers tab."""
    big = bench.layer
    small = Layer(name="small")
    bench.doc.add_child(small)
    small.workflow.set_steps([])
    for layer, size in ((big, 60), (small, 10)):
        add_step(bench.context, layer)
        add_shape(layer, F_SHAPE, place(size * 5, 20, size, size))
    widths = [
        round(float(line[:, 1].max() - line[:, 1].min()))
        for line in strokes(await bench.sent())
    ]
    if widths != [60, 10]:
        raise RuntimeError(f"unexpected first job: {widths}")

    bench.editor.layer.reorder_layers([small, big])

    widths = [
        round(float(line[:, 1].max() - line[:, 1].min()))
        for line in strokes(await bench.sent())
    ]
    assert widths == [10, 60]


@pytest.mark.asyncio
async def test_a_moved_group_is_cropped_where_it_is_now(bench):
    """
    A part in a group half over the bed's edge, Crop to Stock on:
    the part itself never changes, only the group does.
    """
    step = add_step(bench.context, bench.layer)
    _turn_on(step, "CropTransformer")
    bed_width, _height = bench.machine.axis_extents
    group = Group(name="combined")
    bench.layer.add_child(group)
    for left in (150, 90):
        add_shape(group, F_SHAPE, place(bed_width - left, 100, 40, 50))

    await bench.check_change(
        lambda: bench.editor.transform.nudge_items([group], 130.0, 0.0)
    )


@pytest.mark.asyncio
async def test_the_other_laser_crops_to_its_own_bed(bench):
    """The ilab-626's bed is narrower than the part's place."""
    step = add_step(bench.context, bench.layer)
    _turn_on(step, "CropTransformer")
    add_shape(bench.layer, F_SHAPE, place(20, 30, 40, 50))
    add_shape(bench.layer, F_SHAPE, place(880, 30, 60, 50))

    await bench.check_change(lambda: bench.switch_machine("ilab-626"))


@pytest.mark.asyncio
async def test_a_newer_copy_of_a_project_cuts_what_is_in_it(bench, tmp_path):
    """
    Save, delete a hole, save as a second file, then open one file
    after the other: the second must not get the first one's hole.
    """
    add_step(bench.context, bench.layer)
    part = _add_plate_with_hole(bench.layer)
    first, second = tmp_path / "v1.ryp", tmp_path / "v2.ryp"
    file = bench.editor.file
    assert file.save_project_to_path(first)
    bench.editor.edit.delete_contours(part, {1})
    assert file.save_project_to_path(second)

    assert file.load_project_from_path(first)
    if len(strokes(await bench.sent())) != 2:
        raise RuntimeError("the first file's hole is not cut")
    assert file.load_project_from_path(second)

    if len(job_strokes(bench.editor.doc, bench.machine)) != 1:
        raise RuntimeError("the second file still has the hole")
    assert len(strokes(await bench.sent())) == 1


@pytest.mark.asyncio
async def test_the_other_laser_head_is_selected(bench):
    """Only for a machine with two heads; the shop's have one."""
    second = Laser()
    second.tool_number = 1
    second.set_spot_size(*bench.machine.heads[0].spot_size_mm)
    bench.machine.add_head(second)
    step = add_step(bench.context, bench.layer)
    add_shape(bench.layer)

    await bench.check_change(
        lambda: bench.change(step, "selected_head_uid", second.uid)
    )


@pytest.mark.asyncio
async def test_an_exported_job_is_the_document_on_the_canvas(
    bench, tmp_path, task_mgr
):
    """
    "Auto-update operations" off: Start is greyed out until F5, and
    Export must not quietly write the job from before the edit.
    """
    add_step(bench.context, bench.layer)
    part = add_shape(bench.layer, F_SHAPE, place(20, 30, 40, 50))
    await bench.sent()
    bench.context.config.set_auto_pipeline(False)
    bench.editor.transform.set_size([part], 80.0, 100.0)
    target = tmp_path / "job.rd"

    bench.editor.file.export_rd_to_path(target)
    await asyncio.to_thread(task_mgr.wait_until_settled, 5000)

    if target.exists():
        bench.compare(target.read_bytes(), bench.fresh())
