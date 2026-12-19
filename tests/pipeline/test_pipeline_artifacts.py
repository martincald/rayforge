import asyncio
import logging
from pathlib import Path

import pytest
from raygeo.geo import Geometry

from swiftcut.core.doc import Doc
from swiftcut.core.source_asset import SourceAsset
from swiftcut.core.source_asset_segment import SourceAssetSegment
from swiftcut.core.step import Step
from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.core.workpiece import WorkPiece
from swiftcut.image import SVG_RENDERER
from swiftcut.pipeline.artifact import WorkPieceArtifactHandle
from swiftcut.pipeline.pipeline import Pipeline

logger = logging.getLogger(__name__)


@pytest.fixture(autouse=True)
def _zero_debounce(zero_debounce_delay):
    """Apply zero debounce delay to all tests in this file."""


@pytest.fixture
def real_workpiece():
    """Creates a lightweight WorkPiece with transforms, but no source."""
    workpiece = WorkPiece(name="real_workpiece.svg")
    return workpiece


@pytest.fixture
def doc():
    d = Doc()
    active_layer = d.active_layer
    assert active_layer.workflow is not None
    active_layer.workflow.set_steps([])
    return d


@pytest.mark.usefixtures("context_initializer")
class TestPipelineArtifacts:
    svg_data = b"""
    <svg width="50mm" height="30mm" xmlns="http://www.w3.org/2000/svg">
    <rect width="50" height="30" />
    </svg>"""

    def _setup_doc_with_workpiece(self, doc, workpiece):
        """Helper to correctly link a workpiece to a source within a doc."""
        source = SourceAsset(
            Path(workpiece.name),
            original_data=self.svg_data,
            renderer=SVG_RENDERER,
        )
        doc.add_asset(source)
        gen_config = SourceAssetSegment(
            source_asset_uid=source.uid,
            pristine_geometry=Geometry(),
            vectorization_spec=PassthroughSpec(),
        )
        workpiece.source_segment = gen_config
        workpiece.set_size(50, 30)
        workpiece.pos = 10, 20
        doc.active_layer.add_workpiece(workpiece)
        return doc.active_layer

    @pytest.mark.asyncio
    async def test_get_artifact_handle(
        self,
        doc,
        real_workpiece,
        task_mgr,
        context_initializer,
        contour_step_class,
    ):
        """Verifies retrieving a WorkPieceArtifactHandle after
        generation completes."""
        layer = self._setup_doc_with_workpiece(doc, real_workpiece)
        assert layer.workflow is not None
        step = contour_step_class.create(context_initializer)
        layer.workflow.add_step(step)

        pipeline = Pipeline(
            doc,
            task_mgr,
            context_initializer.artifact_store,
            context_initializer.machine,
        )

        # Wait for pipeline to settle
        deadline = asyncio.get_running_loop().time() + 10.0
        while (
            pipeline.is_busy and asyncio.get_running_loop().time() < deadline
        ):
            await asyncio.sleep(0.05)

        handle = pipeline.get_artifact_handle(step.uid, real_workpiece.uid)
        assert handle is not None
        assert isinstance(handle, WorkPieceArtifactHandle)
        assert handle.generation_size == real_workpiece.size

        await asyncio.to_thread(task_mgr.wait_until_settled, 5000)

    @pytest.mark.asyncio
    async def test_a_removed_workpiece_gives_up_its_artifact(
        self,
        doc,
        real_workpiece,
        task_mgr,
        context_initializer,
        contour_step_class,
    ):
        """
        Deleting a part used to leave its artifact in the store for the
        rest of the session; import, delete, import grew the process by
        every part ever imported (monkey batch A, 66-83 GB).
        """
        layer = self._setup_doc_with_workpiece(doc, real_workpiece)
        step = contour_step_class.create(context_initializer)
        layer.workflow.add_step(step)
        store = context_initializer.artifact_store
        pipeline = Pipeline(doc, task_mgr, store, context_initializer.machine)
        deadline = asyncio.get_running_loop().time() + 10.0
        while (
            pipeline.is_busy and asyncio.get_running_loop().time() < deadline
        ):
            await asyncio.sleep(0.05)
        handle = pipeline.get_artifact_handle(step.uid, real_workpiece.uid)
        assert handle is not None
        assert handle.key in store._handles

        layer.remove_child(real_workpiece)
        await asyncio.sleep(0.2)

        assert (
            pipeline.get_artifact_handle(step.uid, real_workpiece.uid) is None
        )
        assert handle.key not in store._handles
        await asyncio.to_thread(task_mgr.wait_until_settled, 5000)

    @pytest.mark.asyncio
    async def test_a_delivery_after_the_removal_keeps_no_artifact(
        self,
        doc,
        task_mgr,
        context_initializer,
        contour_step_class,
    ):
        """
        A workpiece output queued for the main thread before its
        workpiece was deleted lands after the deletion (the controller
        still finds the workpiece in the last build's map). The view
        manager ignores it; the pipeline used to put it in the store
        and keep the handle for the rest of the session (deferred
        item 5 of the many-shapes report). Replays that late delivery
        for every deleted workpiece, then counts what is left.
        """
        n = 6
        pieces = [WorkPiece(name=f"p{i}.svg") for i in range(n)]
        for piece in pieces:
            layer = self._setup_doc_with_workpiece(doc, piece)
        step = contour_step_class.create(context_initializer)
        layer.workflow.add_step(step)
        store = context_initializer.artifact_store
        pipeline = Pipeline(doc, task_mgr, store, context_initializer.machine)
        ctl = pipeline._intent_ctl
        delivered = {}

        def remember(sender, *, step, workpiece, output, generation_id):
            delivered[workpiece.uid] = (step, workpiece, output)

        ctl.workpiece_artifact_ready.connect(remember)
        deadline = asyncio.get_running_loop().time() + 10.0
        while (
            pipeline.is_busy and asyncio.get_running_loop().time() < deadline
        ):
            await asyncio.sleep(0.05)
        assert len(pipeline._wp_handles) == n
        assert set(delivered) == {p.uid for p in pieces}
        before = len(store._handles)

        for piece in pieces[:4]:
            layer.remove_child(piece)
            st, wp, output = delivered[piece.uid]
            # The queued main-thread callback runs after the removal.
            ctl._reattach(f"workpiece:{wp.uid}:{st.uid}", wp, output)
        await asyncio.to_thread(task_mgr.wait_until_settled, 5000)
        await asyncio.sleep(0.2)

        gone = {p.uid for p in pieces[:4]}
        assert not [k for k in pipeline._wp_handles if k[0] in gone]
        assert len(pipeline._wp_handles) == n - 4
        assert len(store._handles) == before - 4

    @pytest.mark.asyncio
    async def test_replacing_the_document_gives_up_the_artifacts(
        self,
        doc,
        real_workpiece,
        task_mgr,
        context_initializer,
        contour_step_class,
    ):
        """File > New or Open swaps the document: its parts' artifacts
        went on filling the store (monkey seeds 11-13)."""
        layer = self._setup_doc_with_workpiece(doc, real_workpiece)
        step = contour_step_class.create(context_initializer)
        layer.workflow.add_step(step)
        store = context_initializer.artifact_store
        pipeline = Pipeline(doc, task_mgr, store, context_initializer.machine)
        deadline = asyncio.get_running_loop().time() + 10.0
        while (
            pipeline.is_busy and asyncio.get_running_loop().time() < deadline
        ):
            await asyncio.sleep(0.05)
        handle = pipeline.get_artifact_handle(step.uid, real_workpiece.uid)
        assert handle is not None and handle.key in store._handles

        pipeline.doc = Doc()
        await asyncio.sleep(0.2)

        assert handle.key not in store._handles
        await asyncio.to_thread(task_mgr.wait_until_settled, 5000)

    @pytest.mark.asyncio
    async def test_get_artifact(
        self,
        doc,
        real_workpiece,
        task_mgr,
        context_initializer,
        contour_step_class,
    ):
        """Verifies retrieving the full WorkPieceArtifact after
        generation completes."""
        layer = self._setup_doc_with_workpiece(doc, real_workpiece)
        assert layer.workflow is not None
        step = contour_step_class.create(context_initializer)
        layer.workflow.add_step(step)

        pipeline = Pipeline(
            doc,
            task_mgr,
            context_initializer.artifact_store,
            context_initializer.machine,
        )

        deadline = asyncio.get_running_loop().time() + 10.0
        while (
            pipeline.is_busy and asyncio.get_running_loop().time() < deadline
        ):
            await asyncio.sleep(0.05)

        artifact = pipeline.get_artifact(step, real_workpiece)
        assert artifact is not None
        assert artifact.generation_id >= 1

        await asyncio.to_thread(task_mgr.wait_until_settled, 5000)

    @pytest.mark.asyncio
    async def test_get_artifact_handle_none_before_generation(
        self,
        doc,
        real_workpiece,
        mock_task_mgr,
        context_initializer,
        contour_step_class,
    ):
        """Verifies get_artifact_handle returns None when no step/workpiece
        has been added yet."""
        pipeline = Pipeline(
            doc,
            mock_task_mgr,
            context_initializer.artifact_store,
            context_initializer.machine,
        )

        assert (
            pipeline.get_artifact_handle("nonexistent", "nonexistent") is None
        )

    @pytest.mark.asyncio
    async def test_get_artifact_none_before_generation(
        self,
        doc,
        real_workpiece,
        mock_task_mgr,
        context_initializer,
        contour_step_class,
    ):
        """Verifies get_artifact returns None when no step/workpiece
        has been added yet."""
        pipeline = Pipeline(
            doc,
            mock_task_mgr,
            context_initializer.artifact_store,
            context_initializer.machine,
        )

        step = Step(typelabel="test")
        assert pipeline.get_artifact(step, real_workpiece) is None


async def _settle(pipeline, task_mgr):
    deadline = asyncio.get_running_loop().time() + 10.0
    await asyncio.sleep(0.05)
    while pipeline.is_busy and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.05)
    await asyncio.to_thread(task_mgr.wait_until_settled, 5000)
    await asyncio.sleep(0.1)


@pytest.mark.asyncio
@pytest.mark.usefixtures("context_initializer")
async def test_a_group_moved_to_another_layer_gives_up_the_old_steps(
    doc, task_mgr, context_initializer, contour_step_class
):
    """
    Codex finding 8: a group moved to a layer with other steps, by the
    batched history command. The removal is announced after the move,
    so its workpieces were all still in the document, and the old
    (workpiece, step) artifacts stayed retained by the pipeline and the
    view manager for the rest of the session. Undo brings them back.
    """
    from swiftcut.core.group import Group
    from swiftcut.core.layer import Layer
    from swiftcut.doceditor.layer_cmd import MoveItemsLayerCommand
    from swiftcut.pipeline.view.view_manager import ViewManager

    layer_a = doc.active_layer
    step_a = contour_step_class.create(context_initializer)
    layer_a.workflow.add_step(step_a)
    layer_b = Layer("B")
    doc.add_layer(layer_b)
    layer_b.workflow.set_steps([])
    step_b = contour_step_class.create(context_initializer)
    layer_b.workflow.add_step(step_b)
    helper = TestPipelineArtifacts()
    wp = WorkPiece(name="grouped.svg")
    helper._setup_doc_with_workpiece(doc, wp)
    group = Group(name="g")
    layer_a.add_child(group)
    group.add_child(wp)

    store = context_initializer.artifact_store
    pipeline = Pipeline(doc, task_mgr, store, context_initializer.machine)
    views = ViewManager(pipeline, store, context_initializer.machine)
    ctl = pipeline._intent_ctl
    delivered = {}

    def remember(sender, *, step, workpiece, output, generation_id):
        delivered[(workpiece.uid, step.uid)] = (step, workpiece, output)

    ctl.workpiece_artifact_ready.connect(remember)
    await _settle(pipeline, task_mgr)
    old = pipeline.get_artifact_handle(step_a.uid, wp.uid)
    assert old is not None
    assert (wp.uid, step_a.uid) in views._source_artifact_handles

    doc.history_manager.execute(
        MoveItemsLayerCommand([group], layer_b, layer_a)
    )
    await _settle(pipeline, task_mgr)

    assert pipeline.get_artifact_handle(step_b.uid, wp.uid) is not None
    assert pipeline.get_artifact_handle(step_a.uid, wp.uid) is None
    assert (wp.uid, step_a.uid) not in views._source_artifact_handles
    assert old.key not in store._handles, "nobody holds the old artifact"
    # The old layer's output, queued for the main thread before the
    # move, lands after it: not kept by either.
    st, w, output = delivered[(wp.uid, step_a.uid)]
    ctl._reattach(f"workpiece:{w.uid}:{st.uid}", w, output)
    assert pipeline.get_artifact_handle(step_a.uid, wp.uid) is None
    assert (wp.uid, step_a.uid) not in views._source_artifact_handles

    doc.history_manager.undo()
    await _settle(pipeline, task_mgr)
    assert pipeline.get_artifact_handle(step_a.uid, wp.uid) is not None
    assert (wp.uid, step_a.uid) in views._source_artifact_handles
    assert pipeline.get_artifact_handle(step_b.uid, wp.uid) is None
    assert (wp.uid, step_b.uid) not in views._source_artifact_handles
    views.shutdown()
    pipeline.shutdown()
