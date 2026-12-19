import logging
import math
import weakref
from copy import deepcopy
from gettext import gettext as _
from typing import TYPE_CHECKING, cast

import cairo
import numpy as np
from gi.repository import Gdk
from raygeo.geo import Matrix

from ....core.tab import Tab
from ....core.undo import ChangePropertyCommand
from ...canvas.element import CanvasElement

if TYPE_CHECKING:
    from ..surface import WorkSurface
    from .workpiece import WorkPieceElement

logger = logging.getLogger(__name__)

#: Per canvas, the frame its accent colours were looked up in, and them.
_colors: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
#: Per canvas, the frame and view its view scale was read in, and it.
_scales: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()

#: The handle's size on screen, in pixels, whatever the zoom.
TARGET_WIDTH_PX = 10.0
TARGET_LENGTH_PX = 22.0
#: From its centre, how far a handle reaches on screen, outline
#: included, in pixels: one whose centre is farther than this outside
#: the area being drawn draws nothing there.
_REACH_PX = math.hypot(TARGET_WIDTH_PX, TARGET_LENGTH_PX) / 2.0 + 2.0


def _frame_view_scale(canvas) -> tuple[float, float]:
    """
    The canvas's view scale, read once per frame and view: a frame
    draws every handle, and reading the scale lays the axes out again
    (it was a third of a handle's cost, 4000 times a frame after Add
    Cardinal Tabs on 1000 shapes). Read again for every view a frame
    draws through (view tiles each have their own), and after every
    zoom, pan or resize, which set a new view_transform.
    """
    clock = canvas.get_frame_clock()
    frame = clock.get_frame_counter() if clock is not None else None
    view = getattr(canvas, "view_transform", None)
    cached = _scales.get(canvas)
    if (
        frame is not None
        and cached is not None
        and cached[0] == frame
        and cached[1] is view
    ):
        return cached[2]
    scale = canvas.get_view_scale()
    if frame is not None:
        _scales[canvas] = (frame, view, scale)
    return scale


def _accent_colors(canvas) -> tuple[Gdk.RGBA, Gdk.RGBA, Gdk.RGBA]:
    """
    The slot, outline and grip colours of the canvas's theme, looked up
    once per frame: a frame draws every handle (4000 after Add Cardinal
    Tabs on 1000 shapes, three style lookups each).
    """
    clock = canvas.get_frame_clock()
    frame = clock.get_frame_counter() if clock is not None else None
    cached = _colors.get(canvas)
    if frame is not None and cached is not None and cached[0] == frame:
        return cached[1]
    style_context = canvas.get_style_context()
    found, bg_color = style_context.lookup_color("accent_bg_color")
    if not found:
        bg_color = Gdk.RGBA(red=0.3, green=0.5, blue=0.9, alpha=0.8)
    found, fg_color = style_context.lookup_color("accent_color")
    if not found:
        fg_color = Gdk.RGBA(red=0.5, green=0.5, blue=0.9, alpha=0.9)
    found, grip_color = style_context.lookup_color("accent_fg_color")
    if not found:
        grip_color = Gdk.RGBA(red=0.9, green=0.9, blue=0.9, alpha=0.5)
    colors = (bg_color, fg_color, grip_color)
    if frame is not None:
        _colors[canvas] = (frame, colors)
    return colors


class TabHandleElement(CanvasElement):
    """
    A canvas element representing a single Tab, which is always visible
    and can be dragged along its parent's vector path.
    """

    def __init__(self, tab_data: Tab, parent: "WorkPieceElement"):
        super().__init__(
            x=0,
            y=0,
            width=1.0,  # A unit square, scaled by the transform
            height=1.0,
            data=tab_data,
            parent=parent,
            selectable=True,
            draggable=True,
            show_selection_frame=False,
            drag_handler_controls_transform=True,
            preserves_selection_on_click=True,  # This is the key flag
            clip=False,
        )
        self._initial_tabs_state: list[Tab] | None = None
        # Cache for geometric calculations, in parent's normalized (0-1) space.
        self._local_pos_norm: tuple[float, float] = (0.0, 0.0)
        self._local_tangent_norm: tuple[float, float] = (1.0, 0.0)

        # Holds the transient state during a drag
        self._dragged_tab_state: Tab | None = None
        # What the transform was last worked out from (see
        # _update_transform), the transform set then, and the handle's
        # centre in world mm.
        self._transform_key: tuple | None = None
        self._transform_set: Matrix | None = None
        self._world_pos: tuple[float, float] = (0.0, 0.0)

    def on_attached(self):
        """Lifecycle hook called when added to the canvas."""
        if self.canvas is None:
            # Added under an element that is not on a canvas (yet): the
            # parent's own attach calls this again once it is.
            return
        self.canvas.move_begin.connect(self._on_drag_begin)
        self.canvas.move_end.connect(self._on_drag_end)

    def on_detached(self):
        """Lifecycle hook called before being removed from the canvas."""
        if self.canvas is None:
            return
        self.canvas.move_begin.disconnect(self._on_drag_begin)
        self.canvas.move_end.disconnect(self._on_drag_end)

    def _on_drag_begin(
        self,
        sender,
        elements: list[CanvasElement],
        drag_target: CanvasElement | None = None,
    ):
        """Called by the canvas when a move operation starts."""
        if drag_target is self:
            parent_view = cast("WorkPieceElement", self.parent)
            # 1. Store the "before" state for the undo command.
            self._initial_tabs_state = deepcopy(parent_view.data.tabs)
            # 2. Create a transient copy of the tab data to modify during drag.
            self._dragged_tab_state = deepcopy(cast(Tab, self.data))
            logger.debug(f"Drag begin for tab {self.data.uid}")

    def _on_drag_end(
        self,
        sender,
        elements: list[CanvasElement],
        drag_target: CanvasElement | None = None,
    ):
        """Called by the canvas when a move operation ends."""
        if (
            drag_target is self
            and self._initial_tabs_state is not None
            and self._dragged_tab_state is not None
        ):
            parent_view = cast("WorkPieceElement", self.parent)
            work_surface = cast("WorkSurface", self.canvas)
            doc = work_surface.editor.doc

            # 1. Create the "after" state from the "before" state.
            new_tabs_state = deepcopy(self._initial_tabs_state)

            # 2. Find the dragged tab in the new list and update it with the
            # final state from our transient copy.
            found = False
            for i, tab in enumerate(new_tabs_state):
                if tab.uid == self.data.uid:
                    new_tabs_state[i] = self._dragged_tab_state
                    found = True
                    break

            if not found:
                logger.error("Could not find dragged tab to finalize move.")
                self._initial_tabs_state = None
                self._dragged_tab_state = None
                return

            # 3. Create a command to perform the atomic update. The model
            # is still in the "old" state, so we can execute directly.
            cmd = ChangePropertyCommand(
                target=parent_view.data,
                property_name="tabs",
                new_value=new_tabs_state,
                old_value=self._initial_tabs_state,
                name=_("Move Tab"),
            )
            doc.history_manager.execute(cmd)

            # 4. Clean up transient state.
            self._initial_tabs_state = None
            self._dragged_tab_state = None
            logger.debug(f"Drag end for tab {self.data.uid}")

    def handle_drag_move(
        self, world_dx: float, world_dy: float
    ) -> tuple[float, float]:
        """
        Performs calculations to move the handle along the path, updating only
        the handle's local state for a fast preview. The document model is NOT
        modified during this operation.
        """
        parent_view = cast("WorkPieceElement", self.parent)
        vectors = parent_view.data.boundaries
        if not self.canvas or not vectors:
            return world_dx, world_dy

        # Get mouse position in world coordinates
        world_mouse_x, world_mouse_y = self.canvas._get_world_coords(
            self.canvas._last_mouse_x, self.canvas._last_mouse_y
        )

        # Transform mouse coordinates to the parent's local,
        # normalized space (0-1).
        try:
            inv_parent_world = parent_view.get_world_transform().invert()
            local_x_norm, local_y_norm = inv_parent_world.transform_point(
                (world_mouse_x, world_mouse_y)
            )
        except np.linalg.LinAlgError:
            return world_dx, world_dy

        # 1. Find the closest point on the normalized geometry path.
        #    The `vectors` object operates in a normalized 0-1 space as per
        #    the WorkPiece model's design.
        closest = vectors.find_closest_point(local_x_norm, local_y_norm)
        if not closest:
            return world_dx, world_dy
        segment_index, pos, local_pos_norm = closest

        # 2. Get the tangent for orientation from the normalized geometry.
        tangent_result = vectors.get_tangent_at(segment_index, pos)
        if not tangent_result:
            return world_dx, world_dy

        local_tangent_norm = tangent_result

        # 3. Update the temporary copy, NOT the document model's data.
        if self._dragged_tab_state:
            self._dragged_tab_state.segment_index = segment_index
            self._dragged_tab_state.pos = pos

        # 4. Update the handle's internal geometry caches for fast visual
        # preview.
        self._local_pos_norm = local_pos_norm
        self._local_tangent_norm = local_tangent_norm

        # 5. Updating the transform. This will trigger a redraw.
        # See the drag_handler_controls_transform constructor argument
        # above.
        self.update_transform()

        return world_dx, world_dy

    def render(self, ctx: cairo.Context):
        """
        Brings the transform up to date before drawing (worked out again
        only if what it depends on changed), and draws nothing when
        hidden or when outside the area being drawn (the canvas's
        cull_box).
        """
        if not self.visible:
            return
        canvas = self.canvas
        if canvas is not None and self.parent is not None:
            scale = _frame_view_scale(canvas)
            if not self._update_transform(scale):
                # The parent's transform cannot be inverted: as before,
                # drawn with the last transform.
                super().render(ctx)
                return
            box = getattr(canvas, "cull_box", None)
            if box is not None:
                x, y = self._world_pos
                zoom = min(scale)
                reach = _REACH_PX / zoom if zoom > 1e-12 else math.inf
                if (
                    x + reach < box[0]
                    or x - reach > box[2]
                    or y + reach < box[1]
                    or y - reach > box[3]
                ):
                    return
        super().render(ctx)

    def update_base_geometry(self):
        """
        Calculates the handle's position and tangent vector based on its
        data model. This is used for initialization and non-performance
        -critical updates.
        """
        parent_view = cast("WorkPieceElement", self.parent)
        tab = cast(Tab, self.data)
        if not parent_view.data.boundaries or tab.segment_index >= len(
            parent_view.data.boundaries
        ):
            return

        point_result = parent_view.data.boundaries.get_point_at(
            tab.segment_index, tab.pos
        )
        tangent_result = parent_view.data.boundaries.get_tangent_at(
            tab.segment_index, tab.pos
        )
        if not point_result or not tangent_result:
            return

        local_pos_norm = point_result[:2]
        local_tangent_norm = tangent_result

        self._local_pos_norm = local_pos_norm
        self._local_tangent_norm = local_tangent_norm

    def update_transform(self):
        """
        Calculates and sets this handle's transform to be a fixed pixel size
        with the correct orientation, regardless of parent transformations.
        """
        if not self.canvas or not self.parent:
            return
        # A zoom works every handle out (WorkSurface), after it set a new
        # view_transform: the scale is read once for them all.
        self._update_transform(_frame_view_scale(self.canvas))

    def _update_transform(self, scale: tuple[float, float]) -> bool:
        """
        update_transform for the view scale `scale`, unless nothing the
        transform depends on changed since it was last worked out: the
        parent's world transform, compared by value (a handle's
        set_transform marks its parent dirty, and the parent's world
        transform comes back as a new, equal matrix), the scale, and
        the handle's place and tangent on the path. A frame used to
        work every handle out again, a matrix inversion each, and to
        mark every parent dirty doing so. False if the parent's
        transform cannot be inverted.
        """
        parent_element = cast(CanvasElement, self.parent)

        # 1. Get transforms and scales
        parent_world_transform = parent_element.get_world_transform()
        key = (
            parent_world_transform.for_cairo(),
            scale,
            self._local_pos_norm,
            self._local_tangent_norm,
        )
        if key == self._transform_key and self.transform is (
            self._transform_set
        ):
            return True
        zoom_x, zoom_y = scale

        # 2. Transform local normalized pos/tangent into world space
        world_pos = parent_world_transform.transform_point(
            self._local_pos_norm
        )
        world_tangent = parent_world_transform.transform_vector(
            self._local_tangent_norm
        )

        # 3. Calculate visually correct angle from the world-space tangent
        world_angle_rad = math.atan2(world_tangent[1], world_tangent[0])

        # 4. Convert the handle's size in pixels to world units
        handle_width_world = TARGET_WIDTH_PX / zoom_x
        handle_length_world = TARGET_LENGTH_PX / zoom_y

        # 5. Construct the desired handle transform in WORLD space
        desired_world_transform = (
            Matrix.translation(world_pos[0], world_pos[1])
            @ Matrix.rotation(math.degrees(world_angle_rad))
            @ Matrix.scale(handle_width_world, handle_length_world)
            @ Matrix.translation(-0.5, -0.5)  # Center handle on its origin
        )

        # 6. Convert this world transform back into the handle's LOCAL
        # transform
        try:
            inv_parent_world = parent_world_transform.invert()
            local_transform = inv_parent_world @ desired_world_transform
        except np.linalg.LinAlgError:
            # Invert can fail if parent is scaled to zero
            return False
        self._transform_key = key
        self._transform_set = local_transform
        self._world_pos = (world_pos[0], world_pos[1])
        self.set_transform(local_transform)
        return True

    def draw(self, ctx: cairo.Context):
        """Draws the tab handle as a themed slot shape with a grip."""
        if not self.canvas:
            return

        bg_color, fg_color, grip_color = _accent_colors(self.canvas)
        if self.is_hovered:
            bg_color = bg_color.copy()
            bg_color.alpha = min(1.0, bg_color.alpha + 0.15)
            fg_color = fg_color.copy()
            fg_color.alpha = 1.0

        # Deconstruct the element's transform to find its screen geometry
        original_ctm = ctx.get_matrix()
        p00 = original_ctm.transform_point(0, 0)
        p10 = original_ctm.transform_point(1, 0)
        p01 = original_ctm.transform_point(0, 1)

        vx_w, vy_w = p10[0] - p00[0], p10[1] - p00[1]
        screen_width = math.hypot(vx_w, vy_w)

        vx_l, vy_l = p01[0] - p00[0], p01[1] - p00[1]
        screen_length = math.hypot(vx_l, vy_l)

        if screen_width < 1 or screen_length < 1:
            return

        orientation_angle_rad = math.atan2(vy_l, vx_l)

        # Draw the shape in a clean, screen-aligned coordinate system
        ctx.save()
        try:
            ctx.identity_matrix()
            center_x = p00[0] + (vx_w + vx_l) / 2.0
            center_y = p00[1] + (vy_w + vy_l) / 2.0
            ctx.translate(center_x, center_y)
            ctx.rotate(orientation_angle_rad - math.pi / 2.0)

            w, h = screen_width, screen_length

            def _create_slot_path():
                """Helper to build the slot path geometry."""
                ctx.new_path()
                if h >= w:  # Taller than wide
                    radius = w / 2.0
                    y1 = -(h / 2.0 - radius)
                    y2 = h / 2.0 - radius
                    ctx.arc(0, y1, radius, math.pi, 0)
                    ctx.line_to(radius, y2)
                    ctx.arc(0, y2, radius, 0, math.pi)
                    ctx.close_path()
                else:  # Wider than tall
                    radius = h / 2.0
                    x1 = -(w / 2.0 - radius)
                    x2 = w / 2.0 - radius
                    ctx.arc(x1, 0, radius, math.pi / 2.0, 3.0 * math.pi / 2.0)
                    ctx.line_to(x2, -radius)
                    ctx.arc(x2, 0, radius, 3.0 * math.pi / 2.0, math.pi / 2.0)
                    ctx.close_path()

            # 1. Fill the slot background
            _create_slot_path()
            ctx.set_source_rgba(
                bg_color.red, bg_color.green, bg_color.blue, bg_color.alpha
            )
            ctx.fill()

            # 2. Draw the grip lines on top of the fill
            ctx.new_path()
            if h >= w:  # Vertical slot: lines are horizontal
                grip_len = w * 0.7
                x_start, x_end = -grip_len / 2.0, grip_len / 2.0
                y_spacing = h * 0.15
                ctx.move_to(x_start, -y_spacing)
                ctx.line_to(x_end, -y_spacing)
                ctx.move_to(x_start, 0)
                ctx.line_to(x_end, 0)
                ctx.move_to(x_start, y_spacing)
                ctx.line_to(x_end, y_spacing)
            else:  # Horizontal slot: lines are vertical
                grip_len = h * 0.8
                y_start, y_end = -grip_len / 2.0, grip_len / 2.0
                x_spacing = w * 0.15
                ctx.move_to(-x_spacing, y_start)
                ctx.line_to(-x_spacing, y_end)
                ctx.move_to(0, y_start)
                ctx.line_to(0, y_end)
                ctx.move_to(x_spacing, y_start)
                ctx.line_to(x_spacing, y_end)

            ctx.set_line_width(1.5)
            ctx.set_source_rgba(
                grip_color.red,
                grip_color.green,
                grip_color.blue,
                grip_color.alpha * 0.6,
            )
            ctx.stroke()

            # 3. Stroke the slot outline on top of everything
            _create_slot_path()
            ctx.set_line_width(1.0)
            ctx.set_source_rgba(
                fg_color.red,
                fg_color.green,
                fg_color.blue,
                fg_color.alpha * 0.6,
            )
            ctx.stroke()

        finally:
            ctx.restore()
