import logging
import math
import threading
import weakref
from dataclasses import replace
from typing import TYPE_CHECKING, Optional, cast

import cairo
import numpy as np
from gi.repository import Gdk, GLib
from raygeo.geo import Arc, Bezier, Geometry, Line, Matrix, Move
from raygeo.geo.shape.polygon import is_point_inside_polygon
from raygeo.image.composite import composite_views_into

from ....core.step import Step
from ....core.workpiece import WorkPiece
from ....pipeline.artifact import (
    BaseArtifactHandle,
    WorkPieceArtifact,
)
from ....pipeline.view.view_compute import render_workpiece_view_region
from ....pipeline.view.view_manager import drop_workpiece_renders
from ....shared.util.render_budget import budget
from ...canvas import CanvasElement
from ...canvas.hittest import STROKE_HIT_DISTANCE
from .tab_handle import TabHandleElement
from .tiles import BLANK, TileLayer, TilePlan, finer_demand, tile_level

if TYPE_CHECKING:
    from ....pipeline.view import ViewManager
    from ..surface import WorkSurface

logger = logging.getLogger(__name__)

# Cairo has a hard limit on surface dimensions.
CAIRO_MAX_DIMENSION = 8192
OPS_MARGIN_PX = 5
REC_MARGIN_MM = 0.1  # A small "safe area" margin in mm for recordings
CONTOUR_HIT_THRESHOLD_PX = 8.0
# A shape keeps the resolution of the closest zoom it was rendered for
# (zooming out draws that render scaled down), but at most this many
# times the view's: beyond, it costs memory and shows nothing more.
HISTORY_SCALE_LIMIT = 8.0


def _on_main_thread(fn, *args):
    """
    Calls fn(*args) now on the main thread, else from the main loop: a
    budget drop runs in the thread that evicts, and an element is only
    changed on the main thread, which draws it.
    """
    if threading.current_thread() is threading.main_thread():
        fn(*args)
        return

    def call():
        fn(*args)
        return False

    # Ahead of redraws: what was dropped is freed at once, not when the
    # main loop is next idle.
    GLib.idle_add(call, priority=GLib.PRIORITY_DEFAULT)


# Workpieces whose element left the canvas, by uid, with the document
# the canvas showed then; checked together once idle.
_left_canvas: dict[str, tuple[WorkPiece, object]] = {}


def _check_left_canvas(workpiece: WorkPiece, doc):
    """Has the renders of workpiece checked once idle (see below)."""
    if not _left_canvas:
        GLib.idle_add(_drop_renders_if_gone)
    _left_canvas[workpiece.uid] = (workpiece, doc)


def _drop_renders_if_gone() -> bool:
    """
    Idle check after elements left the canvas: a workpiece that is not
    in the document the canvas showed any more (deleted and kept by the
    undo history, or of the document File > New or Open replaced) lets
    go of its renders; one only moved (into a group) keeps them for the
    element that takes its place. One pass over the budget for all.
    """
    gone = {
        uid
        for uid, (workpiece, doc) in _left_canvas.items()
        if workpiece.doc is None or workpiece.doc is not doc
    }
    _left_canvas.clear()
    if gone:
        drop_workpiece_renders(gone)
    return False


def _render_ops_tile(plan: TilePlan, rect: tuple, job: tuple):
    """
    One ops tile (worker thread): the views of the steps in job, each
    rendered for the tile's rect alone and composited, as the composite
    holds them. job is (signature, context, workpiece size in mm,
    [(artifact, laser uid, layer uid)]).
    """
    _sig, context, (world_w, world_h), steps = job
    x, y, w, h = rect
    ppm = plan.ppm
    min_x, max_x = x / ppm, (x + w) / ppm
    min_y, max_y = world_h - (y + h) / ppm, world_h - y / ppm
    views = []
    for artifact, laser_uid, layer_uid in steps:
        ref_w, ref_h = artifact.generation_size
        sx = world_w / ref_w if ref_w > 1e-9 else 1.0
        sy = world_h / ref_h if ref_h > 1e-9 else 1.0
        bitmap = render_workpiece_view_region(
            artifact,
            context,
            (min_x / sx, min_y / sy, max_x / sx, max_y / sy),
            (ppm * sx, ppm * sy),
            laser_uid,
            layer_uid,
        )
        if bitmap is not None:
            views.append((bitmap, 0.0, 0.0, 1.0, 1.0))
    if not views:
        return BLANK
    data = np.zeros((h, w, 4), dtype=np.uint8)
    composite_views_into(data, views)
    if not data.any():
        return BLANK
    stride = cairo.ImageSurface.format_stride_for_width(cairo.FORMAT_ARGB32, w)
    return cairo.ImageSurface.create_for_data(
        data, cairo.FORMAT_ARGB32, w, h, stride
    )


def _draw_segment(ctx: cairo.Context, data: list, idx: int):
    """Draws a single segment (LINE/ARC/BEZIER) to a cairo context."""
    cmd = data[idx]
    if isinstance(cmd, Move):
        return
    ex, ey = cmd.end[0], cmd.end[1]
    if idx > 0:
        prev = data[idx - 1]
        sx = prev.end[0] if hasattr(prev, "end") else 0.0
        sy = prev.end[1] if hasattr(prev, "end") else 0.0
    else:
        sx, sy = 0.0, 0.0
    if isinstance(cmd, Line):
        ctx.move_to(sx, sy)
        ctx.line_to(ex, ey)
    elif isinstance(cmd, Bezier):
        ctx.move_to(sx, sy)
        ctx.curve_to(
            cmd.control1[0],
            cmd.control1[1],
            cmd.control2[0],
            cmd.control2[1],
            ex,
            ey,
        )
    elif isinstance(cmd, Arc):
        ci, cj = cmd.center_offset[0], cmd.center_offset[1]
        r = math.hypot(ci, cj)
        cx, cy = sx + ci, sy + cj
        start_angle = math.atan2(-cj, -ci)
        end_angle = math.atan2(ey - cy, ex - cx)
        cw = cmd.clockwise
        ctx.move_to(sx, sy)
        if cw:
            ctx.arc_negative(cx, cy, r, start_angle, end_angle)
        else:
            ctx.arc(cx, cy, r, start_angle, end_angle)


class VectorEditState:
    """Tracks the state of an in-progress vector segment edit session."""

    def __init__(self, geometry: Geometry):
        self.geometry = geometry
        self.selected_segments: set[int] = set()
        self.hovered_segment: int | None = None
        self.frame_start: tuple[float, float] | None = None
        self.frame_end: tuple[float, float] | None = None
        self.frame_drag_start_world: tuple[float, float] | None = None


class WorkPieceElement(CanvasElement):
    """A unified CanvasElement that visualizes a single WorkPiece model.

    This class customizes its rendering by overriding the `draw`
    method to correctly handle the coordinate system transform (from the
    canvas's Y-Up world to Cairo's Y-Down surfaces) for both the base
    image and all ops overlays.

    By setting `clip=False`, this element signals to the base `render`
    method that its drawing should not be clipped to its geometric bounds.
    This allows the ops margin to be drawn correctly.
    """

    def __init__(
        self,
        workpiece: WorkPiece,
        view_manager: "ViewManager",
        **kwargs,
    ):
        """Initializes the WorkPieceElement.

        Args:
            workpiece: The WorkPiece data model to visualize.
            view_manager: The ViewManager for view rendering.
            **kwargs: Additional arguments for the CanvasElement.
        """
        logger.debug(f"Initializing WorkPieceElement for '{workpiece.name}'")
        self.data: WorkPiece = workpiece
        self.view_manager = view_manager
        self._base_image_visible = True
        self._surface: cairo.ImageSurface | None = None

        self._ops_visibility: dict[str, bool] = {}
        self._artifact_cache: dict[str, WorkPieceArtifact | None] = {}
        self._ops_surface_cache: dict[str, cairo.ImageSurface] = {}
        self._ops_surface_data_cache: dict[str, np.ndarray] = {}
        self._ops_metadata_cache: dict[str, tuple] = {}

        # Composited ops surface: a single surface that blends all
        # visible step surfaces, rebuilt incrementally.
        self._composited_surface: cairo.ImageSurface | None = None
        self._composited_data: np.ndarray | None = None
        self._composited_dirty: bool = True
        self._composited_bbox_mm: tuple | None = None
        self._composited_wp_size_mm: tuple | None = None
        self._composited_bytes: int = 0

        self._tab_handles: list[TabHandleElement] = []
        # Default to False; the correct state will be pulled from the surface.
        self._tabs_visible_override: bool = False

        self._rendered_ppm: float = 0.0
        # Render pull (see _schedule_update): a base render is due, to be
        # started when the element is next drawn; the view it was asked
        # for in.
        self._base_wanted: bool = False
        self._want_view: Matrix | None = None
        # The views asked for (see _ensure_views); bumped by a new
        # source artifact.
        self._views_key: tuple | None = None
        self._artifact_epoch = 0
        # The canvas render epoch the budget entries were last touched in.
        self._touch_epoch = -1
        # For culling: (world transform, composite bbox, world box drawn,
        # its width plus height), and (composite bbox, local box drawn).
        self._cull_cache: tuple | None = None
        self._local_box: tuple | None = None
        # Whether the element may be drawn larger than a whole buffer
        # (then it checks whether to draw tiles); set by render.
        self._maybe_tiles = True
        # Zoomed in past a whole buffer, the base image and the ops are
        # drawn as tiles (see tiles.py), each layer's tiles made from
        # what the signature beside it names.
        data = workpiece
        self._base_tiles = TileLayer(
            workpiece.uid,
            "base",
            lambda _plan, rect, size: data.render_region_to_pixels(
                size[0], size[1], rect
            ),
            self._on_tile_ready,
        )
        self._ops_tiles = TileLayer(
            workpiece.uid, "ops", _render_ops_tile, self._on_tile_ready
        )
        self._base_tiles_of: tuple | None = None
        self._ops_tiles_of: tuple | None = None
        self._content_version = 0
        # The view context, and it without its resolution (see
        # _ops_tile_job).
        self._tile_context: tuple | None = None

        # The element's geometry is a 1x1 unit square.
        # The transform matrix handles all scaling and positioning.
        super().__init__(
            0.0,
            0.0,
            1.0,
            1.0,
            data=workpiece,
            # clip must be False so the parent `render` method
            # does not clip the drawing, allowing margins to show.
            clip=False,
            buffered=True,
            pixel_perfect_hit=True,
            hit_distance=5,
            is_editable=True,
            **kwargs,
        )

        # After super().__init__, self.canvas is set. Pull the initial
        # tab visibility state from the WorkSurface, which is the state owner.
        if self.canvas:
            work_surface = cast("WorkSurface", self.canvas)
            self._tabs_visible_override = (
                work_surface.get_global_tab_visibility()
            )

        self.content_transform = Matrix.translation(0, 1) @ Matrix.scale(1, -1)

        self._edit_state: VectorEditState | None = None

        self.data.updated.connect(self._on_model_content_changed)
        self.data.transform_changed.connect(self._on_transform_changed)

        # Senders are workpiece uids (blinker keys str senders by value),
        # so a send reaches only this workpiece's element, not all N.
        self.view_manager.source_artifact_ready.connect(
            self._on_source_artifact_ready, sender=self.data.uid
        )
        self.view_manager.view_artifact_updated.connect(
            self._on_view_artifact_updated, sender=self.data.uid
        )
        self.view_manager.view_artifact_created.connect(
            self._on_view_artifact_created, sender=self.data.uid
        )
        self.view_manager.generation_finished.connect(
            self._on_view_generation_finished, sender=self.data.uid
        )

        # Track the last known model size to detect size changes even when
        # the transform matrix is pre-synced (e.g. during interactive drags).
        self._last_synced_size = self.data.size

        # Attempt to hydrate visual state from the model's transient cache
        hydrated = self._hydrate_from_cache()

        self._on_transform_changed(self.data)
        self._create_or_update_tab_handles()

        # Only invalidate if we didn't recover state from the cache.
        if not hydrated:
            self.invalidate_and_rerender()
        else:
            # We recovered state, but verify if a repaint is needed
            super().trigger_update()

        self._update_editable_state()

        # Pull-on-create: an element made after the pipeline delivered
        # (the canvas makes many in idle slices) takes the source
        # artifacts the view manager holds, as _on_source_artifact_ready
        # stores them. Views need nothing: a new element's composite is
        # dirty and draw() loads each step's bitmap from the manager.
        layer = self.data.layer
        if layer and layer.workflow:
            handles = self.view_manager._source_artifact_handles
            pulled = False
            for step in layer.workflow.steps:
                handle = handles.get((self.data.uid, step.uid))
                if handle is None:
                    continue
                try:
                    artifact = self.view_manager.store.get(handle)
                except RuntimeError:
                    continue  # Released meanwhile; the signal brings it.
                self._artifact_cache[step.uid] = cast(
                    WorkPieceArtifact, artifact
                )
                pulled = True
            if pulled:
                self._update_model_view_cache()

    def _hydrate_from_cache(self) -> bool:
        """
        Restores visual state from the persistent model cache if available.
        Returns True if significant state was restored.
        """
        cache = self.data._view_cache
        if not cache:
            return False

        self._surface = cache.get("surface")
        if self._surface is not None:
            self.surface = self._surface
            self._count_base_surface(self._surface)
        self._artifact_cache = cache.get("artifact_cache", {}).copy()

        return self._surface is not None or len(self._artifact_cache) > 0

    def _update_model_view_cache(self):
        """
        Updates the persistent cache on the model with current view state.
        """
        cache = self.data._view_cache
        cache["surface"] = self._surface
        cache["artifact_cache"] = self._artifact_cache

    def invalidate_and_rerender(self):
        """
        Invalidates all cached rendering artifacts (base image and all ops)
        and schedules a full re-render. This should be called whenever the
        element's content or size changes.
        """
        logger.debug(f"Full invalidation for workpiece '{self.data.name}'")
        self._content_version += 1
        self._rendered_ppm = 0.0
        self._rendered_view_scale = 0.0
        self._views_key = None
        self._artifact_cache.clear()
        self.clear_all_ops_caches()

        # Clear the model cache as well, since the data is invalid
        self.data._view_cache.clear()

        if self.data.layer and self.data.layer.workflow:
            for step in self.data.layer.workflow.steps:
                self.clear_ops_surface(step.uid)
        super().trigger_update()

    def trigger_view_update(self, ppm: float = 0.0) -> bool:
        """
        Invalidates resolution-dependent caches (raster surfaces) and
        triggers a re-render. This is called on view changes like zooming.
        It preserves expensive-to-generate data like vector recordings.

        Only re-renders if the new resolution (ppm) is higher than what
        was previously rendered, since scaling down an existing image
        doesn't require re-rendering.

        Returns True if a re-render was triggered, False if skipped.
        """
        if ppm <= self._rendered_ppm:
            return False
        if ppm <= self._rendered_view_scale * (1 + 1e-6):
            # Already rendered at this resolution (the render that made
            # the surface); remember it, as a higher one will re-render.
            self._rendered_ppm = ppm
            return False

        logger.debug(f"View update for workpiece '{self.data.name}'")
        self._rendered_ppm = ppm

        # Note: We do NOT clear self._surface here to prevent flicker.
        # The old surface will be replaced once the new one is ready
        # in _apply_surface().

        # Note: We do NOT clear the model cache here, as view updates
        # (like zooming) shouldn't erase the persistent data needed by
        # other views or future rebuilds.

        super().trigger_update()  # Re-renders the base image.
        return True

    def _schedule_update(self):
        """
        A base render is due, for the view of now: it starts (debounced)
        when the element is next drawn, so a shape out of view renders
        nothing.
        """
        self._base_wanted = True
        if self.canvas:
            self._want_view = self.canvas.view_transform
            self.canvas.queue_draw_coalesced()

    def _render_view(self) -> Matrix:
        """
        The view the last render was asked for in (a render is made for
        the view of its request, as when it started at once; a lower
        zoom only scales it down), at most HISTORY_SCALE_LIMIT times the
        current view's scale.
        """
        assert self.canvas is not None
        view = self.canvas.view_transform
        want, self._want_view = self._want_view, None
        if want is None:
            return view
        current = view.get_abs_scale()[0]
        if want.get_abs_scale()[0] > current * HISTORY_SCALE_LIMIT:
            return (
                Matrix.scale(HISTORY_SCALE_LIMIT, HISTORY_SCALE_LIMIT) @ view
            )
        return want

    def _apply_surface(self, new_surface: cairo.ImageSurface | None) -> bool:
        """
        Applies the newly rendered surface from the background task.

        This override prevents flicker by only replacing the surface
        if the new one is valid. If the new surface is None, the old
        surface is kept as a fallback.

        Args:
            new_surface: The new surface to apply, or None.
        """
        if new_surface is not None:
            self.surface = new_surface
            self._surface = new_surface
            self._update_model_view_cache()
            self._count_base_surface(new_surface)
            self.mark_dirty(ancestors=True)
        if self.canvas:
            self.canvas.queue_draw_coalesced()
        self._update_future = None
        return False

    def _count_base_surface(self, surface: cairo.ImageSurface):
        """
        Counts the base render in the render budget. When the budget
        lets go of it, the element (and the model's cache) forget it
        and render again when next drawn.
        """
        ref = weakref.ref(self)
        cache = self.data._view_cache

        def forget():
            if cache.get("surface") is surface:
                cache.pop("surface", None)
            elem = ref()
            if elem is not None and elem._surface is surface:
                elem._forget_base_surface()

        budget.put(
            ("base", self.data.uid),
            surface.get_stride() * surface.get_height(),
            lambda: _on_main_thread(forget),
        )

    def _forget_base_surface(self):
        """The budget dropped the base render."""
        self.surface = None
        self._surface = None
        self._rendered_ppm = 0.0
        self._rendered_view_scale = 0.0
        self._base_wanted = True

    def _update_ops_cache(self, step_uid: str):
        """
        Loads the view bitmap from the ViewManager and caches it.

        Reads the current bitmap from the ViewManager's in-memory cache,
        creates a Cairo surface wrapper around it, and stores the result
        in the per-step ops cache.

        Skips if no view is available or the buffer is entirely blank.
        """
        result = self.view_manager.get_view_bitmap(self.data.uid, step_uid)
        if result is None:
            return

        bitmap, bbox_mm, workpiece_size_mm = result
        if bitmap is None:
            return

        try:
            if not np.any(bitmap):
                self._remove_ops_surface(step_uid)
                self._invalidate_composited()
                return
            height, width, _ = bitmap.shape
            stride = cairo.ImageSurface.format_stride_for_width(
                cairo.FORMAT_ARGB32, width
            )
            new_surface = cairo.ImageSurface.create_for_data(
                bitmap,
                cairo.FORMAT_ARGB32,
                width,
                height,
                stride,
            )
            self._store_ops_surface(
                step_uid,
                new_surface,
                bitmap,
                (bbox_mm, workpiece_size_mm),
            )
        except (cairo.Error, ValueError) as e:
            logger.warning(
                f"Failed to update ops cache for step {step_uid}: {e}"
            )

    def _store_ops_surface(
        self,
        step_uid: str,
        surface: cairo.ImageSurface,
        data: np.ndarray,
        metadata: tuple,
    ):
        """
        Stores a step's Cairo surface, backing data, and metadata.

        *data* is the ViewManager's bitmap, counted in the render budget
        there; it is held here only until the composite is built.
        """
        self._ops_surface_cache[step_uid] = surface
        self._ops_surface_data_cache[step_uid] = data
        self._ops_metadata_cache[step_uid] = metadata

    def _remove_ops_surface(self, step_uid: str):
        """Removes a step's cached surface, data, and metadata."""
        self._ops_surface_cache.pop(step_uid, None)
        self._ops_surface_data_cache.pop(step_uid, None)
        self._ops_metadata_cache.pop(step_uid, None)

    def clear_all_ops_caches(self):
        """
        Removes every step cache entry and disposes the composite.

        Called by the registry's LRU eviction and during full invalidation.
        """
        for step_uid in list(self._ops_surface_cache.keys()):
            self._remove_ops_surface(step_uid)
        self._invalidate_composited()

    def _invalidate_composited(self):
        """Marks the composited surface as needing a full rebuild."""
        self._composited_dirty = True
        self._dispose_composited()

    def _dispose_composited(self):
        if self._composited_bytes:
            budget.discard(("comp", self.data.uid))
        self._composited_surface = None
        self._composited_data = None
        self._composited_bbox_mm = None
        self._composited_wp_size_mm = None
        self._composited_bytes = 0

    def _rebuild_composited_surface(self):
        """
        Builds a single composited surface from all visible step caches.

        For each workflow step that is visible and has data, loads it
        from the view handle on demand (if not already cached), computes
        the union bounding box at the highest step PPM, allocates a
        single ARGB32 buffer, and blits each step into position.

        The composite buffer is reused across rebuilds when dimensions
        match, avoiding repeated large allocations. The composite is
        counted in the render budget; the step bitmaps it was built from
        are let go of (they stay in the ViewManager).

        Called from ``draw()`` when ``_composited_dirty`` is True.
        """
        if not self.data.layer or not self.data.layer.workflow:
            self._dispose_composited()
            self._composited_dirty = False
            return

        edited = self.data._edited_boundaries
        if edited is not None and edited.is_empty():
            self._dispose_composited()
            self._composited_dirty = False
            return

        world_w, world_h = self.data.size
        if world_w < 1e-9 or world_h < 1e-9:
            self._dispose_composited()
            self._composited_dirty = False
            return

        visible_steps = []
        for step in self.data.layer.workflow.steps:
            if not self._ops_visibility.get(step.uid, True):
                continue
            if step.uid not in self._ops_surface_cache:
                self._update_ops_cache(step.uid)
            meta = self._ops_metadata_cache.get(step.uid)
            if meta is None:
                if (
                    self.view_manager.get_view_bitmap(self.data.uid, step.uid)
                    is None
                ):
                    # Not rendered yet, or dropped by the budget: ask
                    # again, drawn once more.
                    self._views_key = None
                    if self.canvas is not None:
                        self.canvas.queue_draw_coalesced()
                continue
            surf = self._ops_surface_cache.get(step.uid)
            if surf is None:
                continue
            visible_steps.append((step.uid, surf, meta))

        if not visible_steps:
            self._dispose_composited()
            self._composited_dirty = False
            return

        # Compute union of all scaled bboxes in workpiece-local mm space.
        # Track per-axis PPM so that the CAIRO_MAX_DIMENSION cap, which may
        # affect one axis more than the other for non-square workpieces, does
        # not corrupt the opposite axis' positioning.
        union_x = float("inf")
        union_y = float("inf")
        union_r = float("-inf")
        union_t = float("-inf")
        ppm_x = 0.0
        ppm_y = 0.0

        for step_uid, surf, meta in visible_steps:
            bbox_mm, wp_size_mm = meta
            vx, vy, vw, vh = bbox_mm
            ref_w, ref_h = wp_size_mm
            sx = world_w / ref_w if ref_w > 1e-9 else 1.0
            sy = world_h / ref_h if ref_h > 1e-9 else 1.0
            vx *= sx
            vy *= sy
            vw *= sx
            vh *= sy
            if vw < 1e-9 or vh < 1e-9:
                continue
            w_px = surf.get_width()
            h_px = surf.get_height()
            step_ppm_x = (w_px - 2 * OPS_MARGIN_PX) / vw if vw > 1e-9 else 0
            step_ppm_y = (h_px - 2 * OPS_MARGIN_PX) / vh if vh > 1e-9 else 0
            ppm_x = max(ppm_x, step_ppm_x)
            ppm_y = max(ppm_y, step_ppm_y)
            margin_w = OPS_MARGIN_PX / step_ppm_x if step_ppm_x > 0 else 0
            margin_h = OPS_MARGIN_PX / step_ppm_y if step_ppm_y > 0 else 0
            union_x = min(union_x, vx - margin_w)
            union_y = min(union_y, vy - margin_h)
            union_r = max(union_r, vx + vw + margin_w)
            union_t = max(union_t, vy + vh + margin_h)

        if ppm_x <= 0 or ppm_y <= 0:
            self._release_step_surfaces()
            self._dispose_composited()
            self._composited_dirty = False
            return

        composite_w_mm = union_r - union_x
        composite_h_mm = union_t - union_y
        comp_w_px = min(round(composite_w_mm * ppm_x), CAIRO_MAX_DIMENSION)
        comp_h_px = min(round(composite_h_mm * ppm_y), CAIRO_MAX_DIMENSION)

        if comp_w_px <= 0 or comp_h_px <= 0:
            self._release_step_surfaces()
            self._dispose_composited()
            self._composited_dirty = False
            return

        # Effective PPM per axis after capping surface dimensions. When the
        # 8192 pixel cap binds on one axis but not the other, these differ and
        # must be applied independently to keep each axis aligned.
        eff_ppm_x = (
            comp_w_px / composite_w_mm if composite_w_mm > 1e-9 else ppm_x
        )
        eff_ppm_y = (
            comp_h_px / composite_h_mm if composite_h_mm > 1e-9 else ppm_y
        )

        if (
            self._composited_data is not None
            and self._composited_data.shape == (comp_h_px, comp_w_px, 4)
        ):
            comp_data = self._composited_data
            comp_data[:] = 0
        else:
            comp_data = np.zeros((comp_h_px, comp_w_px, 4), dtype=np.uint8)
        stride = cairo.ImageSurface.format_stride_for_width(
            cairo.FORMAT_ARGB32, comp_w_px
        )
        comp_surf = cairo.ImageSurface.create_for_data(
            comp_data, cairo.FORMAT_ARGB32, comp_w_px, comp_h_px, stride
        )

        # Composite each step bitmap into the target buffer.
        views: list = []
        for step_uid, surf, meta in visible_steps:
            bbox_mm, wp_size_mm = meta
            vx, vy, vw, vh = bbox_mm
            ref_w, ref_h = wp_size_mm
            sx = world_w / ref_w if ref_w > 1e-9 else 1.0
            sy = world_h / ref_h if ref_h > 1e-9 else 1.0
            vx *= sx
            vy *= sy
            vw *= sx
            vh *= sy
            if vw < 1e-9 or vh < 1e-9:
                continue
            step_ppm_x = (
                (surf.get_width() - 2 * OPS_MARGIN_PX) / vw if vw > 1e-9 else 0
            )
            step_ppm_y = (
                (surf.get_height() - 2 * OPS_MARGIN_PX) / vh
                if vh > 1e-9
                else 0
            )
            if step_ppm_x <= 0 or step_ppm_y <= 0:
                continue
            dest_x = (vx - OPS_MARGIN_PX / step_ppm_x - union_x) * eff_ppm_x
            scale_x = eff_ppm_x / step_ppm_x
            scale_y = eff_ppm_y / step_ppm_y
            surf_h = surf.get_height()
            dest_y = (
                comp_h_px
                - (vy - union_y) * eff_ppm_y
                - (surf_h - OPS_MARGIN_PX) * scale_y
            )
            src_data = self._ops_surface_data_cache[step_uid]
            views.append((src_data, dest_x, dest_y, scale_x, scale_y))

        composite_views_into(comp_data, views)

        self._dispose_composited()
        self._composited_surface = comp_surf
        self._composited_data = comp_data
        self._composited_bbox_mm = (
            union_x,
            union_y,
            composite_w_mm,
            composite_h_mm,
        )
        self._composited_wp_size_mm = (world_w, world_h)
        self._composited_bytes = comp_data.nbytes
        self._count_composite(comp_surf, comp_data.nbytes)
        self._composited_dirty = False
        self._release_step_surfaces()

    def _release_step_surfaces(self):
        """
        Lets go of the step views loaded to build the composite: they
        are the ViewManager's, counted in the render budget there.
        """
        for step_uid in list(self._ops_surface_cache):
            self._remove_ops_surface(step_uid)

    def _count_composite(self, surface: cairo.ImageSurface, nbytes: int):
        """
        Counts the composite in the render budget; when the budget lets
        go of it, it is built again (its views asked for again) when the
        element is next drawn.
        """
        ref = weakref.ref(self)

        def forget():
            elem = ref()
            if elem is not None and elem._composited_surface is surface:
                elem._forget_composite()

        budget.put(
            ("comp", self.data.uid), nbytes, lambda: _on_main_thread(forget)
        )

    def _forget_composite(self):
        """The budget dropped the composite."""
        self._composited_surface = None
        self._composited_data = None
        self._composited_bbox_mm = None
        self._composited_wp_size_mm = None
        self._composited_bytes = 0
        self._composited_dirty = True
        self._views_key = None

    def _on_view_artifact_created(
        self,
        sender,
        *,
        step_uid: str,
        workpiece_uid: str,
        handle: BaseArtifactHandle,
        **kwargs,
    ):
        """
        Handles the creation of a new view artifact.

        Invalidates the ops surface cache for this step so that
        ``_rebuild_composited_surface`` will reload from the new
        handle on the next draw.
        """
        if workpiece_uid != self.data.uid or not self.canvas:
            return
        self._remove_ops_surface(step_uid)
        self._composited_dirty = True
        self.canvas.queue_draw_coalesced()

    def _on_view_artifact_updated(
        self,
        sender,
        *,
        step_uid: str,
        workpiece_uid: str,
        handle: BaseArtifactHandle,
        **kwargs,
    ):
        """
        Handles progressive chunk updates from the background worker.

        Marks the composite dirty and schedules a redraw.  The actual
        data loading happens lazily in ``_rebuild_composited_surface``
        during the next ``draw()`` call, so this method is O(1).

        For invisible steps, the cache is evicted immediately so the
        composite is rebuilt without them.
        """
        if workpiece_uid != self.data.uid or not self.canvas:
            return
        if not self._ops_visibility.get(step_uid, True):
            self._remove_ops_surface(step_uid)
            self._composited_dirty = True
            self.canvas.queue_draw_coalesced()
            return
        self._composited_dirty = True
        self.canvas.queue_draw_coalesced()

    def _on_view_generation_finished(
        self,
        sender,
        *,
        key,
        workpiece_uid: str,
        step_uid: str,
        **kwargs,
    ):
        """
        Handler for when view generation is complete (or came out
        empty): the step's old surface goes, and the composite is built
        again, loading the new view, when the element is next drawn; out
        of view it holds nothing outside the render budget.
        """
        if workpiece_uid != self.data.uid:
            return
        edited = self.data._edited_boundaries
        if edited is not None and edited.is_empty():
            self._remove_ops_surface(step_uid)
            self._invalidate_composited()
            return
        self._remove_ops_surface(step_uid)
        self._composited_dirty = True
        if self.canvas:
            self.canvas.queue_draw_coalesced()

    def get_closest_point_on_path(
        self, world_x: float, world_y: float, threshold_px: float = 5.0
    ) -> dict | None:
        """
        Checks if a point in world coordinates is close to the workpiece's
        vector path.

        Args:
            world_x: The x-coordinate in world space (mm).
            world_y: The y-coordinate in world space (mm).
            threshold_px: The maximum distance in screen pixels to be
                          considered "close".

        Returns:
            A dictionary with location info
              `{'segment_index': int, 'pos': float}`
            (`pos` is the normalized position along that segment, as a
            Tab stores it) if the point is within the threshold,
            otherwise None.
        """
        if not self.data.boundaries or not self.canvas:
            return None

        work_surface = cast("WorkSurface", self.canvas)

        # 1. Convert pixel threshold to a world-space (mm) threshold
        ppm_x, _ = work_surface.get_view_scale()
        if ppm_x < 1e-9:
            return None
        threshold_mm = threshold_px / ppm_x

        # 2. Transform click coordinates to the local unit square, where
        #    the normalized boundaries live
        try:
            inv_world_transform = self.get_world_transform().invert()
            local_x_norm, local_y_norm = inv_world_transform.transform_point(
                (world_x, world_y)
            )
        except np.linalg.LinAlgError:
            return None  # Transform not invertible

        # 3. Find closest point on path in the same unit space
        closest = self.data.boundaries.find_closest_point(
            local_x_norm, local_y_norm
        )
        if not closest:
            return None

        segment_index, pos, closest_point_norm = closest

        # 4. Transform local closest point back to world space
        (
            closest_point_world_x,
            closest_point_world_y,
        ) = self.get_world_transform().transform_point(closest_point_norm[:2])

        # 5. Perform distance check in world space
        dist_sq_world = (world_x - closest_point_world_x) ** 2 + (
            world_y - closest_point_world_y
        ) ** 2

        if dist_sq_world > threshold_mm**2:
            return None

        # 6. Return location info if within threshold
        return {"segment_index": segment_index, "pos": pos}

    def is_near_stroke(self, world_x: float, world_y: float) -> bool:
        """
        Checks if a world point is within STROKE_HIT_DISTANCE screen
        pixels of the workpiece's path, measured on screen.
        """
        boundaries = self.data.boundaries
        if not self.canvas or not boundaries or boundaries.is_empty():
            return False

        view = self.canvas.view_transform
        to_screen = view @ self.get_world_transform()
        x, y = view.transform_point((world_x, world_y))

        # The path lies within the element's box: skip the search when
        # the point is well clear of it.
        w, h = self.width, self.height
        corners = [
            to_screen.transform_point(p)
            for p in ((0, 0), (w, 0), (w, h), (0, h))
        ]
        reach = STROKE_HIT_DISTANCE
        if not (
            min(c[0] for c in corners) - reach
            <= x
            <= max(c[0] for c in corners) + reach
            and min(c[1] for c in corners) - reach
            <= y
            <= max(c[1] for c in corners) + reach
        ):
            return False

        path = boundaries.copy()
        path.transform(to_screen)
        closest = path.find_closest_point(x, y)
        if closest is None:
            return False
        closest_x, closest_y = closest[2][0], closest[2][1]
        return math.hypot(x - closest_x, y - closest_y) <= reach

    def encloses_point(self, local_x: float, local_y: float) -> bool:
        """
        Checks if a local point is inside the workpiece's closed shapes;
        a shape inside another is a hole in it.
        """
        boundaries = self.data.boundaries
        if not boundaries:
            return False
        inside = False
        for contour in boundaries.split_into_contours():
            if not contour.is_closed():
                continue
            for polygon in contour.to_polygons():
                if is_point_inside_polygon((local_x, local_y), polygon):
                    inside = not inside
        return inside

    def _update_editable_state(self):
        if self.data.geometry_provider_uid:
            self.is_editable = False
            return
        boundaries = self.data.boundaries
        self.is_editable = boundaries is not None and not boundaries.is_empty()

    def on_edit_mode_enter(self):
        boundaries = self.data.boundaries
        if boundaries is None or boundaries.is_empty():
            return
        self._edit_state = VectorEditState(boundaries)
        self.invalidate_and_rerender()

    def on_edit_mode_leave(self):
        self._edit_state = None
        if self.canvas:
            self.canvas.queue_draw()

    def draw_edit_overlay(self, ctx: cairo.Context):
        if not self._edit_state or not self.canvas:
            return
        data = self._edit_state.geometry.data
        if data is None:
            return

        screen_transform = (
            self.canvas.view_transform @ self.get_world_transform()
        )
        sx, sy = screen_transform.get_scale()
        screen_scale = max(abs(sx), abs(sy))
        if screen_scale < 1e-9:
            return

        ctx.save()
        cairo_matrix = cairo.Matrix(*screen_transform.for_cairo())
        ctx.transform(cairo_matrix)

        default_color = (0.5, 0.5, 0.5, 0.6)
        default_width = 1.5 / screen_scale
        selected_color = (1.0, 0.3, 0.3, 0.9)
        selected_width = 2.5 / screen_scale
        hovered_color = (0.4, 0.6, 1.0, 0.8)
        hovered_width = 2.0 / screen_scale

        prev_color = None
        prev_width = None

        for idx in range(len(data)):
            cmd = data[idx]
            if isinstance(cmd, Move):
                continue

            is_sel = idx in self._edit_state.selected_segments
            is_hov = idx == self._edit_state.hovered_segment

            if is_sel:
                color, width = selected_color, selected_width
            elif is_hov:
                color, width = hovered_color, hovered_width
            else:
                color, width = default_color, default_width

            if color != prev_color or width != prev_width:
                ctx.set_source_rgba(*color)
                ctx.set_line_width(width)
                prev_color = color
                prev_width = width

            _draw_segment(ctx, data, idx)
            ctx.stroke()

        ctx.restore()

        if self._edit_state.frame_start and self._edit_state.frame_end:
            self._draw_selection_frame(ctx, screen_transform)

    def _draw_selection_frame(self, ctx, screen_transform):
        if not self._edit_state:
            return
        fs = self._edit_state.frame_start
        fe = self._edit_state.frame_end
        if fs is None or fe is None:
            return
        s1 = screen_transform.transform_point(fs)
        s2 = screen_transform.transform_point(fe)
        ctx.save()
        ctx.set_source_rgba(0.2, 0.5, 0.8, 0.3)
        fx, fy = min(s1[0], s2[0]), min(s1[1], s2[1])
        fw, fh = abs(s2[0] - s1[0]), abs(s2[1] - s1[1])
        ctx.rectangle(fx, fy, fw, fh)
        ctx.fill_preserve()
        ctx.set_source_rgb(0.2, 0.5, 0.8)
        ctx.set_line_width(1.0)
        ctx.set_dash((4, 4))
        ctx.stroke()
        ctx.restore()

    def _hit_test_segment(self, world_x: float, world_y: float) -> int | None:
        if not self._edit_state or not self.canvas:
            return None

        work_surface = cast("WorkSurface", self.canvas)
        ppm_x, _ = work_surface.get_view_scale()
        if ppm_x < 1e-9:
            return None

        try:
            inv_world = self.get_world_transform().invert()
            local_x, local_y = inv_world.transform_point((world_x, world_y))
        except np.linalg.LinAlgError:
            return None

        world_w, world_h = self.data.size
        if world_w < 1e-9 or world_h < 1e-9:
            return None

        threshold_01 = CONTOUR_HIT_THRESHOLD_PX / (ppm_x * world_w)
        threshold_sq = threshold_01 * threshold_01

        result = self._edit_state.geometry.find_closest_point(local_x, local_y)
        if result is None:
            return None

        seg_idx, _, closest_pt = result
        dx = local_x - closest_pt[0]
        dy = local_y - closest_pt[1]
        if dx * dx + dy * dy <= threshold_sq:
            return seg_idx
        return None

    def _segments_in_frame(
        self, x1: float, y1: float, x2: float, y2: float
    ) -> set[int]:
        if not self._edit_state:
            return set()
        return set(self._edit_state.geometry.segments_in_frame(x1, y1, x2, y2))

    def _world_to_local(
        self, wx: float, wy: float
    ) -> tuple[float, float] | None:
        try:
            inv = self.get_world_transform().invert()
            return inv.transform_point((wx, wy))
        except np.linalg.LinAlgError:
            return None

    def handle_edit_press(
        self, world_x: float, world_y: float, n_press: int = 1
    ) -> bool:
        if not self._edit_state:
            return False

        if n_press >= 2:
            return False

        hit = self._hit_test_segment(world_x, world_y)

        if hit is None:
            local = self._world_to_local(world_x, world_y)
            if local is not None:
                self._edit_state.frame_start = local
                self._edit_state.frame_end = local
                self._edit_state.frame_drag_start_world = (
                    world_x,
                    world_y,
                )
            return True

        shift_pressed = self.canvas._shift_pressed if self.canvas else False

        if shift_pressed:
            if hit in self._edit_state.selected_segments:
                self._edit_state.selected_segments.discard(hit)
            else:
                self._edit_state.selected_segments.add(hit)
        else:
            self._edit_state.selected_segments = {hit}

        if self.canvas:
            self.canvas.queue_draw()
        return True

    def handle_edit_drag(self, world_dx: float, world_dy: float):
        if not self._edit_state or not self.canvas:
            return
        if self._edit_state.frame_drag_start_world is None:
            return

        swx, swy = self._edit_state.frame_drag_start_world
        cur_wx = swx + world_dx
        cur_wy = swy + world_dy

        cur_local = self._world_to_local(cur_wx, cur_wy)
        if cur_local is None:
            return

        start_local = self._world_to_local(swx, swy)
        if start_local is None:
            return

        self._edit_state.frame_start = start_local
        self._edit_state.frame_end = cur_local
        self.canvas.queue_draw()

    def handle_edit_release(self, world_x: float, world_y: float):
        if not self._edit_state:
            return
        if self._edit_state.frame_start and self._edit_state.frame_end:
            x1, y1 = self._edit_state.frame_start
            x2, y2 = self._edit_state.frame_end
            if abs(x2 - x1) > 1e-9 or abs(y2 - y1) > 1e-9:
                in_frame = self._segments_in_frame(x1, y1, x2, y2)
                shift = self.canvas._shift_pressed if self.canvas else False
                if shift:
                    self._edit_state.selected_segments ^= in_frame
                else:
                    self._edit_state.selected_segments = in_frame
            else:
                if not (self.canvas._shift_pressed if self.canvas else False):
                    self._edit_state.selected_segments.clear()
        self._edit_state.frame_start = None
        self._edit_state.frame_end = None
        self._edit_state.frame_drag_start_world = None
        if self.canvas:
            self.canvas.queue_draw()

    def handle_edit_motion(self, world_x: float, world_y: float) -> bool:
        if not self._edit_state:
            return False

        hit = self._hit_test_segment(world_x, world_y)

        if hit != self._edit_state.hovered_segment:
            self._edit_state.hovered_segment = hit
            if self.canvas:
                self.canvas.queue_draw()
        return True

    def handle_edit_key(self, keyval: int) -> bool:
        if not self._edit_state:
            return False

        if keyval in (Gdk.KEY_Delete, Gdk.KEY_BackSpace):
            if not self._edit_state.selected_segments:
                return True
            work_surface = cast("WorkSurface", self.canvas)
            work_surface.editor.edit.delete_segments(
                self.data, self._edit_state.selected_segments
            )
            boundaries = self.data.boundaries
            if boundaries is None or boundaries.is_empty():
                self.clear_all_ops_caches()
                if self.canvas:
                    self.canvas.leave_edit_mode()
                return True
            self._edit_state = VectorEditState(boundaries)
            if self.canvas:
                self.canvas.queue_draw()
            return True

        return False

    def handle_edit_select_all(self) -> bool:
        if not self._edit_state:
            return False
        data = self._edit_state.geometry.data
        if data is not None:
            self._edit_state.selected_segments = {
                i for i in range(len(data)) if not isinstance(data[i], Move)
            }
        else:
            self._edit_state.selected_segments = set()
        if self.canvas:
            self.canvas.queue_draw()
        return True

    def on_detached(self):
        """
        The element leaves the canvas: its composite goes; the base
        render too once the workpiece turns out to be in no document.
        """
        self._dispose_composited()
        self._composited_dirty = True
        self._base_tiles.invalidate()
        self._ops_tiles.invalidate()
        editor = getattr(self.canvas, "editor", None)
        _check_left_canvas(
            self.data, editor.doc if editor is not None else None
        )

    def remove(self):
        """Disconnects signals and removes the element from the canvas."""
        logger.debug(f"Removing WorkPieceElement for '{self.data.name}'")
        self.data.updated.disconnect(self._on_model_content_changed)
        self.data.transform_changed.disconnect(self._on_transform_changed)
        self.view_manager.source_artifact_ready.disconnect(
            self._on_source_artifact_ready, sender=self.data.uid
        )
        self.view_manager.view_artifact_updated.disconnect(
            self._on_view_artifact_updated, sender=self.data.uid
        )
        self.view_manager.view_artifact_created.disconnect(
            self._on_view_artifact_created, sender=self.data.uid
        )
        self.view_manager.generation_finished.disconnect(
            self._on_view_generation_finished, sender=self.data.uid
        )
        self.clear_all_ops_caches()
        self._base_tiles.invalidate()
        self._ops_tiles.invalidate()
        super().remove()

    def set_base_image_visible(self, visible: bool):
        """
        Controls the visibility of the base rendered image, while leaving
        ops overlays unaffected.
        """
        if self._base_image_visible != visible:
            self._base_image_visible = visible
            if self.canvas:
                self.canvas.queue_draw()

    def set_ops_visibility(self, step_uid: str, visible: bool):
        """Sets the visibility for a specific step's ops overlay.

        Args:
            step_uid: The unique identifier of the step.
            visible: True to make the ops visible, False to hide them.
        """
        if self._ops_visibility.get(step_uid, True) != visible:
            logger.debug(
                f"Setting ops visibility for step '{step_uid}' to {visible}"
            )
            self._ops_visibility[step_uid] = visible
            self._composited_dirty = True
            self._views_key = None
            if self.canvas:
                self.canvas.queue_draw()

    def clear_ops_surface(self, step_uid: str):
        """
        Removes the cached ops surface for a step and schedules a
        composite rebuild.

        Called by ``LayerElement.sync_with_model`` when a step is
        deleted from the workflow.  Must mark the composite dirty so
        the next draw() rebuilds it without the removed step.
        """
        logger.debug(f"Clearing ops surface for step '{step_uid}'")
        self._remove_ops_surface(step_uid)
        # Its artifact too, here and in the model's cache (a copy of
        # it once hydrated): kept, it stayed resident for good.
        self._artifact_cache.pop(step_uid, None)
        self.data._view_cache.get("artifact_cache", {}).pop(step_uid, None)
        self._composited_dirty = True
        if self.canvas:
            self.canvas.queue_draw()

    def _on_model_content_changed(self, workpiece: WorkPiece):
        """Handler for when the workpiece model's content changes."""
        logger.debug(
            f"Model content changed for '{workpiece.name}', triggering update."
        )
        self._create_or_update_tab_handles()
        self._update_editable_state()
        self.invalidate_and_rerender()

    def _on_transform_changed(
        self, workpiece: WorkPiece, *, old_matrix: Optional["Matrix"] = None
    ):
        """
        Handler for when the workpiece model's transform changes.

        This is the key fix for the blurriness issue. When the transform
        changes, we check if the object's *size* has also changed. If so,
        the buffered raster image is now invalid (it would be stretched and
        blurry), so we must trigger a full update to re-render it cleanly at
        the new resolution.
        """
        if not self.canvas:
            return

        # Check if the size has changed significantly since the last sync.
        # We cannot rely on comparing self.transform vs workpiece.matrix here,
        # because interactive tools update self.transform before the model
        # commits, leading to them being equal when this signal finally fires.
        # However, the cached artifacts/buffers correspond to the *old* size.
        new_w, new_h = workpiece.size
        old_w, old_h = self._last_synced_size

        if abs(new_w - old_w) > 1e-6 or abs(new_h - old_h) > 1e-6:
            self._last_synced_size = (new_w, new_h)
            # Sync the transform immediately
            self.set_transform(workpiece.matrix)
            # Note: We do NOT request view renders here. The pipeline will
            # automatically trigger view rendering when the workpiece
            # artifact is regenerated after the size change.
            super().trigger_update()
        else:
            # Size hasn't changed, just sync the transform
            self.set_transform(workpiece.matrix)

    def _on_source_artifact_ready(
        self,
        sender,
        *,
        step: Step,
        workpiece: WorkPiece,
        handle,
        **kwargs,
    ):
        """
        Signal handler for when source artifact is ready from ViewManager.
        This runs on a background thread, so it schedules the actual work
        on the main thread to prevent UI deadlocks.
        """
        if workpiece is not self.data:
            return

        artifact = self.view_manager.store.get(handle)
        GLib.idle_add(
            self._on_source_artifact_ready_main_thread,
            step,
            workpiece,
            artifact,
        )

    def _on_source_artifact_ready_main_thread(
        self,
        step: Step,
        workpiece: WorkPiece,
        artifact: WorkPieceArtifact,
    ):
        """The thread-safe part of the source artifact ready handler."""
        logger.debug(
            f"_on_source_artifact_ready_main_thread called for step "
            f"'{step.uid}'"
        )
        layer = self.data.layer
        if (
            workpiece is not self.data
            or self.canvas is None
            or layer is None
            or step.parent is not layer.workflow
        ):
            # Its element left the canvas, or the step its layer, meanwhile.
            return

        self._artifact_cache[step.uid] = artifact
        self._update_model_view_cache()
        # The view of the new artifact is asked for when next drawn.
        self._artifact_epoch += 1

        if self.canvas:
            self.canvas.queue_draw_coalesced()

    def render_to_surface(
        self, width: int, height: int
    ) -> cairo.ImageSurface | None:
        """Renders the base workpiece content to a new surface."""
        return self.data.render_view_to_pixels(width, height)

    def render(self, ctx: cairo.Context):
        """
        Renders the element unless what it draws (its box and the ops
        around it) is outside the area being drawn: then it neither draws
        nor asks for renders.
        """
        canvas = self.canvas
        box = canvas.cull_box if canvas is not None else None
        if canvas is None or box is None:
            self._maybe_tiles = True
        else:
            world = self.get_world_transform()
            comp = self._composited_bbox_mm
            cached = self._cull_cache
            if (
                cached is None
                or cached[0] is not world
                or cached[1] is not comp
            ):
                local = self._local_box
                if local is None or local[0] is not comp:
                    local = self._drawn_local_box(comp)
                x0, y0, x1, y1 = local[1]
                wx, wy, ww, wh = world.transform_rectangle(
                    (x0, y0, x1 - x0, y1 - y0)
                )
                cached = (world, comp, (wx, wy, wx + ww, wy + wh), ww + wh)
                self._cull_cache = cached
            ex0, ey0, ex1, ey1 = cached[2]
            if ex0 > box[2] or ex1 < box[0] or ey0 > box[3] or ey1 < box[1]:
                return
            # Smaller than the widget, whatever its rotation: no tiles.
            self._maybe_tiles = cached[3] > canvas.cull_span
        super().render(ctx)

    def _drawn_local_box(self, comp) -> tuple:
        """
        (comp, the local box (x0, y0, x1, y1) the element draws in: its
        unit square and the ops composite comp around it), kept.
        """
        x0, y0, x1, y1 = 0.0, 0.0, 1.0, 1.0
        world_w, world_h = self._composited_wp_size_mm or (0.0, 0.0)
        if comp is not None and world_w > 1e-9 and world_h > 1e-9:
            cx, cy, cw, ch = comp
            x0 = min(x0, cx / world_w)
            y0 = min(y0, cy / world_h)
            x1 = max(x1, (cx + cw) / world_w)
            y1 = max(y1, (cy + ch) / world_h)
        self._local_box = (comp, (x0, y0, x1, y1))
        return self._local_box

    def draw(self, ctx: cairo.Context):
        """Draws the element's content and ops overlays.

        The context is already transformed into the element's local 1x1
        Y-UP space.

        Args:
            ctx: The cairo context to draw on.
        """
        if self._base_wanted:
            # Drawn, so in view: the render that was due starts now.
            self._base_wanted = False
            CanvasElement._schedule_update(self)
        # Check if the workpiece depends on a hidden geometry provider
        provider_hidden = False
        if self.data.geometry_provider_uid and self.data.doc:
            provider = self.data.doc.get_asset_by_uid(
                self.data.geometry_provider_uid
            )
            if provider and provider.hidden:
                provider_hidden = True

        worksurface = cast("WorkSurface", self.canvas) if self.canvas else None
        # While it is dragged, or the view pans or zooms, the composite
        # and tiles already made keep drawing (they follow the element's
        # and the view's transform); only making new ones waits for idle.
        rebuild = worksurface is not None and not (
            worksurface.ops_suppressed_for(self)
        )

        if (
            self._base_image_visible
            and not provider_hidden
            and not (
                worksurface is not None
                and self._maybe_tiles
                and self._draw_base_tiles(ctx, rebuild)
            )
        ):
            # This handles the Y-flip for the base image and restores the
            # context, leaving it Y-UP for the next drawing operation.
            super().draw(ctx)

        # Draw Ops (hide during interaction)
        if not worksurface:
            return
        if self._touch_epoch != worksurface.render_epoch:
            # Its budget entries were used, as of this epoch.
            self._touch_epoch = worksurface.render_epoch
            uid = self.data.uid
            worksurface.touched.extend((("base", uid), ("comp", uid)))
        self._draw_ops(ctx, rebuild=rebuild)

    def _draw_ops(self, ctx: cairo.Context, rebuild: bool = True):
        """
        Draws the ops overlay, in the element's local 1x1 Y-UP space.
        With ``rebuild`` off a stale composite is drawn as it is, and a
        missing one draws nothing.
        """
        # Draw view artifacts (complete, pre-rendered bitmaps). This runs
        # for every element on every frame: the layer is looked up once
        # (it walks the ancestors) and the size, which needs the world
        # transform, only once there is something to draw.
        layer = self.data.layer
        if layer and layer.workflow:
            if rebuild:
                self._ensure_views(layer.workflow)
            if self._composited_dirty and rebuild:
                self._rebuild_composited_surface()

            if not (
                self._maybe_tiles
                and self._draw_ops_tiles(ctx, rebuild, layer.workflow)
            ):
                self._paint_composite(ctx)

    def _paint_composite(self, ctx: cairo.Context):
        """
        Paints the ops composite, in the local 1x1 Y-UP space. By the
        size it was made for: resized since, it covers the shape as it
        did, until the pipeline has a new one.
        """
        comp_surf = self._composited_surface
        comp_bbox = self._composited_bbox_mm
        if comp_surf is None or comp_bbox is None:
            return

        world_w, world_h = self._composited_wp_size_mm or self.data.size
        if world_w < 1e-9 or world_h < 1e-9:
            return

        try:
            view_x, view_y, view_w, view_h = comp_bbox

            if view_w < 1e-9 or view_h < 1e-9:
                return

            surface_w_px = comp_surf.get_width()
            surface_h_px = comp_surf.get_height()

            ppm_x = surface_w_px / view_w if view_w > 1e-9 else 0
            ppm_y = surface_h_px / view_h if view_h > 1e-9 else 0

            if ppm_x <= 0 or ppm_y <= 0:
                return

            ctx.save()

            ctx.translate(view_x / world_w, view_y / world_h)
            ctx.scale(
                surface_w_px / (world_w * ppm_x),
                surface_h_px / (world_h * ppm_y),
            )
            ctx.translate(0, 1)
            ctx.scale(1, -1)
            ctx.scale(1.0 / surface_w_px, 1.0 / surface_h_px)

            ctx.set_source_surface(comp_surf, 0, 0)
            ctx.get_source().set_filter(cairo.FILTER_NEAREST)
            ctx.paint()

            ctx.restore()
        except cairo.Error as e:
            logger.warning(
                f"Failed to draw composited ops for '{self.data.name}': {e}"
            )

    def _on_tile_ready(self):
        if self.canvas:
            self.canvas.queue_draw_coalesced()

    def _tile_plan(self, ctx: cairo.Context, device: bool) -> TilePlan:
        """
        How the shape's tiles are drawn into ctx (its local space): at
        the power of two pixels per mm at or above the device's (the
        view's unless device), Canvas.tile_coarsen levels coarser, and
        the part of them in ctx's clip.
        """
        assert self.canvas is not None
        world_w, world_h = self.data.size
        m = ctx.get_matrix()
        ppm = max(
            math.hypot(m.xx, m.yx) / world_w,
            math.hypot(m.xy, m.yy) / world_h,
        )
        if device:
            ppm *= max(1.0, ctx.get_target().get_device_scale()[0])
        level = tile_level(ppm, self.canvas.tile_coarsen)
        tile_ppm = 2.0**level
        width, height = world_w * tile_ppm, world_h * tile_ppm
        x0, y0, x1, y1 = ctx.clip_extents()
        visible = (
            x0 * width,
            (1 - y1) * height,
            x1 * width,
            (1 - y0) * height,
        )
        return TilePlan(level, tile_ppm, (width, height), visible)

    def _draw_base_tiles(self, ctx: cairo.Context, request: bool) -> bool:
        """
        Draws the base image as tiles at the device's resolution when
        its whole buffer, no larger than the view, is drawn larger than
        it is (False: draw the whole buffer). A missing tile shows the
        whole buffer.
        """
        surface = self.surface
        m = ctx.get_matrix()
        if (
            surface is not None
            and (abs(m.xx) + abs(m.yx)) * self.width <= surface.get_width() + 1
            and (abs(m.xy) + abs(m.yy)) * self.height
            <= surface.get_height() + 1
        ):
            # Drawn no larger than it is: the common case, cheap.
            return False
        max_w, max_h = self._max_buffer_size()
        if (
            round(self.width * math.hypot(m.xx, m.yx)) <= max_w
            and round(self.height * math.hypot(m.xy, m.yy)) <= max_h
        ):
            return False
        world_w, world_h = self.data.size
        if world_w < 1e-9 or world_h < 1e-9:
            return False
        plan = self._tile_plan(ctx, device=True)
        width = round(plan.size_px[0])
        height = round(plan.size_px[1])
        if surface is not None and width <= surface.get_width():
            canvas = cast("WorkSurface", self.canvas)
            if canvas.tile_coarsen and 2 * width > surface.get_width():
                canvas.tile_demand_finer += finer_demand(
                    plan, (0, 0, width, height)
                )
            return False
        signature = (self.data.size, self._content_version)
        if self._base_tiles_of != signature:
            self._base_tiles.invalidate()
            self._base_tiles_of = signature
        size = (width, height)
        self._base_tiles.draw(
            ctx,
            self.canvas,
            plan,
            size,
            (0, 0, width, height),
            lambda c: CanvasElement.draw(self, c),
            request,
            size,
        )
        return True

    def _draw_ops_tiles(
        self, ctx: cairo.Context, request: bool, workflow
    ) -> bool:
        """
        Draws the ops as tiles at the view's resolution when the view
        bitmaps, no larger than the canvas, are drawn larger than they
        are (False: paint the composite). A missing tile shows the
        composite.
        """
        views_key = self._views_key
        if views_key is None or views_key[2] is None:
            # The views were asked for whole (not capped to the canvas).
            return False
        comp = self._composited_surface
        bbox = self._composited_bbox_mm
        if comp is None or bbox is None:
            return False
        world_w, world_h = self.data.size
        if world_w < 1e-9 or world_h < 1e-9:
            return False
        plan = self._tile_plan(ctx, device=False)
        bx, by, bw, bh = bbox
        p = plan.ppm
        bounds = (
            bx * p,
            (world_h - by - bh) * p,
            (bx + bw) * p,
            (world_h - by) * p,
        )
        if p * bw <= comp.get_width():
            canvas = cast("WorkSurface", self.canvas)
            if canvas.tile_coarsen and 2 * p * bw > comp.get_width():
                canvas.tile_demand_finer += finer_demand(plan, bounds)
            return False
        job = self._ops_tile_job(workflow)
        if job is None:
            return False
        if self._ops_tiles_of != job[0]:
            self._ops_tiles.invalidate()
            self._ops_tiles_of = job[0]
        self._ops_tiles.draw(
            ctx,
            self.canvas,
            plan,
            plan.size_px,
            bounds,
            self._paint_composite,
            request,
            job,
        )
        return True

    def _ops_tile_job(self, workflow) -> tuple | None:
        """
        What an ops tile renders from, taken on the main thread:
        (signature, context, size, [(artifact, laser, layer)]) for the
        visible steps; the signature changes with any of it but the
        context's resolution.
        """
        vm = self.view_manager
        context = vm.current_view_context
        if context is None:
            return None
        if self._tile_context is None or self._tile_context[0] is not context:
            self._tile_context = (
                context,
                replace(context, pixels_per_mm=(1.0, 1.0)),
            )
        sources = []
        for step in workflow.steps:
            if self._ops_visibility.get(step.uid, True):
                source = vm.view_source(self.data.uid, step.uid)
                if source is not None:
                    sources.append(source)
        if not sources:
            return None
        size = self.data.size
        signature = (
            self._tile_context[1],
            size,
            tuple((key, laser, layer) for key, _a, laser, layer in sources),
        )
        steps = [(art, laser, layer) for _k, art, laser, layer in sources]
        return signature, context, size, steps

    def _ensure_views(self, workflow):
        """
        Asks the ViewManager for the views of the visible steps, once per
        context, resolution and source artifact (it renders the stale
        ones). Called when drawn: out of view, nothing is rendered.
        """
        ppm = self._views_ppm()
        vm = self.view_manager
        key = (vm.view_generation_id, self._artifact_epoch, ppm)
        key += (vm.view_failures,)
        if self._views_key == key:
            return
        self._views_key = key
        uid = self.data.uid
        for step in workflow.steps:
            if self._ops_visibility.get(step.uid, True):
                self.view_manager.ensure_view(uid, step.uid, ppm)

    def _views_ppm(self) -> tuple[float, float] | None:
        """
        The resolution of the views: the context's (None), unless the
        view bitmap would be larger than the canvas; then the largest
        power of two pixels per mm that fits (it stays the same over a
        range of zoom levels).
        """
        context = self.view_manager.current_view_context
        if context is None or self.canvas is None:
            return None
        to_screen = self.canvas.view_transform @ self.get_world_transform()
        scale_x, scale_y = to_screen.get_abs_scale()
        width = self.width * scale_x + 2 * OPS_MARGIN_PX
        height = self.height * scale_y + 2 * OPS_MARGIN_PX
        max_w, max_h = self._max_buffer_size()
        fit = min(max_w / width, max_h / height) if width and height else 1
        if fit >= 1.0:
            return None
        ppm_x, ppm_y = context.pixels_per_mm
        capped = 2.0 ** math.floor(math.log2(ppm_x * fit))
        return capped, capped * ppm_y / ppm_x

    def on_travel_visibility_changed(self):
        """Handles changes in travel move visibility."""
        logger.debug("Travel visibility changed. Invalidating composite.")
        self._composited_dirty = True
        self._update_model_view_cache()

        if self.canvas:
            self.canvas.queue_draw()

    def set_tabs_visible_override(self, visible: bool):
        """Sets the global visibility override for tab handles."""
        if self._tabs_visible_override != visible:
            self._tabs_visible_override = visible
            self._update_tab_handle_visibility()

    def _update_tab_handle_visibility(self):
        """Applies the current visibility logic to all tab handles."""
        # A handle is visible if the global toggle is on AND tabs are enabled
        # on the workpiece model.
        is_visible = self._tabs_visible_override and self.data.tabs_enabled
        for handle in self._tab_handles:
            handle.set_visible(is_visible)

    def _create_or_update_tab_handles(self):
        """Creates or replaces TabHandleElements based on the model."""
        # Remove old handles
        for handle in self._tab_handles:
            if handle in self.children:
                self.remove_child(handle)
        self._tab_handles.clear()

        # Determine visibility based on the global override and the model flag
        is_visible = self._tabs_visible_override and self.data.tabs_enabled

        if not self.data.tabs:
            return

        for tab in self.data.tabs:
            handle = TabHandleElement(tab_data=tab, parent=self)
            # The handle is now responsible for its own geometry.
            handle.update_base_geometry()
            handle.update_transform()
            handle.set_visible(is_visible)
            self._tab_handles.append(handle)
            self.add(handle)

    def update_handle_transforms(self):
        """
        Recalculates transforms for all tab handles. This is called on zoom.
        """
        # This method is now only called by the WorkSurface on zoom.
        # The live resize update is handled implicitly by the render pass.
        for handle in self._tab_handles:
            handle.update_transform()
