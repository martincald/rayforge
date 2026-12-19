import logging
import math
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import TYPE_CHECKING, cast

import cairo
from blinker import Signal
from gi.repository import Gdk, GLib, Gtk
from raygeo.geo import Matrix

from ...context import get_context
from ...core.bed_bounds import bed_rect
from ...core.group import Group
from ...core.item import DocItem
from ...core.item_group import ItemGroup
from ...core.layer import Layer
from ...core.stock import StockItem
from ...core.stock_asset import StockAsset
from ...core.workpiece import WorkPiece
from ...doceditor.transform_cmd import TransformCmd
from ...machine.cmd import TEST_CUT_SIZE_MM
from ...machine.models.machine import Machine, StartCorner
from ...machine.models.machine_panel import MachinePanel
from ...pipeline.artifact import RenderContext
from ...shared.units.formatter import get_preferred_unit_factor
from ...shared.util.idle_scheduler import idle_scheduler
from ..canvas import CanvasElement, WorldSurface
from ..canvas.multiselect import MultiSelectionGroup
from ..canvas.overlays import render_selection_frame
from ..canvas.region import ElementRegion
from ..shared.keyboard import SNAP_OVERRIDE_MASK, is_primary_modifier
from . import context_menu
from .elements.axis_extent_frame import (
    AxisExtentFrameElement,
    WorkareaBackgroundElement,
)
from .elements.dot import DotElement
from .elements.group import GroupElement
from .elements.job_preview import JobPreviewElement
from .elements.layer import CANVAS_TAG, LayerElement
from .elements.nogo_zone import NogoZoneElement
from .elements.start_corner import StartCornerElement
from .elements.stock import StockElement
from .elements.tab_handle import TabHandleElement
from .elements.testcut_marker import (
    TestCutMarkerElement,
    square_from_corner,
)
from .elements.work_origin import WorkOriginElement
from .elements.workpiece import WorkPieceElement
from .projection import CanvasProjection

if TYPE_CHECKING:
    from raygeo.geo.types import Rect

    from ...doceditor.editor import DocEditor
    from ...pipeline.job_preview import JobPreviewModel
    from .drag_drop_cmd import DragDropCmd

logger = logging.getLogger(__name__)


class WorkSurface(WorldSurface):
    """
    The WorkSurface displays a grid area with WorkPieces and generated Ops
    according to real world dimensions. It is the application-specific
    subclass of the generic WorldSurface.
    """

    def __init__(
        self,
        editor: "DocEditor",
        parent_window: Gtk.Window,
        machine: Machine | None,
        cam_visible: bool = False,
        **kwargs,
    ):
        logger.debug("WorkSurface.__init__ called")
        self.editor = editor
        self.machine = None  # will be assigned by set_machine() below
        self._show_travel_moves = False
        self._workpieces_visible = True
        self._tracked_axis_extents: tuple[float, float] = (0.0, 0.0)
        x_axis_right = False
        y_axis_down = False
        reverse_x_axis = False
        reverse_y_axis = False
        if machine:
            self._tracked_axis_extents = machine.axis_extents
            # Canvas shows full machine bed, not just workarea
            width_mm, height_mm = (
                float(machine.axis_extents[0]),
                float(machine.axis_extents[1]),
            )
            view = MachinePanel(machine)
            x_axis_right = view.x_axis_right
            y_axis_down = view.y_axis_down
            reverse_x_axis = view.x_axis_negative
            reverse_y_axis = view.y_axis_negative
        else:
            width_mm, height_mm = 100.0, 100.0

        self._cam_visible = cam_visible
        self._transform_start_states: dict[CanvasElement, dict] = {}
        self.right_click_context: dict | None = None
        # The group edited inside, in edit-in-group mode (see
        # enter_group_edit).
        self._editing_group: ItemGroup | None = None
        # While layers make elements in idle slices: the uids selected
        # as their elements come (see select_items), and the redraws
        # asked for inside a slice (see coalesced_draws).
        self._pending_selection: set[str] | None = None
        self._draws_coalesced = 0
        self._draw_wanted = False
        # The selection last reported (see _keep_moved_selected).
        self._reported_selection: list[CanvasElement] = []

        # Click-to-zero mode state
        self._click_to_zero_mode = False
        # Picking where a test cut goes: the next click places it
        self._test_cut_pick_mode = False

        # Ops rendering suppression for lazy ops rendering (Idea 5).
        # During pan/zoom/drag, ops drawing and pipeline context updates
        # are suppressed. They are restored after ~200ms of idle time.
        # A pan/zoom stops every element rebuilding its ops; a drag only
        # the elements it transforms. Each keeps drawing the composite
        # it has, so nothing vanishes during the interaction.
        self._ops_suppressed: bool = False
        self._ops_suppressed_elements: set[CanvasElement] = set()
        self._ops_restore_timer_id: int | None = None

        self._nogo_zone_elements: dict[str, NogoZoneElement] = {}
        self._nogo_zones_visible = True
        self._projection = CanvasProjection()

        # Initialize the base WorldSurface with machine dimensions
        super().__init__(
            width_mm=width_mm,
            height_mm=height_mm,
            x_axis_right=x_axis_right,
            y_axis_down=y_axis_down,
            reverse_x_axis=reverse_x_axis,
            reverse_y_axis=reverse_y_axis,
            **kwargs,
        )
        self.add_css_class("sc-canvas")

        # Keep the grid unit labels in sync with the user's unit preference.
        self._axis_renderer.set_grid_unit_factor(
            get_preferred_unit_factor("length")
        )
        get_context().config.changed.connect(self._on_config_changed)

        # Prevent GTK from implicitly grabbing focus on click, which can
        # interfere with popover/menu closing logic.
        # We'll manage focus manually.
        self.set_focus_on_click(False)

        # DotElement size is in world units (mm) and is dynamically
        # updated to maintain a constant pixel size on screen.
        self._laser_dot_pos_mm = 0.0, 0.0
        self._laser_dot = DotElement(0, 0, 1.0)
        self.root.add(self._laser_dot)

        # Add the Work Origin visual element
        self._work_origin_element = WorkOriginElement()
        self.root.add(self._work_origin_element)

        # Where the head is when the job starts, on the job's outline
        self._start_corner_element = StartCornerElement()
        self.root.add(self._start_corner_element)
        # The corner last shown, so only a change flashes the overlay.
        self._start_corner_seen: StartCorner | None = None

        # Where a test cut goes, while it is being asked about
        self._test_cut_marker = TestCutMarkerElement()
        self.root.add(self._test_cut_marker)

        # The job preview: the job's ops drawn as far as a time
        self._job_preview_element = JobPreviewElement()
        self.root.add(self._job_preview_element)

        # Add the Workarea Background element (gray background for workarea)
        self._workarea_bg_element = WorkareaBackgroundElement()
        self._workarea_bg_element.set_visible(False)
        self.root.add(self._workarea_bg_element)
        # Move to back so it's behind everything
        self.root.children.insert(0, self.root.children.pop())

        # Clear root background since we draw workarea background separately
        self.root.background = (0, 0, 0, 0)

        # Add the Axis Extent Frame element (red frame around machine bed)
        self._extent_frame_element = AxisExtentFrameElement()
        self._extent_frame_element.set_visible(False)
        self.root.add(self._extent_frame_element)

        # Signals for clipboard and duplication operations
        self.cut_requested = Signal()
        self.copy_requested = Signal()
        self.paste_requested = Signal()
        self.duplicate_requested = Signal()
        self.aspect_ratio_changed = Signal()
        self.context_changed = Signal()
        self.transform_initiated = Signal()

        # Signal to request editing an item (handled by MainWindow)
        # Sends: (item, action_name)
        self.edit_item_requested = Signal()

        # Signal to set work zero at clicked position
        self.work_zero_requested = Signal()

        # Signal to cancel click-to-zero mode
        self.click_to_zero_cancelled = Signal()

        # The click that places a test cut, and giving up on it.
        # Sends: offset=(dx, dy), as MachineCmd.run_test_cut takes it
        self.test_cut_spot_picked = Signal()
        self.test_cut_pick_cancelled = Signal()

        # Signal for context menu extension - addons can connect to add items
        # Sends: (item, gesture, menu)
        self.context_menu_requested = Signal()

        # Signal emitted when an asset is dropped onto the canvas
        # Sends: (uid, position_mm) where position_mm is (x, y) in world coords
        self.item_dropped = Signal()

        # Connect to generic signals from the base Canvas class
        self.move_begin.connect(self._on_any_transform_begin)
        self.resize_begin.connect(self._on_resize_begin)
        self.rotate_begin.connect(self._on_any_transform_begin)
        self.shear_begin.connect(self._on_any_transform_begin)

        # The primary connection for model updates
        self.transform_end.connect(self._on_transform_end)

        self.set_machine(machine)

        self.editor.pipeline.data_stale.connect(self._on_pipeline_data_stale)

        self._active_layer_wcs_conn = None
        self._connected_layer = None
        self._connected_doc = None
        self._connect_doc_signals()

        # Connect to view change signals to update pipeline view context
        self.aspect_ratio_changed.connect(self._on_aspect_ratio_changed)

        # Reconnect signals when a new document is loaded.
        self.editor.document_changed.connect(self._on_document_changed)

        # --- View State Management ---
        # This property holds the canonical global state for tab visibility.
        self._tabs_globally_visible: bool = True

        # Drag-drop command will be initialized by MainWindow after
        # construction
        self.drag_drop_cmd: DragDropCmd | None = None

        # Initialize pipeline view context to ensure workpiece artifacts
        # can be rendered immediately when adopted
        self._update_pipeline_view_context()

    @property
    def doc(self):
        """Returns the current document from the editor."""
        return self.editor.doc

    @property
    def projection(self) -> CanvasProjection:
        return self._projection

    @projection.setter
    def projection(self, value: CanvasProjection):
        if self._projection != value:
            self._projection = value
            self._update_extent_frame()
            self.queue_draw()

    @property
    def show_travel_moves(self) -> bool:
        """Returns True if travel moves should be rendered."""
        return self._show_travel_moves

    @property
    def ops_suppressed(self) -> bool:
        """Returns True if ops rendering is suppressed during interaction."""
        return self._ops_suppressed

    def ops_suppressed_for(self, elem: CanvasElement) -> bool:
        """
        Returns True while the element must not rebuild its ops: it
        keeps drawing the composite it has, stale or not, until idle.
        """
        return self._ops_suppressed or elem in self._ops_suppressed_elements

    def _suppress_ops(self, elements: set[CanvasElement] | None = None):
        """Suppresses ops rendering during pan/zoom/drag interactions:
        of every element, or of the given elements only."""
        if elements is not None:
            self._ops_suppressed_elements |= elements
        elif not self._ops_suppressed:
            logger.debug("Suppressing ops rendering during interaction")
            self._ops_suppressed = True
        if self._ops_restore_timer_id is not None:
            GLib.source_remove(self._ops_restore_timer_id)
            self._ops_restore_timer_id = None

    def _defer_restore_ops(self, delay_ms: int = 200):
        """Schedules deferred ops restoration after an idle period."""
        if self._ops_restore_timer_id is not None:
            GLib.source_remove(self._ops_restore_timer_id)
        self._ops_restore_timer_id = GLib.timeout_add(
            delay_ms, self._restore_ops
        )

    def _restore_ops(self) -> bool:
        """Restores ops rendering after interaction ends."""
        self._ops_restore_timer_id = None
        logger.debug("Restoring ops rendering after idle")
        self._ops_suppressed = False
        self._ops_suppressed_elements.clear()

        self._update_pipeline_view_context()

        ppm_x, _ = self.get_view_scale()
        for elem in self.find_by_type(WorkPieceElement):
            wp_view = cast(WorkPieceElement, elem)
            wp_view.trigger_view_update(ppm_x)

        self.queue_draw()
        return False

    def set_laser_dot_visible(self, visible: bool = True) -> None:
        # Called on every task update: a redraw only for a change.
        if self._laser_dot.visible == visible:
            return
        self._laser_dot.set_visible(visible)
        self.queue_draw()

    def set_laser_dot_position(self, x_mm: float, y_mm: float) -> None:
        """Sets the laser dot position in real-world mm."""
        self._laser_dot_pos_mm = x_mm, y_mm

        # Transform machine coordinates to canvas coordinates (similar to
        # Work Origin logic)
        canvas_x, canvas_y = self._machine_coords_to_canvas(x_mm, y_mm)

        # The dot is a child of self.root, so its coordinates are in the
        # world (mm) space. We want to center it on the given mm coords.
        dot_w_mm = self._laser_dot.width
        dot_h_mm = self._laser_dot.height
        self._laser_dot.set_pos(
            canvas_x - dot_w_mm / 2, canvas_y - dot_h_mm / 2
        )

        self.queue_draw()

    def _machine_coords_to_canvas(
        self, m_x: float, m_y: float
    ) -> tuple[float, float]:
        """
        Convert machine-reported coordinates to canvas world coordinates.

        Machine-reported coordinates come from the controller and may be
        negated based on reverse_x/reverse_y settings. The panel's
        machine->world transform undoes this sign flip.
        """
        if self.machine:
            return self.machine.panel.machine_point_to_world(m_x, m_y)
        return m_x, m_y

    def get_global_tab_visibility(self) -> bool:
        """
        Returns the current global visibility state for tab handles. This is
        used by new WorkPieceElements to pull the correct initial state.
        """
        return self._tabs_globally_visible

    def set_global_tab_visibility(self, visible: bool):
        """
        Sets the global visibility for tab handles and propagates the change
        to all existing WorkPieceElements.
        """
        if self._tabs_globally_visible == visible:
            return  # No change
        self._tabs_globally_visible = visible
        # Propagate the new state to all existing views
        for wp_elem in self.find_by_type(WorkPieceElement):
            wp_view = cast(WorkPieceElement, wp_elem)
            wp_view.set_tabs_visible_override(visible)

    def on_right_click_pressed(
        self, gesture: Gtk.GestureClick, n_press: int, x: float, y: float
    ):
        """
        Handles right-clicks. Shows the standard WorkSurface context menu.
        """
        self.finish_elements()
        if self._click_to_zero_mode and n_press == 1:
            self.click_to_zero_cancelled.send(self)
            return
        if self._test_cut_pick_mode and n_press == 1:
            self.test_cut_pick_cancelled.send(self)
            return

        self.right_click_context = None  # Reset context on each click
        world_x, world_y = self._get_world_coords(x, y)
        hit_elem = self.root.get_elem_hit(world_x, world_y, selectable=True)

        if not hit_elem or hit_elem is self.root:
            context_menu.show_background_context_menu(self, gesture)
            self.context_changed.send(self)
            return

        # Determine the context type based on the hit element
        # Case 1: Clicked on a TabHandle
        context_type = None
        if isinstance(hit_elem, TabHandleElement):
            parent_wp_view = cast(WorkPieceElement, hit_elem.parent)
            self.right_click_context = {
                "type": "tab",
                "tab_data": hit_elem.data,
                "workpiece": parent_wp_view.data,
            }
        # Case 2: Clicked on a WorkPieceElement, check for path proximity
        elif isinstance(hit_elem, WorkPieceElement):
            wp_view = cast(WorkPieceElement, hit_elem)

            # Check path proximity
            location = wp_view.get_closest_point_on_path(
                world_x, world_y, threshold_px=5.0
            )
            if location:
                self.right_click_context = {
                    "type": "geometry",
                    "workpiece": wp_view.data,
                    "location": location,
                    "item": hit_elem.data,
                }
            else:
                self.right_click_context = {
                    "type": "item",
                    "item": hit_elem.data,
                }
        # Case 3: Clicked on another selectable item (e.g., a Group)
        elif hit_elem.selectable:
            self.right_click_context = {"type": "item", "item": hit_elem.data}

        # Notify listeners to update action states *before* showing the menu
        self.context_changed.send(self)

        # Now, call the specific function to show the menu.
        if self.right_click_context:
            context_type = self.right_click_context["type"]
            if context_type in ("item", "geometry") and not hit_elem.selected:
                self.select_items([hit_elem.data])
            if context_type == "item":
                context_menu.show_item_context_menu(
                    self, gesture, item=hit_elem.data
                )
            elif context_type == "geometry":
                context_menu.show_geometry_context_menu(
                    self, gesture, item=hit_elem.data
                )
            elif context_type == "tab":
                context_menu.show_tab_context_menu(self, gesture)

    def _on_history_changed(self, sender, **kwargs):
        """
        Called when the undo/redo history changes. This handler acts as a
        synchronizer to fix state timing issues. It re-commits the current
        selection state to ensure all listeners are in sync.
        """
        logger.debug(
            f"History changed, synchronizing selection state. Sender: {sender}"
        )
        if not self._keep_moved_selected():
            self._sync_selection_state()
        self._check_group_edit()
        self.queue_draw()

    def _send_selection_changed(self, selected: list[CanvasElement]):
        self._reported_selection = list(selected)
        super()._send_selection_changed(selected)

    def _keep_moved_selected(self) -> bool:
        """
        An undo or redo leaves the items selected, as after a transform;
        only those it takes out of the document drop out. One that moves
        to another layer gets a new element, unselected: those still on
        a layer are selected again. Returns whether it selected.
        """
        layers = set(self.doc.layers)
        moved = [
            elem.data
            for elem in self._reported_selection
            if elem.canvas is None
            and isinstance(elem.data, DocItem)
            and elem.data.parent in layers
        ]
        if not moved:
            return False
        self.select_items([*self.get_selected_items(), *moved])
        return True

    def _on_pipeline_data_stale(self, sender, **kwargs):
        """Clears ops overlays when the pipeline is in manual mode."""
        if self.editor.pipeline.auto_pipeline:
            return
        for elem in self.find_by_type(WorkPieceElement):
            cast(WorkPieceElement, elem).clear_all_ops_caches()
        self.queue_draw()

    def _on_config_changed(self, sender, **kwargs):
        """Re-renders ops when config settings change."""
        self._axis_renderer.set_grid_unit_factor(
            get_preferred_unit_factor("length")
        )
        self.queue_draw()
        self._update_pipeline_view_context()

    def _on_doc_structure_changed(self, sender, **kwargs):
        """Refreshes render context when layers are added/removed."""
        logger.debug(f"_on_doc_structure_changed fired: sender={sender}")
        self._update_pipeline_view_context()

    def _on_doc_objects_changed(self, sender, **kwargs):
        """Objects came, went or moved: the snap lines rebuild."""
        self.invalidate_snap_candidates()
        self._check_group_edit()

    def _on_document_changed(self, sender, **kwargs):
        """Reconnect all doc signals when a new doc is loaded."""
        # The old document's shapes leave with it: a selection of them
        # (the multi-selection group, the active element) kept them,
        # and the whole old document, alive.
        self.unselect_all()
        self._active_elem = None
        self._selection_group = None
        self._editing_group = None
        self._pending_selection = None
        # Nothing of the old document stays selected, nor the frame of
        # several selected items, whether its elements are gone yet or
        # not.
        self.root.unselect_all()
        self._finalize_selection_state()
        self._disconnect_doc_signals()
        self._connect_doc_signals()
        self._update_pipeline_view_context()
        self.reset_view()

    def _connect_doc_signals(self):
        doc = self.doc
        if not doc:
            return
        doc.history_manager.changed.connect(self._on_history_changed)
        doc.active_layer_changed.connect(self._on_active_layer_changed)
        doc.descendant_added.connect(self._on_doc_structure_changed)
        doc.descendant_removed.connect(self._on_doc_structure_changed)
        doc.descendant_added.connect(self._update_start_corner_element)
        doc.descendant_removed.connect(self._update_start_corner_element)
        doc.descendant_transform_changed.connect(
            self._update_start_corner_element
        )
        for signal in (
            doc.descendant_added,
            doc.descendant_removed,
            doc.descendant_updated,
            doc.descendant_transform_changed,
        ):
            signal.connect(self._on_doc_objects_changed)
        self._connect_active_layer_wcs()
        self._connected_doc = doc
        self._update_start_corner_element()

    def _disconnect_doc_signals(self):
        self._disconnect_active_layer_wcs()
        doc = self._connected_doc
        if doc:
            doc.history_manager.changed.disconnect(self._on_history_changed)
            doc.active_layer_changed.disconnect(self._on_active_layer_changed)
            doc.descendant_added.disconnect(self._on_doc_structure_changed)
            doc.descendant_removed.disconnect(self._on_doc_structure_changed)
            doc.descendant_added.disconnect(self._update_start_corner_element)
            doc.descendant_removed.disconnect(
                self._update_start_corner_element
            )
            doc.descendant_transform_changed.disconnect(
                self._update_start_corner_element
            )
            for signal in (
                doc.descendant_added,
                doc.descendant_removed,
                doc.descendant_updated,
                doc.descendant_transform_changed,
            ):
                signal.disconnect(self._on_doc_objects_changed)
            self._connected_doc = None

    def _on_any_transform_begin(
        self,
        sender,
        elements: list[CanvasElement],
        drag_target: CanvasElement | None = None,
        **kwargs,
    ):
        """
        Saves the initial matrix of all transformed elements (including their
        ancestor groups) and the world size of all affected workpieces.
        The 'drag_target' argument is now explicitly accepted from signals
        that provide it (like move_begin).
        """
        logger.debug(
            f"Transform begin for {len(elements)} element(s). "
            f"Drag target: {drag_target}"
        )
        self.transform_initiated.send(self)
        self._transform_start_states.clear()

        # 1. Collect all unique elements and their group ancestors, and
        #    the transformed elements with their children: only their ops
        #    hide while they move.
        items_to_capture = set()
        moving = set()
        for element in elements:
            items_to_capture.add(element)
            moving.add(element)
            moving.update(element.get_all_children_recursive())
            parent = element.parent
            while isinstance(parent, GroupElement):
                items_to_capture.add(parent)
                parent = parent.parent
        self._suppress_ops(moving)

        # 2. Store the initial matrix for each captured item
        for element in items_to_capture:
            if isinstance(element.data, DocItem):
                self._transform_start_states[element] = {
                    "matrix": element.data.matrix.copy()
                }

        # 2. Find ALL unique workpieces that will be affected (including
        #    those inside selected groups) and store their initial world size.
        affected_workpieces = set()
        for element in elements:
            if isinstance(element.data, WorkPiece):
                affected_workpieces.add(element.data)
            elif isinstance(element.data, Group):
                affected_workpieces.update(
                    element.data.get_descendants(WorkPiece)
                )

        # One walk of the element tree, not one per workpiece.
        elements_by_data = {}
        for el in self.root.get_all_children_recursive():
            if isinstance(el.data, DocItem):
                elements_by_data.setdefault(el.data, el)
        for wp in affected_workpieces:
            wp_element = elements_by_data.get(wp)
            if not wp_element:
                logger.warning(
                    f"Got a transformation for workpiece {wp.name} "
                    "but did not find its element. Skipping."
                )
                continue
            # Store the world size against the element for easy lookup later
            self._transform_start_states.setdefault(wp_element, {})[
                "world_size"
            ] = wp.get_world_transform().get_abs_scale()

    def _on_resize_begin(self, sender, elements: list[CanvasElement]):
        """Handles start of a resize, which may invalidate Ops."""
        logger.debug(
            f"Resize begin for {len(elements)} element(s). Pausing pipeline."
        )
        # Call the generic transform begin handler.
        # Note: resize_begin signal in canvas.py currently doesn't send
        # drag_target, so this call will pass None for drag_target in
        # _on_any_transform_begin, which is correct.
        self._on_any_transform_begin(sender, elements)
        self.editor.pipeline.pause()

    def _on_transform_end(self, sender, elements: list[CanvasElement]):
        """
        Finalizes an interactive transform by collecting all matrix changes
        from view elements and creating a single, undoable transaction.
        """
        # Step 1: Collect all elements that may have changed.
        affected_elements = set()
        for element in elements:
            affected_elements.add(element)
            parent = element.parent
            while isinstance(parent, GroupElement):
                affected_elements.add(parent)
                parent = parent.parent

        # Step 2: Create a list of all model changes found.
        changes_to_commit = []
        for element in affected_elements:
            if (
                not isinstance(element.data, DocItem)
                or element not in self._transform_start_states
                or "matrix" not in self._transform_start_states[element]
            ):
                continue

            docitem: DocItem = element.data
            start_matrix = self._transform_start_states[element]["matrix"]
            new_matrix = element.transform

            if start_matrix != new_matrix:
                changes_to_commit.append(
                    (docitem, start_matrix, new_matrix.copy())
                )

        # Step 3: Delegate to the command handler to create the transaction.
        # Inside a group, what moved moves alone.
        if changes_to_commit:
            self.editor.transform.create_transform_transaction(
                changes_to_commit, propagate=self._editing_group is None
            )

        self._transform_start_states.clear()

        # If it was a resize, the ops are now stale. Resume the pipeline.
        if self._resizing:
            self.editor.pipeline.resume()

        if self._moving:
            # A move leaves the ops as they were: they show again with
            # the release's own frame, not with one more full frame
            # later, when the pipeline's rebuild of the moved job starts
            # (it waits REBUILD_DEBOUNCE_MS) and holds the GIL.
            if self._ops_restore_timer_id is not None:
                GLib.source_remove(self._ops_restore_timer_id)
            self._restore_ops()
        else:
            self._defer_restore_ops()

    def on_button_press(self, gesture, n_press: int, x: float, y: float):
        """
        Overrides base to add application-specific layer selection logic
        and handle double-click editing.
        """
        logger.debug("WorkSurface.on_button_press fired")
        self.finish_elements()

        # Handle click-to-zero mode
        if (
            self._click_to_zero_mode
            and gesture.get_button() == Gdk.BUTTON_PRIMARY
            and n_press == 1
        ):
            world_x, world_y = self._get_world_coords(x, y)
            if self.machine:
                machine_x, machine_y = (
                    self.machine.panel.world_point_to_machine(world_x, world_y)
                )
            else:
                machine_x, machine_y = world_x, world_y
            self.work_zero_requested.send(self, x=machine_x, y=machine_y)
            return

        # The click is the test square's center.
        if (
            self._test_cut_pick_mode
            and gesture.get_button() == Gdk.BUTTON_PRIMARY
            and n_press == 1
        ):
            self._pick_test_cut_spot(*self._get_world_coords(x, y))
            return

        # A left-click should clear any lingering right-click context.
        if (
            gesture.get_button() == Gdk.BUTTON_PRIMARY
            and self.right_click_context
        ):
            self.right_click_context = None
            self.context_changed.send(self)

        logger.debug(
            f"Button press: n_press={n_press}, pos=({x:.2f}, {y:.2f})"
        )

        if (
            gesture.get_button() == Gdk.BUTTON_PRIMARY
            and not self._space_pressed
            and not self.edit_context
        ):
            n_press = self._press_group_edit(n_press, x, y)

        # The base class method handles hit testing and updates
        # self.edit_context
        super().on_button_press(gesture, n_press, x, y)
        new_context = self.edit_context

        # Check for double-click to edit items.
        if n_press == 2:
            world_x, world_y = self._get_world_coords(x, y)
            hit_elem = self.root.get_elem_hit(
                world_x, world_y, selectable=True
            )

            if isinstance(hit_elem, WorkPieceElement):
                wp = hit_elem.data
                if wp.geometry_provider_uid:
                    asset = self.doc.get_asset_by_uid(wp.geometry_provider_uid)
                    if asset:
                        asset_cls = type(asset)
                        action_name = asset_cls.edit_item_action
                        if action_name:
                            self.edit_item_requested.send(
                                self, item=wp, action_name=action_name
                            )
                            return
            elif isinstance(hit_elem, StockElement):
                stock_item = cast(StockItem, hit_elem.data)
                action_name = StockAsset.edit_item_action
                if action_name:
                    self.edit_item_requested.send(
                        self, item=stock_item, action_name=action_name
                    )
                    return

        # After the click, check if the active element dictates a layer change.
        if new_context and isinstance(new_context.data, WorkPiece):
            active_layer = new_context.data.layer
            # If the workpiece's layer is not the document's active layer,
            # create an undoable command to change it.
            if active_layer and active_layer != self.doc.active_layer:
                self.editor.layer.set_active_layer(active_layer)

    def _press_group_edit(self, n_press: int, x: float, y: float) -> int:
        """
        Enters or leaves edit-in-group mode on a primary press, before
        the press selects: one on empty canvas or on an item outside the
        edited group leaves it; a double-click on an item in a group
        enters the group (see _unit_of) and counts as a single click in
        it. Returns the press count left to handle.
        """
        self._update_hover_state(*self._get_world_coords(x, y))
        if self._hovered_region not in (
            ElementRegion.NONE,
            ElementRegion.BODY,
        ):
            return n_press
        hit = self._hovered_elem
        item = hit.data if hit else None
        if self._editing_group is not None and (
            hit is None
            or (isinstance(item, DocItem) and not self._in_edited_group(item))
        ):
            self.leave_group_edit()
        if n_press == 2 and isinstance(item, DocItem):
            unit = self._unit_of(item)
            if isinstance(unit, ItemGroup):
                self.enter_group_edit(unit)
                return 1
        return n_press

    def on_motion(self, gesture: Gtk.Gesture, x: float, y: float) -> None:
        if self._click_to_zero_mode or self._test_cut_pick_mode:
            self.set_cursor(Gdk.Cursor.new_from_name("crosshair"))
            return
        super().on_motion(gesture, x, y)

    def on_motion_leave(self, controller: Gtk.EventControllerMotion) -> None:
        if self._click_to_zero_mode or self._test_cut_pick_mode:
            self.set_cursor(None)
        super().on_motion_leave(controller)

    def set_machine(self, machine: Machine | None):
        """
        Updates the WorkSurface to use a new machine instance. This handles
        disconnecting from the old machine's signals, connecting to the new
        one's, and performing a full reset of the view.
        """
        if self.machine is machine:
            return

        # Disconnect from the old machine's signals
        if self.machine:
            self.machine.changed.disconnect(self._on_machine_changed)
            self.machine.wcs_updated.disconnect(self._on_wcs_updated)
            self.machine.state_changed.disconnect(
                self._on_machine_state_changed
            )

        # Update the machine reference
        self.machine = machine

        # Connect to the new machine's signals
        if self.machine:
            self.machine.changed.connect(self._on_machine_changed)
            self.machine.wcs_updated.connect(self._on_wcs_updated)
            self.machine.state_changed.connect(self._on_machine_state_changed)
            self.reset_view()
            self._on_wcs_updated(self.machine)
        self._update_start_corner_element()

    def _on_wcs_updated(self, machine: Machine):
        """Handles updates to the machine's WCS state."""
        if self._is_rotary_active():
            self._work_origin_element.set_visible(False)
            self._update_extent_frame()
            self.queue_draw()
            return

        panel = machine.panel
        if machine.wcs_origin_is_workarea_origin:
            canvas_x, canvas_y = panel.get_workarea_origin_in_machine()
        else:
            wcs_x, wcs_y, _ = self._get_active_layer_wcs_offset()
            canvas_x, canvas_y = self._machine_coords_to_canvas(wcs_x, wcs_y)

        self._work_origin_element.set_pos(canvas_x, canvas_y)
        self._work_origin_element.set_visible(True)
        self._update_extent_frame()
        self.queue_draw()

    def _is_rotary_active(self):
        """Returns True if the active layer has rotary mode enabled."""
        return (
            self.doc is not None
            and self.doc.active_layer is not None
            and self.doc.active_layer.rotary_enabled
        )

    def _get_active_layer_wcs_offset(self):
        """
        Returns the WCS offset for the active layer.

        If the active layer has a specific WCS, uses that. Otherwise
        falls back to the machine's active WCS.
        """
        if self.machine and self.doc:
            layer = self.doc.active_layer
            if layer and layer.wcs:
                return self.machine.get_wcs_offset(layer.wcs)
        if self.machine:
            return self.machine.get_active_wcs_offset()
        return (0.0, 0.0, 0.0)

    def _connect_active_layer_wcs(self):
        """Connect to the active layer's updated signal for WCS changes."""
        self._disconnect_active_layer_wcs()
        layer = self.doc.active_layer if self.doc else None
        if layer:
            self._active_layer_wcs_conn = layer.updated.connect(
                self._on_active_layer_updated
            )
            self._connected_layer = layer

    def _disconnect_active_layer_wcs(self):
        if self._connected_layer and self._active_layer_wcs_conn:
            self._connected_layer.updated.disconnect(
                self._active_layer_wcs_conn
            )
        self._active_layer_wcs_conn = None
        self._connected_layer = None

    def _on_active_layer_changed(self, sender):
        """Reconnect WCS tracking to the new active layer."""
        self._connect_active_layer_wcs()
        if self.machine:
            self._on_wcs_updated(self.machine)

    def _on_active_layer_updated(self, layer):
        """Handle property changes on the active layer, including WCS."""
        if self.machine:
            self._on_wcs_updated(self.machine)

    def _on_machine_state_changed(self, machine: Machine, state):
        """Handles machine state changes including position updates."""
        # A hidden dot stays put; whoever shows it again places it.
        if not self._laser_dot.visible:
            return
        m_pos = state.machine_pos
        if m_pos and all(p is not None for p in m_pos):
            m_x, m_y = m_pos[0], m_pos[1]
            self.set_laser_dot_position(m_x, m_y)

    def view_tiles_allowed(self) -> bool:
        # The job preview's finished image is the widget's size.
        return (
            super().view_tiles_allowed()
            and not self._job_preview_element.visible
        )

    def layered_frames_allowed(self) -> bool:
        # Inside a group, its box is drawn around its members as they
        # move: the overlays would not stay as the layers hold them.
        return super().layered_frames_allowed() and self._editing_group is None

    def draw_frame(self, ctx: cairo.Context, width: int, height: int):
        # Get offset for axis labels (where 0,0 should appear)
        if self.machine:
            wcs_offset = self._get_active_layer_wcs_offset()
            wcs_is_workarea = self.machine.wcs_origin_is_workarea_origin
            origin_offset_mm = self.machine.panel.get_axis_label_origin(
                wcs_offset=wcs_offset,
                wcs_is_workarea_origin=wcs_is_workarea,
            )
        else:
            origin_offset_mm = (0.0, 0.0, 0.0)

        self._axis_renderer.draw_grid_and_labels(
            ctx,
            self.view_transform,
            width,
            height,
            origin_offset_mm=origin_offset_mm,
        )

        # The elements and overlays, into the same cairo node.
        self.draw_content(ctx)

    def _rebuild_view_transform(self) -> bool:
        """
        Constructs the world-to-view transformation matrix.
        This override propagates view scale changes to WorkPieceElements and
        updates the laser dot to maintain a constant pixel size.
        """
        # Let the base class do the actual transform calculation and tell us
        # if the scale changed.
        scale_changed = super()._rebuild_view_transform()

        logger.debug(
            f"_rebuild_view_transform: scale_changed={scale_changed}, "
            f"view_scale={self.get_view_scale()}"
        )

        if scale_changed:
            # Update laser dot size to maintain a constant size in pixels.
            desired_diameter_px = 6.0
            new_scale_x, _ = self.get_view_scale()
            if new_scale_x > 1e-9:
                diameter_mm = desired_diameter_px / new_scale_x
                self._laser_dot.set_size(diameter_mm, diameter_mm)

            # Skip pipeline context updates and ops re-rendering during
            # interaction. They will be restored after idle via
            # _restore_ops().
            if not self._ops_suppressed:
                logger.debug(
                    "_rebuild_view_transform: Calling "
                    "_update_pipeline_view_context"
                )
                self._update_pipeline_view_context()

                logger.debug(
                    "_rebuild_view_transform: Updating handle transforms "
                    f"for {len(list(self.find_by_type(WorkPieceElement)))} "
                    "WorkPieceElements"
                )
                ppm_x, _ = self.get_view_scale()
                for elem in self.find_by_type(WorkPieceElement):
                    wp_view = cast(WorkPieceElement, elem)
                    wp_view.trigger_view_update(ppm_x)
                    wp_view.update_handle_transforms()
            else:
                logger.debug(
                    "_rebuild_view_transform: ops suppressed, "
                    "skipping pipeline context update"
                )
                for elem in self.find_by_type(WorkPieceElement):
                    cast(WorkPieceElement, elem).update_handle_transforms()

        # Reposition the laser dot after any view change
        self.set_laser_dot_position(
            self._laser_dot_pos_mm[0], self._laser_dot_pos_mm[1]
        )

        return scale_changed

    def on_pan_begin(
        self, gesture: Gtk.GestureDrag, x: float, y: float
    ) -> None:
        self._suppress_ops()
        super().on_pan_begin(gesture, x, y)

    def on_pan_end(self, gesture: Gtk.GestureDrag, x: float, y: float) -> None:
        super().on_pan_end(gesture, x, y)
        self._defer_restore_ops()

    def on_scroll(
        self,
        controller: Gtk.EventControllerScroll,
        dx: float,
        dy: float,
    ) -> None:
        self._suppress_ops()
        super().on_scroll(controller, dx, dy)
        self._defer_restore_ops()

    def set_show_travel_moves(self, show: bool):
        """Sets whether to display travel moves and triggers re-rendering."""
        if self._show_travel_moves != show:
            self._show_travel_moves = show
            # Re-render all ops surfaces on all workpiece views
            for elem in self.find_by_type(WorkPieceElement):
                wp_view = cast(WorkPieceElement, elem)
                wp_view.on_travel_visibility_changed()
            # Update pipeline view context
            self._update_pipeline_view_context()

    def set_click_to_zero_mode(self, active: bool):
        """Sets whether click-to-zero mode is active."""
        self._click_to_zero_mode = active
        if not active:
            self.set_cursor(None)

    def set_test_cut_pick_mode(self, active: bool):
        """
        Sets whether the next click places the test cut. Escape and a
        right-click give up instead.
        """
        self._test_cut_pick_mode = active
        if active:
            # Clicks do not focus the canvas, and Escape needs it.
            self.grab_focus()
        else:
            self.set_cursor(None)

    def _pick_test_cut_spot(self, world_x: float, world_y: float):
        """Send the offset that centers the test square on a point."""
        start = self.job_start_corner()
        if start is None or not self.machine:
            self.test_cut_pick_cancelled.send(self)
            return
        # The square's own start corner, half its size from the center.
        half = TEST_CUT_SIZE_MM / 2
        corner = self.machine.start_corner
        left = corner in (StartCorner.TOP_LEFT, StartCorner.BOTTOM_LEFT)
        top = corner in (StartCorner.TOP_LEFT, StartCorner.TOP_RIGHT)
        x = world_x - half if left else world_x + half
        y = world_y + half if top else world_y - half
        self.test_cut_spot_picked.send(
            self, offset=(x - start[0], y - start[1])
        )

    def _update_pipeline_view_context(self) -> None:
        """
        Updates the view manager context with the current view settings.

        This method collects all the current view context information
        (pixels per mm, show travel moves, theme colors) and calls
        the view_manager's update_render_context method; on a change the
        canvas redraws, and the workpieces it draws ask for their views
        again.
        """
        if not self.editor or not self.editor.view_manager:
            logger.debug(
                "_update_pipeline_view_context: No editor or view_manager"
            )
            return

        ppm_x, ppm_y = self.get_view_scale()

        logger.debug(
            f"_update_pipeline_view_context: ppm=({ppm_x:.2f}, "
            f"{ppm_y:.2f}), show_travel_moves={self._show_travel_moves}"
        )

        if ppm_x <= 1e-9 or ppm_y <= 1e-9:
            logger.debug(
                "_update_pipeline_view_context: Scale too small, skipping"
            )
            return

        theme = get_context().theme
        theme.set_machine(self.machine)
        theme.set_doc(self.doc)
        color_set = theme.color_set
        if color_set is None:
            return

        context = RenderContext(
            pixels_per_mm=(ppm_x, ppm_y),
            show_travel_moves=self._show_travel_moves,
            margin_px=5,
            color_set_dict=color_set.to_dict(),
            laser_color_sets={
                uid: cs.to_dict() for uid, cs in theme.laser_color_sets.items()
            },
            layer_color_sets={
                uid: cs.to_dict() for uid, cs in theme.layer_color_sets.items()
            },
            ops_color_mode=get_context().config.ops_color_mode,
        )
        if self.editor.view_manager.update_render_context(context):
            self.queue_draw()

    def _create_and_add_layer_element(self, layer: "Layer"):
        """Creates a new LayerElement and adds it to the canvas root."""
        logger.debug(f"Adding new LayerElement for '{layer.name}'")
        layer_elem = LayerElement(layer=layer, canvas=self)
        self.root.add(layer_elem)

    def _create_and_add_stock_element(self, stock_item: StockItem):
        """Creates a new StockElement and adds it to the canvas root."""
        logger.debug(f"Adding new StockElement for '{stock_item.name}'")
        stock_elem = StockElement(stock_item=stock_item, canvas=self)
        stock_elem.selectable = stock_elem.visible
        self.root.add(stock_elem)
        child_count = len(self.root.children)
        logger.debug(f"StockElement added, total children: {child_count}")
        # Trigger a redraw to show the new stock element
        self.queue_draw()

    def update_from_doc(self):
        """
        Synchronizes the canvas elements with the document model.

        This method ensures that the layers and their contents (workpieces,
        steps) displayed on the canvas perfectly match the state of the
        document's data model. It also reorders the LayerElements to match
        the Z-order of the layers in the document.
        """
        doc = self.doc

        # --- Step 1: Add and Remove LayerElements ---
        doc_layers_set = set(doc.layers)
        current_elements_on_canvas = {
            elem.data: elem for elem in self.find_by_type(LayerElement)
        }

        # Remove elements for layers that are no longer in the doc
        for layer, elem in current_elements_on_canvas.items():
            if layer not in doc_layers_set:
                elem.remove()

        # Add elements for new layers that are not yet on the canvas
        for layer in doc.layers:
            if layer not in current_elements_on_canvas:
                self._create_and_add_layer_element(layer)

        # --- Step 1.5: Add and Remove StockElements ---
        doc_stock_items_set = set(doc.stock_items)
        current_stock_elements_on_canvas = {
            elem.data: elem for elem in self.find_by_type(StockElement)
        }

        # Remove elements for stock items that are no longer in the doc
        for stock_item, elem in current_stock_elements_on_canvas.items():
            if stock_item not in doc_stock_items_set:
                elem.remove()

        # Add elements for new stock items that are not yet on the canvas
        for stock_item in doc.stock_items:
            if stock_item not in current_stock_elements_on_canvas:
                self._create_and_add_stock_element(stock_item)

        # --- Step 2: Reorder LayerElements for Z-stacking ---
        # The first layer in the list is at the bottom (drawn first).
        # The last layer is at the top (drawn last).
        layer_order_map = {layer: i for i, layer in enumerate(doc.layers)}

        def sort_key(element: CanvasElement):
            """
            Sort key for root's children. WCS origin at bottom, then stock,
            then layers and laser dot on top.
            """
            if isinstance(element, DotElement):
                return float("inf") - 1
            if isinstance(element, LayerElement):
                # LayerElements are ordered according to the doc.layers list.
                # Add a large offset to ensure all layers are above stock
                layer_order = layer_order_map.get(
                    element.data, len(layer_order_map)
                )
                return layer_order + 1000
            if isinstance(element, StockElement):
                # Stock elements are below all layers.
                return 10
            if isinstance(element, WorkOriginElement):
                # WCS origin is at the very bottom.
                return -2
            if isinstance(element, AxisExtentFrameElement):
                # Extent frame is below everything else except the origin.
                return -1.5
            if isinstance(element, NogoZoneElement):
                return -1.4
            # Other elements are below stock and layers.
            return -1

        self.root.children.sort(key=sort_key)

        self._update_extent_frame()
        self.queue_draw()

    def remove_all(self):
        # Clear all children except the fixed ones
        children_to_remove = [
            c
            for c in self.root.children
            if not isinstance(
                c,
                (
                    DotElement,
                    NogoZoneElement,
                    WorkOriginElement,
                    AxisExtentFrameElement,
                ),
            )
        ]
        for child in children_to_remove:
            child.remove()
        self.queue_draw()

    def find_by_type(self, thetype):
        """
        Search recursively through the root's children
        """
        return self.root.find_by_type(thetype)

    def are_workpieces_visible(self) -> bool:
        """Returns True if the workpiece base images should be visible."""
        return self._workpieces_visible

    def set_workpieces_visible(self, visible=True):
        """
        Sets the visibility of the base image for all workpieces. Ops overlays
        remain visible.
        """
        self._workpieces_visible = visible
        # Find the WorkPieceElements and toggle their base image
        for wp_elem in self.find_by_type(WorkPieceElement):
            cast(WorkPieceElement, wp_elem).set_base_image_visible(visible)
        self.queue_draw()

    def set_show_nogo_zones(self, visible: bool):
        self._nogo_zones_visible = visible
        for elem in self._nogo_zone_elements.values():
            elem.set_visible(visible and elem.data.enabled)
        self.queue_draw()

    @property
    def _machine_view(self) -> MachinePanel:
        """Display-facing projection of the current machine's coordinate
        space. Callers must ensure ``self.machine`` is set."""
        assert self.machine
        return MachinePanel(self.machine)

    def _drag_bounds(self) -> "Rect | None":
        """The bed: a drag keeps what it moves, resizes or rotates on it."""
        return bed_rect(self.machine) if self.machine else None

    def _on_machine_changed(self, machine: Machine | None):
        """
        Handles incremental updates from the currently-assigned machine model.
        """
        logger.debug(
            "Machine changed signal received: "
            f"machine={machine.name if machine else 'None'}"
        )
        if not machine:
            return

        extent_w, extent_h = machine.axis_extents
        extent_changed = (extent_w, extent_h) != self._tracked_axis_extents
        view = self._machine_view
        y_axis_changed = view.y_axis_down != self._axis_renderer.y_axis_down
        x_axis_changed = view.x_axis_right != self._axis_renderer.x_axis_right
        x_reverse_changed = (
            view.x_axis_negative != self._axis_renderer.x_axis_negative
        )
        y_reverse_changed = (
            view.y_axis_negative != self._axis_renderer.y_axis_negative
        )

        logger.debug(
            f"_on_machine_changed: extent_changed={extent_changed}, "
            f"extents=({extent_w}, {extent_h}), "
            f"tracked={self._tracked_axis_extents}, "
            f"margins={machine.work_margins}"
        )

        if (
            extent_changed
            or x_axis_changed
            or y_axis_changed
            or x_reverse_changed
            or y_reverse_changed
        ):
            self.reset_view()
        else:
            self._update_extent_frame()
            self._sync_nogo_zone_elements()
            self._on_wcs_updated(machine)
            self._update_pipeline_view_context()
        self._update_start_corner_element()

    def _update_start_corner_element(self, sender=None, **kwargs):
        """
        Put the start-corner overlay on the job's bounding box: the head
        marker on the selected corner, the tick toward the opposite one.
        It shows only when the corner changes or its selector is
        hovered.
        """
        workpieces: list[DocItem] = (
            list(self.doc.all_workpieces) if self.doc else []
        )
        if not self.machine or not workpieces:
            self._start_corner_element.clear_job()
            self.queue_draw()
            return
        min_x, min_y, max_x, max_y = TransformCmd.group_bbox_world(workpieces)
        corner = self.machine.start_corner
        self._start_corner_element.set_job(
            (min_x, min_y, max_x - min_x, max_y - min_y), corner
        )
        if (
            self._start_corner_seen is not None
            and self._start_corner_seen != corner
        ):
            self._start_corner_element.flash()
        self._start_corner_seen = corner
        self.queue_draw()

    def set_start_corner_hovered(self, hovered: bool):
        """Show the start-corner overlay while its selector is hovered."""
        self._start_corner_element.set_hovered(hovered)

    def job_start_corner(self) -> tuple[float, float] | None:
        """
        The world point the start-corner overlay marks as the head's
        place when the job starts; None with no job.
        """
        element = self._start_corner_element
        if not element.has_job:
            return None
        x, y, _, _ = element.rect()
        (hx, hy), _ = element.head_and_opposite()
        return x + hx, y + hy

    def show_test_cut_marker(self, offset: tuple[float, float]):
        """
        Show the test square where MachineCmd.run_test_cut cuts it for
        this offset: its start corner that far from the job's.
        """
        start = self.job_start_corner()
        if start is None or not self.machine:
            self.hide_test_cut_marker()
            return
        point = (start[0] + offset[0], start[1] + offset[1])
        self._test_cut_marker.set_square(
            square_from_corner(
                point, self.machine.start_corner, TEST_CUT_SIZE_MM
            )
        )
        self._test_cut_marker.set_visible(True)
        self.queue_draw()

    def hide_test_cut_marker(self):
        """Hide the test square."""
        self._test_cut_marker.set_visible(False)
        self.queue_draw()

    def set_job_preview(self, model: "JobPreviewModel"):
        """Show a job preview, from its start."""
        self._job_preview_element.set_model(model)

    def set_job_preview_time(self, t: float):
        """Draw the job preview as it is t seconds after Start."""
        self._job_preview_element.set_time(t)

    def clear_job_preview(self):
        self._job_preview_element.set_model(None)

    def reset_view(self):
        """
        Resets the view to fit the given machine's properties.
        """
        if not self.machine:
            self._tracked_axis_extents = (100, 100)
            self.set_size(100.0, 100.0)
            self._axis_renderer.set_width_mm(100.0)
            self._axis_renderer.set_height_mm(100.0)
            self._axis_renderer.set_margins_mm(0.0, 0.0, 0.0, 0.0)
            self._axis_renderer.set_x_axis_right(False)
            self._axis_renderer.set_y_axis_down(False)
            self._axis_renderer.set_x_axis_negative(False)
            self._axis_renderer.set_y_axis_negative(False)
            super().reset_view()
            self.aspect_ratio_changed.send(self, ratio=1.0)
            return

        # Canvas shows full machine bed
        width_mm, height_mm = self.machine.axis_extents

        view = self._machine_view
        logger.debug(
            f"Resetting view for machine '{self.machine.name}' "
            f"with axis_extents=({width_mm}, {height_mm}), "
            f"x_right={view.x_axis_right}, "
            f"y_down={view.y_axis_down}, "
            f"x_negative={view.x_axis_negative}, "
            f"y_negative={view.y_axis_negative}"
        )
        self._tracked_axis_extents = self.machine.axis_extents
        self.set_size(float(width_mm), float(height_mm))
        ml, mt, mr, mb = self.machine.work_margins
        self._axis_renderer.set_width_mm(float(width_mm))
        self._axis_renderer.set_height_mm(float(height_mm))
        self._axis_renderer.set_margins_mm(
            float(ml), float(mt), float(mr), float(mb)
        )
        self._axis_renderer.set_x_axis_right(view.x_axis_right)
        self._axis_renderer.set_y_axis_down(view.y_axis_down)
        self._axis_renderer.set_x_axis_negative(view.x_axis_negative)
        self._axis_renderer.set_y_axis_negative(view.y_axis_negative)

        self._work_origin_element.set_axis_direction(
            view.x_axis_right, view.y_axis_down
        )

        self._update_extent_frame()

        super().reset_view()

        if self.doc.active_layer.rotary_enabled and self.machine:
            self._center_on_rotary_axis()

        new_ratio = width_mm / height_mm if height_mm > 0 else 1.0
        self.aspect_ratio_changed.send(self, ratio=new_ratio)
        self._sync_nogo_zone_elements()
        self._on_wcs_updated(self.machine)
        self._update_pipeline_view_context()

    def _update_extent_frame(self):
        """
        Updates the machine extent frame and workarea background.

        In flat mode, the workarea background shows the usable area
        within the machine bed (margins excluded). In rotary mode,
        the workarea background represents the unrolled cylinder
        surface, centered vertically on the WCS origin.
        """
        if not self.machine:
            self._extent_frame_element.set_visible(False)
            self._workarea_bg_element.set_visible(False)
            return

        active_layer = self.doc.active_layer

        if active_layer.rotary_enabled:
            self._update_extent_frame_rotary()
        else:
            self._update_extent_frame_flat()

        self.queue_draw()

    def _update_extent_frame_flat(self):
        """Updates extent frame and workarea for flat (non-rotary) mode."""
        assert self.machine
        panel = self.machine.panel
        extent_w, extent_h = panel.extents
        ml, mt, mr, mb = panel.margins
        workarea_w, workarea_h = panel.workarea_size

        logger.debug(
            f"_update_extent_frame_flat: extents=({extent_w}, "
            f"{extent_h}), margins=({ml}, {mt}, {mr}, {mb})"
        )

        self._axis_renderer.set_x_axis_y_override(None)

        if (extent_w, extent_h) != (self.width_mm, self.height_mm):
            self.set_size(float(extent_w), float(extent_h))
        self._axis_renderer.set_margins_mm(
            float(ml), float(mt), float(mr), float(mb)
        )

        self._extent_frame_element.set_size(float(extent_w), float(extent_h))
        self._extent_frame_element.set_pos(0.0, 0.0)
        self._extent_frame_element.set_visible(True)

        self._workarea_bg_element.set_size(
            float(workarea_w), float(workarea_h)
        )
        self._workarea_bg_element.set_pos(float(ml), float(mb))
        self._workarea_bg_element.set_visible(True)

    def _update_extent_frame_rotary(self):
        """Updates extent frame and workarea for rotary mode."""
        assert self.machine
        active_layer = self.doc.active_layer
        diameter = active_layer.rotary_diameter
        circumference = math.pi * diameter
        half_circ = circumference / 2.0

        origin_x, origin_y = self._machine_coords_to_canvas(0.0, 0.0)

        bed_width = self.machine.axis_extents[0]
        max_length = bed_width
        default_rm = self.machine.get_default_rotary_module()
        if default_rm:
            max_length = min(max_length, default_rm.max_workpiece_length)

        if self._machine_view.x_axis_right:
            width = min(origin_x, max_length)
            x = origin_x - width
        else:
            x = origin_x
            width = min(bed_width - origin_x, max_length)

        y = origin_y - half_circ
        height = circumference

        if width < 0:
            width = 0.0
        if height < 0:
            height = 0.0

        logger.debug(
            f"_update_extent_frame_rotary: diameter={diameter}, "
            f"circ={circumference:.2f}, pos=({x:.2f}, {y:.2f}), "
            f"size=({width:.2f}, {height:.2f})"
        )

        self._axis_renderer.set_x_axis_y_override(origin_y)

        margin_right = self.width_mm - x - width
        margin_top = self.height_mm - y - height
        self._axis_renderer.set_margins_mm(x, margin_top, margin_right, y)

        self._extent_frame_element.set_size(width, height)
        self._extent_frame_element.set_pos(x, y)
        self._extent_frame_element.set_visible(width > 0)

        self._workarea_bg_element.set_size(width, height)
        self._workarea_bg_element.set_pos(x, y)
        self._workarea_bg_element.set_visible(width > 0)

    def _center_on_rotary_axis(self):
        """Adjusts pan to vertically center the view on the cylinder X axis."""
        assert self.machine
        _, origin_y = self._machine_coords_to_canvas(0.0, 0.0)
        self.set_pan(self.pan_x_mm, origin_y - self.height_mm / 2.0)

    def _sync_nogo_zone_elements(self):
        if not self.machine:
            for elem in self._nogo_zone_elements.values():
                elem.remove()
            self._nogo_zone_elements.clear()
            return

        current_uids = set(self.machine.nogo_zones.keys())
        existing_uids = set(self._nogo_zone_elements.keys())

        for uid in existing_uids - current_uids:
            self._nogo_zone_elements.pop(uid).remove()

        for uid, zone in self.machine.nogo_zones.items():
            if uid in self._nogo_zone_elements:
                elem = self._nogo_zone_elements[uid]
                elem._update_from_zone()
                elem.set_visible(self._nogo_zones_visible and zone.enabled)
            else:
                elem = NogoZoneElement(zone)
                self._nogo_zone_elements[uid] = elem
                self.root.add(elem)

        self.queue_draw()

    def _on_aspect_ratio_changed(self, sender, **kwargs) -> None:
        """
        Handler for aspect ratio changes (zoom level changes).

        When the zoom level changes, the view context (pixels per mm)
        changes, so we need to update the pipeline view context to trigger
        re-rendering of all cached workpiece views.
        """
        self._update_pipeline_view_context()

    def on_key_pressed(
        self,
        controller: Gtk.EventControllerKey,
        keyval: int,
        keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        """Handles key press events for the work surface."""
        self.finish_selection()
        if self._test_cut_pick_mode and keyval == Gdk.KEY_Escape:
            self.test_cut_pick_cancelled.send(self)
            return True

        # Let the base WorldSurface class handle generic keys (e.g., '1')
        if super().on_key_pressed(controller, keyval, keycode, state):
            return True

        # Escape leaves the group edited inside, selecting all of it.
        if keyval == Gdk.KEY_Escape and self._editing_group is not None:
            items = self.doc.item_groups.items_of(self._editing_group)
            self.leave_group_edit()
            self.select_items(items)
            return True

        is_primary = is_primary_modifier(state)
        is_shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        # Inside a group, what moves moves alone.
        propagate = self._editing_group is None

        # Handle moving workpiece to another layer
        if is_primary and (
            keyval == Gdk.KEY_Page_Up or keyval == Gdk.KEY_Page_Down
        ):
            direction = -1 if keyval == Gdk.KEY_Page_Up else 1
            self.editor.layer.move_selected_to_adjacent_layer(
                self, direction, propagate
            )
            return True

        # Handle clipboard and duplication
        if is_primary:
            selected_items = [e.data for e in self.get_selected_elements()]
            if keyval == Gdk.KEY_x:
                if selected_items:
                    self.cut_requested.send(self, items=selected_items)
                    return True
            elif keyval == Gdk.KEY_c:
                if selected_items:
                    self.copy_requested.send(self, items=selected_items)
                    return True
            elif keyval == Gdk.KEY_v:
                self.paste_requested.send(self)
                return True
            elif keyval == Gdk.KEY_d:
                if selected_items:
                    self.duplicate_requested.send(self, items=selected_items)
                    return True
            elif keyval == Gdk.KEY_a:
                self.select_all()
                return True

        move_amount_mm = 1.0
        if is_shift:
            move_amount_mm *= 10
        elif is_primary:
            move_amount_mm *= 0.1

        move_x, move_y = 0.0, 0.0
        if keyval == Gdk.KEY_Up:
            move_y = move_amount_mm
        elif keyval == Gdk.KEY_Down:
            move_y = -move_amount_mm
        elif keyval == Gdk.KEY_Left:
            move_x = -move_amount_mm
        elif keyval == Gdk.KEY_Right:
            move_x = move_amount_mm

        if move_x != 0 or move_y != 0:
            selected_items = [
                e.data
                for e in self.get_selected_elements()
                if isinstance(e.data, DocItem)
            ]
            if not selected_items:
                return True  # Consume event but do nothing

            if not is_primary and not state & SNAP_OVERRIDE_MASK:
                move_x, move_y = self.snap_nudge(move_x, move_y)
            self.transform_initiated.send(self)
            self.editor.transform.nudge_items(
                selected_items, move_x, move_y, propagate
            )
            return True

        return False

    def get_active_workpiece(self) -> WorkPiece | None:
        active_elem = self.get_active_element()
        if active_elem and isinstance(active_elem.data, WorkPiece):
            return active_elem.data
        return None

    def get_selected_workpieces(self) -> list[WorkPiece]:
        all_wps = []
        for elem in self.get_selected_elements():
            # Check for the element's direct data
            if isinstance(elem.data, WorkPiece):
                all_wps.append(elem.data)
            # If it's a group, get all descendant workpieces from the model
            elif isinstance(elem.data, Group):
                all_wps.extend(elem.data.get_descendants(WorkPiece))
        # Return a unique list
        return list(dict.fromkeys(all_wps))

    def get_selection_bounds(
        self,
    ) -> tuple[float, float, float, float] | None:
        """
        Get the bounding box of selected items or workarea bounds.

        Returns:
            A tuple (min_x, min_y, max_x, max_y) in world coordinates,
            or None if there is no machine configured.
        """
        selected_elements = self.get_selected_elements()

        if selected_elements:
            workpieces = []
            for elem in selected_elements:
                if isinstance(elem.data, WorkPiece):
                    workpieces.append(elem.data)
                elif isinstance(elem.data, Group):
                    workpieces.extend(elem.data.get_descendants(WorkPiece))

            bboxes = []
            for wp in workpieces:
                bbox = wp.get_geometry_world_bbox()
                if bbox is not None:
                    bboxes.append(bbox)

            if bboxes:
                min_x = min(b[0] for b in bboxes)
                min_y = min(b[1] for b in bboxes)
                max_x = max(b[2] for b in bboxes)
                max_y = max(b[3] for b in bboxes)
                return (min_x, min_y, max_x, max_y)

        machine = get_context().machine
        if not machine:
            return None

        wx, wy, w, h = machine.panel.get_workarea_world_rect()
        return (wx, wy, wx + w, wy + h)

    def get_selected_items(self) -> Sequence[DocItem]:
        return [
            elem.data
            for elem in self.get_selected_elements()
            if isinstance(elem.data, DocItem)
        ]

    def get_selected_top_level_items(self) -> list[DocItem]:
        """
        Returns a list of the highest-level selected DocItems.

        This follows a simple, robust algorithm:
        1. For each selected item, find its highest selected ancestor.
        2. Collect these ancestors.
        3. Return the unique list of ancestors.

        This correctly handles all cases, including selecting items inside a
        group. If two workpieces inside a group are selected (and not the
        group itself), this method will correctly return just those two
        workpieces. The business logic for what to do with them belongs
        in the calling code.
        """
        selected_elements = self.get_selected_elements()
        if not selected_elements:
            return []

        # Create a set of the data models for efficient lookup.
        selected_item_data = {
            elem.data
            for elem in selected_elements
            if isinstance(elem.data, DocItem)
        }
        if not selected_item_data:
            return []

        top_level_ancestors = []
        for item in selected_item_data:
            # For each item, walk up its hierarchy to find the highest
            # ancestor that is ALSO in the selection set.
            current = item
            highest_selected_ancestor = item
            while current.parent:
                if current.parent in selected_item_data:
                    highest_selected_ancestor = current.parent
                current = current.parent
            top_level_ancestors.append(highest_selected_ancestor)

        # Return a unique list, preserving order.
        return list(dict.fromkeys(top_level_ancestors))

    def select_all(self):
        """
        Selects all workpieces on all layers.
        In edit mode, selects all segments instead.
        """
        if self.edit_context and self.edit_context.handle_edit_select_all():
            return
        self.finish_elements()
        self.leave_group_edit()
        for elem in self.root.get_all_children_recursive():
            if isinstance(elem.data, DocItem) and elem.selectable:
                elem.selected = True

        self._finalize_selection_state()

    def select_items(self, items_to_select: Sequence[DocItem]):
        """
        Clears the current selection and selects the canvas elements
        corresponding to the given list of DocItem objects, each with
        its unit (see _selection_units). An item outside the edited
        group leaves edit-in-group mode first.
        """
        if self._editing_group is not None and not all(
            self._in_edited_group(item) for item in items_to_select
        ):
            self.leave_group_edit()
        self.unselect_all()
        uids_to_select = {item.uid for item in items_to_select}

        chosen = {
            elem
            for elem in self.root.get_all_children_recursive()
            if (
                isinstance(elem.data, DocItem)
                and elem.data.uid in uids_to_select
                and elem.selectable
            )
        }
        for elem in self._selection_units(chosen):
            elem.selected = True

        if idle_scheduler.pending(CANVAS_TAG):
            # Some elements are still being made: each is selected as it
            # comes, and the selection is reported once they all are.
            self._pending_selection = uids_to_select
            return
        self._finalize_selection_state()

    def unselect_all(self):
        """Deselects everything, also what was to be selected later."""
        self._pending_selection = None
        super().unselect_all()

    def adopt_pending_selection(self, elem: CanvasElement):
        """
        A layer made elem in an idle slice: it and its children are
        selected if select_items asked for their items meanwhile.
        """
        uids = self._pending_selection
        if not uids:
            return
        for e in (elem, *elem.get_all_children_recursive()):
            if (
                e.selectable
                and isinstance(e.data, DocItem)
                and e.data.uid in uids
            ):
                e.selected = True

    def layer_commit_ended(self, layer_elem: LayerElement):
        """
        A layer has made all its elements (or stopped): once no layer
        is making any, the selection asked for meanwhile is complete.
        """
        if self._pending_selection is None:
            return
        if idle_scheduler.pending(CANVAS_TAG, ignore=layer_elem):
            return
        self._apply_pending_selection()

    def _apply_pending_selection(self):
        self._pending_selection = None
        selected = set(self.get_selected_elements())
        for elem in self._selection_units(selected):
            elem.selected = True
        self._finalize_selection_state()

    def finish_elements(self):
        """
        Makes every element still to be made, now: for what needs them
        all (a hit test, select all). Then the selection is complete.
        """
        idle_scheduler.flush(CANVAS_TAG)
        if self._pending_selection is not None:
            self._apply_pending_selection()

    def finish_selection(self):
        """
        Completes a selection still waiting for its elements, now: for
        a user action on the selection (a key, a menu action).
        """
        if self._pending_selection is not None:
            self.finish_elements()

    def queue_draw(self):
        """
        Redraws the canvas. Inside coalesced_draws the redraws asked for
        are served by one coalesced draw at its end.
        """
        if self._draws_coalesced:
            self._draw_wanted = True
            return
        super().queue_draw()

    @contextmanager
    def coalesced_draws(self) -> Iterator[None]:
        """
        For a layer's idle slice that adds elements: every frame draws
        all elements, so the slice's redraws (one per element added)
        are one coalesced draw, like background results.
        """
        self._draws_coalesced += 1
        try:
            yield
        finally:
            self._draws_coalesced -= 1
            if not self._draws_coalesced and self._draw_wanted:
                self._draw_wanted = False
                self.queue_draw_coalesced()

    @property
    def editing_group(self) -> ItemGroup | None:
        """The group edited inside; None outside edit-in-group mode."""
        return self._editing_group

    def enter_group_edit(self, group: ItemGroup):
        """
        Enters edit-in-group mode for group, with nothing selected: a
        click selects one of its items, or a group in it, without the
        rest, and what moves then moves alone.
        """
        self._editing_group = group
        self.root.unselect_all()
        self._finalize_selection_state()

    def leave_group_edit(self):
        """
        Leaves edit-in-group mode; what is selected is selected again
        with its whole unit.
        """
        if self._editing_group is None:
            return
        self._editing_group = None
        self.select_items(self.get_selected_items())

    def _check_group_edit(self):
        """
        Leaves edit-in-group mode once its group is gone from the
        document or none of its items is on a visible layer.
        """
        group = self._editing_group
        if group is None:
            return
        groups = self.doc.item_groups
        if groups.get(group.uid) is not group or not any(
            isinstance(item.parent, Layer) and item.parent.visible
            for item in groups.items_of(group)
        ):
            self.leave_group_edit()

    def _unit_of(self, item: DocItem) -> DocItem | ItemGroup:
        """
        What selecting item selects: the outermost group it is in or,
        in edit-in-group mode, the one it is in one level below the
        edited group; the item itself when it is in neither.
        """
        groups = self.doc.item_groups
        unit: DocItem | ItemGroup = item
        parent = groups.parent_of(item.uid)
        while parent is not None and parent is not self._editing_group:
            unit = parent
            parent = groups.parent_of(parent.uid)
        return unit

    def _in_edited_group(self, item: DocItem) -> bool:
        """Whether item is in the edited group, at any depth."""
        groups = self.doc.item_groups
        return (
            self._editing_group is not None
            and groups.parent_of(self._unit_of(item).uid)
            is self._editing_group
        )

    def _selection_units(
        self, elements: set[CanvasElement]
    ) -> set[CanvasElement]:
        """
        The elements with the rest of their units (see _unit_of): every
        selectable element, so on a visible layer, of the same unit.
        """
        units = {
            self._unit_of(elem.data)
            for elem in elements
            if isinstance(elem.data, DocItem)
        }
        if not any(isinstance(unit, ItemGroup) for unit in units):
            return elements
        return elements | {
            elem
            for elem in self.root.get_all_children_recursive()
            if elem.selectable
            and isinstance(elem.data, DocItem)
            and self._unit_of(elem.data) in units
        }

    def _render_overlays(self, ctx: cairo.Context):
        """
        In edit-in-group mode, first draws the edited group's box, around
        its items on visible layers, as a dashed frame.
        """
        if self._editing_group is not None:
            uids = {
                item.uid
                for item in self.doc.item_groups.items_of(self._editing_group)
            }
            members = [
                elem
                for elem in self.root.get_all_children_recursive()
                if elem.selectable
                and isinstance(elem.data, DocItem)
                and elem.data.uid in uids
            ]
            if members:
                box = MultiSelectionGroup(members, self)
                render_selection_frame(
                    ctx,
                    box,
                    self.view_transform @ Matrix.translation(box.x, box.y),
                )
        super()._render_overlays(ctx)
