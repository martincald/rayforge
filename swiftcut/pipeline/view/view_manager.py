from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Collection
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, cast

import numpy as np

from ...shared.util.keyed_signal import KeyedSignal
from ...shared.util.render_budget import budget
from ..artifact import (
    BaseArtifactHandle,
    WorkPieceArtifact,
    WorkPieceArtifactHandle,
)
from ..artifact.workpiece_view import (
    RenderContext,
    WorkPieceViewArtifact,
    WorkPieceViewArtifactHandle,
)
from .view_compute import (
    calculate_render_dimensions,
    render_workpiece_view_in_process,
)

if TYPE_CHECKING:
    from ...core.step import Step
    from ...core.workpiece import WorkPiece
    from ...machine.models.machine import Machine
    from ...shared.tasker.task import Task
    from ..artifact.store import ArtifactStore
    from ..pipeline import Pipeline


logger = logging.getLogger(__name__)

MAX_CONCURRENT_VIEW_RENDERS = 3
#: Times a failed view render is tried again for the same request (a
#: failure that repeats is a bug, not memory: each try logs it).
MAX_VIEW_RETRIES = 2

#: The kinds of render budget entries that belong to one workpiece: their
#: keys are (kind, workpiece_uid, ...).
WORKPIECE_RENDER_KINDS = frozenset({"base", "comp", "view", "vips", "tile"})


def drop_workpiece_renders(
    workpiece_uids: str | Collection[str] | None = None,
) -> None:
    """
    Drops the render budget entries of a workpiece or of several (all
    workpieces' and source assets' when None), in one pass: pixels
    nobody can show any more.
    """
    if isinstance(workpiece_uids, str):
        workpiece_uids = {workpiece_uids}

    def match(key) -> bool:
        if not isinstance(key, tuple) or len(key) < 2:
            return False
        if workpiece_uids is None:
            return key[0] in WORKPIECE_RENDER_KINDS or key[0] == "asset"
        return key[0] in WORKPIECE_RENDER_KINDS and key[1] in workpiece_uids

    budget.drop_where(match)


@dataclass
class ViewEntry:
    """Holds state for a single view artifact."""

    bitmap: np.ndarray | None = None
    bbox_mm: tuple[float, float, float, float] | None = None
    workpiece_size_mm: tuple[float, float] | None = None
    handle: WorkPieceViewArtifactHandle | None = None
    render_context: RenderContext | None = None
    source_handle: WorkPieceArtifactHandle | None = None
    laser_uid: str | None = None
    layer_uid: str | None = None
    #: Failed renders in a row (see MAX_VIEW_RETRIES).
    failures: int = 0


class ViewManager:
    """
    Manages view rendering for workpieces, decoupled from the data pipeline.

    The ViewManager is responsible for:
    - Maintaining the current RenderContext (from UI events like zoom/pan)
    - Tracking source WorkPieceArtifact handles it is displaying
    - Triggering rendering tasks when source data or render context changes
    - Managing view artifact lifecycle (retain/release handles)

    It indexes views by (workpiece_uid, step_uid) to support visualizing
    intermediate states of a workpiece across multiple steps.

    Shared Memory Lifecycle
    -----------------------
    The ViewManager retains handles for two purposes:

    1. Source artifact tracking: Handles in _source_artifact_handles are
       retained when stored and released in shutdown() or reconcile().

    2. Async task execution: Handles are retained before launching a task
       and released in the task's completion callback (e.g., when_done).

    Every retain() is paired with a release() to prevent memory leaks.
    """

    def __init__(
        self,
        pipeline: Pipeline,
        artifact_store: ArtifactStore,
        machine: Machine | None,
    ):
        self._pipeline = pipeline
        self._store = artifact_store
        self._task_manager = pipeline.task_manager
        self._machine = machine
        self._current_view_context: RenderContext | None = None
        self._view_generation_id = 0
        self._is_shutdown = False
        self._render_semaphore = threading.Semaphore(
            MAX_CONCURRENT_VIEW_RENDERS
        )
        # (workpiece uid, step uid, pixels per mm or None, generation)
        self._pending_render_queue: list[
            tuple[str, str, tuple[float, float] | None, int]
        ] = []
        self._pending_render_lock = threading.Lock()
        self._draining = False

        # Keys are (workpiece_uid, step_uid)
        self._source_artifact_handles: dict[
            tuple[str, str], WorkPieceArtifactHandle
        ] = {}
        self._view_entries: dict[tuple[str, str], ViewEntry] = {}

        # Stable task keys for view computation (deduplication/cancellation).
        self._view_task_keys: dict[tuple[str, str], str] = {}
        # What ensure_view last asked for, per view: (context generation,
        # pixels per mm, source key). Asked again only when it changes or
        # the bitmap was dropped.
        self._view_wanted: dict[tuple[str, str], tuple] = {}
        #: View renders that failed so far: the canvas asks for its
        #: views again when it changes (a failed one renders again when
        #: next drawn).
        self.view_failures = 0

        # Throttling state keyed by the composite key (workpiece_uid, step_uid)
        self._pending_updates: dict[tuple[str, str], bool] = {}
        self._last_update_time: dict[tuple[str, str], float] = {}
        self._throttle_timers: dict[tuple[str, str], threading.Timer] = {}

        # One receiver per shape, connected for its shape alone.
        self.view_artifact_created = KeyedSignal()
        self.view_artifact_updated = KeyedSignal()
        self.generation_finished = KeyedSignal()
        self.source_artifact_ready = KeyedSignal()

        self._connect_pipeline_signals()

    def _connect_pipeline_signals(self):
        """Connect to pipeline signals."""
        self._pipeline.workpiece_artifact_ready.connect(
            self.on_workpiece_artifact_ready
        )
        self._pipeline.workpiece_starting.connect(self.on_generation_starting)
        self._pipeline.step_assembly_starting.connect(
            self.on_workpiece_artifact_ready
        )
        if self._pipeline.doc:
            self._pipeline.doc.descendant_removed.connect(
                self._on_doc_item_removed
            )
        self._pipeline.doc_changed.connect(self._on_pipeline_doc_changed)

    def _disconnect_pipeline_signals(self):
        """Disconnect from pipeline signals."""
        self._pipeline.workpiece_artifact_ready.disconnect(
            self.on_workpiece_artifact_ready
        )
        self._pipeline.workpiece_starting.disconnect(
            self.on_generation_starting
        )
        self._pipeline.step_assembly_starting.disconnect(
            self.on_workpiece_artifact_ready
        )
        if self._pipeline.doc:
            self._pipeline.doc.descendant_removed.disconnect(
                self._on_doc_item_removed
            )
        self._pipeline.doc_changed.disconnect(self._on_pipeline_doc_changed)

    def _on_pipeline_doc_changed(self, sender, *, old_doc, new_doc):
        """
        Follow the pipeline to its new document: listen for removals in
        it, and let go of every view of the old one. (File > New and
        Open swap the document; views of its parts used to stay for the
        rest of the session, and removals in the new document were not
        heard at all.)
        """
        if old_doc is not None:
            old_doc.descendant_removed.disconnect(self._on_doc_item_removed)
        if new_doc is not None:
            new_doc.descendant_removed.connect(self._on_doc_item_removed)
        for composite_id in list(
            set(self._view_entries) | set(self._source_artifact_handles)
        ):
            self._remove_view_entry(composite_id)
        drop_workpiece_renders()

    def _on_doc_item_removed(
        self, sender, *, origin, parent_of_origin, origins=None, **kwargs
    ):
        """
        Handle removal of workpieces and steps from the document; a
        batch of removals (Doc.batch) names them all in origins.
        """
        from ...core.step import Step
        from ...core.workpiece import WorkPiece

        workpiece_uids = set()
        containers = False
        for item in origins or (origin,):
            if isinstance(item, WorkPiece):
                workpiece_uids.add(item.uid)
            elif isinstance(item, Step):
                self._cleanup_views_for_step(item.uid)
            elif item is not None:
                # A layer or group left: its parts are not listed.
                containers = True
        if containers:
            self._cleanup_views_not_in_doc()
        if workpiece_uids:
            self._cleanup_views_for_workpieces(workpiece_uids)

    def _cleanup_views_not_in_doc(self):
        doc = self._pipeline.doc
        if doc is None:
            return
        # (workpiece, step) pairs: a group moved to another layer keeps
        # its workpieces in the document, not their old layer's steps.
        live = {
            (wp.uid, step.uid)
            for wp in doc.all_workpieces
            if wp.layer and wp.layer.workflow
            for step in wp.layer.workflow.steps
        }
        for composite_id in list(
            set(self._view_entries) | set(self._source_artifact_handles)
        ):
            if composite_id not in live:
                self._remove_view_entry(composite_id)

    def _cleanup_views_for_workpieces(self, workpiece_uids: set[str]):
        """Remove all view entries for the workpieces."""
        # Collect keys from both _view_entries and _source_artifact_handles
        all_keys = set(self._view_entries.keys()) | set(
            self._source_artifact_handles.keys()
        )
        keys_to_remove = [
            composite_id
            for composite_id in all_keys
            if composite_id[0] in workpiece_uids
        ]
        for composite_id in keys_to_remove:
            self._remove_view_entry(composite_id)

        if keys_to_remove:
            logger.debug(
                f"Cleaned up {len(keys_to_remove)} view entries for "
                f"{len(workpiece_uids)} workpiece(s)"
            )

    def _cleanup_views_for_step(self, step_uid: str):
        """Remove all view entries for a step."""
        # Collect keys from both _view_entries and _source_artifact_handles
        all_keys = set(self._view_entries.keys()) | set(
            self._source_artifact_handles.keys()
        )
        keys_to_remove = [
            composite_id
            for composite_id in all_keys
            if composite_id[1] == step_uid
        ]
        for composite_id in keys_to_remove:
            self._remove_view_entry(composite_id)

        if keys_to_remove:
            logger.debug(
                f"Cleaned up {len(keys_to_remove)} view entries for "
                f"step {step_uid}"
            )

    def _remove_view_entry(self, composite_id: tuple):
        """Remove a view entry and release its resources."""
        self._view_entries.pop(composite_id, None)
        self._view_wanted.pop(composite_id, None)
        budget.discard(("view", *composite_id))

        source_handle = self._source_artifact_handles.pop(composite_id, None)
        if source_handle:
            self._store.release(source_handle)

        task_key = self._view_task_keys.pop(composite_id, None)
        if task_key:
            self._task_manager.cancel_task(task_key)

        timer = self._throttle_timers.pop(composite_id, None)
        if timer:
            timer.cancel()
        self._pending_updates.pop(composite_id, None)
        self._last_update_time.pop(composite_id, None)

    @property
    def current_view_context(self) -> RenderContext | None:
        """Returns the current render context."""
        return self._current_view_context

    @property
    def view_generation_id(self) -> int:
        """Returns the current view generation ID."""
        return self._view_generation_id

    @property
    def store(self) -> ArtifactStore:
        """Returns the artifact store."""
        return self._store

    def _get_task_key(self, workpiece_uid: str, step_uid: str) -> str:
        """
        Retrieves or creates a stable task key for managing tasks associated
        with a specific (workpiece, step) view.
        """
        composite_id = (workpiece_uid, step_uid)
        if composite_id not in self._view_task_keys:
            self._view_task_keys[composite_id] = str(uuid.uuid4())
        return self._view_task_keys[composite_id]

    def _is_view_stale(
        self,
        workpiece_uid: str,
        step_uid: str,
        new_context: RenderContext | None,
        source_handle: WorkPieceArtifactHandle | None,
        laser_uid: str | None = None,
        layer_uid: str | None = None,
    ) -> bool:
        """Check if a view needs re-rendering."""
        composite_id = (workpiece_uid, step_uid)
        entry = self._view_entries.get(composite_id)

        if entry is None or entry.bitmap is None:
            logger.debug(f"_is_view_stale[{composite_id}]: no entry -> STALE")
            return True

        if new_context is not None:
            if entry.render_context is None:
                logger.debug(
                    f"_is_view_stale[{composite_id}]: no context -> STALE"
                )
                return True
            if entry.render_context != new_context:
                logger.debug(
                    f"_is_view_stale[{composite_id}]: context changed -> STALE"
                )
                return True

        if source_handle is not None:
            if entry.source_handle is None:
                logger.debug(
                    f"_is_view_stale[{composite_id}]: no src handle -> STALE"
                )
                return True
            if entry.source_handle.key != source_handle.key:
                logger.debug(
                    f"_is_view_stale[{composite_id}]: key changed -> STALE"
                )
                return True
            entry_gen_size = entry.source_handle.generation_size
            new_gen_size = source_handle.generation_size
            if entry_gen_size != new_gen_size:
                logger.debug(
                    f"_is_view_stale[{composite_id}]: "
                    f"gen_size {entry_gen_size} -> {new_gen_size} -> STALE"
                )
                return True
            entry_src_dims = entry.source_handle.source_dimensions
            new_src_dims = source_handle.source_dimensions
            if entry_src_dims != new_src_dims:
                logger.debug(
                    f"_is_view_stale[{composite_id}]: "
                    f"src_dims {entry_src_dims} -> {new_src_dims} -> STALE"
                )
                return True

        if entry.laser_uid != laser_uid:
            logger.debug(
                f"_is_view_stale[{composite_id}]: laser_uid changed -> STALE"
            )
            return True

        if entry.layer_uid != layer_uid:
            logger.debug(
                f"_is_view_stale[{composite_id}]: layer_uid changed -> STALE"
            )
            return True

        return False

    def update_render_context(
        self,
        context: RenderContext,
    ) -> bool:
        """
        Makes context the one views are rendered with. Nothing renders
        here: a view renders when the canvas, drawing its workpiece,
        asks for it (ensure_view), so views out of sight cost nothing.

        Args:
            context: The new render context to apply.

        Returns:
            True if the context changed (the canvas should redraw).
        """
        if self._current_view_context == context:
            logger.debug("update_render_context: Context unchanged, skipping")
            return False

        logger.debug(
            f"update_render_context called with context "
            f"ppm={context.pixels_per_mm}, "
            f"show_travel_moves={context.show_travel_moves}"
        )

        self._current_view_context = context
        self._view_generation_id += 1
        return True

    def ensure_view(
        self,
        workpiece_uid: str,
        step_uid: str,
        pixels_per_mm: tuple[float, float] | None = None,
    ) -> None:
        """
        Called by the canvas for a view it draws: renders it, unless it
        was already asked for with this context, resolution (the
        context's when None) and source artifact. Cheap when it was.
        """
        composite_id = (workpiece_uid, step_uid)
        source_handle = self._source_artifact_handles.get(composite_id)
        if source_handle is None or self._current_view_context is None:
            return
        wanted = (self._view_generation_id, pixels_per_mm, source_handle.key)
        if self._view_wanted.get(composite_id) == wanted:
            return
        self._view_wanted[composite_id] = wanted
        self.request_view_render(workpiece_uid, step_uid, pixels_per_mm)

    def view_source(
        self, workpiece_uid: str, step_uid: str
    ) -> tuple[str, WorkPieceArtifact, str | None, str | None] | None:
        """
        What the view of a workpiece's step is rendered from: (source
        artifact key, artifact, laser uid, layer uid), for rendering a
        region of it (render_workpiece_view_region); None without one.
        """
        handle = self._source_artifact_handles.get((workpiece_uid, step_uid))
        if handle is None:
            return None
        try:
            artifact = cast(WorkPieceArtifact, self._store.get(handle))
        except RuntimeError:
            return None
        doc = self._pipeline.doc
        laser_uid = doc.get_laser_uid_for_step(step_uid) if doc else None
        layer_uid = doc.get_layer_uid_for_step(step_uid) if doc else None
        return handle.key, artifact, laser_uid, layer_uid

    def _effective_context(
        self, pixels_per_mm: tuple[float, float] | None
    ) -> RenderContext | None:
        """The current context, at pixels_per_mm if given."""
        context = self._current_view_context
        if context is None or pixels_per_mm is None:
            return context
        return replace(context, pixels_per_mm=pixels_per_mm)

    def _handles_represent_same_artifact(
        self,
        handle1: WorkPieceArtifactHandle | None,
        handle2: WorkPieceArtifactHandle | None,
    ) -> bool:
        """
        Check if two handles represent the same artifact.

        Two handles represent the same artifact if they point to the same
        shared memory (key), have the same generation_size, and the
        same source_dimensions.

        Returns True if both handles are None, or if they represent the
        same artifact.
        """
        if handle1 is None and handle2 is None:
            return True
        if handle1 is None or handle2 is None:
            return False
        return (
            handle1.key == handle2.key
            and handle1.generation_size == handle2.generation_size
            and handle1.source_dimensions == handle2.source_dimensions
        )

    def on_workpiece_artifact_ready(
        self,
        sender,
        *,
        step: Step,
        workpiece: WorkPiece,
        handle: BaseArtifactHandle,
        **kwargs,
    ) -> None:
        """
        Handler for the pipeline.workpiece_artifact_ready signal.

        This method manages the source artifact handles:
        - Releases any old handle for this workpiece (if not in use by tasks)
        - Retains the new handle
        - Triggers a view render

        If the handle represents the same artifact as the existing one
        (e.g., when step_assembly_starting is emitted during a
        position-only transform change), no signal is emitted to avoid
        unnecessary UI redraws.

        Args:
            sender: The signal sender.
            step: The step for which the artifact is ready.
            workpiece: The workpiece whose artifact is ready.
            handle: The artifact handle.
            **kwargs: Additional keyword arguments.
        """
        if self._is_shutdown:
            return

        doc = self._pipeline.doc
        if not doc:
            return

        # Fast path: a workpiece still attached to this doc is in it
        # (O(depth)); only a detached one needs the full scan.
        live = (
            workpiece
            if workpiece.doc is doc
            else next(
                (wp for wp in doc.all_workpieces if wp.uid == workpiece.uid),
                None,
            )
        )
        if live is None:
            return

        # A step of the workpiece's own layer: an artifact queued before
        # its group moved to another layer is not kept.
        layer = live.layer
        step_exists = (
            layer is not None
            and layer.workflow is not None
            and any(s.uid == step.uid for s in layer.workflow.steps)
        )
        if not step_exists:
            return

        if not isinstance(handle, WorkPieceArtifactHandle):
            logger.warning(
                f"Expected WorkPieceArtifactHandle, got {type(handle)}"
            )
            return

        composite_id = (workpiece.uid, step.uid)

        old_handle = self._source_artifact_handles.get(composite_id)
        wp_handle = cast(WorkPieceArtifactHandle, handle)

        same_artifact = self._handles_represent_same_artifact(
            old_handle, wp_handle
        )

        logger.debug(
            f"on_workpiece_artifact_ready: composite_id={composite_id}, "
            f"old_handle={old_handle.key if old_handle else None}, "
            f"new_handle={wp_handle.key}, "
            f"same_artifact={same_artifact}"
        )

        if not same_artifact:
            if old_handle is not None:
                logger.debug(
                    f"Releasing old source artifact handle for {composite_id}"
                )
                self._store.release(old_handle)

            self._source_artifact_handles[composite_id] = wp_handle
            self._store.retain(wp_handle)
            logger.debug(
                f"Retained new source artifact handle for {composite_id}"
            )

            # The view renders when the canvas draws the workpiece and
            # asks for it (ensure_view). Sender is the workpiece uid:
            # each canvas element connects with sender=its uid, so only
            # that element is called.
            self.source_artifact_ready.send(
                workpiece.uid,
                step=step,
                workpiece=workpiece,
                handle=wp_handle,
            )
        else:
            laser_uid = doc.get_laser_uid_for_step(step.uid)
            layer_uid = doc.get_layer_uid_for_step(step.uid)
            entry = self._view_entries.get(composite_id)
            if entry and (
                entry.laser_uid != laser_uid or entry.layer_uid != layer_uid
            ):
                logger.debug(
                    f"Same artifact for {composite_id}, but "
                    f"laser/layer uid changed -> asking for a re-render"
                )
                self._view_wanted.pop(composite_id, None)
                self.source_artifact_ready.send(
                    workpiece.uid,
                    step=step,
                    workpiece=workpiece,
                    handle=wp_handle,
                )
            else:
                logger.debug(
                    f"Same artifact already tracked for {composite_id}, "
                    "skipping signal emission"
                )

    def request_view_render(
        self,
        workpiece_uid: str,
        step_uid: str,
        pixels_per_mm: tuple[float, float] | None = None,
    ) -> None:
        """
        Requests an asynchronous render of a workpiece view for a specific
        step.

        Args:
            workpiece_uid: The unique identifier of the workpiece.
            step_uid: The unique identifier of the step (optional).
            pixels_per_mm: The resolution, the context's when None.
        """
        if self._current_view_context is None:
            logger.debug(
                f"Cannot render view for ({workpiece_uid}, {step_uid}): "
                "No render context set."
            )
            return

        if not self._render_semaphore.acquire(blocking=False):
            logger.debug(
                f"View render for ({workpiece_uid}, {step_uid}) "
                "queued: max concurrent renders reached."
            )
            with self._pending_render_lock:
                self._pending_render_queue.append(
                    (
                        workpiece_uid,
                        step_uid,
                        pixels_per_mm,
                        self._view_generation_id,
                    )
                )
            return

        context = self._effective_context(pixels_per_mm)
        assert context is not None
        view_id = self._view_generation_id

        task_key = self._get_task_key(workpiece_uid, step_uid)

        source_handle = self._source_artifact_handles.get(
            (workpiece_uid, step_uid)
        )
        if source_handle is None:
            self._render_semaphore.release()
            logger.warning(
                f"Cannot render view for ({workpiece_uid}, {step_uid}): "
                "No source artifact handle tracked."
            )
            return

        self._request_view_render_internal(
            task_key,
            context,
            view_id,
            source_handle,
            step_uid,
            workpiece_uid,
        )

    def _request_view_render_internal(
        self,
        key: str,
        context: RenderContext,
        view_id: int,
        source_handle: WorkPieceArtifactHandle,
        step_uid: str,
        workpiece_uid: str,
    ):
        """
        Internal method to request a view render.

        Args:
            key: The task key for the workpiece view.
            context: The render context to use.
            view_id: The view generation ID for this render.
            source_handle: The source WorkPieceArtifact handle.
            step_uid: The unique identifier of the step (optional).
            workpiece_uid: The unique identifier of the workpiece.
        """
        logger.debug(
            f"_request_view_render_internal: workpiece_uid={workpiece_uid}, "
            f"step_uid={step_uid}, source_handle={source_handle.key}"
        )

        doc = self._pipeline.doc
        laser_uid = doc.get_laser_uid_for_step(step_uid) if doc else None
        layer_uid = doc.get_layer_uid_for_step(step_uid) if doc else None

        if not self._is_view_stale(
            workpiece_uid,
            step_uid,
            context,
            source_handle,
            laser_uid,
            layer_uid,
        ):
            logger.debug(f"View for ({workpiece_uid}, {step_uid}) is valid.")
            self._render_semaphore.release()
            self._drain_pending_render_queue()
            return

        task = self._task_manager.get_task(key)
        if task and not task.is_final():
            logger.debug(
                f"[{key}] View render already in progress. Cancelling."
            )
            self._task_manager.cancel_task(key)

        composite_id = (workpiece_uid, step_uid)
        entry = self._view_entries.get(composite_id)
        if entry is None:
            entry = ViewEntry()
            self._view_entries[composite_id] = entry
        entry.render_context = context
        entry.source_handle = source_handle
        entry.laser_uid = laser_uid
        entry.layer_uid = layer_uid

        # Retain source handle for the duration of this task
        self._store.retain(source_handle)
        task_source_handle = source_handle

        # Load the artifact before the thread starts so the thread is
        # pure computation — no store access.
        artifact = self._store.get(source_handle)

        def when_done_callback(task: Task):
            logger.debug(
                f"[{key}] when_done_callback called, "
                f"task_status={task.get_status()}"
            )
            self._render_semaphore.release()
            try:
                self._drain_pending_render_queue()
                if task.get_status() == "canceled":
                    logger.debug(
                        f"[{key}] Task was cancelled, skipping "
                        "_on_render_complete signal."
                    )
                elif (
                    self._view_entries.get(composite_id) is not entry
                    or entry.source_handle is not task_source_handle
                    or entry.render_context is not context
                ):
                    # The view was removed (deleted, File > New) or asked
                    # for again (newer artifact or zoom) meanwhile: stale.
                    logger.debug(f"[{key}] Stale view render, dropped.")
                elif task.get_status() == "failed":
                    # Not done: asked for again, it renders again. Not
                    # announced: the canvas would ask on every redraw.
                    logger.debug(f"[{key}] View render failed.")
                    entry.render_context = None
                    entry.failures += 1
                    if entry.failures <= MAX_VIEW_RETRIES:
                        self._view_wanted.pop(composite_id, None)
                        self.view_failures += 1
                elif task.result() is not None:
                    bitmap, bbox_mm, workpiece_size_mm = task.result()
                    entry.failures = 0
                    entry.bitmap = bitmap
                    entry.bbox_mm = bbox_mm
                    entry.workpiece_size_mm = workpiece_size_mm
                    self._count_view_bitmap(composite_id, entry)
                    self._on_render_complete(
                        task, key, view_id, workpiece_uid, step_uid
                    )
                else:
                    # Task completed but returned nothing — clear stale
                    # view, and say so: the canvas drops what it shows.
                    entry.failures = 0
                    entry.bitmap = None
                    entry.bbox_mm = None
                    entry.workpiece_size_mm = None
                    budget.discard(("view", *composite_id))
                    self._on_render_complete(
                        task, key, view_id, workpiece_uid, step_uid
                    )
            finally:
                # Also when the callback raises.
                self._store.release(task_source_handle)

        self._task_manager.run_thread(
            render_workpiece_view_in_process,
            artifact,
            context,
            laser_uid,
            layer_uid,
            key=key,
            when_done=when_done_callback,
        )

    def _count_view_bitmap(self, composite_id: tuple, entry: ViewEntry):
        """
        Counts a view's new bitmap in the render budget, which lets go
        of it (the canvas asks again when it draws the view) when it is
        the least recently used.
        """
        bitmap = entry.bitmap
        assert bitmap is not None
        wanted = self._view_wanted

        def drop():
            if entry.bitmap is bitmap:
                entry.bitmap = None
                entry.bbox_mm = None
                entry.workpiece_size_mm = None
                wanted.pop(composite_id, None)

        budget.put(("view", *composite_id), bitmap.nbytes, drop)

    def _drain_pending_render_queue(self):
        """
        Process queued render requests now that a slot is available.

        A request whose view is still valid frees its slot and drains
        again at once. That nested call used to recurse once per queued
        view, so a few hundred up-to-date views (an undo of a big edit)
        ended in a RecursionError. The nested call now returns and the
        loop already running takes the next request.
        """
        if self._draining:
            return
        self._draining = True
        try:
            self._drain_loop()
        finally:
            self._draining = False

    def _drain_loop(self):
        while True:
            with self._pending_render_lock:
                if not self._pending_render_queue:
                    return
                request = self._pending_render_queue.pop(0)
            workpiece_uid, step_uid, pixels_per_mm, view_id = request
            if view_id != self._view_generation_id:
                # Asked for before the context changed (a zoom): the
                # canvas asks again for what it still draws.
                composite_id = (workpiece_uid, step_uid)
                wanted = self._view_wanted.get(composite_id)
                if wanted is not None and wanted[0] == view_id:
                    del self._view_wanted[composite_id]
                continue

            if not self._render_semaphore.acquire(blocking=False):
                with self._pending_render_lock:
                    self._pending_render_queue.insert(0, request)
                return

            context = self._effective_context(pixels_per_mm)
            if context is None:
                self._render_semaphore.release()
                return

            view_id = self._view_generation_id
            task_key = self._get_task_key(workpiece_uid, step_uid)
            source_handle = self._source_artifact_handles.get(
                (workpiece_uid, step_uid)
            )
            if source_handle is None:
                self._render_semaphore.release()
                continue

            self._request_view_render_internal(
                task_key,
                context,
                view_id,
                source_handle,
                step_uid,
                workpiece_uid,
            )

    def shutdown(self):
        """Cancels any active rendering tasks and releases held handles."""
        logger.debug("ViewManager shutting down.")
        self._is_shutdown = True

        self._disconnect_pipeline_signals()

        # Cancel all managed tasks
        for key in self._view_task_keys.values():
            self._task_manager.cancel_task(key)
        self._view_task_keys.clear()

        for entry in self._view_entries.values():
            if entry.handle is not None:
                self._store.release(entry.handle)
        self._view_entries.clear()

        for timer in self._throttle_timers.values():
            if timer:
                timer.cancel()
        self._throttle_timers.clear()
        self._pending_updates.clear()
        self._pending_render_queue.clear()
        self._last_update_time.clear()

        for handle in self._source_artifact_handles.values():
            self._store.release(handle)
        self._source_artifact_handles.clear()
        self._view_wanted.clear()
        budget.discard_where(lambda k: isinstance(k, tuple) and k[0] == "view")

    def _send_view_artifact_created_signals(
        self,
        step_uid: str,
        workpiece_uid: str,
        handle: WorkPieceViewArtifactHandle,
    ):
        """Sends signals when a view artifact is created."""
        logger.debug(
            f"_send_view_artifact_created_signals: step_uid={step_uid}, "
            f"workpiece_uid={workpiece_uid}"
        )
        self.view_artifact_created.send(
            workpiece_uid,
            step_uid=step_uid,
            workpiece_uid=workpiece_uid,
            handle=handle,
        )

    def _on_render_complete(
        self,
        task: Task,
        key: str,
        view_id: int,
        workpiece_uid: str,
        step_uid: str,
    ):
        """Callback for when a rendering task finishes."""
        self.generation_finished.send(
            workpiece_uid,
            key=key,
            workpiece_uid=workpiece_uid,
            step_uid=step_uid,
        )

    def _cancel_pending_throttled_update(self, composite_id: tuple[str, str]):
        """Cancels any pending throttled update for the given composite."""
        self._pending_updates.pop(composite_id, None)
        timer = self._throttle_timers.pop(composite_id, None)
        if timer:
            timer.cancel()

    def allocate_live_buffer(
        self,
        workpiece: WorkPiece,
        step_uid: str,
        view_id: int,
        generation_id: int,
        context: RenderContext,
    ) -> None:
        """
        Allocates a new blank view artifact based on the workpiece size and
        registers it as the live buffer for this generation.
        """
        workpiece_uid = workpiece.uid
        composite_id = (workpiece_uid, step_uid)

        w_mm, h_mm = workpiece.size
        bbox = (0.0, 0.0, w_mm, h_mm)

        dims = calculate_render_dimensions(bbox, context)
        if dims is None:
            return

        width_px, height_px, _, _ = dims
        logger.debug(
            f"[{composite_id}] Allocating live buffer: "
            f"{width_px}x{height_px} px"
        )

        try:
            bitmap = np.zeros(shape=(height_px, width_px, 4), dtype=np.uint8)
            view_artifact = WorkPieceViewArtifact(
                bitmap_data=bitmap,
                bbox_mm=bbox,
                workpiece_size_mm=(w_mm, h_mm),
                generation_id=generation_id,
            )

            handle = self._store.put(view_artifact, creator_tag="view_live")
            view_handle = cast(WorkPieceViewArtifactHandle, handle)

            entry = self._view_entries.get(composite_id)
            if entry is None:
                entry = ViewEntry()
                self._view_entries[composite_id] = entry
            if entry.handle is not None:
                self._store.release(entry.handle)
            self._cancel_pending_throttled_update(composite_id)
            entry.bitmap = bitmap
            entry.bbox_mm = bbox
            entry.workpiece_size_mm = (w_mm, h_mm)
            entry.handle = view_handle
            entry.render_context = context
            entry.source_handle = None
            entry.laser_uid = None
            entry.layer_uid = None

            self._send_view_artifact_created_signals(
                step_uid, workpiece_uid, view_handle
            )

        except Exception:
            logger.exception(
                f"[{composite_id}] Failed to allocate live buffer"
            )

    def on_generation_starting(
        self,
        sender,
        *,
        step: Step,
        workpiece: WorkPiece,
        generation_id: int,
    ):
        """
        Called when workpiece generation starts.
        Pre-allocates the view buffer to enable progressive rendering.
        """
        composite_id = (workpiece.uid, step.uid)
        entry = self._view_entries.get(composite_id)
        existing_handle = entry.handle if entry else None

        task_key = self._get_task_key(workpiece.uid, step.uid)
        task = self._task_manager.get_task(task_key)
        if task and not task.is_final():
            self._task_manager.cancel_task(task_key)

        context = self._current_view_context
        if not context:
            return

        need_new_buffer = False
        if (
            existing_handle is None
            or entry is not None
            and entry.render_context != context
        ):
            need_new_buffer = True
        else:
            w_mm, h_mm = workpiece.size
            if existing_handle.workpiece_size_mm != (w_mm, h_mm):
                need_new_buffer = True

        if need_new_buffer:
            # Invalidate the old view bitmap so the canvas doesn't
            # display stale content at the wrong size while the new
            # generation is being computed.
            if entry is not None:
                entry.bitmap = None
                entry.bbox_mm = None
                entry.workpiece_size_mm = None
            self.allocate_live_buffer(
                workpiece=workpiece,
                step_uid=step.uid,
                view_id=self._view_generation_id,
                generation_id=self._view_generation_id,
                context=context,
            )

    def get_view_handle(
        self, workpiece_uid: str, step_uid: str
    ) -> WorkPieceViewArtifactHandle | None:
        """Get the view handle for a specific workpiece and step."""
        composite_id = (workpiece_uid, step_uid)
        entry = self._view_entries.get(composite_id)
        return entry.handle if entry else None

    def get_view_bitmap(
        self, workpiece_uid: str, step_uid: str
    ) -> (
        tuple[
            np.ndarray, tuple[float, float, float, float], tuple[float, float]
        ]
        | None
    ):
        """Get the view bitmap for a specific workpiece and step.

        Returns ``(bitmap, bbox_mm, workpiece_size_mm)`` or ``None``
        if no view is available.
        """
        composite_id = (workpiece_uid, step_uid)
        entry = self._view_entries.get(composite_id)
        if entry is None:
            return None
        # Read once: the render budget may let go of it from any thread.
        bitmap = entry.bitmap
        bbox_mm = entry.bbox_mm
        workpiece_size_mm = entry.workpiece_size_mm
        if bitmap is None or bbox_mm is None or workpiece_size_mm is None:
            return None
        return bitmap, bbox_mm, workpiece_size_mm
