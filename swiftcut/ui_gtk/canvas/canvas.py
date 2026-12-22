from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from enum import Enum, auto
from functools import partial
from typing import (
    TYPE_CHECKING,
    Any,
)

import cairo
import numpy as np
from blinker import Signal
from gi.repository import Gdk, GLib, Graphene, Gtk
from raygeo.geo import Matrix

from ...core.bed_bounds import clamp_offset, inside
from ...doceditor.selection_rules import point_in_polygon
from ...shared.util.render_budget import budget
from ..layout import HANDLE_HIT_SIZE, ROTATION_ARC_RADIUS
from ..shared.keyboard import (
    SNAP_OVERRIDE_MASK,
    is_primary_keyval,
    is_snap_override_keyval,
)
from . import snapping, transform
from .cursor import get_cursor_for_region
from .element import CanvasElement
from .move_layers import RunPlan, moving_closure
from .multiselect import MultiSelectionGroup
from .overlays import (
    render_angle_readout,
    render_rotation_arc,
    render_selection_frame,
    render_selection_handles,
    render_snap_guides,
)
from .region import (
    BBOX_REGIONS,
    RESIZE_HANDLES,
    ROTATE_HANDLES,
    ROTATE_SHEAR_HANDLES,
    SHEAR_HANDLES,
    ElementRegion,
)
from .shrinkwrap import ShrinkWrapGroup
from .view_tiles import ViewTiles

if TYPE_CHECKING:
    from raygeo.geo.types import Point, Rect


logger = logging.getLogger(__name__)
DRAG_THRESHOLD = 5.0
#: A lasso takes a pointer position this many pixels from its last one.
LASSO_STEP_PX = 2.0


class SelectionMode(Enum):
    """Defines the interaction mode for the current selection."""

    NONE = auto()  # nothing selected
    RESIZE = auto()
    ROTATE_SHEAR = auto()


class Canvas(Gtk.DrawingArea):
    """
    An interactive drawing area that manages and renders `CanvasElement`
    objects.

    It handles user interactions like clicking, dragging, resizing, and
    rotating elements, as well as selection management (single, multi,
    and framing).
    """

    BASE_HANDLE_SIZE = HANDLE_HIT_SIZE
    # After a frame composited from scaled tiles, the canvas is drawn
    # sharp again once the view has rested this long (ms).
    VIEW_SETTLE_MS = 150
    # Rotation snaps with Ctrl to the fine step, with Shift to the coarse.
    SNAP_ANGLE_DEGREES = 5.0
    SHIFT_SNAP_ANGLE_DEGREES = 15.0

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.root = CanvasElement(
            0.0,
            0.0,
            0.0,  # Initial size is 0, set in do_size_allocate
            0.0,  # Initial size is 0, set in do_size_allocate
            canvas=self,
            parent=self,
        )
        self.grid_size = 5
        self.view_transform: Matrix = Matrix.identity()
        # The primary element within the current selection, which receives
        # keyboard focus. This is a persistent state.
        self._active_elem: CanvasElement | None = None

        # Stores the state of an element or group at the start of a transform
        self._active_origin: Rect | None = None  # Group bbox (x,y,w,h)
        # Stores the initial transform of a single element being transformed
        self._initial_transform: Matrix | None = None
        self._initial_world_transform: Matrix | None = None

        self._setup_interactions()

        # --- View tiles (see view_tiles) ---
        # Bumped by every queue_draw that is not for a moved view.
        self._content_version = 0
        # Above zero while the view transform is being rebuilt: the
        # redraws asked for meanwhile are for the view, not content.
        self._view_change_depth = 0
        # The redraw was asked for by a moved view only.
        self._view_moved = False
        self._last_frame_key: tuple | None = None
        self._view_tiles = ViewTiles()
        self._view_settle_id: int | None = None
        # Redraws asked for by background results (see
        # queue_draw_coalesced): the window is open while a timer runs.
        self._coalesce_source: int | None = None
        self._coalesce_pending = False
        # Milliseconds the last frame took in do_snapshot (see
        # coalesce_window_ms).
        self._last_draw_ms = 0.0
        # While the elements are drawn: the world box the drawing can
        # reach (see draw_content); None otherwise.
        self.cull_box: tuple[float, float, float, float] | None = None
        # With it, the smallest world span (width plus height of what an
        # element draws) the view shows larger than the widget: anything
        # smaller fits a buffer no larger than the view.
        self.cull_span = 0.0
        # Bumped at most every TOUCH_PERIOD_S by a frame: drawn elements
        # mark their render cache entries as used once per epoch.
        self.render_epoch = 0
        self._render_epoch_at = 0.0
        # The render budget keys the elements drawn in this frame marked
        # as used; touched together (one lock) after the frame.
        self.touched: list = []
        # The bytes of shape tiles the frame being drawn needs, and how
        # many levels coarser than the device's they are drawn (see
        # canvas2d.elements.tiles and _settle_tile_level).
        self.tile_demand = 0
        self.tile_coarsen = 0
        # What the same tiles would need a level finer (counted only
        # while tile_coarsen > 0).
        self.tile_demand_finer = 0

        # --- Layered frames (see move_layers, view_tiles) ---
        # The move in progress may be drawn from move layers: what it
        # moves is a rigid selection whose redraws only it asks for.
        self._move_layered = False
        # Above zero while a drag step moves the selection: the redraws
        # asked for meanwhile are for the move (see _move_draws).
        self._move_draw_depth = 0
        self._move_draw_queued = False
        # The world offset of the moving selection from where the drag
        # started, now and when its layer tiles were drawn.
        self._move_offset: Point = (0.0, 0.0)
        self._move_base: Point = (0.0, 0.0)
        # (content key, the move's RunPlan or None when it has none).
        self._run_plan: tuple[tuple, RunPlan | None] | None = None
        # While a layer is drawn: the run draw_content renders, and
        # whether it leaves the overlays (or only the selection's) out.
        self._run_pass: tuple[RunPlan, int] | None = None
        self._overlays_off = False
        self._selection_overlay_off = False
        # While a view tile or a layer's is drawn, as opposed to a frame.
        self._drawing_tile = False
        # (content version, every element in drawing order, those with
        # an overlay of their own): what the overlays of a layered frame
        # walk instead of the tree (while _walk_overlays is set).
        self._overlay_walk: (
            tuple[int, list[CanvasElement], list[CanvasElement]] | None
        ) = None
        self._walk_overlays = False
        # The render budget keys the layers' drawing used, touched again
        # while layered frames show them (see _touch_layered).
        self._layer_touched: dict = {}
        self._layer_touched_at = 0.0
        # (content version, the selectable elements, their world boxes
        # as rows of x, y, w, h): a rubber band's hit test.
        self._framing_boxes: (
            tuple[int, list[CanvasElement], np.ndarray] | None
        ) = None
        self._framing_selectable: set[CanvasElement] = set()
        # Set while the rubber band's own selection change is reported:
        # its redraw is for the overlays (see _queue_overlay_draw).
        self._band_update = False

        # --- Interaction State ---
        self._hovered_elem: CanvasElement | None = None
        self._hovered_region: ElementRegion = ElementRegion.NONE
        self._active_region: ElementRegion = ElementRegion.NONE
        # The element being actively manipulated. This is a transient state,
        # lasting only for the duration of an interaction.
        self._drag_target: CanvasElement | None = None
        self._selection_mode: SelectionMode = SelectionMode.NONE
        self._selection_just_changed: bool = False
        self._selection_group: MultiSelectionGroup | None = None
        self._framing_selection: bool = False
        self._framing_notified_at = 0.0
        self._framing_notice_id: int | None = None
        self._selection_frame_rect: Rect | None = None
        self._selection_before_framing: set[CanvasElement] = set()
        # The lasso's points in pixels while Alt frames freehand.
        self._lasso_points: list[Point] | None = None
        self._group_hovered: bool = False
        self._last_mouse_x: float = 0.0
        self._last_mouse_y: float = 0.0
        self._resizing: bool = False
        self._moving: bool = False
        self._rotating: bool = False
        self._shearing: bool = False
        self._was_dragging: bool = False
        self._edit_dragging: bool = False
        self._transforming_elements: list[CanvasElement] = []
        self.edit_context: CanvasElement | None = None

        # --- Rotation State ---
        self._drag_start_angle: float = 0.0
        self._rotation_pivot: Point | None = None
        # Where the rotate press was, on screen: the arc starts there.
        self._rotation_start_screen: Point | None = None
        # The live readout while rotating: the angle, and the pointer's
        # position on screen.
        self._rotation_readout: tuple[float, Point] | None = None

        # --- Haptics ---
        # Called with a pattern name, "alignment" when a drag lands on
        # a new snap, "generic" on zoom-to-fit.
        self.haptic_hook: Callable[[str], None] | None = None
        # The snap the current drag sits on, None when unsnapped.
        self._last_snap: tuple | None = None

        # --- Object snapping ---
        # View > Snapping: a move snaps to other objects and the bed.
        self.object_snap_enabled: bool = True
        # The x and y lines a move snaps to, built on its first frame.
        self._snap_lines: (
            tuple[list[snapping.SnapLine], list[snapping.SnapLine]] | None
        ) = None
        # The guides of the snap a move sits on, world-space segments.
        self._snap_guides: list[tuple[Point, Point]] = []

        # --- Signals ---
        self.move_begin = Signal()
        self.move_end = Signal()
        self.resize_begin = Signal()
        self.resize_end = Signal()
        self.rotate_begin = Signal()
        self.rotate_end = Signal()
        self.shear_begin = Signal()
        self.shear_end = Signal()

        # Fired after any transform gesture ends.
        self.transform_end = Signal()

        # Fired during an active transform gesture on each mouse-move
        # (after the elements have been repositioned).  Receives one
        # argument ``elements`` — the list of canvas elements that
        # were just moved / resized / rotated / sheared.
        self.transform_moved = Signal()

        self.elements_deleted = Signal()
        self.selection_changed = Signal()
        self.active_element_changed = Signal()
        self.elem_removed = Signal()

        self.edit_drag_begin = Signal()
        self.edit_drag_end = Signal()

    def add(self, elem: CanvasElement):
        """Adds a top-level element to the canvas."""
        self.root.add(elem)

    def remove(self, elem: CanvasElement):
        """Removes a top-level element from the canvas."""
        self.root.remove_child(elem)

    def find_by_data(self, data: Any) -> CanvasElement | None:
        """
        Finds the first element with matching data in the canvas.
        """
        return self.root.find_by_data(data)

    def find_by_type(
        self, thetype: Any
    ) -> Generator[CanvasElement, None, None]:
        """
        Finds all elements of a given type in the canvas.
        """
        return self.root.find_by_type(thetype)

    def size(self) -> tuple[float, float]:
        """Gets the (width, height) of the canvas."""
        return self.root.size()

    def _get_world_coords(self, widget_x: float, widget_y: float) -> Point:
        """
        Converts widget pixel coordinates to canvas world coordinates using
        the active view_transform.
        """
        try:
            return self.view_transform.invert().transform_point(
                (widget_x, widget_y)
            )
        except np.linalg.LinAlgError:
            # Fallback to 1:1 if matrix is non-invertible
            return widget_x, widget_y

    def _setup_interactions(self):
        """Initializes and attaches all GTK event controllers."""
        self._click_gesture = Gtk.GestureClick()
        self._click_gesture.connect("pressed", self.on_button_press)
        self._click_gesture.connect("released", self.on_click_released)
        self.add_controller(self._click_gesture)

        self._motion_controller = Gtk.EventControllerMotion()
        self._motion_controller.connect("motion", self.on_motion)
        self._motion_controller.connect("leave", self.on_motion_leave)
        self.add_controller(self._motion_controller)

        self._drag_gesture = Gtk.GestureDrag()
        self._drag_gesture.set_button(Gdk.BUTTON_PRIMARY)
        self._drag_gesture.connect("drag-update", self.on_mouse_drag)
        self._drag_gesture.connect("drag-end", self.on_drag_end)
        self.add_controller(self._drag_gesture)

        self._key_controller = Gtk.EventControllerKey.new()
        self._key_controller.connect("key-pressed", self.on_key_pressed)
        self._key_controller.connect("key-released", self.on_key_released)
        self.add_controller(self._key_controller)
        self._shift_pressed: bool = False
        self._ctrl_pressed: bool = False
        # Alt (Cmd on macOS) held: a move snaps to nothing.
        self._snap_override: bool = False
        self.set_focusable(True)
        self.grab_focus()

    def do_size_allocate(self, width: int, height: int, baseline: int):
        """GTK handler for when the widget's size changes."""
        self.root.set_size(float(width), float(height))
        self.root.allocate()

    def queue_draw(self):
        """
        Redraws the canvas. Anything that changes what is drawn calls
        this, which is what keeps view tiles from showing stale content.
        """
        if self._move_draw_depth:
            # A drag step moving the selection: the move layers show it
            # at its new offset. One request per step is enough.
            if not self._move_draw_queued:
                self._move_draw_queued = True
                super().queue_draw()
            return
        if self._view_change_depth == 0:
            # The frame this asks for draws everything there is now, so a
            # coalesced request waiting for its window is served by it.
            # (Not while the view is rebuilt: such a frame may come from
            # view tiles, which show the content as of the last bump.)
            self._coalesce_pending = False
            self._content_version += 1
            # Kept for one content version only: let go of the elements
            # now, or a document replaced after a drag or a rubber band
            # stays reachable until the next one.
            self._overlay_walk = None
            self._framing_boxes = None
            self._framing_selectable = set()
        super().queue_draw()

    #: Shortest time between two redraws asked for by background results.
    #: A frame is O(elements), so more often only costs the burst time.
    COALESCE_MS = 200
    #: A frame takes at most 1 / (COALESCE_FRAME_SHARE + 1) of the main
    #: thread's time during a burst: the window is at least this many
    #: frame times. Frames are O(elements), so at thousands of
    #: elements a fixed window leaves the main thread to frames alone.
    COALESCE_FRAME_SHARE = 4

    def coalesce_window_ms(self) -> int:
        """The window after a frame: COALESCE_MS, or longer for slow frames."""
        return int(
            max(
                self.COALESCE_MS,
                self.COALESCE_FRAME_SHARE * self._last_draw_ms,
            )
        )

    def queue_draw_coalesced(self):
        """
        queue_draw for changes that arrive in bursts from background
        work (artifacts and chunks of them, one event per workpiece):
        the first request draws at once, the ones that follow within
        COALESCE_MS are served by one more draw at the end of that
        window, so a burst of thousands of events costs one frame per
        window and the last state is always drawn. Redraws for the
        user's own actions (selection, drag, zoom) use queue_draw and
        stay immediate.
        """
        if self._coalesce_source is not None:
            self._coalesce_pending = True
            return
        self.queue_draw()
        self._coalesce_source = GLib.timeout_add(
            self.coalesce_window_ms(), self._on_coalesce_window_end
        )

    def _on_coalesce_window_end(self) -> bool:
        if self._coalesce_pending:
            # Draws the burst's last state and opens the next window,
            # sized by the frame time seen so far.
            self.queue_draw()
            self._coalesce_source = GLib.timeout_add(
                self.coalesce_window_ms(), self._on_coalesce_window_end
            )
            return GLib.SOURCE_REMOVE
        self._coalesce_source = None
        return GLib.SOURCE_REMOVE

    def queue_view_draw(self):
        """
        Redraws for a moved view only, nothing else changed: the frame
        may be composited from view tiles.
        """
        self._view_moved = True
        super().queue_draw()

    def _queue_overlay_draw(self):
        """
        Redraws for a change of the overlays only (the rubber band's
        frame, the selection it makes, the hovered handle) while a
        rubber band is dragged: band frames draw the overlays on top of
        the content's tiles every frame, so the content stays. Otherwise
        a plain queue_draw: other tiles hold the overlays.
        """
        if self._framing_selection and self.layered_frames_allowed():
            super().queue_draw()
        else:
            self.queue_draw()

    @contextmanager
    def _move_draws(self) -> Iterator[None]:
        """
        Around a drag step that moves the selection drawn from move
        layers: the redraws it asks for (the moving elements' new
        transforms) are for the move, not new content. Outside such a
        move, a plain block.
        """
        if not self._move_layered:
            yield
            return
        self._move_draw_depth += 1
        try:
            yield
        finally:
            self._move_draw_depth -= 1
            if not self._move_draw_depth:
                self._move_draw_queued = False

    def _apply_group_move(
        self, group: MultiSelectionGroup, world_dx: float, world_dy: float
    ):
        """
        group.apply_move(world_dx, world_dy). For a move drawn from move
        layers, the same transforms and dirty flags with less work per
        element: the parents, which do not react to a child's move (see
        _move_layers_feasible), are marked once, not once per child, and
        one redraw is asked for.
        """
        if not self._move_layered:
            group.apply_move(world_dx, world_dy)
            return
        group.transform = Matrix.translation(world_dx, world_dy)
        parents: dict[int, CanvasElement] = {}
        for state in group.initial_states:
            elem: CanvasElement = state["elem"]
            elem.transform = state["parent_inv_world"] @ (
                group.transform @ state["initial_world"]
            )
            elem.mark_dirty(ancestors=False, recursive=True)
            if isinstance(elem.parent, CanvasElement):
                parents[id(elem.parent)] = elem.parent
        for parent in parents.values():
            parent.mark_dirty(ancestors=True)
        self.queue_draw()

    def view_tiles_allowed(self) -> bool:
        """
        Whether the drawing depends on nothing but the view transform
        and content: not in edit mode, whose tools read the widget's
        size. Subclasses add their own cases.
        """
        return self.edit_context is None

    #: The most runs of moving drawing a move is drawn from layers with
    #: (a selection interleaved in z-order with still shapes needs more);
    #: beyond it the move draws directly, exact and slower.
    MAX_MOVING_RUNS = 3

    def layered_frames_allowed(self) -> bool:
        """
        Whether a drag of the selection and a rubber band may be drawn
        from layered tiles (move layers, band tiles): whenever view
        tiles may be, as every overlay is drawn by _render_overlays,
        after all content. Subclasses add their own cases.
        """
        return self.view_tiles_allowed()

    def _move_layers_feasible(self, elements: list[CanvasElement]) -> bool:
        """
        Whether a move of elements can be drawn from move layers: a
        rigid move of exactly these elements (the selection's group, or
        the one target, not draggable: such a target constrains its own
        move), none inside another, whose parents do not react to their
        children moving (a group's live box would change still content),
        and every selection frame drawn moves with them.
        """
        if not self.layered_frames_allowed() or not elements:
            return False
        group = self._selection_group
        target = self._drag_target
        if group is not None:
            if set(group.elements) != set(elements):
                return False
        elif target is None or elements != [target] or target.draggable:
            return False
        roots = set(elements)
        for elem in elements:
            parent = elem.parent
            if (
                isinstance(parent, CanvasElement)
                and type(parent).on_child_transform_changed
                is not CanvasElement.on_child_transform_changed
            ):
                return False
            while isinstance(parent, CanvasElement):
                if parent in roots:
                    return False
                parent = parent.parent
        return self._selection_frames_move(elements)

    def _selection_frames_move(self, elements: list[CanvasElement]) -> bool:
        """Whether every selection frame drawn moves with elements."""
        moving = moving_closure(elements)
        return all(
            elem in moving or not elem.show_selection_frame
            for elem in self.root.get_selected()
        )

    def do_snapshot(self, snapshot):
        """GTK4 snapshot-based drawing handler."""
        t0 = time.perf_counter()
        try:
            self._snapshot(snapshot)
        finally:
            self._last_draw_ms = (time.perf_counter() - t0) * 1000

    def _snapshot(self, snapshot):
        width, height = self.get_width(), self.get_height()
        scale = self.get_scale_factor()
        self.tile_demand = 0
        self.tile_demand_finer = 0
        key = None
        if self.view_tiles_allowed():
            key = (width, height, scale, self._content_version)
        done = False
        # The content is as the last frame drew it: tiles may show it.
        if key is not None and key == self._last_frame_key:
            done = self._snapshot_tiled(snapshot, key, width, height, scale)
        if not done:
            self._view_tiles.clear()
            self._layer_touched.clear()
            bounds = Graphene.Rect().init(0, 0, width, height)
            self.draw_frame(snapshot.append_cairo(bounds), width, height)
            self._settle_tile_level()
        self._view_moved = False
        self._last_frame_key = key

    def _snapshot_tiled(
        self,
        snapshot: Gtk.Snapshot,
        key: tuple,
        width: int,
        height: int,
        scale: int,
    ) -> bool:
        """
        A frame of the content as the last frame drew it, from tiles: a
        drag of the selection from move layers, a rubber band from band
        tiles, a moved view from view tiles. False when none applies:
        the frame is drawn directly.
        """
        if self._moving and self._move_layered:
            if not self.layered_frames_allowed():
                return False
            return self._snapshot_move(snapshot, key, width, height, scale)
        if self._framing_selection and self.layered_frames_allowed():
            self._snapshot_band(snapshot, key, width, height, scale)
            return True
        if not self._view_moved:
            return False
        ratio = self._view_tiles.snapshot(
            snapshot,
            ("view", key),
            self.view_transform,
            (width, height),
            scale,
            [self._draw_with_view],
        )
        if ratio != 1.0:
            self._schedule_view_settle()
        return True

    def _snapshot_move(
        self,
        snapshot: Gtk.Snapshot,
        key: tuple,
        width: int,
        height: int,
        scale: int,
    ) -> bool:
        """
        A drag frame from move layers: a layer of view tiles per run of
        still or moving drawing (move_layers.RunPlan), the moving ones
        at the drag's offset since they were drawn, then the selection's
        frames moving with them, then the rest of the overlays drawn
        live. False when the content has no plan within the run bound:
        the frame is drawn directly, as when the view is turned (the
        move would not be a shift of the layers on the widget's axes).
        """
        view = self.view_transform
        xx, yx, xy, yy, _x0, _y0 = view.for_cairo()
        if yx or xy:
            return False
        if self._run_plan is None or self._run_plan[0] != key:
            # (Content changed since the move began, the selection too,
            # maybe: its frames must still all move.)
            moving = self._transforming_elements
            self._run_plan = (
                key,
                RunPlan.build(self.root, moving, self.MAX_MOVING_RUNS)
                if self._selection_frames_move(moving)
                else None,
            )
        plan = self._run_plan[1]
        if plan is None:
            return False
        # A zoom draws the layers anew: scaled, they would blur.
        tiles_key = ("move", key, xx, yy)
        if not self._view_tiles.fits(tiles_key, view):
            # Drawn anew: at the selection's offset now.
            self._move_base = self._move_offset
            self._layer_touched.clear()
        # The move since the tiles were drawn, in widget pixels.
        moved = (
            xx * (self._move_offset[0] - self._move_base[0]),
            yy * (self._move_offset[1] - self._move_base[1]),
        )
        last = len(plan.moving) - 1
        draws, offsets = [], []
        for run, moving in enumerate(plan.moving):
            draws.append(
                partial(
                    self._draw_move_layer,
                    plan=plan,
                    run=run,
                    moving=moving,
                    # Nothing still above the last run: the selection's
                    # frames go into its layer.
                    frames=moving and run == last,
                )
            )
            offsets.append(moved if moving else (0.0, 0.0))
        if not plan.moving[last]:
            draws.append(
                partial(
                    self._draw_move_layer,
                    plan=plan,
                    run=None,
                    moving=True,
                    frames=True,
                )
            )
            offsets.append(moved)
        # Recorded, as a drag frame drawn directly is: text and all
        # then match it.
        self._view_tiles.snapshot(
            snapshot,
            tiles_key,
            view,
            (width, height),
            scale,
            draws,
            offsets,
            record=True,
        )
        self._touch_layered()
        self._append_overlays(snapshot, width, height, move=True)
        return True

    def _draw_move_layer(
        self,
        ctx: cairo.Context,
        view: Matrix,
        width: int,
        height: int,
        plan: RunPlan,
        run: int | None,
        moving: bool,
        frames: bool,
    ):
        """
        Draws a move layer for a view tile: the run's elements (run 0
        with what draw_frame draws under them), then the selection's
        frames if frames is set; a moving layer as the selection was
        when the tiles were started (_move_base), wherever it is now.
        """
        if moving:
            view = view @ Matrix.translation(
                self._move_base[0] - self._move_offset[0],
                self._move_base[1] - self._move_offset[1],
            )
        current, self.view_transform = self.view_transform, view
        self._drawing_tile = True
        try:
            if run is not None:
                self._run_pass = (plan, run)
                self._overlays_off = True
                try:
                    if run == 0:
                        self.draw_frame(ctx, width, height)
                    else:
                        self.draw_content(ctx)
                finally:
                    self._run_pass = None
                    self._overlays_off = False
            if frames:
                self._render_selection_overlay(ctx, self.root)
        finally:
            self._drawing_tile = False
            self.view_transform = current

    def _snapshot_band(
        self,
        snapshot: Gtk.Snapshot,
        key: tuple,
        width: int,
        height: int,
        scale: int,
    ):
        """
        A rubber band frame: the content (all but the overlays) from
        view tiles, which the band's changing selection does not touch
        (_queue_overlay_draw), and the overlays drawn live on top.
        """
        tiles_key = ("band", key)
        if not self._view_tiles.fits(tiles_key, self.view_transform):
            self._layer_touched.clear()
        ratio = self._view_tiles.snapshot(
            snapshot,
            tiles_key,
            self.view_transform,
            (width, height),
            scale,
            [self._draw_content_only],
            record=True,
        )
        if ratio != 1.0:
            self._schedule_view_settle()
        self._touch_layered()
        self._append_overlays(snapshot, width, height, move=False)

    def _draw_content_only(
        self, ctx: cairo.Context, view: Matrix, width: int, height: int
    ):
        """Draws the canvas without its overlays, for a band tile."""
        self._overlays_off = True
        try:
            self._draw_with_view(ctx, view, width, height)
        finally:
            self._overlays_off = False

    def _append_overlays(
        self, snapshot: Gtk.Snapshot, width: int, height: int, move: bool
    ):
        """
        Appends what _render_overlays draws now, as a cairo node of the
        area it inks only; nothing when it inks nothing. A move's frames
        are in its layers: with move set they are left out.
        """
        recording = cairo.RecordingSurface(cairo.CONTENT_COLOR_ALPHA, None)
        ctx = cairo.Context(recording)
        walk = self._overlay_walk
        if walk is None or walk[0] != self._content_version:
            elems = [self.root, *self.root.get_all_children_recursive()]
            self._overlay_walk = (
                self._content_version,
                elems,
                [
                    e
                    for e in elems
                    if type(e).draw_overlay is not CanvasElement.draw_overlay
                ],
            )
        self._selection_overlay_off = move
        self._walk_overlays = True
        try:
            self._render_overlays(ctx)
        finally:
            self._selection_overlay_off = False
            self._walk_overlays = False
        self._append_ink(snapshot, recording, width, height)

    @staticmethod
    def _append_ink(
        snapshot: Gtk.Snapshot,
        recording: cairo.RecordingSurface,
        width: int,
        height: int,
    ):
        """
        Appends what a recording inks of a widget of the given size, as
        a cairo node of that area only; nothing when it inks nothing.
        """
        x, y, w, h = recording.ink_extents()
        if w <= 0 or h <= 0:
            return
        x0, y0 = max(0, math.floor(x)), max(0, math.floor(y))
        x1 = min(width, math.ceil(x + w))
        y1 = min(height, math.ceil(y + h))
        if x1 <= x0 or y1 <= y0:
            return
        node = snapshot.append_cairo(
            Graphene.Rect().init(x0, y0, x1 - x0, y1 - y0)
        )
        node.set_source_surface(recording, 0, 0)
        node.paint()

    def _touch_layered(self):
        """
        Marks the render cache entries the layers' drawing used as used,
        as drawing them every frame would (at most every TOUCH_PERIOD_S).
        """
        now = time.monotonic()
        if now - self._layer_touched_at >= self.TOUCH_PERIOD_S:
            self._layer_touched_at = now
            if self._layer_touched:
                budget.touch_many(list(self._layer_touched))

    def _schedule_view_settle(self):
        """Draws sharp at rest the view that scaled tiles showed."""
        if self._view_settle_id is not None:
            GLib.source_remove(self._view_settle_id)
        self._view_settle_id = GLib.timeout_add(
            self.VIEW_SETTLE_MS, self._on_view_settled
        )

    def _on_view_settled(self) -> bool:
        self._view_settle_id = None
        self.queue_draw()
        return GLib.SOURCE_REMOVE

    def _draw_with_view(
        self, ctx: cairo.Context, view: Matrix, width: int, height: int
    ):
        """Draws the canvas as seen through view, for a view tile."""
        current, self.view_transform = self.view_transform, view
        self._drawing_tile = True
        try:
            self.draw_frame(ctx, width, height)
        finally:
            self._drawing_tile = False
            self.view_transform = current

    def draw_frame(self, ctx: cairo.Context, width: int, height: int):
        """
        Draws everything the canvas shows into ctx, widget pixels of a
        width x height surface seen through view_transform. Subclasses
        that draw underneath (a grid) draw here, into the same context:
        GTK rasterizes and uploads every cairo node whole on each frame,
        so one node per widget, not two.
        """
        self.draw_content(ctx)

    #: Screen pixels around the drawn area inside which an element still
    #: counts as visible: what it draws outside its box (ops margins,
    #: tab handles) stays within them.
    CULL_MARGIN_PX = 24
    #: Seconds between two touches of a drawn element's render cache
    #: entries (see touched): the least recently used order needs no
    #: finer grain.
    TOUCH_PERIOD_S = 0.25
    #: Shares of the render budget the shape tiles of a whole frame may
    #: need before they are drawn a level coarser, and that they must
    #: need a level finer to go back to it: below the first, so a change
    #: does not undo itself.
    TILE_DEMAND_HIGH = 0.5
    TILE_DEMAND_LOW = 0.3

    def _settle_tile_level(self):
        """
        After a whole frame: draws the shape tiles a level coarser when
        they needed more than TILE_DEMAND_HIGH of the render budget (so
        they fit, and stop evicting each other), a level finer when that
        level would need less than TILE_DEMAND_LOW (tile_demand_finer,
        as a coarser level can need no tiles at all: the whole buffers
        are as sharp).
        """
        limit = budget.limit_bytes
        if self.tile_demand > self.TILE_DEMAND_HIGH * limit:
            self.tile_coarsen += 1
            self.queue_draw()
        elif (
            self.tile_coarsen > 0
            and self.tile_demand_finer < self.TILE_DEMAND_LOW * limit
        ):
            self.tile_coarsen -= 1
            self.queue_draw()

    def draw_content(self, ctx: cairo.Context):
        """
        Draws the elements under the view transform, then the overlays
        in pixel space.
        """
        # Apply the view transform to render all elements in world space.
        ctx.save()
        cairo_matrix = cairo.Matrix(*self.view_transform.for_cairo())
        ctx.transform(cairo_matrix)
        self.cull_box = self._drawn_world_box(ctx)
        scale_x, scale_y = self.view_transform.get_abs_scale()
        self.cull_span = (
            min(self.get_width() / scale_x, self.get_height() / scale_y)
            if scale_x > 1e-12 and scale_y > 1e-12
            else 0.0
        )
        now = time.monotonic()
        if (
            now - self._render_epoch_at >= self.TOUCH_PERIOD_S
            or self._overlays_off
        ):
            # (A layer's pass notes every entry it draws: layered frames
            # touch them again, see _touch_layered.)
            self._render_epoch_at = now
            self.render_epoch += 1
        try:
            if self._run_pass is not None:
                plan, run = self._run_pass
                plan.render(ctx, run)
            elif self.edit_context:
                # 1. Render everything with low alpha
                ctx.push_group()
                self.root.render(ctx)
                ctx.pop_group_to_source()
                ctx.paint_with_alpha(0.3)
                # 2. Re-render the edit context and its children on top at
                #    full alpha
                self.edit_context.render(ctx)
            else:
                self.root.render(ctx)
        finally:
            self.cull_box = None
            if self.touched:
                budget.touch_many(self.touched)
                if self._overlays_off:
                    self._layer_touched.update(dict.fromkeys(self.touched))
                self.touched = []
        ctx.restore()

        # After restoring the context, we are now in pure pixel space.
        # All overlays are drawn here so they are not affected by
        # view zoom/pan. (A layer of a layered frame leaves them out.)
        if not self._overlays_off:
            self._render_overlays(ctx)

    def _drawn_world_box(
        self, ctx: cairo.Context
    ) -> tuple[float, float, float, float]:
        """
        The world box (x1, y1, x2, y2) that ctx, under the view
        transform, can draw into: its clip, widened by CULL_MARGIN_PX.
        """
        x1, y1, x2, y2 = ctx.clip_extents()
        scale = self.view_transform.get_abs_scale()[0]
        margin = self.CULL_MARGIN_PX / scale if scale > 1e-12 else 0.0
        return x1 - margin, y1 - margin, x2 + margin, y2 + margin

    def _render_element_overlays(
        self, ctx: cairo.Context, elem: CanvasElement
    ):
        """Recursively calls the draw_overlay method for all elements."""
        walk = self._overlay_walk
        if self._walk_overlays and elem is self.root and walk is not None:
            # The same calls, in the same order, without the tree walk.
            for each in walk[2]:
                each.draw_overlay(ctx)
            return
        elem.draw_overlay(ctx)
        for child in elem.children:
            self._render_element_overlays(ctx, child)

    def _render_overlays(self, ctx: cairo.Context):
        """Renders all non-content overlays in pixel space."""
        # Draw selection frames and handles on top of everything. (A
        # move's layers hold them: see _snapshot_move.)
        if not self._selection_overlay_off:
            self._render_selection_overlay(ctx, self.root)

        # If in edit mode, the context element draws its own special overlay.
        if self.edit_context:
            self.edit_context.draw_edit_overlay(ctx)

        # Allow elements to draw their own custom overlays (e.g., previews)
        self._render_element_overlays(ctx, self.root)

        # Draw the framing rectangle if we are in framing mode.
        if self._framing_selection and self._selection_frame_rect:
            ctx.save()
            x, y, w, h = self._selection_frame_rect
            ctx.rectangle(x, y, w, h)
            self._paint_selection_frame(ctx)
            ctx.restore()

        if self._framing_selection and self._lasso_points:
            ctx.save()
            ctx.move_to(*self._lasso_points[0])
            for point in self._lasso_points[1:]:
                ctx.line_to(*point)
            ctx.close_path()
            self._paint_selection_frame(ctx)
            ctx.restore()

        if self._rotating and self._rotation_readout:
            angle, (x, y) = self._rotation_readout
            if self._rotation_pivot and self._rotation_start_screen:
                render_rotation_arc(
                    ctx,
                    self.view_transform.transform_point(self._rotation_pivot),
                    self._rotation_start_screen,
                    (x, y),
                    ROTATION_ARC_RADIUS,
                )
            render_angle_readout(ctx, angle, x, y)

        if self._snap_guides:
            to_screen = self.view_transform.transform_point
            render_snap_guides(
                ctx,
                [(to_screen(a), to_screen(b)) for a, b in self._snap_guides],
            )

    def _paint_selection_frame(self, ctx: cairo.Context):
        """Fills and strokes the current path as a framing selection."""
        # A semi-transparent blue fill
        ctx.set_source_rgba(0.2, 0.5, 0.8, 0.3)
        ctx.fill_preserve()
        # A solid blue, dashed border
        ctx.set_source_rgb(0.2, 0.5, 0.8)
        ctx.set_line_width(1)
        ctx.set_dash((4, 4))
        ctx.stroke()

    def _render_selection_overlay(
        self, ctx: cairo.Context, elem: CanvasElement
    ):
        """
        Recursively orchestrates the drawing of selection overlays in pixel
        space.
        """
        is_multi_select = self._selection_group is not None

        walk = self._overlay_walk
        if self._walk_overlays and elem is self.root and walk is not None:
            # The same frames, in the same order, without the tree walk.
            for each in walk[1]:
                if (
                    each.selected
                    and each.show_selection_frame
                    and each is not self.edit_context
                ):
                    self._draw_selection_frame(ctx, each)
                    if not is_multi_select:
                        self._render_single_selection_overlay(ctx, each)
            if self._selection_group:
                self._render_multi_selection_overlay(
                    ctx, self._selection_group
                )
            return

        # Draw frame for any selected element, respecting show_selection_frame,
        # but hide it if the element is the one currently being edited.
        if (
            elem.selected
            and elem.show_selection_frame
            and elem is not self.edit_context
        ):
            self._draw_selection_frame(ctx, elem)
            if not is_multi_select:
                self._render_single_selection_overlay(ctx, elem)

        for child in elem.children:
            self._render_selection_overlay(ctx, child)

        # The group overlay is handled once at the root level.
        if elem is self.root and self._selection_group:
            self._render_multi_selection_overlay(ctx, self._selection_group)

    def _draw_selection_frame(self, ctx: cairo.Context, elem: CanvasElement):
        """Draws the dashed selection frame for any given element."""
        screen_transform = self.view_transform @ elem.get_world_transform()
        render_selection_frame(ctx, elem, screen_transform)

    def _render_single_selection_overlay(
        self, ctx: cairo.Context, elem: CanvasElement
    ):
        """Draws the interactive handles for a single selected element."""
        # Hide standard handles if transforming or if in edit mode.
        if (
            self._moving
            or self._resizing
            or self._rotating
            or self._shearing
            or elem is self.edit_context
        ):
            return

        screen_transform = self.view_transform @ elem.get_world_transform()
        render_selection_handles(
            ctx,
            target=elem,
            transform_to_screen=screen_transform,
            mode=self._selection_mode,
            hovered_region=self._hovered_region,
            base_handle_size=self.BASE_HANDLE_SIZE,
            with_labels=False,  # Set to True to debug
        )

    def _render_multi_selection_overlay(
        self, ctx: cairo.Context, group: MultiSelectionGroup
    ):
        """Draws the selection frame and handles for a group."""
        group._calculate_bounding_box()

        # The transform from the group's local AABB space to screen space.
        group_offset_transform = Matrix.translation(group.x, group.y)
        transform_to_screen = self.view_transform @ group_offset_transform

        # Draw the frame for the group.
        render_selection_frame(ctx, group, transform_to_screen)

        # Draw handles if not currently transforming.
        if not (
            self._moving or self._resizing or self._rotating or self._shearing
        ):
            render_selection_handles(
                ctx,
                target=group,
                transform_to_screen=transform_to_screen,
                mode=self._selection_mode,
                hovered_region=self._hovered_region,
                base_handle_size=self.BASE_HANDLE_SIZE,
                with_labels=False,  # Set to True to debug
            )

    def _update_hover_state(self, x: float, y: float) -> bool:
        """
        Updates the hover state based on cursor position.

        This is the single source of truth for the interactive region. It
        checks for hits in a specific order:
        1. Resize/rotation handles on the current selection, respecting the
           current selection mode.
        2. Body of any selectable element under the cursor.

        Args:
            x: The x-coordinate in WORLD space.
            y: The y-coordinate in WORLD space.

        Returns:
            True if the hover state changed and a redraw is needed.
        """
        selected_elems = self.get_selected_elements()
        is_multi_select = len(selected_elems) > 1
        new_hovered_region = ElementRegion.NONE
        new_hovered_elem = None

        # Priority 1: Check for a valid handle hit on the current selection.
        # We build a set of candidate regions based on the current mode.
        handle_candidates: set[ElementRegion] | None = None
        if self._selection_mode == SelectionMode.RESIZE:
            handle_candidates = RESIZE_HANDLES | ROTATE_HANDLES
        elif self._selection_mode == SelectionMode.ROTATE_SHEAR:
            handle_candidates = ROTATE_SHEAR_HANDLES

        if handle_candidates:
            target: CanvasElement | MultiSelectionGroup | None = None
            if is_multi_select:
                target = self._selection_group
            elif selected_elems:
                target = selected_elems[0]

            if target:
                # Pass the candidates to the hit-test function. It will only
                # return a valid region from this set, or NONE.
                region = target.check_region_hit(
                    x, y, candidates=handle_candidates
                )

                if region != ElementRegion.NONE:
                    new_hovered_region = region
                    if isinstance(target, CanvasElement):
                        new_hovered_elem = target

        # Priority 2: If no valid handles were hit, find the element body.
        if new_hovered_region == ElementRegion.NONE:
            hit_elem = self._get_body_hit(x, y)
            if hit_elem:
                new_hovered_region = ElementRegion.BODY
                new_hovered_elem = hit_elem

        # Compare new state with old to see if a redraw is needed.
        needs_redraw = (
            self._hovered_region != new_hovered_region
            or self._hovered_elem is not new_hovered_elem
        )
        self._hovered_region = new_hovered_region
        self._hovered_elem = new_hovered_elem

        # Update the group hover flag.
        new_group_hovered = False
        if self._selection_group:
            # Check for body or any handle to set the general group hover flag
            all_group_regions = (
                RESIZE_HANDLES | ROTATE_SHEAR_HANDLES | {ElementRegion.BODY}
            )
            if (
                self._selection_group.check_region_hit(
                    x, y, candidates=all_group_regions
                )
                != ElementRegion.NONE
            ):
                new_group_hovered = True

        if self._group_hovered != new_group_hovered:
            self._group_hovered = new_group_hovered
            needs_redraw = True

        return needs_redraw

    def _get_body_hit(self, x: float, y: float) -> CanvasElement | None:
        """
        Finds the element a press at WORLD (x, y) would move. A stroke in
        reach wins over the inside of a shape, which wins over the
        bounding box of a selected element; the top-most wins among
        equals.
        """
        for strokes_only in (True, False):
            hit = self.root.get_elem_hit(
                x, y, selectable=True, strokes_only=strokes_only
            )
            if hit and hit is not self.root:
                return hit

        for elem in reversed(self.get_selected_elements()):
            try:
                inv_world = elem.get_world_transform().invert()
            except np.linalg.LinAlgError:
                continue
            local_x, local_y = inv_world.transform_point((x, y))
            if 0 <= local_x < elem.width and 0 <= local_y < elem.height:
                return elem
        return None

    def on_button_press(self, gesture, n_press: int, x: float, y: float):
        """
        Handles the start of a click or drag operation.

        This method determines the user's intent based on what was
        clicked (element, handle, or background) and modifier keys. It
        manages selection changes and initiates move, resize, rotate, or
        framing operations.
        """
        logger.debug(f"Canvas.on_button_press fired for {type(self).__name__}")
        self.grab_focus()
        self._was_dragging = False
        alt_pressed = False
        event = gesture.get_current_event()
        if event:
            mods = event.get_modifier_state()
            alt_pressed = bool(mods & Gdk.ModifierType.ALT_MASK)
            self._shift_pressed = bool(mods & Gdk.ModifierType.SHIFT_MASK)
            self._ctrl_pressed = bool(mods & Gdk.ModifierType.CONTROL_MASK)
            self._snap_override = bool(mods & SNAP_OVERRIDE_MASK)
        world_x, world_y = self._get_world_coords(x, y)
        self._update_hover_state(world_x, world_y)

        # Edit mode logic
        if self.edit_context:
            handled = self.edit_context.handle_edit_press(
                world_x, world_y, n_press
            )
            # If press was not handled by element, leave edit mode
            if not handled:
                self.leave_edit_mode()
            self.queue_draw()
            return  # Stop further processing in edit mode

        # Double-click to enter edit mode
        if (
            n_press == 2
            and self._hovered_elem
            and self._hovered_elem.is_editable
        ):
            self.enter_edit_mode(self._hovered_elem)
            return

        self._active_region = self._hovered_region
        hit = self._hovered_elem
        self._framing_selection = False
        self._lasso_points = None
        selection_changed = False

        # Step 1: Always identify the transient target for a drag operation.
        self._drag_target = hit

        # Step 2: Decide if the persistent selection state should change.
        if self._active_region in [ElementRegion.NONE, ElementRegion.BODY]:
            if hit is None:  # Clicked on background: start framing.
                self._framing_selection = True
                # Alt (Option on macOS) frames with a freehand lasso.
                if alt_pressed:
                    self._lasso_points = [(x, y)]
                if self._shift_pressed:
                    self._selection_before_framing = set(
                        self.get_selected_elements()
                    )
                else:
                    if self.get_selected_elements():
                        selection_changed = True
                    self.root.unselect_all()
                    self._selection_before_framing = set()
            elif not hit.preserves_selection_on_click:
                # This is a standard element; perform normal selection logic.
                if not self._shift_pressed:
                    if not hit.selected:
                        self.root.unselect_all()
                        selection_changed = True
                        for elem in self._selection_units({hit}):
                            elem.selected = True
                else:  # Shift-click toggles selection.
                    selected = not hit.selected
                    for elem in self._selection_units({hit}):
                        elem.selected = selected
                    selection_changed = True
                # A standard click always updates the active element.
                self._active_elem = hit

        # This flag may be used in on_click_released to toggling the
        # selection mode.
        self._selection_just_changed = selection_changed

        if self._framing_selection:
            if selection_changed:
                self._finalize_selection_state()
            self.queue_draw()
            return

        # If the selection changed, finalize it so the transform logic
        # below has the correct state (e.g., active_elem) to work with.
        if selection_changed:
            self._finalize_selection_state()

        # --- Prepare for Transform ---
        target = self._selection_group or self._drag_target
        if not target:
            self.queue_draw()
            return

        # Special case: rotation needs to be prepared on press.
        if self._active_region in ROTATE_HANDLES:
            self._start_rotation(target, world_x, world_y)

        # Store initial state for the transform. The action itself
        # (_moving=True, etc.) will be initiated in on_mouse_drag.
        if isinstance(target, MultiSelectionGroup):
            self._active_origin = target._bounding_box
            target.store_initial_states()
        elif isinstance(target, CanvasElement):
            self._initial_transform = target.transform.copy()
            self._initial_world_transform = target.get_world_transform().copy()
            tx, ty = target.transform.get_translation()
            self._active_origin = (tx, ty, target.width, target.height)

        self.queue_draw()

    def on_motion(self, gesture, x: float, y: float):
        """
        Handles mouse movement, updating hover state and cursor icon.
        This is the single source of truth for cursor updates.
        """
        # Store raw pixel coordinates for selection frame rendering
        self._last_mouse_x = x
        self._last_mouse_y = y

        is_dragging = (
            self._moving or self._resizing or self._rotating or self._shearing
        )

        # If in edit mode, forward motion to the element for hover tracking.
        if self.edit_context:
            world_x, world_y = self._get_world_coords(x, y)
            self.edit_context.handle_edit_motion(world_x, world_y)
            return

        # Only update hover state when not dragging.
        if not is_dragging:
            world_x, world_y = self._get_world_coords(x, y)
            if self._update_hover_state(world_x, world_y):
                # The hovered handle is drawn by the overlays only.
                self._queue_overlay_draw()

        # Determine the relevant region: the one being dragged or the one
        # hovered.
        current_region = (
            self._active_region if is_dragging else self._hovered_region
        )

        # Determine the final visual rotation angle for the cursor.
        selected_elems = self.get_selected_elements()
        cursor_angle = 0.0
        use_absolute_angle = False

        # For all handles (resize, rotate, shear), the cursor angle depends on
        # the total visual rotation of the selection. This is the correct
        # logic.
        if self._selection_group:
            # Group is axis-aligned in world, so only view transform matters,
            # unless we are actively rotating it.
            if self._rotating and self._rotation_pivot:
                # We are actively rotating a group. Calculate dynamic angle.
                world_x, world_y = self._get_world_coords(x, y)
                pivot_x, pivot_y = self._rotation_pivot
                current_mouse_angle = math.degrees(
                    math.atan2(world_y - pivot_y, world_x - pivot_x)
                )
                # Total rotation of the group is the difference from start.
                angle_delta = self._drag_start_angle - current_mouse_angle
                # Final cursor angle is delta + view rotation.
                cursor_angle = angle_delta + self.view_transform.get_rotation()
            else:
                # For resize/shear/move, group is visually axis-aligned.
                cursor_angle = self.view_transform.get_rotation()
        elif selected_elems:
            # For a single element, combine its world transform with the view.
            elem = selected_elems[0]
            transform_to_screen = (
                self.view_transform @ elem.get_world_transform()
            )

            if current_region in SHEAR_HANDLES:
                # For shear, the cursor must align with the visual edge.
                # We calculate the edge's absolute angle and tell the cursor
                # logic not to add its own base angle.
                use_absolute_angle = True
                if current_region in (
                    ElementRegion.SHEAR_TOP,
                    ElementRegion.SHEAR_BOTTOM,
                ):
                    cursor_angle = transform_to_screen.get_x_axis_angle()
                else:  # SHEAR_LEFT, SHEAR_RIGHT
                    cursor_angle = transform_to_screen.get_y_axis_angle()
            else:
                # For resize/rotate, the cursor angle is the element's
                # overall rotation.
                cursor_angle = transform_to_screen.get_rotation()

        cursor = get_cursor_for_region(
            current_region, cursor_angle, absolute=use_absolute_angle
        )
        self.set_cursor(cursor)

    def on_motion_leave(self, controller):
        """Resets hover state when the mouse leaves the canvas."""
        self._last_mouse_x, self._last_mouse_y = -1.0, -1.0  # Out of bounds
        if (
            self._hovered_elem is None
            and self._hovered_region == ElementRegion.NONE
        ):
            return

        self._hovered_elem = None
        self._group_hovered = False
        self._hovered_region = ElementRegion.NONE
        self.queue_draw()
        self.set_cursor(Gdk.Cursor.new_from_name("default"))

    def _update_framing_selection_from_drag(
        self, offset_x: float, offset_y: float
    ):
        """Helper to update the rubber-band selection frame during a drag."""
        ok, start_x, start_y = self._drag_gesture.get_start_point()
        if not ok:
            return
        x1, y1 = start_x, start_y
        x2, y2 = start_x + offset_x, start_y + offset_y
        self._selection_frame_rect = (
            min(x1, x2),
            min(y1, y2),
            abs(x1 - x2),
            abs(y1 - y2),
        )
        self._update_framing_selection()  # Update selection live
        self._queue_overlay_draw()

    def _extend_lasso(self, offset_x: float, offset_y: float):
        """
        Adds the pointer to the lasso during a drag, once it is
        LASSO_STEP_PX from the lasso's last point.
        """
        ok, start_x, start_y = self._drag_gesture.get_start_point()
        if not ok or self._lasso_points is None:
            return
        x, y = start_x + offset_x, start_y + offset_y
        last_x, last_y = self._lasso_points[-1]
        if math.hypot(x - last_x, y - last_y) < LASSO_STEP_PX:
            return
        self._lasso_points.append((x, y))
        self._queue_overlay_draw()

    def _calculate_snap_offset(
        self, target_pos: float, size: float, grid_size: float
    ) -> float:
        """
        Calculates the snap adjustment for one axis, considering both edges.
        It returns the smallest offset needed to align either the start or
        the end of the object with the grid.
        """
        if grid_size <= 0:
            return 0.0

        # Target positions of the two edges
        target_start = target_pos
        target_end = target_pos + size

        # The closest grid line for each edge
        snap_start = round(target_start / grid_size) * grid_size
        snap_end = round(target_end / grid_size) * grid_size

        # The adjustment needed to snap each edge
        delta_start = snap_start - target_start
        delta_end = snap_end - target_end

        # Return the adjustment with the smallest absolute magnitude
        if abs(delta_start) < abs(delta_end):
            return delta_start
        else:
            return delta_end

    def on_mouse_drag(self, gesture, offset_x: float, offset_y: float):
        """
        Handles an active drag, dispatching to transform-specific methods.
        It now includes a threshold to distinguish between a click and a
        true drag.
        """
        # Edit mode logic
        if self.edit_context:
            logger.debug(
                f"on_mouse_drag: edit_context exists, "
                f"offset_x={offset_x}, offset_y={offset_y}"
            )
            ok, start_x, start_y = self._drag_gesture.get_start_point()
            if not ok:
                return
            current_x, current_y = start_x + offset_x, start_y + offset_y
            start_world_x, start_world_y = self._get_world_coords(
                start_x, start_y
            )
            current_world_x, current_world_y = self._get_world_coords(
                current_x, current_y
            )
            world_dx = current_world_x - start_world_x
            world_dy = current_world_y - start_world_y
            if not self._edit_dragging:
                self._edit_dragging = True
                self.edit_drag_begin.send(self)
            logger.debug(
                f"on_mouse_drag: calling handle_edit_drag with "
                f"dx={world_dx}, dy={world_dy}"
            )
            self.edit_context.handle_edit_drag(world_dx, world_dy)
            self.queue_draw()
            return  # Stop further processing

        if self._framing_selection:
            if self._lasso_points is not None:
                self._extend_lasso(offset_x, offset_y)
            else:
                self._update_framing_selection_from_drag(offset_x, offset_y)
            return

        is_transforming = (
            self._moving or self._resizing or self._rotating or self._shearing
        )

        # If a transform hasn't started yet, check if we've passed the drag
        # threshold to prevent tiny movements from hiding handles on a click.
        if not is_transforming:
            dist_sq = offset_x**2 + offset_y**2
            if dist_sq < (DRAG_THRESHOLD**2):
                return  # Not a real drag yet, ignore.

            # Now that the drag is confirmed, set the state and fire signals.
            self._was_dragging = True

            # The elements to transform are either the current selection, or
            # the single drag target if there's no selection.
            elements_to_transform = self.get_selected_elements()
            if not elements_to_transform and self._drag_target:
                elements_to_transform = [self._drag_target]

            if not elements_to_transform:
                return

            if self._active_region == ElementRegion.BODY:
                self._moving = True
                self.move_begin.send(
                    self,
                    elements=elements_to_transform,
                    drag_target=self._drag_target,
                )
            elif self._active_region in ROTATE_HANDLES:
                self._rotating = True
                self.rotate_begin.send(self, elements=elements_to_transform)
            elif self._active_region in SHEAR_HANDLES:
                self._shearing = True
                self.shear_begin.send(self, elements=elements_to_transform)
            elif self._active_region != ElementRegion.NONE:
                self._resizing = True
                self.resize_begin.send(self, elements=elements_to_transform)

            # Set a generic "interactive" flag on the elements being
            # transformed. This allows complex parents (like ShrinkWrapGroup)
            # to react appropriately without the Canvas needing to know
            # about them.
            self._transforming_elements = elements_to_transform
            for elem in self._transforming_elements:
                elem.begin_interactive_transform()
            self._move_offset = self._move_base = (0.0, 0.0)
            self._move_layered = self._moving and self._move_layers_feasible(
                elements_to_transform
            )

        # If we reach here, the drag is confirmed and active.
        # Calculate drag delta in WORLD coordinates
        ok, start_x, start_y = self._drag_gesture.get_start_point()
        if not ok:
            return
        current_x, current_y = start_x + offset_x, start_y + offset_y
        start_world_x, start_world_y = self._get_world_coords(start_x, start_y)
        current_world_x, current_world_y = self._get_world_coords(
            current_x, current_y
        )
        world_dx = current_world_x - start_world_x
        world_dy = current_world_y - start_world_y

        if self._moving:
            world_dx, world_dy = self._clamp_move(
                *self._snap_move(world_dx, world_dy)
            )

        if self._rotating and self._rotation_pivot:
            angle, (current_world_x, current_world_y) = self._rotate_pointer(
                current_world_x, current_world_y
            )
            self._rotation_readout = (angle, (current_x, current_y))

        # Dispatch to transform handlers (copied from base class)
        if self._selection_group:
            group = self._selection_group
            origin = self._active_origin
            pivot = self._rotation_pivot
            if self._moving:
                with self._move_draws():
                    self._apply_group_move(group, world_dx, world_dy)
                self._move_offset = (world_dx, world_dy)
                self.transform_moved.send(
                    self, elements=self._selection_group.elements
                )
            elif self._resizing:
                if origin:
                    self._stop_at_bounds(
                        lambda t: group.resize_from_drag(
                            self._active_region,
                            world_dx * t,
                            world_dy * t,
                            origin,
                            self._ctrl_pressed,
                            self._shift_pressed,
                        )
                    )
                for elem in self._selection_group.elements:
                    elem.trigger_update()
            elif self._rotating:
                if pivot:
                    self._rotate_within_bounds(
                        lambda x, y: group.rotate_from_drag(
                            x, y, pivot, self._drag_start_angle
                        ),
                        (current_world_x, current_world_y),
                    )
            elif self._shearing:
                if origin:
                    self._stop_at_bounds(
                        lambda t: group.shear_from_drag(
                            self._active_region,
                            world_dx * t,
                            world_dy * t,
                            origin,
                        )
                    )
            with self._move_draws():
                self.queue_draw()
        elif self._drag_target:
            if self._moving:
                if self._drag_target and self._initial_world_transform:
                    if (
                        self._drag_target.draggable
                        and self._drag_target.drag_handler_controls_transform
                    ):
                        # This element handles its own transform update.
                        self._drag_target.handle_drag_move(world_dx, world_dy)
                        # No need for queue_draw here, handler should do it.
                    elif self._drag_target.draggable:
                        # This element returns a constrained delta.
                        (
                            constrained_dx,
                            constrained_dy,
                        ) = self._drag_target.handle_drag_move(
                            world_dx, world_dy
                        )
                        transform.move_element(
                            self._drag_target,
                            constrained_dx,
                            constrained_dy,
                            self._initial_world_transform,
                        )
                        self.transform_moved.send(
                            self, elements=[self._drag_target]
                        )
                        self.queue_draw()
                    else:
                        # Standard, unconstrained move.
                        with self._move_draws():
                            transform.move_element(
                                self._drag_target,
                                world_dx,
                                world_dy,
                                self._initial_world_transform,
                            )
                        self._move_offset = (world_dx, world_dy)
                        self.transform_moved.send(
                            self, elements=[self._drag_target]
                        )
                        with self._move_draws():
                            self.queue_draw()
            elif self._resizing:
                target = self._drag_target
                initial = self._initial_transform
                initial_world = self._initial_world_transform
                if target and initial and initial_world:
                    self._stop_at_bounds(
                        lambda t: transform.resize_element(
                            element=target,
                            world_dx=world_dx * t,
                            world_dy=world_dy * t,
                            initial_local_transform=initial,
                            initial_world_transform=initial_world,
                            active_region=self._active_region,
                            view_transform=self.view_transform,
                            shift_pressed=self._shift_pressed,
                            ctrl_pressed=self._ctrl_pressed,
                        )
                    )
                    self._drag_target.trigger_update()
                    self.queue_draw()
            elif self._rotating:
                target = self._drag_target
                initial_world = self._initial_world_transform
                pivot = self._rotation_pivot
                if target and initial_world and pivot:
                    self._rotate_within_bounds(
                        lambda x, y: transform.rotate_element(
                            element=target,
                            world_x=x,
                            world_y=y,
                            initial_world_transform=initial_world,
                            rotation_pivot=pivot,
                            drag_start_angle=self._drag_start_angle,
                        ),
                        (current_world_x, current_world_y),
                    )
                    self.queue_draw()
            elif self._shearing:
                target = self._drag_target
                initial = self._initial_transform
                initial_world = self._initial_world_transform
                if target and initial and initial_world:
                    self._stop_at_bounds(
                        lambda t: transform.shear_element(
                            element=target,
                            world_dx=world_dx * t,
                            world_dy=world_dy * t,
                            initial_local_transform=initial,
                            initial_world_transform=initial_world,
                            active_region=self._active_region,
                            view_transform=self.view_transform,
                        )
                    )
                    self.queue_draw()

    def _start_rotation(
        self,
        target: CanvasElement | MultiSelectionGroup,
        x: float,
        y: float,
    ):
        """
        Stores the initial state for a rotation operation.
        The x and y coordinates are in WORLD space.
        """
        is_group = isinstance(target, MultiSelectionGroup)
        center_x, center_y = (
            target.center if is_group else target.get_world_center()
        )

        # The pivot is always the center of the selection.
        self._rotation_pivot = (center_x, center_y)
        # The press point back on screen, where the drawn arc starts.
        self._rotation_start_screen = self.view_transform.transform_point(
            (x, y)
        )

        self._drag_start_angle = math.degrees(
            math.atan2(
                y - self._rotation_pivot[1], x - self._rotation_pivot[0]
            )
        )

    def _rotate_pointer(self, x: float, y: float) -> tuple[float, Point]:
        """
        Snaps a rotate drag's pointer, in WORLD space, and reads its angle.

        Shift snaps the selection's angle to SHIFT_SNAP_ANGLE_DEGREES,
        Ctrl to SNAP_ANGLE_DEGREES; the pointer moves onto the snapped
        angle at its own distance from the pivot. The angle read is the
        selection's, clockwise positive as the Angle field reads it; a
        group's starts at zero.

        Returns:
            The angle in degrees, and the pointer.
        """
        assert self._rotation_pivot is not None
        pivot_x, pivot_y = self._rotation_pivot
        initial_angle_deg = 0.0
        if self._initial_world_transform and not self._selection_group:
            initial_angle_deg = self._initial_world_transform.get_rotation()

        current_mouse_angle_deg = math.degrees(
            math.atan2(y - pivot_y, x - pivot_x)
        )
        angle_delta_deg = current_mouse_angle_deg - self._drag_start_angle
        angle_delta_deg = (angle_delta_deg + 180) % 360 - 180
        target_angle_deg = initial_angle_deg + angle_delta_deg

        step = 0.0
        if self._shift_pressed:
            step = self.SHIFT_SNAP_ANGLE_DEGREES
        elif self._ctrl_pressed:
            step = self.SNAP_ANGLE_DEGREES
        if step:
            target_angle_deg = round(target_angle_deg / step) * step
            snapped_mouse_angle_rad = math.radians(
                self._drag_start_angle + target_angle_deg - initial_angle_deg
            )
            dist = math.hypot(x - pivot_x, y - pivot_y)
            x = pivot_x + dist * math.cos(snapped_mouse_angle_rad)
            y = pivot_y + dist * math.sin(snapped_mouse_angle_rad)
        self._snapped(("angle", target_angle_deg) if step else None)

        return -((target_angle_deg + 180) % 360 - 180), (x, y)

    def _moving_box(self) -> Rect | None:
        """The world box of what a move drags, where it started."""
        if self._selection_group and self._active_origin:
            return self._active_origin
        target = self._drag_target
        if target and self._initial_world_transform:
            return self._initial_world_transform.transform_rectangle(
                (0, 0, target.width, target.height)
            )
        return None

    def _drag_bounds(self) -> Rect | None:
        """
        The world box a move, resize, rotate or shear keeps what it
        drags inside, None for none: the base canvas has no bounds.
        """
        return None

    def _transformed_box(self) -> Rect:
        """The world box of what a transform drags, where it is now."""
        boxes = [
            elem.get_world_bounding_box()
            for elem in self._transforming_elements
        ]
        left = min(b[0] for b in boxes)
        bottom = min(b[1] for b in boxes)
        return (
            left,
            bottom,
            max(b[0] + b[2] for b in boxes) - left,
            max(b[1] + b[3] for b in boxes) - bottom,
        )

    def _clamp_move(
        self, world_dx: float, world_dy: float
    ) -> tuple[float, float]:
        """
        Cuts a move so what it drags stays inside the drag bounds, and
        pulls back in what started outside. A guide on an axis the cut
        moves no longer holds, so it goes.
        """
        bounds = self._drag_bounds()
        origin = self._moving_box()
        target = self._drag_target
        if bounds is None or origin is None or (target and target.draggable):
            return world_dx, world_dy
        x, y, w, h = origin
        cut_x, cut_y = clamp_offset((x + world_dx, y + world_dy, w, h), bounds)
        self._snap_guides = [
            (start, end)
            for start, end in self._snap_guides
            if not (cut_x and start[0] == end[0])
            and not (cut_y and start[1] == end[1])
        ]
        return world_dx + cut_x, world_dy + cut_y

    def _stop_at_bounds(self, apply: Callable[[float], None]) -> float:
        """
        Applies a resize, rotate or shear drag through apply(fraction):
        all of it, or, where that would take what it drags out of the
        drag bounds, the largest fraction bisection finds inside, so it
        stops at the edge. What started outside is not held.

        Returns:
            The fraction applied.
        """
        apply(1.0)
        bounds = self._drag_bounds()
        origin = self._moving_box()
        if (
            bounds is None
            or origin is None
            or not inside(origin, bounds)
            or inside(self._transformed_box(), bounds)
        ):
            return 1.0
        low, high = 0.0, 1.0
        for _ in range(16):
            mid = (low + high) / 2
            apply(mid)
            if inside(self._transformed_box(), bounds):
                low = mid
            else:
                high = mid
        apply(low)
        return low

    def _rotate_within_bounds(
        self, rotate: Callable[[float, float], None], pointer: Point
    ) -> None:
        """
        Rotates through rotate(x, y), the pointer in WORLD space, held
        inside the drag bounds: a rotate that would leave them stops at
        the edge, and the readout shows where it stopped.
        """
        assert self._rotation_pivot is not None
        pivot_x, pivot_y = self._rotation_pivot
        x, y = pointer[0] - pivot_x, pointer[1] - pivot_y
        turn = math.degrees(math.atan2(y, x)) - self._drag_start_angle
        turn = (turn + 180) % 360 - 180

        def turned(fraction: float) -> Point:
            if fraction == 1.0:
                return pointer
            back = math.radians((fraction - 1.0) * turn)
            cos, sin = math.cos(back), math.sin(back)
            return pivot_x + x * cos - y * sin, pivot_y + x * sin + y * cos

        fraction = self._stop_at_bounds(lambda t: rotate(*turned(t)))
        if fraction < 1.0 and self._rotation_readout:
            angle = self._rotation_readout[0] + (1.0 - fraction) * turn
            self._rotation_readout = (
                (angle + 180) % 360 - 180,
                self.view_transform.transform_point(turned(fraction)),
            )

    def _snap_sources(self) -> list[Rect]:
        """
        The world boxes a move snaps to: the bed, and every visible
        object that is neither selected nor moving.
        """
        moving = set(self._transforming_elements)
        sources = [self.root.get_world_bounding_box()]

        def visit(elem: CanvasElement) -> None:
            for child in elem.children:
                if not child.visible:
                    continue
                if not child.selectable:
                    visit(child)
                elif not (
                    child.selected or child.draggable or child in moving
                ):
                    sources.append(child.get_world_bounding_box())

        visit(self.root)
        return sources

    def invalidate_snap_candidates(self) -> None:
        """Drops the lines a move snaps to; they rebuild when next used."""
        self._snap_lines = None

    def _object_snap_lines(
        self,
    ) -> tuple[list[snapping.SnapLine], list[snapping.SnapLine]] | None:
        """The x and y lines a move snaps to, None when it snaps to none."""
        target = self._drag_target
        if not self.object_snap_enabled or (target and target.draggable):
            return None
        if self._snap_lines is None:
            self._snap_lines = snapping.candidate_lines(self._snap_sources())
        return self._snap_lines

    def _snap_move(
        self, world_dx: float, world_dy: float
    ) -> tuple[float, float]:
        """
        Snaps a move, each axis on its own: to an edge or centre of
        another object or the bed within SNAP_DISTANCE_PX on screen,
        else to the grid with Ctrl. Alt (Cmd on macOS) turns both off.
        Records the snap for the haptic hook, and its guides.
        """
        self._snap_guides = []
        origin = self._moving_box()
        if origin is None or self._snap_override:
            self._snapped(None)
            return world_dx, world_dy
        x, y, w, h = origin
        rect = (x + world_dx, y + world_dy, w, h)
        lines = self._object_snap_lines()
        scale = self.view_transform.get_abs_scale()
        move = [world_dx, world_dy]
        keys: list[tuple | None] = [None, None]
        matches: list[snapping.SnapMatch | None] = [None, None]
        for axis in (0, 1):
            if lines is not None:
                matches[axis] = snapping.nearest(
                    snapping.features(rect, axis),
                    lines[axis],
                    snapping.SNAP_DISTANCE_PX / scale[axis],
                )
            match = matches[axis]
            if match:
                move[axis] += match.offset
                keys[axis] = ("object", round(match.line.value, 6))
            elif self._ctrl_pressed:
                offset = self._calculate_snap_offset(
                    rect[axis], rect[axis + 2], self.grid_size
                )
                move[axis] += offset
                keys[axis] = ("grid", round(rect[axis] + offset, 6))
        snapped = (x + move[0], y + move[1], w, h)
        for axis, match in enumerate(matches):
            if match:
                self._snap_guides.append(
                    snapping.guide(axis, match.line, snapped)
                )
        self._snapped(tuple(keys) if any(keys) else None)
        return move[0], move[1]

    def snap_nudge(self, dx: float, dy: float) -> tuple[float, float]:
        """
        A keyboard nudge of the selection by (dx, dy), snapped on the
        nudged axis to an edge or centre of another object or the bed
        within SNAP_DISTANCE_PX on screen, ahead of where it starts.
        """
        selected = self.get_selected_elements()
        if not selected or not self.object_snap_enabled:
            return dx, dy
        boxes = [elem.get_world_bounding_box() for elem in selected]
        left = min(b[0] for b in boxes)
        bottom = min(b[1] for b in boxes)
        rect = (
            left,
            bottom,
            max(b[0] + b[2] for b in boxes) - left,
            max(b[1] + b[3] for b in boxes) - bottom,
        )
        lines = snapping.candidate_lines(self._snap_sources())
        scale = self.view_transform.get_abs_scale()
        move = [dx, dy]
        for axis in (0, 1):
            if move[axis]:
                move[axis] = snapping.nudge(
                    snapping.features(rect, axis),
                    lines[axis],
                    snapping.SNAP_DISTANCE_PX / scale[axis],
                    move[axis],
                )
        return move[0], move[1]

    def _snapped(self, key: tuple | None) -> None:
        """
        Records the snap a drag frame landed on, None for no snap, and
        fires the haptic hook once each time it lands on a new one.
        """
        if key == self._last_snap:
            return
        self._last_snap = key
        if key is not None and self.haptic_hook is not None:
            self.haptic_hook("alignment")

    def on_drag_end(self, gesture, offset_x: float, offset_y: float):
        """
        Handles the end of a drag operation, finalizing transforms.
        """
        self._last_snap = None
        self._snap_guides = []
        self._snap_lines = None
        if self.edit_context:
            was_dragging = self._edit_dragging
            ok, start_x, start_y = self._drag_gesture.get_start_point()
            if ok:
                world_x, world_y = self._get_world_coords(
                    start_x + offset_x, start_y + offset_y
                )
                self.edit_context.handle_edit_release(world_x, world_y)
            if was_dragging:
                self._edit_dragging = False
                self.edit_drag_end.send(self)
            self.queue_draw()
            return

        if self._framing_selection:
            self._apply_lasso_selection()
            self._selection_frame_rect = None
            self._selection_before_framing.clear()
            self._finalize_selection_state()
            return

        is_transforming = (
            self._moving or self._resizing or self._rotating or self._shearing
        )
        if not is_transforming:
            # Clear the drag target if a drag didn't start.
            self._drag_target = None
            return

        elements = self._transforming_elements
        if not elements:
            return

        # Fire specific signals for detailed event handling
        if self._moving:
            self.move_end.send(
                self, elements=elements, drag_target=self._drag_target
            )
        elif self._resizing:
            self.resize_end.send(self, elements=elements)
        elif self._rotating:
            self.rotate_end.send(self, elements=elements)
        elif self._shearing:
            self.shear_end.send(self, elements=elements)

        # Fire the single, generic signal for model synchronization.
        self.transform_end.send(self, elements=elements)

        # Recalculate group bounding box if it was being transformed
        if self._selection_group:
            self._selection_group._calculate_bounding_box()
            self._active_origin = self._selection_group._bounding_box

        # Notify elements that the interaction is over. This allows parent
        # groups to perform a final state consolidation.
        for elem in self._transforming_elements:
            elem.end_interactive_transform()
        self._transforming_elements.clear()

        # Reset all interaction state variables
        self._resizing, self._moving, self._rotating, self._shearing = (
            False,
            False,
            False,
            False,
        )
        self._move_layered = False
        self._run_plan = None
        self._active_region = ElementRegion.NONE
        self._initial_transform = None
        self._initial_world_transform = None
        self._rotation_pivot = None
        self._rotation_start_screen = None
        self._rotation_readout = None
        self._drag_target = None

        self.queue_draw()

    def on_click_released(self, gesture, n_press: int, x: float, y: float):
        """
        Handles the completion of a click that did not become a drag.
        This is where the selection mode is toggled.
        """
        if self.edit_context:
            return  # Clicks are fully handled by on_button_press in edit mode

        if self._framing_selection:
            self._framing_selection = False
            self._apply_lasso_selection()
            self._selection_frame_rect = None
            self._selection_before_framing.clear()
            # A framing operation (even a zero-pixel one) should finalize
            # the selection but never toggle the mode.
            self._finalize_selection_state()
            self._selection_just_changed = False
            return

        if self._was_dragging:
            self._was_dragging = False
            self._selection_just_changed = False
            self._drag_target = None
            return

        # Check for mode switch on simple click
        world_x, world_y = self._get_world_coords(x, y)
        hit = self._get_body_hit(world_x, world_y)
        hover_region = ElementRegion.NONE
        if hit and hit.selected:
            # Re-check region hit to be sure, testing against ALL handles
            # to allow mode switching from resize handles to rotate handles,
            # etc.
            target = self._selection_group if self._selection_group else hit
            hover_region = target.check_region_hit(world_x, world_y)
            # Outside the box only the stroke is hit. If the press grabbed
            # it as the body, the release counts it as the body too.
            if (
                hover_region == ElementRegion.NONE
                and self._active_region == ElementRegion.BODY
            ):
                hover_region = ElementRegion.BODY

        # ONLY toggle mode if selection did NOT just change in this click
        if hit and hit.selected and not self._selection_just_changed:
            new_mode = self._selection_mode
            if (
                self._selection_mode != SelectionMode.RESIZE
                and hover_region in BBOX_REGIONS
            ):
                new_mode = SelectionMode.RESIZE
            elif (
                self._selection_mode != SelectionMode.ROTATE_SHEAR
                and hover_region == ElementRegion.BODY
            ):
                new_mode = SelectionMode.ROTATE_SHEAR

            if new_mode != self._selection_mode:
                self._selection_mode = new_mode
                self.queue_draw()

        # Reset transient states after the full click action is complete
        self._selection_just_changed = False
        self._drag_target = None

    def enter_edit_mode(self, element: CanvasElement):
        """Enters edit mode, focusing on a specific element."""
        if not element.is_editable or self.edit_context is element:
            return
        if self.edit_context:
            self.leave_edit_mode()

        logger.debug(f"Entering edit mode for {element}")
        self.unselect_all()  # Clear any existing selections
        self.edit_context = element
        element.selected = True  # Select the context element for visual cues
        self._sync_selection_state()
        element.on_edit_mode_enter()
        self.set_cursor(Gdk.Cursor.new_from_name("default"))
        self.queue_draw()

    def leave_edit_mode(self):
        """Exits the current edit mode."""
        if not self.edit_context:
            return
        logger.debug(f"Leaving edit mode for {self.edit_context}")
        self.edit_context.on_edit_mode_leave()
        self.edit_context = None
        self.unselect_all()
        self.set_cursor(Gdk.Cursor.new_from_name("default"))
        self.queue_draw()

    def _sync_selection_state(self, notify: bool = True):
        """
        Synchronizes the internal selection state with the current `selected`
        flags on elements, and reports it (selection_changed) unless
        notify is off: the rubber band reports at a limited rate.
        """
        selected = self.get_selected_elements()

        # Update the active element, which is the last one selected.
        if self._active_elem and self._active_elem not in selected:
            self._active_elem = None
        if not self._active_elem and selected:
            self._active_elem = selected[-1]

        if len(selected) > 1:
            if not self._selection_group or set(
                self._selection_group.elements
            ) != set(selected):
                self._selection_group = MultiSelectionGroup(selected, self)
        else:
            self._selection_group = None

        if notify:
            self._send_selection_changed(selected)
        if self._band_update:
            # The rubber band's selection: frames and handles only.
            self._queue_overlay_draw()
        else:
            self.queue_draw()

    def _send_selection_changed(self, selected: list[CanvasElement]):
        self._cancel_framing_notice()
        self._framing_notified_at = time.monotonic()
        # The active_element is the single, primary item in the selection.
        self.active_element_changed.send(self, element=self._active_elem)
        # The selection_changed signal reports the entire group.
        self.selection_changed.send(
            self, elements=selected, active_element=self._active_elem
        )

    #: Shortest time between two selection_changed signals while a
    #: rubber band is dragged: each one refreshes the properties panel and
    #: the layer cards, which walk every selected item. The release always
    #: reports the final selection.
    FRAMING_NOTICE_S = 0.1

    def _notify_framing_selection(self):
        """The rubber band changed the selection: report it, rate limited."""
        due = self._framing_notified_at + self.FRAMING_NOTICE_S
        notify = time.monotonic() >= due
        self._finalize_selection_state(notify=notify)
        if not notify and self._framing_notice_id is None:
            self._framing_notice_id = GLib.timeout_add(
                max(1, int((due - time.monotonic()) * 1000) + 1),
                self._on_framing_notice,
            )

    def _on_framing_notice(self) -> bool:
        self._framing_notice_id = None
        self._send_selection_changed(self.get_selected_elements())
        return GLib.SOURCE_REMOVE

    def _cancel_framing_notice(self):
        if self._framing_notice_id is not None:
            GLib.source_remove(self._framing_notice_id)
            self._framing_notice_id = None

    def _finalize_selection_state(self, notify: bool = True):
        """
        Fully updates the selection state after a user interaction, including
        resetting the interaction mode to its default.
        """
        self._sync_selection_state(notify=notify)

        selected = self.get_selected_elements()
        self._selection_mode = SelectionMode.NONE

        if len(selected) > 0:
            self._selection_mode = SelectionMode.RESIZE

    def _update_framing_selection(self):
        """
        Updates element selection based on the rubber-band frame.
        """
        if not self._selection_frame_rect:
            return

        frame_x, frame_y, frame_w, frame_h = self._selection_frame_rect
        world_tl = self._get_world_coords(frame_x, frame_y)
        world_br = self._get_world_coords(frame_x + frame_w, frame_y + frame_h)
        world_frame_x = min(world_tl[0], world_br[0])
        world_frame_y = min(world_tl[1], world_br[1])
        world_frame_w = abs(world_br[0] - world_tl[0])
        world_frame_h = abs(world_br[1] - world_tl[1])

        # Avoid selection changes from a simple click (zero-area frame).
        if world_frame_w < 2 and world_frame_h < 2:
            return

        selection_changed = False
        # Whether an element whose own drawing shows its selection (a
        # group's box: see ShrinkWrapGroup.draw) changed: content, then.
        content_changed = False

        selectable, boxes = self._framing_hit_boxes()
        # Select if it intersects or was part of the initial set in
        # shift-mode. (The box is axis-aligned: the plain overlap test
        # of aabb_overlaps_rect is the same answer as the separating-axis
        # one; here for all boxes at once.)
        rx, ry = world_frame_x, world_frame_y
        x, y, w, h = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
        hits = (
            (x <= rx + world_frame_w)
            & (rx <= x + w)
            & (y <= ry + world_frame_h)
            & (ry <= y + h)
        )
        chosen = {selectable[i] for i in np.flatnonzero(hits)}
        chosen.update(
            elem
            for elem in self._selection_before_framing
            if elem in self._framing_selectable
        )
        chosen = self._selection_units(chosen)
        for elem in selectable:
            newly_selected = elem in chosen
            if elem.selected != newly_selected:
                elem.selected = newly_selected
                selection_changed = True
                if isinstance(elem, ShrinkWrapGroup):
                    content_changed = True

        if selection_changed:
            self._band_update = True
            try:
                self._notify_framing_selection()
            finally:
                self._band_update = False
        if content_changed:
            self.queue_draw()

    def _framing_hit_boxes(self) -> tuple[list[CanvasElement], np.ndarray]:
        """
        The selectable elements in drawing order and their world boxes
        (rows of x, y, w, h), kept while the content stays as it is: a
        rubber band tests them on every pointer motion.
        """
        cached = self._framing_boxes
        if cached is not None and cached[0] == self._content_version:
            return cached[1], cached[2]
        selectable = [
            elem
            for elem in self.root.get_all_children_recursive()
            if elem.selectable
        ]
        boxes = np.array(
            [elem.get_world_bounding_box() for elem in selectable],
            dtype=np.float64,
        ).reshape(-1, 4)
        self._framing_boxes = (self._content_version, selectable, boxes)
        self._framing_selectable = set(selectable)
        return selectable, boxes

    def _apply_lasso_selection(self):
        """
        Ends a lasso: selects the elements whose box center lies inside
        it, keeping those selected before it with Shift. The selection
        changes once, at the release, not on every pointer motion.
        """
        points = self._lasso_points
        self._lasso_points = None
        if points is None or len(points) < 3:
            return
        lasso = [self._get_world_coords(x, y) for x, y in points]
        selectable = [
            elem
            for elem in self.root.get_all_children_recursive()
            if elem.selectable
        ]
        chosen = set()
        for elem in selectable:
            x, y, w, h = elem.get_world_bounding_box()
            if elem in self._selection_before_framing or point_in_polygon(
                (x + w / 2, y + h / 2), lasso
            ):
                chosen.add(elem)
        chosen = self._selection_units(chosen)
        for elem in selectable:
            newly_selected = elem in chosen
            if elem.selected != newly_selected:
                elem.selected = newly_selected
        self.queue_draw()

    def _selection_units(
        self, elements: set[CanvasElement]
    ) -> set[CanvasElement]:
        """
        The elements, with every element a selection takes along with one
        of them as one unit. Here each element is a unit of its own; a
        subclass ties elements together.
        """
        return elements

    def on_key_pressed(
        self, controller, keyval: int, keycode: int, state: Gdk.ModifierType
    ) -> bool:
        """Handles key press events for modifiers and actions."""
        if keyval == Gdk.KEY_Escape and self.edit_context:
            self.leave_edit_mode()
            return True
        if is_snap_override_keyval(keyval):
            self._snap_override = True
        if keyval in (Gdk.KEY_Shift_L, Gdk.KEY_Shift_R):
            self._shift_pressed = True
            # Allow propagation for accelerators
        elif is_primary_keyval(keyval):
            self._ctrl_pressed = True
            # Allow propagation for accelerators
        elif keyval in (Gdk.KEY_Delete, Gdk.KEY_BackSpace):
            if self.edit_context and self.edit_context.handle_edit_key(keyval):
                return True
            selected_elements = list(self.root.get_selected())
            if selected_elements:
                self.elements_deleted.send(self, elements=selected_elements)
                self.root.remove_selected()
                self._finalize_selection_state()
            return True
        return False

    def on_key_released(
        self, controller, keyval: int, keycode: int, state: Gdk.ModifierType
    ):
        """Handles key release events for modifiers."""
        if is_snap_override_keyval(keyval):
            self._snap_override = False
        if keyval in (Gdk.KEY_Shift_L, Gdk.KEY_Shift_R):
            self._shift_pressed = False
        elif is_primary_keyval(keyval):
            self._ctrl_pressed = False

    def get_active_element(self) -> CanvasElement | None:
        """
        Returns the element that is the primary focus of the current
        selection. This element receives keyboard events and determines
        the context for property panels.
        """
        return self._active_elem

    def get_selected_elements(self) -> list[CanvasElement]:
        """Returns a list of all currently selected elements."""
        return list(self.root.get_selected())

    def unselect_all(self):
        """Deselects all elements on the canvas."""
        # Do nothing if there's no selection to clear, to avoid
        # unnecessary state changes and signal emissions.
        if not self.get_selected_elements():
            return

        self.root.unselect_all()
        self._finalize_selection_state()

    def dump(self):
        """Prints a representation of the entire element hierarchy."""
        self.root.dump()
