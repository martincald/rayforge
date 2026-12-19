"""
A real Pipeline and ViewManager: what the views hold after the
IntentController stopped delivering unchanged workpiece artifacts.

The handle the view manager tracks for (workpiece, step) must stay put
over a rebuild that changed nothing, change when the step's speed is
edited, and exist again after a delete that is undone (the view manager
drops its handles on removal).
"""

import asyncio
from pathlib import Path

import pytest
from raygeo.geo import Geometry

from swiftcut.core.doc import Doc
from swiftcut.core.source_asset import SourceAsset
from swiftcut.core.source_asset_segment import SourceAssetSegment
from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.core.workpiece import WorkPiece
from swiftcut.image import SVG_RENDERER
from swiftcut.pipeline.artifact import RenderContext
from swiftcut.pipeline.pipeline import Pipeline
from swiftcut.pipeline.view.view_manager import ViewManager

SVG = b"""<svg width="50mm" height="30mm" xmlns="http://www.w3.org/2000/svg">
<rect width="50" height="30" /></svg>"""


@pytest.fixture(autouse=True)
def _zero_debounce(zero_debounce_delay):
    pass


async def _settle(pipeline, task_mgr, timeout=15.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    await asyncio.sleep(0.1)
    while pipeline.is_busy and loop.time() < deadline:
        await asyncio.sleep(0.05)
    await asyncio.to_thread(task_mgr.wait_until_settled, 5000)
    await asyncio.sleep(0.1)


@pytest.mark.asyncio
async def test_views_keep_unchanged_artifacts_and_get_changed_ones(
    task_mgr, context_initializer, contour_step_class
):
    doc = Doc()
    layer = doc.active_layer
    assert layer.workflow is not None
    layer.workflow.set_steps([])
    wp = WorkPiece(name="r.svg")
    source = SourceAsset(
        Path(wp.name), original_data=SVG, renderer=SVG_RENDERER
    )
    doc.add_asset(source)
    wp.source_segment = SourceAssetSegment(
        source_asset_uid=source.uid,
        pristine_geometry=Geometry(),
        vectorization_spec=PassthroughSpec(),
    )
    wp.set_size(50, 30)
    wp.pos = 10, 20
    layer.add_workpiece(wp)
    step = contour_step_class.create(context_initializer)
    layer.workflow.add_step(step)

    pipeline = Pipeline(
        doc,
        task_mgr,
        context_initializer.artifact_store,
        context_initializer.machine,
    )
    vm = ViewManager(
        pipeline,
        context_initializer.artifact_store,
        context_initializer.machine,
    )
    ctl = pipeline._intent_ctl
    cid = (wp.uid, step.uid)
    try:
        await _settle(pipeline, task_mgr)
        first = vm._source_artifact_handles[cid].key
        # The artifact arrived before the view manager had a render
        # context; the canvas asks for the view once there is one.
        assert cid not in vm._view_entries
        vm.update_render_context(
            RenderContext(
                pixels_per_mm=(10.0, 10.0),
                show_travel_moves=False,
                margin_px=0,
                color_set_dict={},
            )
        )
        vm.ensure_view(*cid)
        await _settle(pipeline, task_mgr)
        assert cid in vm._view_entries

        # A rebuild that changes nothing: same handle, still there.
        skipped = ctl.stats["wp_skipped"]
        delivered = ctl.stats["wp_delivered"]
        pipeline.recalculate()
        await _settle(pipeline, task_mgr)
        assert ctl.stats["wp_skipped"] == skipped + 1
        assert ctl.stats["wp_delivered"] == delivered
        assert vm._source_artifact_handles[cid].key == first
        assert vm._view_entries[cid].source_handle.key == first

        # A speed edit: new artifact, new handle, the view re-rendered
        # when the canvas asks for it.
        step.set_cut_speed(step.cut_speed + 100)
        await _settle(pipeline, task_mgr)
        second = vm._source_artifact_handles[cid].key
        assert second != first
        vm.ensure_view(*cid)
        await _settle(pipeline, task_mgr)
        assert vm._view_entries[cid].source_handle.key == second

        # Delete, then undo (re-add): the views get it again.
        layer.remove_child(wp)
        await _settle(pipeline, task_mgr)
        assert cid not in vm._source_artifact_handles
        assert cid not in vm._view_entries
        layer.add_child(wp)
        await _settle(pipeline, task_mgr)
        assert cid in vm._source_artifact_handles
        vm.ensure_view(*cid)
        await _settle(pipeline, task_mgr)
        assert vm._view_entries[cid].source_handle.key == (
            vm._source_artifact_handles[cid].key
        )

        # A forced recalculate delivers everything again.
        delivered = ctl.stats["wp_delivered"]
        pipeline.recalculate(force=True)
        await _settle(pipeline, task_mgr)
        assert ctl.stats["wp_delivered"] == delivered + 1
    finally:
        vm.shutdown()
        pipeline.shutdown()
