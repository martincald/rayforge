"""
Intent controller for the raygeo-backed pipeline.

The :class:`IntentController` listens to the same Doc signals that
:class:`~swiftcut.pipeline.pipeline.Pipeline` already listens to
(``descendant_updated``, ``descendant_transform_changed``,
``descendant_added``, ``descendant_removed``, ``job_assembly_invalidated``)
and rebuilds a raygeo :class:`Intent` whenever the document changes.

On each debounced rebuild:

1. :class:`~swiftcut.pipeline.intent_builder.IntentBuilder` is called
   to produce a fresh list of :class:`NodeRequest` objects from the
   current :class:`Doc`.
2. The new list is wrapped into a raygeo :class:`Intent` via
   :func:`create_intent_from_nodes`.
3. :meth:`Intent.update` diffs the previous intent against the new one
   using the ``version_token`` values and evicts any stale cache entries
   on the shared :class:`~raygeo.pipeline.execute.Pipeline`.
4. The new intent is executed via :func:`run_intent`; the
   ``on_completed`` callback performs the epoch filter (discarding
   results whose ``generation_id`` is older than the controller's
   current generation) and then marshals a DOM reattachment back to the
   application main thread via the shared task manager.
"""

from __future__ import annotations

import logging
import threading
import weakref
from collections.abc import Callable
from gettext import gettext as _
from typing import (
    TYPE_CHECKING,
    Any,
    Protocol,
    runtime_checkable,
)

from blinker import Signal
from raygeo.cnc.execution.intent import (
    Intent,
    create_intent_from_nodes,
    run_intent,
)
from raygeo.ops.types import CommandType
from raygeo.pipeline.execute import Pipeline as RaygeoPipeline
from raygeo.pipeline.request import NodeRequest

from .intent_builder import (
    IntentBuilder,
    job_encode_key,
    job_key,
    parse_workpiece_key,
)
from .status_messages import status_message_for_key

if TYPE_CHECKING:
    from ..core.doc import Doc
    from ..core.item import DocItem
    from ..core.step import Step
    from ..core.workpiece import WorkPiece
    from ..machine.models.machine import Machine

from raygeo.pipeline.completed import ErrorKind

logger = logging.getLogger(__name__)


# Debounce window for signal-driven intent rebuilds (milliseconds).
REBUILD_DEBOUNCE_MS = 200

# Upper bound on node keys kept in the active-progress window.
MAX_ACTIVE_PROGRESS_KEYS = 8

# How many active statuses are shown before collapsing into (+N more).
ACTIVE_PROGRESS_DISPLAY_LIMIT = 3

# Every command the pipeline counts as a cut. A step whose section of
# the job has none of these produced nothing the encoder can bind to
# the step's settings.
_CUTTING_TYPES = (
    CommandType.LINE_TO,
    CommandType.ARC_TO,
    CommandType.BEZIER_TO,
    CommandType.QUADRATIC_BEZIER_TO,
    CommandType.SCAN_LINE,
)


def _audit_job_ops(ops: Any, step_uids: list[str]) -> None:
    """Warn about every step the job aggregate did not carry intact.

    Each step the build gave a node must reach the job as a
    LayerStart/LayerEnd pair marked with its uid, with a feed rate and
    a power set before its first cut, and with at least one cut. A
    step that misses any of these ran through the whole pipeline and
    produced nothing the encoder can bind to its own settings, which
    is how a job came to cut one step's geometry under another step's
    settings. Silence here is what let that pass.
    """
    if ops is None:
        return
    starts = {
        ops.layer_uid(i): i for i in ops.indices_of(CommandType.LAYER_START)
    }
    ends = {ops.layer_uid(i): i for i in ops.indices_of(CommandType.LAYER_END)}
    for uid in step_uids:
        start, end = starts.get(uid), ends.get(uid)
        if start is None or end is None or end < start:
            logger.warning(
                "Step %s is missing from the job ops: the aggregate "
                "carries no layer marked with it",
                uid,
            )
            continue
        section = ops.extract_range(start, end)
        cuts = [i for ct in _CUTTING_TYPES for i in section.indices_of(ct)]
        if not cuts:
            logger.warning(
                "Step %s contributed no cutting ops to the job", uid
            )
            continue
        before_first_cut = section.extract_range(0, min(cuts))
        for ct, what in (
            (CommandType.SET_FEED_RATE, "feed rate"),
            (CommandType.SET_POWER, "power"),
        ):
            if not before_first_cut.indices_of(ct):
                logger.warning(
                    "Step %s reached the job with no %s command before "
                    "its first cut: a settings command was dropped "
                    "during assembly",
                    uid,
                    what,
                )


@runtime_checkable
class _DelayedScheduler(Protocol):
    """The subset of :class:`TaskManager` the controller depends on.

    Decoupling from the concrete :class:`TaskManager` lets tests supply
    a minimal fake without needing the asyncio loop / worker pool the
    real one wires up.
    """

    def schedule_delayed_on_main_thread(
        self,
        delay_ms: int,
        callback: Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> Any: ...

    def schedule_on_main_thread(
        self,
        callback: Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> Any: ...

    def run_thread(
        self,
        func: Callable[..., Any],
        *args: Any,
        key: Any | None = None,
        when_done: Callable[[Any], None] | None = None,
        **kwargs: Any,
    ) -> Any: ...


class IntentController:
    """
    Owns a raygeo :class:`Intent` and the surrounding rebuild lifecycle.

    Pairs with the existing :class:`~swiftcut.pipeline.pipeline.Pipeline`
    instance; it consumes the same signals but generates a parallel,
    cache-aware Intent that the future pipeline cutover will use.
    """

    def __init__(
        self,
        doc: Doc | None,
        task_manager: _DelayedScheduler,
        machine: Machine | None = None,
        raygeo_pipeline: RaygeoPipeline | None = None,
    ):
        self._doc: Doc | None = doc
        self._task_manager = task_manager
        self._machine = machine
        self._raygeo_pipeline: RaygeoPipeline = (
            raygeo_pipeline or RaygeoPipeline()
        )
        self._intent: Intent | None = None
        self._generation_id: int = 0
        # Counts the documents this controller was given. Part of every
        # compute token: two versions of a project share their uids and
        # revisions, but not their shapes.
        self._doc_epoch: int = 0
        self._rebuild_timer: Any | None = None
        self._rebuilding: bool = False
        self._rebuild_pending: bool = False
        self._rebuild_task: Any | None = None
        self._pause_count: int = 0
        self._auto_rebuild: bool = True
        self._data_stale_flag: bool = False
        self._doc_changes: int = 0
        self._shut_down: bool = False
        # Node keys currently reported as active by ``on_batch_progress``
        # mapped to their raw payload (translated when shown), first seen first.
        # Completed nodes are removed via the ``\t{key}`` completion
        # payload so a few parallel tasks can be shown at once.
        self._active_progress: dict[str, str] = {}
        # Progress messages posted by the worker threads and not yet
        # folded in; one main-thread drain callback is armed at a time.
        self._progress_lock = threading.Lock()
        self._progress_queue: list[tuple[float, str]] = []
        self._progress_armed = False
        # Flat map from node key back to the originating :class:`DocItem`
        # for DOM reattachment.  Rebuilt on every successful
        # ``IntentBuilder.build`` call.
        self._key_to_item: dict[str, DocItem] = {}
        self._workpieces_by_uid: dict[str, WorkPiece] = {}
        self._steps_by_uid: dict[str, Step] = {}
        # The steps the last build gave a node, in workflow order. The
        # job aggregate is audited against this list.
        self._job_step_uids: list[str] = []
        # Version token and view signature of every node of the last
        # build, by node key. The token covers what the artifact is made
        # from; the signature (layer uid, laser uid) covers what the view
        # additionally keys its render on.
        self._key_token: dict[str, int] = {}
        self._step_sig: dict[str, tuple[Any, Any]] = {}
        # What the views were last given, by workpiece uid:
        # ``(weakref to the WorkPiece, {step_uid: (token, signature)})``.
        # A node is delivered again only if this does not describe it
        # exactly (see :meth:`_is_delivered`). Written on the main thread
        # only; the worker threads only read it.
        self._delivered: dict[
            str,
            tuple[weakref.ref, dict[str, tuple[int, tuple[Any, Any]]]],
        ] = {}
        # Counters (diagnostics and tests): workpiece nodes completed,
        # skipped because the views already had them, and delivered.
        self.stats: dict[str, int] = {
            "wp_completed": 0,
            "wp_skipped": 0,
            "wp_delivered": 0,
        }

        # Signals for notifying the UI of generation progress.
        self.workpiece_artifact_ready = Signal()
        self.step_artifact_ready = Signal()
        self.job_aggregate_ready = Signal()
        self.job_generation_finished = Signal()
        self.job_time_updated = Signal()
        self.progress_changed = Signal()
        self.rebuild_started = Signal()
        self.rebuild_finished = Signal()
        self.data_stale = Signal()
        self.pipeline_error = Signal()
        self.pipeline_warnings = Signal()

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def raygeo_pipeline(self) -> RaygeoPipeline:
        return self._raygeo_pipeline

    @property
    def intent(self) -> Intent | None:
        return self._intent

    @property
    def generation_id(self) -> int:
        return self._generation_id

    @property
    def is_paused(self) -> bool:
        return self._pause_count > 0

    @property
    def is_rebuild_pending(self) -> bool:
        return self._rebuild_timer is not None or self._rebuilding

    @property
    def is_data_stale(self) -> bool:
        return self._data_stale_flag

    @property
    def is_rebuild_queued(self) -> bool:
        """True when a rebuild is due that has not started yet.

        Either the debounce timer is armed, or a change arrived while
        the current rebuild was running, so whatever that rebuild
        produces describes a document that has already moved on.
        """
        return self._rebuild_timer is not None or self._rebuild_pending

    @property
    def auto_rebuild(self) -> bool:
        return self._auto_rebuild

    @auto_rebuild.setter
    def auto_rebuild(self, value: bool) -> None:
        if self._auto_rebuild == value:
            return
        self._auto_rebuild = value
        if value and self._data_stale_flag:
            self._data_stale_flag = False
            self._schedule_rebuild()

    def pause(self) -> None:
        self._pause_count += 1

    def resume(self) -> None:
        if self._pause_count == 0:
            return
        self._pause_count -= 1
        if (
            self._pause_count == 0
            and self._data_stale_flag
            and self._auto_rebuild
        ):
            self._data_stale_flag = False
            self._schedule_rebuild()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def connect(self) -> None:
        """Connect to the document's bubbled signals."""
        if self._doc is None:
            return
        doc = self._doc
        doc.descendant_updated.connect(self._on_doc_changed)
        doc.descendant_transform_changed.connect(self._on_doc_changed)
        doc.descendant_added.connect(self._on_doc_changed)
        doc.descendant_removed.connect(self._on_descendant_removed)
        doc.job_assembly_invalidated.connect(self._on_doc_changed)

    def disconnect(self) -> None:
        """Disconnect from the document's signals."""
        if self._doc is None:
            return
        doc = self._doc
        doc.descendant_updated.disconnect(self._on_doc_changed)
        doc.descendant_transform_changed.disconnect(self._on_doc_changed)
        doc.descendant_added.disconnect(self._on_doc_changed)
        doc.descendant_removed.disconnect(self._on_descendant_removed)
        doc.job_assembly_invalidated.disconnect(self._on_doc_changed)

    # ------------------------------------------------------------------
    # Signal handling (debounced)
    # ------------------------------------------------------------------

    def _on_doc_changed(self, *args: Any, **kwargs: Any) -> None:
        """Trigger a debounced intent rebuild on any doc change."""
        self._doc_changes += 1
        if self._pause_count > 0 or not self._auto_rebuild:
            if not self._data_stale_flag:
                self._data_stale_flag = True
                self.data_stale.send(self)
            return
        self._schedule_rebuild()

    def _on_descendant_removed(
        self, sender: Any = None, *args: Any, **kwargs: Any
    ) -> None:
        """Forget what the views were given for what left the document.

        The view manager drops its handles for a removed workpiece or
        step on the same signal, so the next build (undo of the delete
        included) must deliver the node again even if its token is the
        same. Anything else removed (a layer, a group) is not tracked
        per node: everything is delivered again.
        """
        from ..core.step import Step
        from ..core.workpiece import WorkPiece

        origin = kwargs.get("origin")
        for item in kwargs.get("origins") or (origin,):
            if isinstance(item, WorkPiece):
                self._delivered.pop(item.uid, None)
            elif isinstance(item, Step):
                for _ref, steps in self._delivered.values():
                    steps.pop(item.uid, None)
            else:
                self._delivered.clear()
                break
        self._on_doc_changed(sender, *args, **kwargs)

    def reset_deliveries(self) -> None:
        """Deliver every workpiece node again on the next build."""
        self._delivered.clear()

    def set_doc(self, doc: Doc | None) -> None:
        """Replace the document and trigger a rebuild.

        Preserves the existing :class:`RaygeoPipeline` and
        :class:`~raygeo.Intent`; the new epoch keeps the new document
        from being given what was made for the old one. The epoch goes
        up after the document is in place: a build that is starting
        reads them the other way round, so it can never store the old
        document's shapes under the new epoch.
        """
        self.disconnect()
        self._doc = doc
        self._doc_epoch += 1
        self.reset_deliveries()
        if doc is not None:
            self.connect()
        self.force_rebuild()

    def set_machine(self, machine: Machine | None) -> None:
        """Replace the machine and trigger a rebuild.

        Preserves the existing :class:`RaygeoPipeline` and
        :class:`~raygeo.Intent` so cache entries survive the machine
        swap.
        """
        self._machine = machine
        self.reset_deliveries()
        self.force_rebuild()

    def force_rebuild(self) -> None:
        """Cancel any pending debounce and rebuild immediately.

        If a rebuild is already running on the background thread, the
        in-flight run is signalled to cancel so the next generation
        starts as soon as possible.
        """
        if self._rebuild_timer is not None:
            self._rebuild_timer.cancel()
            self._rebuild_timer = None
        if self._rebuilding:
            self._rebuild_pending = True
            if self._intent is not None:
                self._intent.cancel()
            return
        self._rebuild()

    def _schedule_rebuild(self) -> None:
        if self._rebuild_timer is not None:
            self._rebuild_timer.cancel()
        if self._rebuilding:
            self._rebuild_pending = True
            if self._intent is not None:
                self._intent.cancel()
            return
        self._rebuild_timer = (
            self._task_manager.schedule_delayed_on_main_thread(
                REBUILD_DEBOUNCE_MS,
                self._rebuild,
            )
        )

    def _rebuild(self) -> None:
        """Build a fresh intent from the doc and execute it.

        The heavy work (intent construction including raster rendering,
        and pipeline execution) runs on a background thread via the
        task manager so the GTK main loop stays responsive.
        ``rebuild_started`` fires before the thread starts;
        ``rebuild_finished`` fires on the main thread after the thread
        completes.
        """
        if self._rebuilding:
            return
        self._rebuild_timer = None
        self._generation_id += 1
        self._rebuilding = True
        self._data_stale_flag = False
        self._active_progress = {}
        gen = self._generation_id
        self.rebuild_started.send(self)

        failed = False

        def _worker() -> None:
            nonlocal failed
            try:
                _build()
            except Exception:
                failed = True
                raise

        def _build() -> None:
            if self._doc is None or self._machine is None:
                return
            builder = IntentBuilder(
                machine=self._machine,
                generation_id=gen,
                loop=getattr(self._task_manager, "loop", None),
                doc_epoch=self._doc_epoch,
            )
            changes = self._doc_changes
            nodes = builder.build(self._doc)
            if self._shut_down:
                return
            if self._rebuild_pending or self._doc_changes != changes:
                # Edited while it was read: a node may hold one state
                # of a shape or step under the token of another, and
                # would stay in the cache as that. The edit asks for
                # the next build itself, at the latest when a pause
                # ends; without Auto-update nothing else does.
                if not self._auto_rebuild:
                    self._rebuild_pending = True
                return
            self._refresh_key_to_item_map(nodes)
            new_intent = create_intent_from_nodes(nodes)
            if self._intent is None:
                self._intent = new_intent
            else:
                self._intent.update(new_intent, pipeline=self._raygeo_pipeline)
            if nodes:
                try:
                    run_intent(
                        self._intent,
                        on_completed=self._on_completed,
                        on_batch_progress=self._on_batch_progress,
                        pipeline=self._raygeo_pipeline,
                    )
                except RuntimeError as exc:
                    logger.debug("run_intent failed: %s", exc)
            else:
                # Nothing to run is still a finished generation: the
                # document has no job now, and the artifact of the
                # document that had one must not stay on offer.
                self._task_manager.schedule_on_main_thread(
                    self.job_generation_finished.send,
                    self,
                    handle=None,
                    task_status="completed",
                )

        def _on_done(_task: Any) -> None:
            self._rebuild_task = None
            self._rebuilding = False
            if self._rebuild_pending:
                self._rebuild_pending = False
                self._rebuild()
            else:
                if failed:
                    # No node will say that there is no job.
                    self._task_manager.schedule_on_main_thread(
                        self._emit_job_encode_failed,
                        _("the drawing could not be worked out"),
                    )
                self._task_manager.schedule_on_main_thread(
                    self._emit_rebuild_finished
                )

        self._rebuild_task = self._task_manager.run_thread(
            _worker, when_done=_on_done, key="intent-rebuild"
        )

    def _emit_rebuild_finished(self) -> None:
        """Emit ``rebuild_finished`` on the main thread."""
        self.rebuild_finished.send(self)

    def _emit_pipeline_error(self, error_kind: ErrorKind) -> None:
        """Emit ``pipeline_error`` on the main thread."""
        self.pipeline_error.send(self, error_kind=error_kind)

    def _emit_pipeline_warnings(self, warnings: list) -> None:
        """Emit ``pipeline_warnings`` on the main thread."""
        self.pipeline_warnings.send(self, warnings=warnings)

    def _emit_job_encode_failed(self, error: str) -> None:
        """Emit ``job_generation_finished`` for a job that would not
        encode, on the main thread."""
        self.job_generation_finished.send(
            self, handle=None, task_status="failed", error=error
        )

    # ------------------------------------------------------------------
    # on_completed → epoch filter → DOM reattachment via main-thread
    # schedule
    # ------------------------------------------------------------------

    def _on_completed(self, node: Any) -> None:
        """
        raygeo ``on_completed`` callback.

        Invoked on a rayon worker thread with the GIL held.  We check
        the node's ``generation_id`` against the controller's current
        generation (epoch filter) and, if still current, schedule a
        DOM reattachment onto the application main thread via the
        shared task manager.
        """
        gen = node.generation_id
        if gen < self._generation_id:
            logger.debug(
                "Discarding superseded result for %s (gen %s < %s)",
                node.key,
                gen,
                self._generation_id,
            )
            return
        if node.error is not None:
            kind = node.error_kind
            if kind == ErrorKind.CANCELLED:
                logger.debug("Node %s was cancelled", node.key)
                return
            if kind == ErrorKind.UPSTREAM_FAILED:
                logger.debug("Node %s: upstream failed", node.key)
            elif kind == ErrorKind.CACHE_BUDGET_EXCEEDED:
                logger.error("Node %s failed: %s", node.key, node.error)
                self._task_manager.schedule_on_main_thread(
                    self._emit_pipeline_error, kind
                )
            else:
                # Internal errors (cache type mismatch, etc.) — log.
                logger.error("Node %s failed: %s", node.key, node.error)
            if node.key == job_encode_key():
                # The job did not encode, so this generation has no
                # artifact. Say so: left unsaid, the previous
                # generation's artifact stays on offer, and a send
                # transmits a job the document no longer describes.
                self._task_manager.schedule_on_main_thread(
                    self._emit_job_encode_failed, str(node.error)
                )
            return
        key = node.key
        if key == job_key():
            _audit_job_ops(
                getattr(node.output, "ops", None), self._job_step_uids
            )
        item = self._key_to_item.get(key)
        if item is None:
            logger.debug(
                "No DocItem mapped for completed node %s; skipping",
                key,
            )
            return
        output = node.output
        warnings = getattr(output, "warnings", None) or []
        if warnings:
            self._task_manager.schedule_on_main_thread(
                self._emit_pipeline_warnings, warnings
            )
        stamp = None
        if key.startswith("workpiece:"):
            self.stats["wp_completed"] += 1
            stamp = self._stamp_for(key)
            if stamp is not None and self._is_delivered(item, stamp):
                # The views hold exactly this artifact already (same
                # token, same element, same layer and laser): delivering
                # it again would only rebuild their state.
                self.stats["wp_skipped"] += 1
                return
        self._task_manager.schedule_on_main_thread(
            self._reattach, key, item, output, stamp
        )

    def _stamp_for(self, key: str) -> tuple[str, str, int, tuple] | None:
        """``(wp_uid, step_uid, token, signature)`` of a workpiece node
        of the current build, taken now: the maps are replaced by the
        next build while a delivery may still be queued."""
        token = self._key_token.get(key)
        parsed = parse_workpiece_key(key)
        if token is None or parsed is None:
            return None
        sig = self._step_sig.get(parsed[1], (None, None))
        return (parsed[0], parsed[1], token, sig)

    def _is_delivered(self, item: DocItem, stamp: tuple) -> bool:
        """True if the views were given this node's artifact for this
        very WorkPiece object, token and layer/laser, and not since told
        to forget it."""
        wp_uid, step_uid, token, sig = stamp
        rec = self._delivered.get(wp_uid)
        if rec is None or rec[0]() is not item:
            return False
        return rec[1].get(step_uid) == (token, sig)

    def _on_batch_progress(self, fraction: float, message: str) -> None:
        """raygeo ``on_batch_progress`` callback.

        Invoked on a rayon worker thread with the GIL held.  Relays
        the aggregate progress fraction and node key to the main
        thread, where the key is translated into a user-facing status
        message.
        """
        with self._progress_lock:
            self._progress_queue.append((fraction, message))
            if self._progress_armed:
                return
            self._progress_armed = True
        self._task_manager.schedule_on_main_thread(self._drain_progress)

    def _drain_progress(self) -> None:
        """Fold every progress message posted since the last drain.

        Runs on the application main thread. A rebuild of N nodes sends
        about fifteen messages per node from the worker threads; one
        main-thread callback per message (each a status translation, a
        task update and a ``tasks_updated`` fan-out) kept the main loop
        busy for as long as the pipeline ran. The messages are folded in
        arrival order, so the window of active nodes ends exactly as it
        would have after each of them in turn, and the task and
        ``progress_changed`` get one update per drain, with the latest
        fraction.
        """
        with self._progress_lock:
            batch = self._progress_queue
            self._progress_queue = []
            self._progress_armed = False
        if batch:
            self._update_rebuild_progress_batch(batch)

    def _update_rebuild_progress_batch(
        self, batch: list[tuple[float, str]]
    ) -> None:
        """Update the ``intent-rebuild`` task with progress and status.

        Runs on the application main thread.  The batch progress
        payloads are folded into a small window of currently-active node
        keys so that a few parallel tasks can be shown at once:

        * ``{key}`` or ``{key}\\t{activity}`` marks a node as active;
        * ``\\t{key}`` (a completion marker) removes that node;
        * ``""`` (the final tick) clears the whole window.

        The window holds the raw payloads; each is translated into a
        status message only when the window is shown, and only the
        few that are (the translation looks up a catalog). The result
        is pushed into the rebuild :class:`Task` so the UI can display
        it.  The :attr:`progress_changed` signal is still emitted with
        the bare node key of the last payload for backward compatibility
        with existing listeners.
        """
        task = self._rebuild_task
        fraction = batch[-1][0]
        node_key = ""
        for _fraction, key in batch:
            if not key:
                self._active_progress.clear()
                node_key = ""
            elif key.startswith("\t"):
                self._active_progress.pop(key[1:], None)
                node_key = ""
            else:
                node_key, _sep, _detail = key.partition("\t")
                if node_key:
                    self._active_progress[node_key] = key
                    if len(self._active_progress) > MAX_ACTIVE_PROGRESS_KEYS:
                        self._active_progress.pop(
                            next(iter(self._active_progress))
                        )
        if task is not None:
            task.update(
                progress=fraction,
                message=self._format_active_progress(),
            )
        self.progress_changed.send(self, fraction=fraction, message=node_key)

    def _format_active_progress(self) -> str:
        """Join the currently-active node statuses for the progress bar.

        At most three statuses are shown on separate lines; further
        active nodes are summarised as a ``(+N more)`` suffix so the
        overlay stays compact while still hinting at parallel work.
        """
        keys = list(self._active_progress.values())
        if not keys:
            return ""
        items = [
            status_message_for_key(
                key, self._workpieces_by_uid, self._steps_by_uid
            )
            for key in keys[:ACTIVE_PROGRESS_DISPLAY_LIMIT]
        ]
        text = "\n".join(items)
        if len(keys) > ACTIVE_PROGRESS_DISPLAY_LIMIT:
            text += "\n" + _("(+{n} more)").format(
                n=len(keys) - ACTIVE_PROGRESS_DISPLAY_LIMIT
            )
        return text

    def _reattach(
        self,
        key: str,
        item: DocItem,
        output: Any,
        stamp: tuple | None = None,
    ) -> None:
        """
        Reattach a completed node's output onto the owning DocItem and
        emit the corresponding signal so the UI can update.

        Runs on the application main thread.  Dispatches on the node
        key shape:

        * ``workpiece:{wp_uid}:{step_uid}`` →
          :attr:`workpiece_artifact_ready`
        * ``step:{step_uid}`` → :attr:`step_artifact_ready`
        * ``job`` → :attr:`job_aggregate_ready`
        * ``job:encode`` → :attr:`job_generation_finished` (and
          :attr:`job_time_updated` when a time estimate is available)
        """
        gen = self._generation_id
        if key.startswith("workpiece:"):
            parsed = parse_workpiece_key(key)
            if parsed is None:
                logger.warning("Malformed workpiece key: %s", key)
                return
            wp_uid, step_uid = parsed
            workpiece = self._find_workpiece(wp_uid)
            step = self._find_step(step_uid)
            if workpiece is not None and step is not None:
                self.stats["wp_delivered"] += 1
                self.workpiece_artifact_ready.send(
                    self,
                    step=step,
                    workpiece=workpiece,
                    output=output,
                    generation_id=gen,
                )
                self._record_delivered(workpiece, output, stamp)
        elif key.startswith("step:"):
            step = self._find_step(key.split(":", 1)[1])
            if step is not None:
                self.step_artifact_ready.send(
                    self, step=step, output=output, generation_id=gen
                )
        elif key == "job":
            self.job_aggregate_ready.send(
                self, output=output, generation_id=gen
            )
            time_estimate = (
                output.time_estimate if output is not None else None
            )
            self.job_time_updated.send(self, total_seconds=time_estimate)
        elif key == "job:encode":
            self.job_generation_finished.send(
                self, handle=output, task_status="completed"
            )

    def _record_delivered(
        self,
        workpiece: WorkPiece,
        output: Any,
        stamp: tuple | None,
    ) -> None:
        """Remember (main thread) that the views were given *output*.

        Only if it really reached them: the view manager ignores a
        workpiece or step that is no longer in the document, and a
        missing output is not an artifact.
        """
        if stamp is None or output is None or self._doc is None:
            return
        _wp_uid, step_uid, token, sig = stamp
        step = self._steps_by_uid.get(step_uid)
        if workpiece.doc is not self._doc:
            return
        if step is None or step.doc is not self._doc:
            return
        rec = self._delivered.get(workpiece.uid)
        if rec is None or rec[0]() is not workpiece:
            rec = (weakref.ref(workpiece), {})
            self._delivered[workpiece.uid] = rec
        rec[1][step_uid] = (token, sig)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _refresh_key_to_item_map(self, nodes: list[NodeRequest]) -> None:
        """
        Build a flat ``key -> DocItem`` map from the freshly built
        ``NodeRequest`` list so the ``on_completed`` epoch-filtered
        callback can reattach outputs onto the originating WorkPiece or
        Step without needing to re-walk the Doc.
        """

        self._key_to_item = {}
        self._job_step_uids = []
        self._key_token = {n.key: n.version_token for n in nodes}
        self._step_sig = {}
        if self._doc is None:
            return
        # Index workpieces and steps by uid for fast lookup.  Kept on
        # the instance so :meth:`_reattach` can resolve the owning
        # DocItem for a node key without re-walking the doc.
        workpieces: dict[str, WorkPiece] = {}
        steps: dict[str, Step] = {}
        for layer in self._doc.layers:
            for wp in layer.all_workpieces:
                workpieces[wp.uid] = wp
            if layer.workflow:
                for step in layer.workflow.steps:
                    steps[step.uid] = step
                    self._step_sig[step.uid] = (
                        layer.uid,
                        step.selected_head_uid,
                    )
        self._workpieces_by_uid = workpieces
        self._steps_by_uid = steps

        for n in nodes:
            key = n.key
            # ``workpiece:{wp_uid}:{step_uid}``
            if key.startswith("workpiece:"):
                parsed = parse_workpiece_key(key)
                if parsed is None:
                    raise ValueError(
                        f"Malformed workpiece key in node key map: {key!r}"
                    )
                wp_uid, _step_uid = parsed
                wp = workpieces.get(wp_uid)
                if wp is not None:
                    self._key_to_item[key] = wp
            # ``step:{step_uid}``
            elif key.startswith("step:"):
                _, s_uid = key.split(":")
                step = steps.get(s_uid)
                if step is not None:
                    self._key_to_item[key] = step
                    self._job_step_uids.append(s_uid)
            # ``job`` or ``job:encode``
            elif key == "job" or key == "job:encode":
                self._key_to_item[key] = self._doc

    def _find_workpiece(self, uid: str) -> WorkPiece | None:
        return self._workpieces_by_uid.get(uid)

    def _find_step(self, uid: str) -> Step | None:
        return self._steps_by_uid.get(uid)

    def shutdown(self) -> None:
        """Cancel the running and any pending rebuild and disconnect
        signals."""
        self._shut_down = True
        self._rebuild_pending = False
        if self._intent is not None:
            self._intent.cancel()
        if self._rebuild_timer is not None:
            self._rebuild_timer.cancel()
            self._rebuild_timer = None
        try:
            self.disconnect()
        except Exception:
            logger.warning(
                "Error during IntentController shutdown",
                exc_info=True,
            )
