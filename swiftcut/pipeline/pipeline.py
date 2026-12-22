from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import (
    TYPE_CHECKING,
    Any,
)

from blinker import Signal
from raygeo.pipeline.completed import ErrorKind
from raygeo.pipeline.execute import Pipeline as RaygeoPipeline

from ..core.capability import MachineCapability
from ..core.doc import Doc
from ..core.workpiece import WorkPiece
from ..machine.kinematic_mapping import KinematicMapping
from .artifact import BaseArtifactHandle, JobArtifact, WorkPieceArtifact
from .artifact.store import ArtifactStore
from .encoder.base import EncodedOutput, MachineCodeOpMap
from .intent_controller import IntentController

if TYPE_CHECKING:
    from ..core.step import Step
    from ..machine.models.machine import Machine
    from ..shared.tasker.manager import TaskManager


logger = logging.getLogger(__name__)


def _encode_error(error: str) -> RuntimeError:
    return RuntimeError(f"Job encoding failed: {error}")


class NoVisibleStepsError(RuntimeError):
    """The document has nothing to assemble: an empty document, not a
    failed generation."""


class Pipeline:
    """
    Public facade over the raygeo-backed intent pipeline.

    Owns the :class:`ArtifactStore` integration: translates the raw
    raygeo outputs emitted by its internal :class:`IntentController`
    into refcounted artifact handles that the UI and export paths
    consume, and exposes the signal/property surface the rest of the
    application expects.

    Consumers (:class:`~swiftcut.doceditor.editor.DocEditor`,
    :class:`ViewManager`, UI widgets, test code) should depend on this
    class only.  :class:`IntentController` and
    :class:`~swiftcut.pipeline.intent_builder.IntentBuilder` are
    implementation details of the facade and may change without
    notice.
    """

    def __init__(
        self,
        doc: Doc | None,
        task_manager: TaskManager,
        artifact_store: ArtifactStore,
        machine: Machine | None,
        cache_budget_bytes: int = 2 * 1024 * 1024 * 1024,
    ):
        if machine is None:
            raise RuntimeError("Machine is not configured in context")

        self._doc: Doc | None = doc
        self._task_manager = task_manager
        self._store = artifact_store
        self._machine = machine
        self._is_shutting_down = False
        self._last_known_busy = False

        self._wp_handles: dict[tuple[str, str], BaseArtifactHandle] = {}
        self._last_aggregate_output: Any = None
        self._last_job_handle: BaseArtifactHandle | None = None
        # Set when a rebuild starts and cleared when its artifact
        # lands: in between, the artifact on hand describes a document
        # that has since changed.
        self._job_handle_stale = False
        # Why the last finished generation has no artifact, if so.
        self._job_error: str | None = None

        self.processing_state_changed = Signal()
        self.workpiece_starting = Signal()
        self.workpiece_artifact_ready = Signal()
        self.workpiece_artifact_adopted = Signal()
        self.step_assembly_starting = Signal()
        self.job_generation_finished = Signal()
        self.job_time_updated = Signal()
        self.visual_chunk_available = Signal()
        self.data_stale = Signal()
        self.pipeline_error = Signal()
        self.assembly_warnings = Signal()
        # Sent with the old and the new document after the swap.
        self.doc_changed = Signal()

        self._raygeo_pipeline = RaygeoPipeline(budget_bytes=cache_budget_bytes)
        self._intent_ctl = IntentController(
            doc=doc,
            task_manager=task_manager,
            machine=machine,
            raygeo_pipeline=self._raygeo_pipeline,
        )
        self._connect_ctl_signals()
        machine.changed.connect(self._on_machine_changed)

        if doc:
            self._intent_ctl.connect()
            doc.descendant_removed.connect(self._on_descendant_removed)
            if self._doc and self._has_workflow_content():
                self._intent_ctl._schedule_rebuild()

    def _has_workflow_content(self) -> bool:
        if not self._doc:
            return False
        for layer in self._doc.layers:
            if (
                layer.workflow
                and layer.workflow.steps
                and layer.all_workpieces
            ):
                return True
        return False

    def _can_generate_job(self) -> bool:
        """True when the current doc can produce a job aggregate.

        Mirrors the intent builder's criteria: a visible step with at
        least one workpiece in its layer.  Without these the builder
        emits no job node, so any rebuild would be a no-op and asking
        for a job artifact would spin forever.
        """
        if not self._doc:
            return False
        for layer in self._doc.layers:
            if not layer.workflow:
                continue
            if not layer.all_workpieces:
                continue
            if any(step.visible for step in layer.workflow.steps):
                return True
        return False

    def _connect_ctl_signals(self) -> None:
        ctl = self._intent_ctl
        ctl.workpiece_artifact_ready.connect(self._on_wp_output)
        ctl.job_aggregate_ready.connect(self._on_job_aggregate)
        ctl.job_generation_finished.connect(self._on_job_encoded)
        ctl.job_time_updated.connect(self._job_time_relay)
        ctl.rebuild_started.connect(self._on_rebuild_started)
        ctl.rebuild_finished.connect(self._on_rebuild_finished)
        ctl.data_stale.connect(self._on_data_stale)
        ctl.pipeline_error.connect(self._on_pipeline_error)
        ctl.pipeline_warnings.connect(self._on_pipeline_warnings)

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def doc(self) -> Doc | None:
        return self._doc

    @doc.setter
    def doc(self, new_doc: Doc | None) -> None:
        if self._doc is new_doc:
            return
        old_doc = self._doc
        if old_doc is not None:
            old_doc.descendant_removed.disconnect(self._on_descendant_removed)
        self._doc = new_doc
        if new_doc is not None:
            new_doc.descendant_removed.connect(self._on_descendant_removed)
        self._release_all_handles()
        self._release_job_handle()
        self._last_aggregate_output = None
        self._intent_ctl.set_doc(new_doc)
        self.doc_changed.send(self, old_doc=old_doc, new_doc=new_doc)

    @property
    def machine(self) -> Machine | None:
        return self._machine

    @property
    def task_manager(self) -> TaskManager:
        return self._task_manager

    @property
    def artifact_store(self) -> ArtifactStore:
        return self._store

    @property
    def data_generation_id(self) -> int:
        return self._intent_ctl.generation_id

    @property
    def last_completed_handle(self) -> BaseArtifactHandle | None:
        return self._last_job_handle

    @property
    def auto_pipeline(self) -> bool:
        return self._intent_ctl.auto_rebuild

    @auto_pipeline.setter
    def auto_pipeline(self, value: bool) -> None:
        self._intent_ctl.auto_rebuild = value

    @property
    def is_paused(self) -> bool:
        return self._intent_ctl.is_paused

    @property
    def is_data_stale(self) -> bool:
        return self._intent_ctl.is_data_stale

    @property
    def is_busy(self) -> bool:
        return (
            self._intent_ctl.is_rebuild_pending
            or self._task_manager.has_tasks()
        )

    # ------------------------------------------------------------------
    # Pause / resume
    # ------------------------------------------------------------------

    def pause(self) -> None:
        self._intent_ctl.pause()

    def resume(self) -> None:
        self._intent_ctl.resume()

    @contextmanager
    def paused(self) -> Generator[None, None, None]:
        self.pause()
        try:
            yield
        finally:
            self.resume()

    # ------------------------------------------------------------------
    # Machine
    # ------------------------------------------------------------------

    def set_machine(self, machine: Machine) -> None:
        if self._machine is machine:
            return
        if self._machine is not None:
            self._machine.changed.disconnect(self._on_machine_changed)
        self._machine = machine
        self._intent_ctl.set_machine(machine)
        machine.changed.connect(self._on_machine_changed)

    # ------------------------------------------------------------------
    # Recalculate
    # ------------------------------------------------------------------

    def recalculate(self, force: bool = False) -> None:
        if force:
            # Deliver every workpiece artifact to the views again, even
            # those whose inputs did not change.
            self._intent_ctl.reset_deliveries()
        self._intent_ctl.force_rebuild()

    def set_cache_budget_bytes(self, budget: int) -> None:
        """Update the pipeline cache byte budget dynamically."""
        self._raygeo_pipeline.set_cache_budget_bytes(budget)

    def _on_descendant_removed(
        self, sender: Any = None, *, origin: Any = None, **kwargs: Any
    ) -> None:
        """Let go of the artifacts of workpieces and steps that left.

        Each removed workpiece used to keep its artifact in the store for
        the rest of the session (a student who imports, deletes and
        imports again grew the process by the size of every part ever
        imported). A workpiece that comes back (undo) is delivered again
        by the next build.
        """
        from ..core.step import Step

        gone_wp: set[str] = set()
        gone_step: set[str] = set()
        for item in kwargs.get("origins") or (origin,):
            if isinstance(item, WorkPiece):
                gone_wp.add(item.uid)
            elif isinstance(item, Step):
                gone_step.add(item.uid)
            elif item is not None:
                # a layer or group: its descendants are not listed
                self._release_handles_not_in_doc()
                return
        if not gone_wp and not gone_step:
            return
        for key in [
            k for k in self._wp_handles if k[0] in gone_wp or k[1] in gone_step
        ]:
            self._store.release(self._wp_handles.pop(key))

    def _release_job_handle(self) -> None:
        handle, self._last_job_handle = self._last_job_handle, None
        if handle is None:
            return
        try:
            self._store.release(handle)
        except Exception:
            # A document swap goes on whatever state the old job is in.
            logger.debug("Could not release the previous job", exc_info=True)

    def _release_all_handles(self) -> None:
        for handle in list(self._wp_handles.values()):
            self._store.release(handle)
        self._wp_handles.clear()

    def _release_handles_not_in_doc(self) -> None:
        doc = self._doc
        if doc is None:
            return
        # A (workpiece, step) pair: a group moved to another layer keeps
        # its workpieces in the document, not their old layer's steps.
        live = {
            (wp.uid, step.uid)
            for wp in doc.all_workpieces
            if wp.layer and wp.layer.workflow
            for step in wp.layer.workflow.steps
        }
        for key in [k for k in self._wp_handles if k not in live]:
            self._store.release(self._wp_handles.pop(key))

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------

    def shutdown(self) -> None:
        self._is_shutting_down = True
        if self._machine is not None:
            self._machine.changed.disconnect(self._on_machine_changed)
        self._intent_ctl.shutdown()
        self._wp_handles.clear()
        self._last_job_handle = None
        self._last_aggregate_output = None

    # ------------------------------------------------------------------
    # IntentController signal handlers
    # ------------------------------------------------------------------

    def _on_machine_changed(self, sender, **kwargs) -> None:
        """Trigger a rebuild when the machine config changes (e.g.
        rotary mode, supports_curves, axis settings)."""
        self._intent_ctl._schedule_rebuild()

    def _on_rebuild_started(self, sender) -> None:
        self._job_handle_stale = True
        self._job_error = None
        self._set_busy(True)

    def _on_rebuild_finished(self, sender) -> None:
        self._task_manager.schedule_on_main_thread(self._check_busy)

    def _on_data_stale(self, sender) -> None:
        self.data_stale.send(self)

    def _on_pipeline_error(self, sender, *, error_kind) -> None:
        if error_kind == ErrorKind.CACHE_BUDGET_EXCEEDED:
            message = (
                "Scene too complex for the current cache budget. "
                "Reduce the number of layers or increase the cache budget."
            )
        else:
            message = f"Pipeline error: {error_kind.value}"
        logger.error("Pipeline execution error: %s", message)
        self.pipeline_error.send(self, message=message)

    def _on_pipeline_warnings(self, sender, *, warnings) -> None:
        """Forward assembler warnings to the UI for translation."""
        if not warnings:
            return
        self.assembly_warnings.send(self, warnings=warnings)

    def _check_busy(self) -> None:
        self._set_busy(self.is_busy)

    def _set_busy(self, busy: bool) -> None:
        if self._last_known_busy != busy:
            self._last_known_busy = busy
            self.processing_state_changed.send(self, is_processing=busy)

    def _on_wp_output(
        self, sender, *, step, workpiece, output, generation_id
    ) -> None:
        if self._is_shutting_down or output is None:
            return
        if workpiece.doc is not self._doc or step.doc is not self._doc:
            # Queued before its workpiece (or step) left the document:
            # nothing would ever release a handle kept for it.
            return
        layer = workpiece.layer
        if layer is None or step.parent is not layer.workflow:
            # Queued before its group moved to another layer: the same.
            return
        source_dims = output.source_dimensions
        gen_size = workpiece.size if workpiece else (0.0, 0.0)
        artifact = WorkPieceArtifact(
            ops=output.ops,
            is_scalable=output.is_scalable,
            generation_size=gen_size,
            generation_id=generation_id,
            source_dimensions=source_dims,
        )
        old = self._wp_handles.pop((workpiece.uid, step.uid), None)
        if old is not None:
            self._store.release(old)
        handle = self._store.put(artifact, "wp")
        self._wp_handles[(workpiece.uid, step.uid)] = handle
        self.workpiece_artifact_ready.send(
            self,
            step=step,
            workpiece=workpiece,
            handle=handle,
            generation_id=generation_id,
        )

    def _on_job_aggregate(self, sender, *, output, generation_id) -> None:
        if self._is_shutting_down:
            return
        if output is not None:
            self._last_aggregate_output = output
            time_est = output.time_estimate
            self.job_time_updated.send(self, total_seconds=time_est)

    def _on_job_encoded(
        self, sender, *, handle, task_status, error=None
    ) -> None:
        if self._is_shutting_down:
            return
        if handle is None:
            # This generation produced no job, or one that would not
            # encode. The previous generation's artifact is dropped
            # rather than left on offer: a send would transmit it, and
            # an export would write it, as if it were this document.
            self._drop_job_handle()
            self._job_handle_stale = False
            self._job_error = error
            self.job_generation_finished.send(
                self, handle=None, task_status=task_status, error=error
            )
            return
        agg = self._last_aggregate_output
        if agg is None:
            logger.debug("Encode finished but no aggregate output cached")
            return

        text = handle.text or ""
        op_to_mc = handle.op_to_machine_code
        mc_to_op = handle.machine_code_to_op
        encoded = EncodedOutput(
            text=text,
            op_map=MachineCodeOpMap(
                op_to_machine_code=op_to_mc,
                machine_code_to_op=mc_to_op,
            ),
        )

        ops = agg.ops
        distance = ops.distance() if ops else 0.0

        mapped_ops = None
        if (
            ops
            and self._doc
            and self._machine
            and self._doc.has_rotary_layer
            and MachineCapability.ROTARY in self._machine.get_capabilities()
        ):
            mapped_ops = ops.copy()
            KinematicMapping.apply_to_job_ops(
                mapped_ops,
                self._doc,
                self._machine,
                apply_gear_ratio=False,
            )

        artifact = JobArtifact(
            ops=ops,
            distance=distance,
            generation_id=self._intent_ctl.generation_id,
            time_estimate=agg.time_estimate,
            encoded_output=encoded,
            mapped_ops=mapped_ops,
        )
        self._drop_job_handle()
        job_handle = self._store.put(artifact, "job")
        self._last_job_handle = job_handle
        # A change that arrived while this generation ran has already
        # queued the next one, and made this artifact stale.
        self._job_handle_stale = self._intent_ctl.is_rebuild_queued
        self._job_error = None
        self.job_generation_finished.send(
            self, handle=job_handle, task_status=task_status
        )

    def _drop_job_handle(self) -> None:
        if self._last_job_handle is not None:
            self._store.release(self._last_job_handle)
        self._last_job_handle = None

    def _job_time_relay(self, sender, *, total_seconds) -> None:
        self.job_time_updated.send(self, total_seconds=total_seconds)

    # ------------------------------------------------------------------
    # Public API for artifact access
    # ------------------------------------------------------------------

    def get_artifact_handle(
        self, step_uid: str, workpiece_uid: str
    ) -> BaseArtifactHandle | None:
        return self._wp_handles.get((workpiece_uid, step_uid))

    def get_artifact(self, step: Step, workpiece: WorkPiece) -> Any:
        handle = self._wp_handles.get((workpiece.uid, step.uid))
        if handle is None:
            return None
        return self._store.get(handle)

    def get_existing_job_handle(self) -> BaseArtifactHandle | None:
        return self._last_job_handle

    # ------------------------------------------------------------------
    # Job generation
    # ------------------------------------------------------------------

    def generate_job(self) -> None:
        def no_op(handle, error):
            if error:
                logger.error(f"Fire-and-forget job generation failed: {error}")

        self.generate_job_artifact(when_done=no_op)

    def generate_job_artifact(
        self,
        when_done: Callable[
            [BaseArtifactHandle | None, Exception | None], None
        ],
    ):
        if not self._doc:
            when_done(None, RuntimeError("No document is loaded."))
            return

        ctl = self._intent_ctl
        if not (
            self._job_handle_stale
            or ctl.is_rebuild_queued
            or ctl.is_data_stale
        ):
            # The last generation describes the current document: hand
            # out what it produced, or the reason it produced nothing.
            if self._job_error is not None:
                when_done(None, _encode_error(self._job_error))
                return
            if self._last_job_handle is not None:
                when_done(self._last_job_handle, None)
                return

        if not self._can_generate_job():
            when_done(
                None,
                NoVisibleStepsError(
                    "The document has no visible steps with workpieces "
                    "to assemble."
                ),
            )
            return

        def _on_finished(sender, *, handle, task_status, error=None):
            if ctl.is_rebuild_queued:
                # A newer generation is already on its way; the caller
                # gets that one, not this one.
                return
            self.job_generation_finished.disconnect(_on_finished)
            if handle is None and error is not None:
                when_done(None, _encode_error(error))
                return
            when_done(handle, None)

        self.job_generation_finished.connect(_on_finished, weak=False)
        if not ctl.is_rebuild_pending:
            ctl.force_rebuild()

    async def generate_job_artifact_async(
        self,
    ) -> BaseArtifactHandle | None:
        future = asyncio.get_running_loop().create_future()

        def _when_done(handle, error):
            if not future.done():
                if error:
                    future.set_exception(error)
                else:
                    future.set_result(handle)

        self.generate_job_artifact(when_done=_when_done)
        return await future
