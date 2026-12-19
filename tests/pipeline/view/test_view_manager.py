import logging
import uuid
from dataclasses import replace
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from raygeo.ops import Ops

from swiftcut.core.doc import Doc
from swiftcut.pipeline.artifact import (
    RenderContext,
    WorkPieceArtifact,
    WorkPieceArtifactHandle,
    WorkPieceViewArtifactHandle,
)
from swiftcut.pipeline.pipeline import Pipeline
from swiftcut.pipeline.view.view_compute import (
    render_workpiece_view_in_process,
)
from swiftcut.pipeline.view.view_manager import (
    MAX_CONCURRENT_VIEW_RENDERS,
    ViewEntry,
    ViewManager,
)
from swiftcut.shared.util.render_budget import budget


@pytest.fixture
def mock_pipeline():
    pipeline = MagicMock()
    pipeline.task_manager = MagicMock()
    pipeline.task_manager.cancel_task = MagicMock()
    pipeline.task_manager.get_task = MagicMock(return_value=None)
    pipeline.task_manager.run_thread = MagicMock()
    pipeline.workpiece_artifact_ready = MagicMock()
    pipeline.workpiece_artifact_ready.connect = MagicMock()
    pipeline.workpiece_starting = MagicMock()
    pipeline.workpiece_starting.connect = MagicMock()
    return pipeline


@pytest.fixture
def mock_store():
    store = MagicMock()
    store.retain = MagicMock()
    store.release = MagicMock()
    store.get = MagicMock()
    store.put = MagicMock()
    return store


@pytest.fixture
def mock_machine():
    return MagicMock()


@pytest.fixture
def view_manager(mock_pipeline, mock_store, mock_machine):
    with patch.object(
        ViewManager, "_connect_pipeline_signals", lambda x: None
    ):
        vm = ViewManager(
            mock_pipeline,
            mock_store,
            mock_machine,
        )
    return vm


@pytest.fixture
def source_handle():
    return WorkPieceArtifactHandle(
        key="source_shm",
        handle_class_name="WorkPieceArtifactHandle",
        artifact_type_name="WorkPieceArtifact",
        is_scalable=True,
        source_dimensions=(10, 10),
        generation_size=(10, 10),
        generation_id=0,
    )


@pytest.fixture
def context():
    return RenderContext(
        pixels_per_mm=(10.0, 10.0),
        show_travel_moves=False,
        margin_px=0,
        color_set_dict={},
    )


def setup_view_manager_with_source(
    view_manager, wp_uid, source_handle, context, step_uid
):
    view_manager._source_artifact_handles[(wp_uid, step_uid)] = source_handle
    view_manager._current_view_context = context
    return view_manager._get_task_key(wp_uid, step_uid)


def test_view_manager_requests_vector_render(
    view_manager,
    mock_store,
    source_handle,
    context,
):
    step_uid = str(uuid.uuid4())
    wp_uid = str(uuid.uuid4())
    setup_view_manager_with_source(
        view_manager, wp_uid, source_handle, context, step_uid
    )

    view_manager.request_view_render(wp_uid, step_uid)

    view_manager._task_manager.run_thread.assert_called_once()
    call_args = view_manager._task_manager.run_thread.call_args
    assert call_args.args[0] is render_workpiece_view_in_process
    assert len(call_args.args) >= 3


def test_view_manager_handles_events_and_completion(
    view_manager,
    mock_store,
    source_handle,
    context,
):
    step_uid = str(uuid.uuid4())
    wp_uid = str(uuid.uuid4())
    setup_view_manager_with_source(
        view_manager, wp_uid, source_handle, context, step_uid
    )
    key = view_manager._get_task_key(wp_uid, step_uid)

    view_manager.request_view_render(wp_uid, step_uid)

    view_manager._task_manager.run_thread.assert_called_once()
    call_kwargs = view_manager._task_manager.run_thread.call_args.kwargs
    when_done_cb = call_kwargs["when_done"]

    bitmap = np.zeros((20, 20, 4), dtype=np.uint8)
    mock_task = MagicMock()
    mock_task.key = key
    mock_task.get_status.return_value = "completed"
    mock_task.result.return_value = (bitmap, (0, 0, 10.0, 10.0), (10.0, 10.0))

    finished_handler = MagicMock()
    view_manager.generation_finished.connect(finished_handler)

    when_done_cb(mock_task)

    finished_handler.assert_called_once()
    assert finished_handler.call_args.kwargs["key"] == key


def test_adoption_failure_does_not_crash(
    view_manager,
    mock_store,
    source_handle,
    context,
):
    step_uid = str(uuid.uuid4())
    wp_uid = str(uuid.uuid4())
    setup_view_manager_with_source(
        view_manager, wp_uid, source_handle, context, step_uid
    )
    key = view_manager._get_task_key(wp_uid, step_uid)

    view_manager.request_view_render(wp_uid, step_uid)

    view_manager._task_manager.run_thread.assert_called_once()
    call_kwargs = view_manager._task_manager.run_thread.call_args.kwargs
    when_done_cb = call_kwargs["when_done"]

    mock_task = MagicMock()
    mock_task.key = key
    mock_task.get_status.return_value = "completed"
    mock_task.result.return_value = None

    # Should not crash even with a failed task result
    when_done_cb(mock_task)


def _requested_render(view_manager, source_handle, context):
    """A view render asked for; returns its ids and when_done."""
    step_uid = str(uuid.uuid4())
    wp_uid = str(uuid.uuid4())
    setup_view_manager_with_source(
        view_manager, wp_uid, source_handle, context, step_uid
    )
    view_manager.request_view_render(wp_uid, step_uid)
    call_kwargs = view_manager._task_manager.run_thread.call_args.kwargs
    return wp_uid, step_uid, call_kwargs["when_done"]


def _done_task(result):
    task = MagicMock()
    task.get_status.return_value = "completed"
    task.result.return_value = result
    return task


def test_an_empty_render_says_the_view_is_finished(
    view_manager, mock_store, source_handle, context
):
    """A new artifact that renders nothing must take the old picture
    off the canvas: the canvas hears the view is finished."""
    wp_uid, step_uid, when_done = _requested_render(
        view_manager, source_handle, context
    )
    finished = MagicMock()
    view_manager.generation_finished.connect(finished)
    when_done(_done_task(None))
    finished.assert_called_once()
    assert view_manager.get_view_bitmap(wp_uid, step_uid) is None


def test_a_render_finishing_after_its_view_was_removed_is_dropped(
    view_manager, mock_store, source_handle, context
):
    """Deleted, or File > New, while it rendered: the bitmap is not
    kept, counted or announced."""
    wp_uid, step_uid, when_done = _requested_render(
        view_manager, source_handle, context
    )
    view_manager._remove_view_entry((wp_uid, step_uid))
    finished = MagicMock()
    view_manager.generation_finished.connect(finished)
    bitmap = np.ones((20, 20, 4), dtype=np.uint8)
    when_done(_done_task((bitmap, (0, 0, 10.0, 10.0), (10.0, 10.0))))
    finished.assert_not_called()
    assert ("view", wp_uid, step_uid) not in budget
    assert view_manager.get_view_bitmap(wp_uid, step_uid) is None


def test_a_render_finishing_after_a_newer_request_is_dropped(
    view_manager, mock_store, source_handle, context
):
    """Asked for again at another zoom while it rendered: the older
    bitmap must not be shown as the newer one."""
    wp_uid, step_uid, old_done = _requested_render(
        view_manager, source_handle, context
    )
    view_manager._current_view_context = replace(
        context, pixels_per_mm=(20.0, 20.0)
    )
    view_manager.request_view_render(wp_uid, step_uid)
    finished = MagicMock()
    view_manager.generation_finished.connect(finished)
    bitmap = np.ones((20, 20, 4), dtype=np.uint8)
    old_done(_done_task((bitmap, (0, 0, 10.0, 10.0), (10.0, 10.0))))
    finished.assert_not_called()
    assert view_manager.get_view_bitmap(wp_uid, step_uid) is None


def test_an_empty_view_is_not_rendered_again_for_the_same_artifact(
    view_manager, mock_store, source_handle, context
):
    """The canvas draws once more after an empty view and asks for it
    again: with the same artifact and context nothing is rendered."""
    step_uid = str(uuid.uuid4())
    wp_uid = str(uuid.uuid4())
    setup_view_manager_with_source(
        view_manager, wp_uid, source_handle, context, step_uid
    )
    run_thread = view_manager._task_manager.run_thread
    view_manager.ensure_view(wp_uid, step_uid)
    assert run_thread.call_count == 1
    run_thread.call_args.kwargs["when_done"](_done_task(None))
    view_manager.ensure_view(wp_uid, step_uid)
    view_manager.ensure_view(wp_uid, step_uid)
    assert run_thread.call_count == 1


def test_a_replacement_queued_behind_others_renders_in_the_end(
    view_manager, mock_store, source_handle, context
):
    """A newer artifact asked for while every render slot is taken,
    behind another view: the older render finishing first is shown
    until then (as it was before), and the newer one replaces it."""
    wp_uid, step_uid, old_done = _requested_render(
        view_manager, source_handle, context
    )
    sem = view_manager._render_semaphore
    taken = 0
    while sem.acquire(blocking=False):
        taken += 1
    other_wp, other_step = str(uuid.uuid4()), str(uuid.uuid4())
    setup_view_manager_with_source(
        view_manager, other_wp, source_handle, context, other_step
    )
    view_manager.request_view_render(other_wp, other_step)
    newer = WorkPieceArtifactHandle(
        key="newer_shm",
        handle_class_name="WorkPieceArtifactHandle",
        artifact_type_name="WorkPieceArtifact",
        is_scalable=True,
        source_dimensions=(10, 10),
        generation_size=(10, 10),
        generation_id=1,
    )
    view_manager._source_artifact_handles[(wp_uid, step_uid)] = newer
    view_manager.request_view_render(wp_uid, step_uid)
    assert len(view_manager._pending_render_queue) == 2

    old = np.full((20, 20, 4), 1, dtype=np.uint8)
    old_done(_done_task((old, (0, 0, 10.0, 10.0), (10.0, 10.0))))
    shown = view_manager.get_view_bitmap(wp_uid, step_uid)
    assert shown is not None and shown[0] is old
    for _ in range(taken):
        sem.release()
    view_manager._drain_pending_render_queue()
    calls = view_manager._task_manager.run_thread.call_args_list
    newer_done = calls[-1].kwargs["when_done"]
    new = np.full((20, 20, 4), 2, dtype=np.uint8)
    newer_done(_done_task((new, (0, 0, 10.0, 10.0), (10.0, 10.0))))
    result = view_manager.get_view_bitmap(wp_uid, step_uid)
    assert result is not None and result[0] is new


def test_multiple_view_artifact_updated_events(
    view_manager,
    mock_store,
    source_handle,
    context,
):
    step_uid = str(uuid.uuid4())
    wp_uid = str(uuid.uuid4())
    setup_view_manager_with_source(
        view_manager, wp_uid, source_handle, context, step_uid
    )

    updated_handler = MagicMock()
    view_manager.view_artifact_updated.connect(updated_handler)

    view_manager.view_artifact_updated.send(
        view_manager, step_uid=step_uid, workpiece_uid=wp_uid
    )
    view_manager.view_artifact_updated.send(
        view_manager, step_uid=step_uid, workpiece_uid=wp_uid
    )
    view_manager.view_artifact_updated.send(
        view_manager, step_uid=step_uid, workpiece_uid=wp_uid
    )

    assert updated_handler.call_count == 3
    for call in updated_handler.call_args_list:
        assert call.kwargs["step_uid"] == step_uid
        assert call.kwargs["workpiece_uid"] == wp_uid


def test_progressive_rendering_sends_multiple_updates(
    view_manager,
    mock_store,
    source_handle,
    context,
):
    step_uid = str(uuid.uuid4())
    wp_uid = str(uuid.uuid4())

    created_handler = MagicMock()
    updated_handler = MagicMock()
    view_manager.view_artifact_created.connect(created_handler)
    view_manager.view_artifact_updated.connect(updated_handler)

    view_handle = WorkPieceViewArtifactHandle(
        key="test_progressive",
        bbox_mm=(0, 0, 1, 1),
        workpiece_size_mm=(1.0, 1.0),
        handle_class_name="WorkPieceViewArtifactHandle",
        artifact_type_name="WorkPieceViewArtifact",
        generation_id=0,
    )

    view_manager.view_artifact_created.send(
        view_manager,
        handle=view_handle,
        step_uid=step_uid,
        workpiece_uid=wp_uid,
    )

    created_handler.assert_called_once()

    view_manager.view_artifact_updated.send(
        view_manager,
        step_uid=step_uid,
        workpiece_uid=wp_uid,
        handle=view_handle,
    )
    view_manager.view_artifact_updated.send(
        view_manager,
        step_uid=step_uid,
        workpiece_uid=wp_uid,
        handle=view_handle,
    )
    view_manager.view_artifact_updated.send(
        view_manager,
        step_uid=step_uid,
        workpiece_uid=wp_uid,
        handle=view_handle,
    )

    assert updated_handler.call_count == 3
    for call in updated_handler.call_args_list:
        assert call.kwargs["step_uid"] == step_uid
        assert call.kwargs["workpiece_uid"] == wp_uid
        assert call.kwargs["handle"] is not None


def test_live_render_context_established_on_view_creation(
    view_manager,
    mock_store,
    source_handle,
    context,
):
    step_uid = str(uuid.uuid4())
    wp_uid = str(uuid.uuid4())
    composite_id = (wp_uid, step_uid)
    entry = ViewEntry(render_context=context)
    view_manager._view_entries[composite_id] = entry

    assert entry.render_context == context


def test_update_render_context_triggers_renders(view_manager, source_handle):
    wp_uid = str(uuid.uuid4())
    step_uid = str(uuid.uuid4())
    composite_id = (wp_uid, step_uid)
    view_manager._source_artifact_handles[composite_id] = source_handle

    context = RenderContext(
        pixels_per_mm=(10.0, 10.0),
        show_travel_moves=False,
        margin_px=0,
        color_set_dict={},
    )

    view_manager.update_render_context(context)

    assert view_manager._current_view_context == context
    assert view_manager._view_generation_id == 1


def test_update_render_context_renders_nothing(view_manager, source_handle):
    """
    A new context (a zoom) rendered every view of the document at the
    new resolution, in view or not: 3000 renders per zoom level at 3000
    shapes, and gigabytes at the largest zoom. Views render when the
    canvas draws their workpiece and asks (ensure_view).
    """
    for key in (("a", "s"), ("b", "s")):
        view_manager._source_artifact_handles[key] = source_handle
    view_manager._view_entries[("a", "s")] = ViewEntry()
    context = RenderContext(
        pixels_per_mm=(10.0, 10.0),
        show_travel_moves=False,
        margin_px=0,
        color_set_dict={},
    )
    with patch.object(view_manager, "request_view_render") as req:
        assert view_manager.update_render_context(context) is True
        assert view_manager.update_render_context(context) is False
    req.assert_not_called()


def test_ensure_view_renders_once_per_context_and_artifact(
    view_manager, source_handle
):
    """
    A view asked for by the canvas renders once for a context,
    resolution and source artifact, also one delivered before there was
    a context (the pipeline delivers an artifact only once).
    """
    key = ("b", "s")
    view_manager._source_artifact_handles[key] = source_handle
    view_manager.ensure_view(*key)  # no context yet: nothing to do
    context = RenderContext(
        pixels_per_mm=(10.0, 10.0),
        show_travel_moves=False,
        margin_px=0,
        color_set_dict={},
    )
    view_manager.update_render_context(context)
    with patch.object(view_manager, "request_view_render") as req:
        view_manager.ensure_view(*key)
        view_manager.ensure_view(*key)
        view_manager.ensure_view(*key, (4.0, 4.0))
    assert [c.args for c in req.call_args_list] == [
        ("b", "s", None),
        ("b", "s", (4.0, 4.0)),
    ]


def test_view_source_gives_what_the_view_renders_from(
    view_manager, mock_pipeline, mock_store, source_handle
):
    """The canvas renders regions of a view (tiles) from the artifact,
    laser and layer the view itself renders from."""
    artifact = MagicMock()
    mock_store.get.return_value = artifact
    mock_pipeline.doc.get_laser_uid_for_step.return_value = "laser"
    mock_pipeline.doc.get_layer_uid_for_step.return_value = "layer"
    assert view_manager.view_source("b", "s") is None
    view_manager._source_artifact_handles[("b", "s")] = source_handle
    assert view_manager.view_source("b", "s") == (
        "source_shm",
        artifact,
        "laser",
        "layer",
    )
    mock_store.get.side_effect = RuntimeError("gone")
    assert view_manager.view_source("b", "s") is None


def test_on_workpiece_artifact_ready_manages_handles(
    view_manager, mock_store, source_handle
):
    wp_uid = str(uuid.uuid4())
    step_uid = str(uuid.uuid4())

    mock_step = MagicMock()
    mock_step.uid = step_uid

    mock_workpiece = MagicMock()
    mock_workpiece.uid = wp_uid

    mock_layer = MagicMock()
    mock_layer.workflow.steps = [mock_step]
    mock_doc = MagicMock()
    mock_doc.all_workpieces = [mock_workpiece]
    mock_doc.layers = [mock_layer]
    mock_workpiece.layer = mock_layer  # on the step's layer
    view_manager._pipeline.doc = mock_doc

    view_manager.on_workpiece_artifact_ready(
        sender=None,
        step=mock_step,
        workpiece=mock_workpiece,
        handle=source_handle,
    )

    composite_id = (wp_uid, step_uid)
    assert composite_id in view_manager._source_artifact_handles
    mock_store.retain.assert_called_once_with(source_handle)


def test_on_workpiece_artifact_ready_releases_old_handle(
    view_manager, mock_store, source_handle
):
    wp_uid = str(uuid.uuid4())
    step_uid = str(uuid.uuid4())
    composite_id = (wp_uid, step_uid)

    mock_step = MagicMock()
    mock_step.uid = step_uid

    old_handle = WorkPieceArtifactHandle(
        key="old_shm",
        handle_class_name="WorkPieceArtifactHandle",
        artifact_type_name="WorkPieceArtifact",
        is_scalable=True,
        source_dimensions=(10, 10),
        generation_size=(10, 10),
        generation_id=0,
    )
    view_manager._source_artifact_handles[composite_id] = old_handle

    mock_workpiece = MagicMock()
    mock_workpiece.uid = wp_uid

    mock_layer = MagicMock()
    mock_layer.workflow.steps = [mock_step]
    mock_doc = MagicMock()
    mock_doc.all_workpieces = [mock_workpiece]
    mock_doc.layers = [mock_layer]
    mock_workpiece.layer = mock_layer  # on the step's layer
    view_manager._pipeline.doc = mock_doc

    view_manager.on_workpiece_artifact_ready(
        sender=None,
        step=mock_step,
        workpiece=mock_workpiece,
        handle=source_handle,
    )

    mock_store.release.assert_called_once_with(old_handle)
    mock_store.retain.assert_called_once_with(source_handle)


def test_on_workpiece_artifact_ready_same_handle_no_signal(
    view_manager, mock_store, source_handle, context
):
    """
    When the same handle is received (e.g., from step_assembly_starting
    during a position-only transform change), source_artifact_ready
    signal should NOT be emitted to avoid unnecessary redraws.
    """
    wp_uid = str(uuid.uuid4())
    step_uid = str(uuid.uuid4())
    composite_id = (wp_uid, step_uid)

    mock_step = MagicMock()
    mock_step.uid = step_uid

    mock_workpiece = MagicMock()
    mock_workpiece.uid = wp_uid

    mock_layer = MagicMock()
    mock_layer.workflow.steps = [mock_step]
    mock_doc = MagicMock()
    mock_doc.all_workpieces = [mock_workpiece]
    mock_doc.layers = [mock_layer]
    mock_workpiece.layer = mock_layer  # on the step's layer
    view_manager._pipeline.doc = mock_doc

    view_manager._source_artifact_handles[composite_id] = source_handle
    view_manager._current_view_context = context

    signal_handler = MagicMock()
    view_manager.source_artifact_ready.connect(signal_handler)

    view_manager.on_workpiece_artifact_ready(
        sender=None,
        step=mock_step,
        workpiece=mock_workpiece,
        handle=source_handle,
    )

    signal_handler.assert_not_called()


def test_on_workpiece_artifact_ready_different_handle_emits_signal(
    view_manager, mock_store, source_handle, context
):
    """
    When a different handle is received (new artifact generated),
    source_artifact_ready signal SHOULD be emitted.
    """
    wp_uid = str(uuid.uuid4())
    step_uid = str(uuid.uuid4())
    composite_id = (wp_uid, step_uid)

    mock_step = MagicMock()
    mock_step.uid = step_uid

    mock_workpiece = MagicMock()
    mock_workpiece.uid = wp_uid

    mock_layer = MagicMock()
    mock_layer.workflow.steps = [mock_step]
    mock_doc = MagicMock()
    mock_doc.all_workpieces = [mock_workpiece]
    mock_doc.layers = [mock_layer]
    mock_workpiece.layer = mock_layer  # on the step's layer
    view_manager._pipeline.doc = mock_doc

    old_handle = WorkPieceArtifactHandle(
        key="old_shm",
        handle_class_name="WorkPieceArtifactHandle",
        artifact_type_name="WorkPieceArtifact",
        is_scalable=True,
        source_dimensions=(10, 10),
        generation_size=(10, 10),
        generation_id=0,
    )
    view_manager._source_artifact_handles[composite_id] = old_handle
    view_manager._current_view_context = context

    signal_handler = MagicMock()
    view_manager.source_artifact_ready.connect(signal_handler)

    view_manager.on_workpiece_artifact_ready(
        sender=None,
        step=mock_step,
        workpiece=mock_workpiece,
        handle=source_handle,
    )

    signal_handler.assert_called_once()


def test_request_view_render_no_context(view_manager, source_handle):
    wp_uid = str(uuid.uuid4())
    step_uid = str(uuid.uuid4())
    composite_id = (wp_uid, step_uid)

    view_manager._source_artifact_handles[composite_id] = source_handle
    view_manager._current_view_context = None

    view_manager.request_view_render(wp_uid, step_uid)

    view_manager._task_manager.run_thread.assert_not_called()


def test_request_view_render_no_source_handle(view_manager, context):
    wp_uid = str(uuid.uuid4())
    step_uid = str(uuid.uuid4())

    view_manager._current_view_context = context

    view_manager.request_view_render(wp_uid, step_uid)

    view_manager._task_manager.run_thread.assert_not_called()


@pytest.fixture
def real_artifact_store(context_initializer):
    return context_initializer.artifact_store


@pytest.fixture
def real_pipeline(task_mgr, context_initializer):
    pipeline = Pipeline(
        Doc(),
        task_mgr,
        context_initializer.artifact_store,
        context_initializer.machine,
    )
    return pipeline


@pytest.fixture
def real_view_manager(real_pipeline, context_initializer):
    return ViewManager(
        real_pipeline,
        context_initializer.artifact_store,
        context_initializer.machine,
    )


@pytest.mark.usefixtures("context_initializer")
def test_on_workpiece_artifact_ready_refcount_increased(
    real_view_manager, real_artifact_store
):
    """
    Verify that when ViewManager receives workpiece_artifact_ready signal,
    the ArtifactStore refcount for the handle is increased.

    The refcount should be at least 2:
    - 1 for the original put() call (GenerationContext)
    - 1 for ViewManager's retain_handle()
    """
    wp_uid = str(uuid.uuid4())

    ops = Ops()
    ops.move_to(0, 0, 0)
    ops.line_to(10, 10, 0)

    artifact = WorkPieceArtifact(
        ops=ops,
        is_scalable=True,
        source_dimensions=(10.0, 10.0),
        generation_size=(10.0, 10.0),
        generation_id=0,
    )

    handle = real_artifact_store.put(artifact)

    initial_refcount = handle.refcount
    assert initial_refcount == 1, (
        f"Initial refcount should be 1 after put(), got {initial_refcount}"
    )

    step_uid = str(uuid.uuid4())
    mock_step = MagicMock()
    mock_step.uid = step_uid

    mock_workpiece = MagicMock()
    mock_workpiece.uid = wp_uid

    mock_layer = MagicMock()
    mock_layer.workflow.steps = [mock_step]
    mock_doc = MagicMock()
    mock_doc.all_workpieces = [mock_workpiece]
    mock_doc.layers = [mock_layer]
    mock_workpiece.layer = mock_layer  # on the step's layer
    # Bypass the property setter to avoid triggering a pipeline rebuild
    # on a mock doc (which would crash in intent_builder).
    real_view_manager._pipeline._doc = mock_doc

    real_view_manager.on_workpiece_artifact_ready(
        sender=None,
        step=mock_step,
        workpiece=mock_workpiece,
        handle=handle,
    )

    final_refcount = handle.refcount
    assert final_refcount >= 2, (
        f"Refcount should be at least 2 after ViewManager retains, "
        f"got {final_refcount}"
    )

    composite_id = (wp_uid, step_uid)
    assert composite_id in real_view_manager._source_artifact_handles


@pytest.mark.usefixtures("context_initializer")
def test_on_workpiece_artifact_ready_releases_old_and_refcount_decreased(
    real_view_manager, real_artifact_store
):
    """
    Verify that when ViewManager receives a new handle for same workpiece:
    1. The old handle's refcount is decreased (released)
    2. The new handle's refcount is increased (retained)
    """
    wp_uid = str(uuid.uuid4())

    ops1 = Ops()
    ops1.move_to(0, 0, 0)
    ops1.line_to(5, 5, 0)

    artifact1 = WorkPieceArtifact(
        ops=ops1,
        is_scalable=True,
        source_dimensions=(10.0, 10.0),
        generation_size=(10.0, 10.0),
        generation_id=0,
    )

    old_handle = real_artifact_store.put(artifact1)

    mock_step = MagicMock()
    mock_step.uid = str(uuid.uuid4())

    mock_workpiece = MagicMock()
    mock_workpiece.uid = wp_uid

    mock_layer = MagicMock()
    mock_layer.workflow.steps = [mock_step]
    mock_doc = MagicMock()
    mock_doc.all_workpieces = [mock_workpiece]
    mock_doc.layers = [mock_layer]
    mock_workpiece.layer = mock_layer  # on the step's layer
    # Bypass the property setter to avoid triggering a pipeline rebuild
    # on a mock doc (which would crash in intent_builder).
    real_view_manager._pipeline._doc = mock_doc

    real_view_manager.on_workpiece_artifact_ready(
        sender=None,
        step=mock_step,
        workpiece=mock_workpiece,
        handle=old_handle,
    )

    old_refcount_after_retain = old_handle.refcount
    assert old_refcount_after_retain == 2, (
        f"Old handle refcount should be 2 after retain, "
        f"got {old_refcount_after_retain}"
    )

    ops2 = Ops()
    ops2.move_to(0, 0, 0)
    ops2.line_to(10, 10, 0)

    artifact2 = WorkPieceArtifact(
        ops=ops2,
        is_scalable=True,
        source_dimensions=(10.0, 10.0),
        generation_size=(10.0, 10.0),
        generation_id=0,
    )

    new_handle = real_artifact_store.put(artifact2)

    real_view_manager.on_workpiece_artifact_ready(
        sender=None,
        step=mock_step,
        workpiece=mock_workpiece,
        handle=new_handle,
    )

    old_refcount_after_release = old_handle.refcount
    assert old_refcount_after_release == 1, (
        f"Old handle refcount should be 1 after release, "
        f"got {old_refcount_after_release}"
    )

    new_refcount = new_handle.refcount
    assert new_refcount == 2, (
        f"New handle refcount should be 2 after retain, got {new_refcount}"
    )


def test_view_entry_defaults():
    entry = ViewEntry()
    assert entry.handle is None
    assert entry.render_context is None
    assert entry.source_handle is None


def test_view_entry_with_values():
    handle = WorkPieceViewArtifactHandle(
        key="test",
        bbox_mm=(0, 0, 1, 1),
        workpiece_size_mm=(1.0, 1.0),
        handle_class_name="WorkPieceViewArtifactHandle",
        artifact_type_name="WorkPieceViewArtifact",
        generation_id=0,
    )
    context = RenderContext(
        pixels_per_mm=(10.0, 10.0),
        show_travel_moves=False,
        margin_px=0,
        color_set_dict={},
    )
    entry = ViewEntry(handle=handle, render_context=context)
    assert entry.handle == handle
    assert entry.render_context == context


def test_is_view_stale_no_entry(view_manager):
    assert view_manager._is_view_stale("wp_uid", None, None, None) is True


def test_is_view_stale_context_changed(view_manager, context):
    wp_uid = "wp_uid"
    step_uid = "step_uid"
    composite_id = (wp_uid, step_uid)
    old_context = RenderContext(
        pixels_per_mm=(5.0, 5.0),
        show_travel_moves=True,
        margin_px=10,
        color_set_dict={},
    )
    view_manager._view_entries[composite_id] = ViewEntry(
        handle=MagicMock(),
        render_context=old_context,
    )

    assert view_manager._is_view_stale(wp_uid, step_uid, context, None) is True


def test_is_view_stale_same_context(view_manager, context):
    wp_uid = "wp_uid"
    step_uid = "step_uid"
    composite_id = (wp_uid, step_uid)
    view_manager._view_entries[composite_id] = ViewEntry(
        bitmap=np.zeros((1, 1, 4), dtype=np.uint8),
        render_context=context,
    )

    assert (
        view_manager._is_view_stale(wp_uid, step_uid, context, None) is False
    )


def test_is_view_stale_entry_exists_but_no_source_handle(
    view_manager, context, source_handle
):
    wp_uid = "wp_uid"
    step_uid = "step_uid"
    composite_id = (wp_uid, step_uid)
    view_manager._view_entries[composite_id] = ViewEntry(
        handle=MagicMock(),
        render_context=context,
        source_handle=None,
    )

    assert (
        view_manager._is_view_stale(wp_uid, step_uid, context, source_handle)
        is True
    )


def test_is_view_stale_source_handle_key_changed(
    view_manager, context, source_handle
):
    wp_uid = "wp_uid"
    step_uid = "step_uid"
    composite_id = (wp_uid, step_uid)

    old_source_handle = WorkPieceArtifactHandle(
        key="old_shm",
        handle_class_name="WorkPieceArtifactHandle",
        artifact_type_name="WorkPieceArtifact",
        is_scalable=True,
        source_dimensions=(10, 10),
        generation_size=(10, 10),
        generation_id=0,
    )
    new_source_handle = WorkPieceArtifactHandle(
        key="new_shm",
        handle_class_name="WorkPieceArtifactHandle",
        artifact_type_name="WorkPieceArtifact",
        is_scalable=True,
        source_dimensions=(10, 10),
        generation_size=(10, 10),
        generation_id=0,
    )

    view_manager._view_entries[composite_id] = ViewEntry(
        handle=MagicMock(),
        render_context=context,
        source_handle=old_source_handle,
    )

    assert (
        view_manager._is_view_stale(
            wp_uid, step_uid, context, new_source_handle
        )
        is True
    )


def test_handles_represent_same_artifact_both_none(view_manager):
    assert view_manager._handles_represent_same_artifact(None, None) is True


def test_handles_represent_same_artifact_one_none(view_manager, source_handle):
    assert (
        view_manager._handles_represent_same_artifact(None, source_handle)
        is False
    )
    assert (
        view_manager._handles_represent_same_artifact(source_handle, None)
        is False
    )


def test_handles_represent_same_artifact_same_handle(
    view_manager, source_handle
):
    assert (
        view_manager._handles_represent_same_artifact(
            source_handle, source_handle
        )
        is True
    )


def test_handles_represent_same_artifact_different_key(
    view_manager, source_handle
):
    other_handle = WorkPieceArtifactHandle(
        key="different_shm",
        handle_class_name="WorkPieceArtifactHandle",
        artifact_type_name="WorkPieceArtifact",
        is_scalable=True,
        source_dimensions=(10, 10),
        generation_size=(10, 10),
        generation_id=0,
    )
    assert (
        view_manager._handles_represent_same_artifact(
            source_handle, other_handle
        )
        is False
    )


def test_handles_represent_same_artifact_different_generation_size(
    view_manager, source_handle
):
    other_handle = WorkPieceArtifactHandle(
        key="source_shm",
        handle_class_name="WorkPieceArtifactHandle",
        artifact_type_name="WorkPieceArtifact",
        is_scalable=True,
        source_dimensions=(10, 10),
        generation_size=(20, 20),
        generation_id=0,
    )
    assert (
        view_manager._handles_represent_same_artifact(
            source_handle, other_handle
        )
        is False
    )


def test_handles_represent_same_artifact_different_source_dimensions(
    view_manager, source_handle
):
    other_handle = WorkPieceArtifactHandle(
        key="source_shm",
        handle_class_name="WorkPieceArtifactHandle",
        artifact_type_name="WorkPieceArtifact",
        is_scalable=True,
        source_dimensions=(20, 20),
        generation_size=(10, 10),
        generation_id=0,
    )
    assert (
        view_manager._handles_represent_same_artifact(
            source_handle, other_handle
        )
        is False
    )


def test_multiple_position_only_moves_no_signal(
    view_manager, mock_store, source_handle, context
):
    """
    Simulates multiple consecutive position-only moves.
    Each move should NOT emit source_artifact_ready because the handle
    represents the same artifact.
    """
    wp_uid = str(uuid.uuid4())
    step_uid = str(uuid.uuid4())
    composite_id = (wp_uid, step_uid)

    mock_step = MagicMock()
    mock_step.uid = step_uid

    mock_workpiece = MagicMock()
    mock_workpiece.uid = wp_uid

    mock_layer = MagicMock()
    mock_layer.workflow.steps = [mock_step]
    mock_doc = MagicMock()
    mock_doc.all_workpieces = [mock_workpiece]
    mock_doc.layers = [mock_layer]
    mock_workpiece.layer = mock_layer  # on the step's layer
    view_manager._pipeline.doc = mock_doc

    view_manager._source_artifact_handles[composite_id] = source_handle
    view_manager._current_view_context = context

    signal_handler = MagicMock()
    view_manager.source_artifact_ready.connect(signal_handler)

    for i in range(5):
        view_manager.on_workpiece_artifact_ready(
            sender=None,
            step=mock_step,
            workpiece=mock_workpiece,
            handle=source_handle,
        )

    signal_handler.assert_not_called()


def test_alternating_artifact_ready_signals(
    view_manager, mock_store, source_handle, context
):
    """
    Tests that when the same artifact handle is received multiple times
    (simulating position-only transform changes that trigger step reassembly
    but not workpiece regeneration), the source_artifact_ready signal is
    only emitted once for the first occurrence.
    """
    wp_uid = str(uuid.uuid4())
    step_uid = str(uuid.uuid4())

    mock_step = MagicMock()
    mock_step.uid = step_uid

    mock_workpiece = MagicMock()
    mock_workpiece.uid = wp_uid

    mock_layer = MagicMock()
    mock_layer.workflow.steps = [mock_step]
    mock_doc = MagicMock()
    mock_doc.all_workpieces = [mock_workpiece]
    mock_doc.layers = [mock_layer]
    mock_workpiece.layer = mock_layer  # on the step's layer
    view_manager._pipeline.doc = mock_doc

    view_manager._current_view_context = context

    signal_handler = MagicMock()
    view_manager.source_artifact_ready.connect(signal_handler)
    view_render_handler = MagicMock()
    view_manager.view_artifact_updated.connect(view_render_handler)

    view_manager._task_manager.run_thread = MagicMock()

    first_handle = source_handle
    second_handle = WorkPieceArtifactHandle(
        key="second_shm",
        handle_class_name="WorkPieceArtifactHandle",
        artifact_type_name="WorkPieceArtifact",
        is_scalable=True,
        source_dimensions=(10, 10),
        generation_size=(10, 10),
        generation_id=0,
    )

    view_manager.on_workpiece_artifact_ready(
        sender=None,
        step=mock_step,
        workpiece=mock_workpiece,
        handle=first_handle,
    )
    assert signal_handler.call_count == 1

    for i in range(5):
        view_manager.on_workpiece_artifact_ready(
            sender=None,
            step=mock_step,
            workpiece=mock_workpiece,
            handle=first_handle,
        )
    assert signal_handler.call_count == 1

    view_manager.on_workpiece_artifact_ready(
        sender=None,
        step=mock_step,
        workpiece=mock_workpiece,
        handle=second_handle,
    )
    assert signal_handler.call_count == 2

    for i in range(5):
        view_manager.on_workpiece_artifact_ready(
            sender=None,
            step=mock_step,
            workpiece=mock_workpiece,
            handle=second_handle,
        )
    assert signal_handler.call_count == 2


def test_simulated_position_only_transform_changes(
    view_manager, mock_store, context
):
    """
    Simulates the actual pipeline flow for position-only transform changes:
    1. Initial workpiece generation stores a handle
    2. Position-only changes trigger step_assembly_starting with SAME handle
    3. ViewManager should NOT re-emit source_artifact_ready
    """
    wp_uid = str(uuid.uuid4())
    step_uid = str(uuid.uuid4())

    mock_step = MagicMock()
    mock_step.uid = step_uid

    mock_workpiece = MagicMock()
    mock_workpiece.uid = wp_uid

    mock_layer = MagicMock()
    mock_layer.workflow.steps = [mock_step]
    mock_doc = MagicMock()
    mock_doc.all_workpieces = [mock_workpiece]
    mock_doc.layers = [mock_layer]
    mock_workpiece.layer = mock_layer  # on the step's layer
    view_manager._pipeline.doc = mock_doc

    view_manager._current_view_context = context
    view_manager._task_manager.run_thread = MagicMock()

    signal_handler = MagicMock()
    view_manager.source_artifact_ready.connect(signal_handler)

    initial_handle = WorkPieceArtifactHandle(
        key="initial_shm",
        handle_class_name="WorkPieceArtifactHandle",
        artifact_type_name="WorkPieceArtifact",
        is_scalable=True,
        source_dimensions=(10, 10),
        generation_size=(10, 10),
        generation_id=0,
    )

    view_manager.on_workpiece_artifact_ready(
        sender=None,
        step=mock_step,
        workpiece=mock_workpiece,
        handle=initial_handle,
    )
    assert signal_handler.call_count == 1, "First call should emit signal"

    same_artifact_handle = WorkPieceArtifactHandle(
        key="initial_shm",
        handle_class_name="WorkPieceArtifactHandle",
        artifact_type_name="WorkPieceArtifact",
        is_scalable=True,
        source_dimensions=(10, 10),
        generation_size=(10, 10),
        generation_id=0,
    )

    signal_counts = []
    for i in range(10):
        view_manager.on_workpiece_artifact_ready(
            sender=None,
            step=mock_step,
            workpiece=mock_workpiece,
            handle=same_artifact_handle,
        )
        signal_counts.append(signal_handler.call_count)

    assert signal_handler.call_count == 1, (
        f"Subsequent calls with same artifact should NOT emit signal, "
        f"signal_counts: {signal_counts}"
    )


def test_alternating_signal_debug(view_manager, mock_store, context, caplog):
    """
    Debug test to understand the alternating pattern.
    """

    caplog.set_level(logging.DEBUG)

    wp_uid = str(uuid.uuid4())
    step_uid = str(uuid.uuid4())

    mock_step = MagicMock()
    mock_step.uid = step_uid

    mock_workpiece = MagicMock()
    mock_workpiece.uid = wp_uid

    mock_layer = MagicMock()
    mock_layer.workflow.steps = [mock_step]
    mock_doc = MagicMock()
    mock_doc.all_workpieces = [mock_workpiece]
    mock_doc.layers = [mock_layer]
    mock_workpiece.layer = mock_layer  # on the step's layer
    view_manager._pipeline.doc = mock_doc

    view_manager._current_view_context = context
    view_manager._task_manager.run_thread = MagicMock()

    signal_handler = MagicMock()
    view_manager.source_artifact_ready.connect(signal_handler)

    handles = []
    for i in range(10):
        handle = WorkPieceArtifactHandle(
            key="same_shm",
            handle_class_name="WorkPieceArtifactHandle",
            artifact_type_name="WorkPieceArtifact",
            is_scalable=True,
            source_dimensions=(10, 10),
            generation_size=(10, 10),
            generation_id=0,
        )
        handles.append(handle)

    view_manager.on_workpiece_artifact_ready(
        sender=None,
        step=mock_step,
        workpiece=mock_workpiece,
        handle=handles[0],
    )
    assert signal_handler.call_count == 1

    call_results = []
    for i in range(1, 10):
        view_manager.on_workpiece_artifact_ready(
            sender=None,
            step=mock_step,
            workpiece=mock_workpiece,
            handle=handles[i],
        )
        call_results.append(signal_handler.call_count)

    expected = [1] * 9
    assert call_results == expected, f"Expected all 1s, got {call_results}"


def test_alternating_keys_cause_alternating_signals(
    view_manager, mock_store, context
):
    """
    If the pipeline sends different keys on alternating calls,
    signals will be emitted on alternating calls. This test verifies
    that our deduplication logic works based on key comparison.
    """
    wp_uid = str(uuid.uuid4())
    step_uid = str(uuid.uuid4())

    mock_step = MagicMock()
    mock_step.uid = step_uid

    mock_workpiece = MagicMock()
    mock_workpiece.uid = wp_uid

    mock_layer = MagicMock()
    mock_layer.workflow.steps = [mock_step]
    mock_doc = MagicMock()
    mock_doc.all_workpieces = [mock_workpiece]
    mock_doc.layers = [mock_layer]
    mock_workpiece.layer = mock_layer  # on the step's layer
    view_manager._pipeline.doc = mock_doc

    view_manager._current_view_context = context
    view_manager._task_manager.run_thread = MagicMock()

    signal_handler = MagicMock()
    view_manager.source_artifact_ready.connect(signal_handler)

    handle_a = WorkPieceArtifactHandle(
        key="handle_a_shm",
        handle_class_name="WorkPieceArtifactHandle",
        artifact_type_name="WorkPieceArtifact",
        is_scalable=True,
        source_dimensions=(10, 10),
        generation_size=(10, 10),
        generation_id=0,
    )
    handle_b = WorkPieceArtifactHandle(
        key="handle_b_shm",
        handle_class_name="WorkPieceArtifactHandle",
        artifact_type_name="WorkPieceArtifact",
        is_scalable=True,
        source_dimensions=(10, 10),
        generation_size=(10, 10),
        generation_id=0,
    )

    view_manager.on_workpiece_artifact_ready(
        sender=None,
        step=mock_step,
        workpiece=mock_workpiece,
        handle=handle_a,
    )
    assert signal_handler.call_count == 1

    view_manager.on_workpiece_artifact_ready(
        sender=None,
        step=mock_step,
        workpiece=mock_workpiece,
        handle=handle_b,
    )
    assert signal_handler.call_count == 2

    view_manager.on_workpiece_artifact_ready(
        sender=None,
        step=mock_step,
        workpiece=mock_workpiece,
        handle=handle_a,
    )
    assert signal_handler.call_count == 3, (
        "handle_a is different from handle_b, so signal should be emitted"
    )

    view_manager.on_workpiece_artifact_ready(
        sender=None,
        step=mock_step,
        workpiece=mock_workpiece,
        handle=handle_b,
    )
    assert signal_handler.call_count == 4, (
        "handle_b is different from handle_a, so signal should be emitted"
    )


def test_shutdown_releases_handles(view_manager, mock_store, source_handle):
    wp_uid = str(uuid.uuid4())
    step_uid = str(uuid.uuid4())
    composite_id = (wp_uid, step_uid)
    view_manager._source_artifact_handles[composite_id] = source_handle

    view_handle = WorkPieceViewArtifactHandle(
        key="test",
        bbox_mm=(0, 0, 1, 1),
        workpiece_size_mm=(1.0, 1.0),
        handle_class_name="WorkPieceViewArtifactHandle",
        artifact_type_name="WorkPieceViewArtifact",
        generation_id=0,
    )
    view_manager._view_entries[composite_id] = ViewEntry(handle=view_handle)

    view_manager.shutdown()

    mock_store.release.assert_called()
    assert len(view_manager._source_artifact_handles) == 0
    assert len(view_manager._view_entries) == 0


def test_get_view_handle(view_manager):
    wp_uid = "wp_uid"
    step_uid = "step_uid"
    view_handle = WorkPieceViewArtifactHandle(
        key="test",
        bbox_mm=(0, 0, 1, 1),
        workpiece_size_mm=(1.0, 1.0),
        handle_class_name="WorkPieceViewArtifactHandle",
        artifact_type_name="WorkPieceViewArtifact",
        generation_id=0,
    )
    view_manager._view_entries[(wp_uid, step_uid)] = ViewEntry(
        handle=view_handle
    )

    result = view_manager.get_view_handle(wp_uid, step_uid)
    assert result == view_handle


def test_get_view_handle_missing(view_manager):
    result = view_manager.get_view_handle("nonexistent", "step_uid")
    assert result is None


def test_draining_many_valid_queued_views_does_not_recurse(
    view_manager, source_handle, context
):
    """
    Each queued view that is still valid used to drain the queue from
    inside its own request, one stack level per view: a few hundred of
    them (an undo of a big edit) raised RecursionError in the main loop.
    """
    count = 3000
    for i in range(count):
        key = (f"wp{i}", "step")
        view_manager._source_artifact_handles[key] = source_handle
        view_manager._pending_render_queue.append((*key, None, 0))
    view_manager._current_view_context = context
    with patch.object(view_manager, "_is_view_stale", return_value=False):
        view_manager._drain_pending_render_queue()

    assert view_manager._pending_render_queue == []
    view_manager._task_manager.run_thread.assert_not_called()
    # every slot taken for a valid view was given back
    for _ in range(MAX_CONCURRENT_VIEW_RENDERS):
        assert view_manager._render_semaphore.acquire(blocking=False)


def test_a_queued_view_from_an_older_context_is_not_rendered(
    view_manager, source_handle, context
):
    """
    Views queued behind the render slots at one zoom level rendered
    after the next zoom, for shapes no longer in view, at the new
    resolution; the canvas asks again for the ones it still draws.
    """
    key = ("wp", "step")
    view_manager._source_artifact_handles[key] = source_handle
    view_manager._current_view_context = context
    view_manager._view_wanted[key] = (0, None, source_handle.key)
    view_manager._pending_render_queue.append((*key, None, 0))
    view_manager._view_generation_id = 1
    with patch.object(
        view_manager, "_request_view_render_internal"
    ) as internal:
        view_manager._drain_pending_render_queue()
    internal.assert_not_called()
    assert key not in view_manager._view_wanted
    assert view_manager._pending_render_queue == []


def test_swapping_the_document_lets_go_of_the_old_views(
    view_manager, source_handle, mock_store
):
    """
    File > New and Open swap the pipeline's document. The views and
    source handles of the old document's parts stayed for the session
    (monkey seeds 11-13: hundreds of artifacts for an empty document),
    and removals in the new document were not heard.
    """
    old_doc, new_doc = MagicMock(), MagicMock()
    key = ("wp-old", "step-old")
    view_manager._source_artifact_handles[key] = source_handle
    view_manager._view_entries[key] = ViewEntry(handle=None)

    view_manager._on_pipeline_doc_changed(
        None, old_doc=old_doc, new_doc=new_doc
    )

    assert not view_manager._view_entries
    assert not view_manager._source_artifact_handles
    mock_store.release.assert_called_with(source_handle)
    old_doc.descendant_removed.disconnect.assert_called_once_with(
        view_manager._on_doc_item_removed
    )
    new_doc.descendant_removed.connect.assert_called_once_with(
        view_manager._on_doc_item_removed
    )


def _failed_task():
    """A render that raised: Task.result() raises it again."""
    task = MagicMock()
    task.get_status.return_value = "failed"
    task.result.side_effect = MemoryError("bitmap allocation failed")
    return task


def test_a_failed_render_lets_go_of_its_source_artifact(
    view_manager, mock_store, source_handle, context
):
    """
    Codex finding 3: the completion callback of a render that raised
    stopped at task.result(), before releasing the source handle it
    retained for the render (a leak per failure).
    """
    _wp_uid, _step_uid, when_done = _requested_render(
        view_manager, source_handle, context
    )
    retained = mock_store.retain.call_count
    released = mock_store.release.call_count
    when_done(_failed_task())
    assert mock_store.release.call_count - released == 1
    assert mock_store.retain.call_count == retained


def test_a_view_is_rendered_again_after_a_failed_render(
    view_manager, mock_store, source_handle, context
):
    """
    After a failed render the view is not taken as done: asked again
    for the same context and artifact, it renders (it was skipped for
    good, the canvas showing the older bitmap at the older zoom).
    """
    wp_uid, step_uid = str(uuid.uuid4()), str(uuid.uuid4())
    setup_view_manager_with_source(
        view_manager, wp_uid, source_handle, context, step_uid
    )
    run_thread = view_manager._task_manager.run_thread
    view_manager.ensure_view(wp_uid, step_uid)
    good = np.ones((20, 20, 4), dtype=np.uint8)
    run_thread.call_args.kwargs["when_done"](
        _done_task((good, (0, 0, 10.0, 10.0), (10.0, 10.0)))
    )
    view_manager.update_render_context(
        replace(context, pixels_per_mm=(20.0, 20.0))
    )
    view_manager.ensure_view(wp_uid, step_uid)
    assert run_thread.call_count == 2
    finished = MagicMock()
    view_manager.generation_finished.connect(finished)
    run_thread.call_args.kwargs["when_done"](_failed_task())
    # No announcement: the canvas would ask again on every redraw.
    finished.assert_not_called()
    view_manager.ensure_view(wp_uid, step_uid)
    assert run_thread.call_count == 3


def test_a_queued_render_of_a_removed_view_is_not_run(
    view_manager, mock_store, source_handle, context
):
    """
    Earlier Codex item (c): a render queued behind the slot limit whose
    view was removed meanwhile (deleted, File > New) is skipped when the
    queue drains, not rendered for nobody.
    """
    sem = view_manager._render_semaphore
    while sem.acquire(blocking=False):
        pass
    wp_uid, step_uid = str(uuid.uuid4()), str(uuid.uuid4())
    setup_view_manager_with_source(
        view_manager, wp_uid, source_handle, context, step_uid
    )
    view_manager.request_view_render(wp_uid, step_uid)
    assert len(view_manager._pending_render_queue) == 1
    view_manager._remove_view_entry((wp_uid, step_uid))
    for _ in range(MAX_CONCURRENT_VIEW_RENDERS):
        sem.release()
    view_manager._drain_pending_render_queue()
    view_manager._task_manager.run_thread.assert_not_called()
    assert view_manager._pending_render_queue == []


def test_a_render_that_always_fails_is_not_tried_on_every_draw(
    view_manager, mock_store, source_handle, context
):
    """
    A render that fails each time (a renderer bug, not memory) is
    tried again a few times, then not for the same request: each try
    logs an exception, and the canvas draws (hover, panning) many times
    a second. A new context or artifact asks again.
    """
    from swiftcut.pipeline.view.view_manager import MAX_VIEW_RETRIES

    wp_uid, step_uid = str(uuid.uuid4()), str(uuid.uuid4())
    setup_view_manager_with_source(
        view_manager, wp_uid, source_handle, context, step_uid
    )
    run_thread = view_manager._task_manager.run_thread
    for _ in range(20):
        launched = run_thread.call_count
        view_manager.ensure_view(wp_uid, step_uid)
        if run_thread.call_count > launched:
            run_thread.call_args.kwargs["when_done"](_failed_task())
    assert run_thread.call_count == 1 + MAX_VIEW_RETRIES
    view_manager.update_render_context(
        replace(context, pixels_per_mm=(20.0, 20.0))
    )
    view_manager.ensure_view(wp_uid, step_uid)
    assert run_thread.call_count == 2 + MAX_VIEW_RETRIES
