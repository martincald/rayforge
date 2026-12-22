import asyncio
import logging
import time
from collections.abc import Callable, Coroutine
from concurrent.futures import Future
from functools import partial
from gettext import gettext as _
from pathlib import Path

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk
from raygeo.ops.axis import Axis

from .. import __version__, const
from .. import config as app_config
from ..addon_mgr.update_cmd import UpdateCommand
from ..context import get_context
from ..core.asset_registry import asset_type_registry
from ..core.group import Group
from ..core.item import DocItem
from ..core.item_group import ItemGroup
from ..core.registration import call_registration_hooks
from ..core.undo import Command, HistoryManager
from ..core.workpiece import WorkPiece
from ..doceditor.editor import DocEditor
from ..doceditor.job_history import JobHistory
from ..machine.cmd import (
    MachineCmd,
    default_test_cut_offset,
    snapshot_for_test_cut,
)
from ..machine.driver.driver import DeviceState, DeviceStatus
from ..machine.driver.dummy import NoDeviceDriver
from ..machine.models.machine import Machine
from ..machine.sanity import CheckMode, SanityChecker
from ..machine.transport import TransportStatus
from ..pipeline.artifact import JobArtifact
from ..pipeline.artifact.handle import BaseArtifactHandle
from ..pipeline.encoder import MachineCodeOpMap
from ..pipeline.job_preview import JobPreviewModel
from ..pipeline.pipeline import NoVisibleStepsError
from ..shared.tasker import task_mgr
from ..shared.util.idle_scheduler import idle_scheduler
from ..shared.util.memory import release_document
from ..shared.util.time_format import format_hours_to_hm
from . import window_geometry
from .about import AboutDialog
from .action_registry import action_registry
from .actions import (
    SHORTCUTS,
    ActionManager,
    action_extension_registry,
)
from .canvas import CanvasElement
from .canvas2d.drag_drop_cmd import DragDropCmd
from .canvas2d.elements.stock import StockElement
from .canvas2d.surface import WorkSurface
from .debug_log_dialog import DebugLogDialog
from .doceditor import file_dialogs
from .doceditor.bottom_panel import BottomPanel
from .doceditor.import_handler import (
    ask_scale_to_fit,
    start_interactive_import,
)
from .doceditor.item_properties import DocItemPropertiesWidget
from .doceditor.layout_progress import LayoutProgress
from .doceditor.missing_features_dialog import MissingFeaturesDialog
from .doceditor.property_providers import register_builtin_providers
from .doceditor.workflow_view import WorkflowView
from .getting_started import (
    GettingStartedWindow,
    should_show_getting_started,
)
from .haptics import haptics
from .layout import (
    OVERLAY_PANEL_HEIGHT_FRACTION,
    OVERLAY_PANEL_WIDTH,
    PREVIEW_ROW,
    SPACE_CONTROL,
    SPACE_GROUP,
    stylesheet,
)
from .machine.job_history_dialog import JobHistoryWindow
from .machine.job_history_recorder import JobHistoryRecorder
from .machine.reconnect_banner import ReconnectBanner
from .machine.settings_dialog import MachineSettingsDialog
from .machine.start_position_dialog import request_start
from .machine.testcut_dialog import TestCutDialog
from .main_menu import MainMenu
from .project_cmd import ProjectCmd
from .settings.settings_dialog import SettingsWindow
from .shared.gtk import get_active_monitor
from .shared.progress_bar import ProgressBar
from .shared.sanity_check_dialog import SanityCheckDialog
from .shared.time_estimate_overlay import TimeEstimateOverlay
from .shared.toast import show_toast
from .shared.visibility_overlay import VisibilityOverlay
from .theme import install as install_theme
from .toolbar import MainToolbar
from .tour.content import FIRST_CUT, TOURS
from .tour.dialog import ToursWindow
from .tour.runner import TourRunner

logger = logging.getLogger(__name__)

# Canvas width, in px, at and below which the right sidebar collapses:
# the sidebar would leave the canvas barely two thirds. Not
# sp: libadwaita scales sp by dpi/96, which is 0.75 on macOS.
_NARROW_WIDTH = 1100

# Seconds a slice of the job preview's build may hold the main thread:
# a third of a frame at 60 Hz.
_JOB_PREVIEW_SLICE = 0.005


css = stylesheet("""
/* A transparent column; each card in it is its own .sc-overlay. Its
   left margin is right_pane_box's, inside the scroller. */
.right-panel-overlay {
    background-color: transparent;
    margin: $space_control $space_group $space_group 0;
}

/* The floating panels take the dock's density: a row is one compact
   row, title and caption included, and a glyph is one glyph. */
.right-panel-overlay list > row {
    min-height: $compact_row;
    padding: 0;
}

.right-panel-overlay list > row > box.header {
    min-height: $compact_row;
    margin-left: $compact_space_group;
    margin-right: $compact_space_group;
    border-spacing: $compact_space_control;
}

.right-panel-overlay list > row > box.header > box.title {
    margin-top: 0;
    margin-bottom: 0;
    border-spacing: 0;
}

.right-panel-overlay list > row > box.header > box.title > .subtitle {
    font-size: $caption_font;
}

.right-panel-overlay list > row > box.header > .suffixes {
    border-spacing: $compact_space_control;
}

.right-panel-overlay image {
    -gtk-icon-size: $icon_glyph;
}

.status-message-overlay {
    padding: $space_tight $space_group;
}

.in-header-menubar {
    margin-left: $space_control;
    box-shadow: none;
}

.in-header-menubar item {
    padding: $space_control $space_group $space_control $space_group;
}

.menu separator {
    border-top: $hairline solid @borders;
    margin-top: $space_tight;
    margin-bottom: $space_tight;
}

.warning-label {
    color: @warning_color;
    font-weight: bold;
}

dropdown.machine-dropdown button {
    padding-top: $space_tight;
    padding-bottom: $space_tight;
}
""")


class CappedWidthBox(Gtk.Box):
    """A Gtk.Box whose natural width is capped to a maximum value."""

    def __init__(self, max_natural_width: int, **kwargs):
        super().__init__(**kwargs)
        self._max_natural_width = max_natural_width

    def do_measure(self, orientation, for_size):
        minimum, natural, min_baseline, nat_baseline = super().do_measure(
            orientation, for_size
        )
        if orientation == Gtk.Orientation.HORIZONTAL:
            minimum = min(minimum, self._max_natural_width)
            natural = min(natural, self._max_natural_width)
        return minimum, natural, min_baseline, nat_baseline


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.set_title(const.APP_NAME)
        self._current_machine: Machine | None = None  # For signal handling
        self._saved_bottom_panel_visible = False
        self._old_doc = None  # Track previous document for signal reconnection
        self._getting_started: GettingStartedWindow | None = None

        # Track active toasts so they can be cleared programmatically
        self._active_toasts: list[Adw.Toast] = []

        # The main content box sits in the tour's overlay: a guided
        # tour dims the whole box but its target.
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.tour_overlay = Gtk.Overlay()
        self.tour_overlay.set_child(vbox)
        self.set_content(self.tour_overlay)
        # The guided tour playing over the window, if one is.
        self.tour: TourRunner | None = None

        # Create the central document editor. This now owns the Doc and
        # Pipeline.
        context = get_context()
        self.doc_editor = DocEditor(task_mgr, context)
        self.doc_editor.file.oversize_policy = partial(ask_scale_to_fit, self)
        context.addon_mgr.addon_state_changed.connect(
            self._on_addon_state_changed
        )
        self.machine_cmd = MachineCmd(self.doc_editor)
        self.machine_cmd.job_started.connect(self._on_job_started)
        self.machine_cmd.job_state_changed.connect(
            self._on_job_state_changed
        )
        # Where the test cut goes, once picked: kept for the session.
        self._test_cut_offset: tuple[float, float] | None = None

        # Instantiate and connect the UpdateCommand's notification signal
        self.update_cmd = UpdateCommand(task_mgr, context)
        self.update_cmd.notification_requested.connect(
            self._on_editor_notification
        )

        # Instantiate UI-specific command handlers
        self.project_cmd = ProjectCmd(self, self.doc_editor)

        self._restore_geometry()

        # HeaderBar with left-aligned menu and centered title
        self.header_bar = Adw.HeaderBar()
        vbox.append(self.header_bar)

        # Create the menu model and the popover menubar
        self.menu_model = MainMenu()
        self.menubar = Gtk.PopoverMenuBar.new_from_model(self.menu_model)
        self.menubar.add_css_class("in-header-menubar")
        self.header_bar.pack_start(self.menubar)

        # Set up Recent Files manager
        self.recent_manager = Gtk.RecentManager.get_default()
        self.recent_manager.connect(
            "changed", self.project_cmd.update_recent_files_menu
        )
        self.project_cmd.update_recent_files_menu()

        # Create and set the centered title widget
        window_title = Adw.WindowTitle(
            title=self.get_title() or "", subtitle=__version__ or ""
        )
        window_title.set_tooltip_text(
            _("{app_name}, made by {author}. Press F1 for About.").format(
                app_name=const.APP_NAME, author=const.AUTHOR
            )
        )
        self.header_bar.set_title_widget(window_title)

        # Create a vertical paned for main content and bottom control panel
        self.vertical_paned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL)
        self.vertical_paned.set_resize_start_child(True)
        self.vertical_paned.set_resize_end_child(False)
        self.vertical_paned.set_shrink_start_child(False)
        self.vertical_paned.set_shrink_end_child(False)

        # Under the header bar while the laser's connection is retried.
        self.reconnect_banner = ReconnectBanner()
        vbox.append(self.reconnect_banner.banner)
        vbox.append(self.vertical_paned)

        # Create a stack for switching between main view and addon pages
        self.main_stack = Gtk.Stack()
        self.main_stack.set_vexpand(True)
        self.main_stack.set_transition_type(
            Gtk.StackTransitionType.SLIDE_UP_DOWN
        )
        # What the app is working on, at the bottom of this part too: at
        # the bottom of the window it lay on the head's position.
        self._status_message_label = Gtk.Label(
            halign=Gtk.Align.START,
            valign=Gtk.Align.END,
            margin_start=SPACE_GROUP,
            margin_bottom=SPACE_GROUP,
            can_target=False,
            visible=False,
        )
        self._status_message_label.add_css_class("status-message-overlay")
        self._status_message_label.add_css_class("sc-overlay")
        self._status_overlay = Gtk.Overlay(child=self.main_stack)
        self._status_overlay.add_overlay(self._status_message_label)
        # Toasts show at the bottom of this part, over the canvas: over
        # the whole window they lay on the machine's controls.
        self.toast_overlay = Adw.ToastOverlay(child=self._status_overlay)
        self.vertical_paned.set_start_child(self.toast_overlay)

        # Create a container for the main UI
        main_ui_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.main_stack.add_named(main_ui_box, "main")

        # Create and add the main toolbar.
        self.toolbar = MainToolbar()
        self._connect_toolbar_signals()
        main_ui_box.append(self.toolbar)
        # A running Auto Layout's progress and Cancel, at the toolbar's
        # end.
        self.layout_progress = LayoutProgress(task_mgr)
        self.toolbar.append(self.layout_progress)

        # Create an overlay so the right panel can float above the canvas.
        self._canvas_overlay = Gtk.Overlay()
        # The canvas area measures its own width for the narrow
        # breakpoint below. A window-level breakpoint would drop the
        # window's minimum size to libadwaita's 360x200 and let the
        # dock clip under it.
        self._canvas_bin = Adw.BreakpointBin(child=self._canvas_overlay)
        self._canvas_bin.set_size_request(1, 1)
        self._canvas_bin.set_vexpand(True)
        main_ui_box.append(self._canvas_bin)

        # Apply styles
        display = Gdk.Display.get_default()
        if display:
            provider = Gtk.CssProvider()
            provider.load_from_string(css)
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
        install_theme()

        # Determine initial machine dimensions for canvases.
        context = get_context()
        config = context.config

        self.surface = WorkSurface(
            editor=self.doc_editor,
            parent_window=self,
            machine=config.machine,
            cam_visible=True,  # Will be set by action state
        )
        self.surface.set_hexpand(True)
        self.surface.haptic_hook = haptics.perform
        haptics.enabled = config.canvas_view.haptics_enabled

        # Initialize drag-and-drop command for the surface
        self.drag_drop_cmd = DragDropCmd(self, self.surface)
        self.surface.drag_drop_cmd = self.drag_drop_cmd
        self.drag_drop_cmd.setup_drop_targets()

        # Set up action registry before registering actions
        action_registry.set_window(self)
        self.action_registry = action_registry

        # Let addons register action extension handlers before
        # ActionManager.register_actions() invokes setup handlers.
        call_registration_hooks(context.plugin_mgr, window_required=True)

        # Setup keyboard actions using the new ActionManager.
        self.action_manager = ActionManager(self)
        self.action_manager.register_actions()

        shortcut_controller = Gtk.ShortcutController()
        self.action_manager.register_shortcuts(shortcut_controller)
        self.add_controller(shortcut_controller)

        # Connect document signals
        doc = self.doc_editor.doc
        self._old_doc = doc  # Track initial document for signal reconnection
        self._initialize_document()
        self._doc_change_due = False
        self._doc_change_timer: int | None = None
        # Gtk.Window.destroy unrealizes at once; "destroy" waits for the
        # last reference (the application holds one).
        self.connect("unrealize", self._drop_due_doc_change)
        doc.updated.connect(self.on_doc_changed)
        doc.descendant_added.connect(self.on_doc_changed)
        doc.descendant_removed.connect(self.on_doc_changed)
        doc.descendant_updated.connect(self._on_descendant_updated)
        doc.active_layer_changed.connect(self._on_active_layer_changed)
        doc.history_manager.changed.connect(self.on_history_changed)

        # Connect editor signals
        self.doc_editor.notification_requested.connect(
            self._on_editor_notification
        )
        self.doc_editor.file.items_imported.connect(self._on_items_imported)
        self.doc_editor.document_settled.connect(self._on_document_settled)
        self.doc_editor.saved_state_changed.connect(
            self.project_cmd.on_saved_state_changed
        )
        self.doc_editor.document_changed.connect(self._on_document_changed)

        # Create the view stack for 2D and 3D views
        self.view_stack = Gtk.Stack()
        self.view_stack.set_transition_type(
            Gtk.StackTransitionType.SLIDE_LEFT_RIGHT
        )
        self.view_stack.set_margin_start(SPACE_GROUP)
        self.view_stack.set_hexpand(True)

        # The view stack is the base child of the canvas overlay
        self._canvas_overlay.set_child(self.view_stack)

        # Wrap surface in an overlay to allow preview controls
        self.surface_overlay = Gtk.Overlay()
        self.surface_overlay.set_child(self.surface)
        self._surface_vis_overlay = VisibilityOverlay(
            show_workpiece=True,
            show_tabs=True,
            show_side_panel=True,
            shortcuts=SHORTCUTS,
        )
        # Level with the workflow card, and off the top ruler's numbers.
        self._surface_vis_overlay.set_margin_top(2 * SPACE_CONTROL)
        self.surface_overlay.add_overlay(self._surface_vis_overlay)
        self._time_estimate_overlay = TimeEstimateOverlay()
        self.surface_overlay.add_overlay(self._time_estimate_overlay)
        # The job preview: the request a pending preview answers, the
        # job handle a shown one was built from, and its frame tick.
        self._job_preview_request = 0
        self._job_preview_handle: BaseArtifactHandle | None = None
        self._job_preview_tick_id: int | None = None
        self._job_preview_frame_us: int | None = None
        preview_bar = self._time_estimate_overlay.preview_bar
        preview_bar.preview_toggled.connect(self._on_job_preview_toggled)
        preview_bar.time_changed.connect(self._on_job_preview_time_changed)
        preview_bar.playing_changed.connect(
            self._on_job_preview_playing_changed
        )
        self.view_stack.add_named(self.surface_overlay, "2d")

        # Add a click handler to unfocus when clicking the "dead space" of the
        # canvas area. This is the correct place for this handler, as it won't
        # interfere with clicks on the sidebar.
        canvas_click_gesture = Gtk.GestureClick.new()
        canvas_click_gesture.connect(
            "pressed", self._on_canvas_area_click_pressed
        )
        # self.surface_overlay.add_controller(canvas_click_gesture)

        self._sync_view_toggle_actions()

        # Undo/Redo buttons are now connected to the doc via actions.
        self.toolbar.undo_button.set_history_manager(
            self.doc_editor.history_manager
        )
        self.toolbar.redo_button.set_history_manager(
            self.doc_editor.history_manager
        )

        # Create a vertical paned for the right pane content
        self._right_pane = Gtk.ScrolledWindow()
        self._right_pane.set_policy(
            Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC
        )
        self._right_pane.set_vexpand(True)
        self._right_pane.add_css_class("right-panel-overlay")
        self._right_pane.set_halign(Gtk.Align.END)
        self._right_pane.set_valign(Gtk.Align.START)
        self._right_pane.set_propagate_natural_height(True)
        self._right_pane.set_visible(get_context().config.right_panel_visible)
        self._canvas_overlay.add_overlay(self._right_pane)
        self._right_pane.connect(
            "notify::visible", self._keep_toggles_clear_of_right_pane
        )
        self._keep_toggles_clear_of_right_pane()
        # The last height cap given to the floating panels.
        self._panel_height_cap: int | None = None
        self._canvas_overlay.connect(
            "get-child-position", self._on_canvas_overlay_child_position
        )

        # Create a vertical box to organize the content within the
        # ScrolledWindow.
        right_pane_box = CappedWidthBox(
            OVERLAY_PANEL_WIDTH, orientation=Gtk.Orientation.VERTICAL
        )
        right_pane_box.set_size_request(OVERLAY_PANEL_WIDTH, -1)
        # Room for the cards' shadows inside the scroller's clip.
        right_pane_box.set_margin_start(SPACE_CONTROL)
        self._right_pane.set_child(right_pane_box)

        # The WorkflowView will be updated when a layer is activated.
        initial_workflow = self.doc_editor.doc.active_layer.workflow
        assert initial_workflow, "Initial active layer must have a workflow"
        self.workflowview = WorkflowView(
            self.doc_editor,
            initial_workflow,
        )
        self.workflowview.set_margin_top(SPACE_CONTROL)
        self.workflowview.set_margin_end(SPACE_GROUP)
        right_pane_box.append(self.workflowview)

        # Register built-in property providers before creating the widget
        register_builtin_providers()

        # Add the WorkpiecePropertiesWidget
        self.item_props_widget = DocItemPropertiesWidget(
            editor=self.doc_editor
        )
        item_props_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.item_props_widget.set_margin_top(SPACE_CONTROL)
        self.item_props_widget.set_margin_end(SPACE_GROUP)
        item_props_container.append(self.item_props_widget)

        self.item_revealer = Gtk.Revealer()
        self.item_revealer.set_child(item_props_container)
        self.item_revealer.set_reveal_child(False)
        self.item_revealer.set_transition_type(
            Gtk.RevealerTransitionType.SLIDE_UP
        )
        right_pane_box.append(self.item_revealer)

        # Below this width the sidebar would cover most of the canvas,
        # so it collapses. The panel button in the canvas's toggles, and
        # the View menu, can still bring it back.
        self._narrow = False
        narrow = Adw.Breakpoint.new(
            Adw.BreakpointCondition.parse(f"max-width: {_NARROW_WIDTH}px")
        )
        narrow.connect("apply", self._on_narrow_changed, True)
        narrow.connect("unapply", self._on_narrow_changed, False)
        self._canvas_bin.add_breakpoint(narrow)

        # Connect signals for item selection and actions
        self.surface.selection_changed.connect(self._on_selection_changed)
        self.surface.elements_deleted.connect(self.on_elements_deleted)
        self.surface.cut_requested.connect(self.on_cut_requested)
        self.surface.copy_requested.connect(self.on_copy_requested)
        self.surface.paste_requested.connect(self.on_paste_requested)
        self.surface.duplicate_requested.connect(self.on_duplicate_requested)
        self.surface.transform_initiated.connect(
            self._on_surface_transform_initiated
        )
        self.surface.transform_end.connect(self._on_surface_transform_end)
        self.surface.work_zero_requested.connect(self._on_work_zero_requested)
        self.surface.click_to_zero_cancelled.connect(
            self._on_click_to_zero_cancelled
        )
        self.surface.test_cut_spot_picked.connect(
            self._on_test_cut_spot_picked
        )
        self.surface.test_cut_pick_cancelled.connect(
            self._on_test_cut_pick_cancelled
        )

        # Connect new signal from WorkSurface for edit item requests
        self.surface.edit_item_requested.connect(self._on_edit_item_requested)

        # Create the control panel
        config = get_context().config
        self.bottom_panel = BottomPanel(
            config.machine, self.doc_editor, self.machine_cmd
        )
        self.bottom_panel.set_visible(True)
        self.vertical_paned.set_end_child(self.bottom_panel)

        # The machine switcher: the bundled machines, in the Machine menu
        # and in the machine panel's header.
        self.menu_model.update_machines_menu(
            context.machine_mgr.switchable_machines()
        )
        self.bottom_panel.set_machines_menu(self.menu_model.machines_section)

        self.bottom_panel.gcode_viewer.line_activated.connect(
            self._on_gcode_line_activated
        )

        # Connect edit item requests from the layers tab
        self.bottom_panel.edit_item_requested.connect(
            self._on_edit_item_requested
        )
        self.bottom_panel.select_items_requested.connect(
            self._on_select_items_requested
        )
        self.bottom_panel.start_corner_hovered.connect(
            self._on_start_corner_hovered
        )

        config = get_context().config
        if config.bottom_panel:
            self.bottom_panel.from_dict(config.bottom_panel)

        self.bottom_panel.tab_changed.connect(self._on_bottom_tab_changed)
        self.bottom_panel.layout_changed.connect(
            self._on_bottom_layout_changed
        )

        self.bottom_panel.click_to_zero_mode_changed.connect(
            self._on_click_to_zero_mode_changed
        )

        self.bottom_panel.asset_browser.add_asset_requested.connect(
            self.on_add_asset_requested
        )
        self.bottom_panel.asset_browser.asset_activated.connect(
            self.on_asset_activated
        )

        self.bottom_panel.set_get_bounds_callback(
            self.surface.get_selection_bounds
        )

        # The toolbar's Go Scale and Cut Scale press the jog panel's
        # buttons, so they follow those buttons' state.
        jog = self.bottom_panel.jog_widget
        for button in (jog.go_scale_btn, jog.cut_scale_btn):
            button.connect("notify::sensitive", self._update_scale_actions)
            button.connect(
                "notify::tooltip-text", self._update_scale_actions
            )

        self.view_stack.connect(
            "notify::visible-child-name", self._on_view_stack_changed
        )

        # Remember the height the user drags the dock to.
        self.vertical_paned.connect(
            "notify::position", self._on_vertical_pane_position_changed
        )

        # Create and add the progress bar at the bottom of vbox
        self.progress_bar = ProgressBar(task_mgr)
        gesture = Gtk.GestureClick()
        gesture.connect(
            "pressed", lambda *args: self.on_status_bar_clicked(None)
        )
        self.progress_bar.add_controller(gesture)
        vbox.append(self.progress_bar)
        # The text of the work shows and hides with its bar.
        self.progress_bar.bind_property(
            "opacity",
            self._status_message_label,
            "opacity",
            GObject.BindingFlags.SYNC_CREATE,
        )

        self.doc_editor.pipeline.job_time_updated.connect(
            self._on_job_time_updated
        )
        self.doc_editor.pipeline.job_generation_finished.connect(
            self._on_job_generation_finished_for_preview
        )

        # The job history follows every Start from here, and a Stop
        # from either button marks the job stopped.
        self.job_history = JobHistory(app_config.JOB_HISTORY_DIR)
        self.job_history_recorder = JobHistoryRecorder(
            self, self.job_history
        )
        self.action_manager.get_action("machine-cancel").connect(
            "activate", self._on_stop_pressed
        )
        self.bottom_panel.jog_widget.stop_btn.connect(
            "clicked", self._on_stop_pressed
        )

        # Set up config signals.
        config.changed.connect(self.on_config_changed)
        self._latest_tasks: list = []
        self._tasks_update_pending = False
        self._tasks_ui_last = 0.0
        task_mgr.tasks_updated.connect(self.on_running_tasks_changed)
        # Canvas elements and panel rows made in idle slices: the
        # document is busy until they are all there (see
        # _on_view_busy_changed).
        self._view_busy_editor: DocEditor | None = None
        self._view_busy_period = 0
        self._view_progress_shown = False
        idle_scheduler.busy_changed.connect(self._on_view_busy_changed)
        self.needs_homing = (
            config.machine.home_on_start if config.machine else False
        )

        # Set initial state
        self.on_config_changed(None)

        # Apply saved visibility state
        self._apply_saved_visibility_state()

        # Notify addons that main window is ready
        context.plugin_mgr.hook.main_window_ready(main_window=self)

        # Trigger startup tasks when window is shown
        self.connect("map", self._trigger_startup_tasks)

    def _trigger_startup_tasks(self, widget):
        """
        Runs once when the window is first shown.
        """
        # Disconnect self to ensure it only runs once
        self.disconnect_by_func(self._trigger_startup_tasks)

        # Trigger the non-blocking check for addon updates
        self.update_cmd.check_for_updates_on_startup()

    def _on_click_to_zero_mode_changed(self, sender, *, active: bool):
        """Handle click-to-zero mode toggle from control panel."""
        self.surface.set_click_to_zero_mode(active)

    def _on_work_zero_requested(self, sender, *, x: float, y: float):
        """Handle work zero request from canvas click."""
        config = get_context().config
        if not config.machine or self.machine_cmd.is_job_running:
            return

        async def set_zero_func(ctx):
            if config.machine:
                await config.machine.set_work_origin(x, y, 0.0)

        task_mgr.add_coroutine(set_zero_func)
        self.bottom_panel.set_click_to_zero_mode(False)

    def _on_click_to_zero_cancelled(self, sender):
        """Handle click-to-zero mode cancellation."""
        self.bottom_panel.set_click_to_zero_mode(False)

    def _apply_saved_visibility_state(self):
        """
        Applies the saved visibility state for control panel.
        This should be called after actions are registered.
        """
        config = get_context().config

        bottom_panel_action = self.action_manager.get_action(
            "toggle_bottom_panel"
        )
        if (
            bottom_panel_action
            and config.bottom_panel
            and config.bottom_panel.get("visible")
        ):
            bottom_panel_action.change_state(GLib.Variant.new_boolean(True))

    def add_stack_page(self, name: str, widget: Gtk.Widget):
        """Add a page to the main stack.

        This is a public API for addons to add their own pages to the
        main stack (e.g., editor views).

        Args:
            name: The name/identifier for the page
            widget: The widget to add as a page
        """
        self.main_stack.add_named(widget, name)

    def show_stack_page(self, name: str):
        """Switch to a named page in the main stack.

        Args:
            name: The name of the page to show
        """
        self.main_stack.set_visible_child_name(name)

    def remove_stack_page(self, name: str):
        """Remove a page from the main stack.

        Args:
            name: The name of the page to remove
        """
        child = self.main_stack.get_child_by_name(name)
        if child:
            self.main_stack.remove(child)

    def get_stack_page(self, name: str) -> Gtk.Widget | None:
        """Get a page widget from the main stack by name.

        Args:
            name: The name of the page to get

        Returns:
            The widget if found, None otherwise
        """
        return self.main_stack.get_child_by_name(name)

    def open_modal_page(self, name: str):
        """Open a modal page, hiding auxiliary panels.

        This is used for full-screen editor modes (like the sketcher) that
        should hide panels like the control panel.

        Args:
            name: The name of the modal page to show
        """
        self._saved_bottom_panel_visible = self.bottom_panel.get_visible()
        if self._saved_bottom_panel_visible:
            self.bottom_panel.set_visible(False)
        self.main_stack.set_visible_child_name(name)

    def close_modal_page(self):
        """Close the current modal page and return to main view.

        Restores the visibility of auxiliary panels that were hidden.
        """
        if self._saved_bottom_panel_visible:
            self.bottom_panel.set_visible(True)
        self.main_stack.set_visible_child_name("main")

    def on_add_child(self, sender):
        """Handler for adding a new stock item."""
        self.doc_editor.stock.add_stock()

    def on_add_asset_requested(self, sender, *, type_name: str):
        """Handler for add asset requests, dispatches via action lookup."""
        asset_cls = asset_type_registry.get(type_name)
        if asset_cls and asset_cls.add_action:
            action = self.action_manager.get_action(asset_cls.add_action)
            if action:
                action.activate(None)

    def on_asset_activated(self, sender, *, asset):
        """Handler for asset activation, dispatches via action lookup."""
        asset_cls = type(asset)
        if asset_cls.activate_action:
            action = self.action_manager.get_action(asset_cls.activate_action)
            if action:
                action.activate(GLib.Variant.new_string(asset.uid))

    def _on_edit_item_requested(self, sender, *, item, action_name: str):
        """Signal handler for edit item requests from the surface."""
        action = self.action_manager.get_action(action_name)
        if action:
            action.activate(GLib.Variant.new_string(item.uid))

    def _on_select_items_requested(self, sender, *, items, **kwargs):
        self.surface.select_items(items)

    def _on_items_imported(self, sender, *, items, individual: bool):
        """
        Shapes imported individually are selected (a hidden layer's
        shapes cannot be). An import that does not fit the view as it
        stands, or is a speck on the bed, is brought into view.
        """
        if individual:
            self.surface.select_items(items)
        boxes = [item.bbox for item in items if hasattr(item, "bbox")]
        if boxes:
            x0 = min(b[0] for b in boxes)
            y0 = min(b[1] for b in boxes)
            x1 = max(b[0] + b[2] for b in boxes)
            y1 = max(b[1] + b[3] for b in boxes)
            panel = self._right_pane
            self.surface.reveal_world_box(
                x0,
                y0,
                x1,
                y1,
                covered_right=panel.get_width() if panel.get_mapped() else 0,
            )

    def _on_start_corner_hovered(self, sender, *, hovered: bool):
        self.surface.set_start_corner_hovered(hovered)

    def on_select_machine(self, action, param):
        """
        Switches to the bundled machine whose id is the parameter. The
        action's state follows once the switch has landed.
        """
        if not action.get_enabled() or self.machine_cmd.is_job_running:
            return
        machine_mgr = get_context().machine_mgr
        machine = machine_mgr.get_machine_by_id(param.get_string())
        if machine:
            machine_mgr.set_active_machine(machine)

    def load_project(self, file_path: Path):
        """Public method to load a project from a given path."""
        self.project_cmd.load_project(file_path)

    def _on_job_started(self, sender):
        logger.debug("Job started")
        self._exit_job_preview()
        # The document remembers the machine it last ran on. No doc
        # signal: the job is already encoded.
        machine = get_context().config.machine
        doc = self.doc_editor.doc
        if machine and doc.last_machine != machine.name:
            doc.last_machine = machine.name
            self.doc_editor.mark_as_unsaved()
        self.toolbar.set_job_progress(0.0)
        self._set_inspector_locked(True)
        self._update_actions_and_ui()

    def _on_job_state_changed(self, sender):
        """A job started or ended: Start follows it."""
        self._update_actions_and_ui()

    def _on_send_done(self):
        """
        The send task ended, however it ended.

        A failed send never fires the driver's job_finished, so the
        progress bar and the inspector are released here too.
        """
        self.toolbar.set_job_progress(None)
        self._set_inspector_locked(False)
        self._update_actions_and_ui()

    def _set_inspector_locked(self, locked: bool):
        """
        Lock the inspector while the machine is running a job.

        Editing the workflow under a job that has already been
        encoded and sent would show settings the running job is
        not using.
        """
        self._right_pane.set_sensitive(not locked)

    def _on_addon_state_changed(self, sender, addon_name):
        """Handle addon enable/disable to refresh action handlers."""
        action_extension_registry.invoke_setup_handlers(self.action_manager)
        self.action_manager.update_action_states()

    def _on_job_progress_updated(self, metrics: dict):
        """Callback for when job progress is updated."""
        eta_seconds = metrics.get("eta_seconds")
        self.toolbar.set_job_progress(
            metrics.get("progress_fraction"), eta_seconds
        )

    def _on_job_finished(self, sender):
        """Handles the completion of a machine job."""
        logger.debug("Job finished")
        self.toolbar.set_job_progress(None)
        self._set_inspector_locked(False)

    def _on_job_future_done(self, future: Future):
        """Callback for when the job submission task completes or fails."""
        try:
            # Check for exceptions during job assembly or submission.
            future.result()
        except Exception:
            logger.exception("Job submission failed")
            # If the submission failed, the driver's 'job_finished' signal
            # will never fire, so we must stop the live view here to prevent
            # the UI from getting stuck.
            self.toolbar.set_job_progress(None)
            self._set_inspector_locked(False)

        # Ensure UI is updated (e.g. Cancel button disabled, others enabled)
        self._update_actions_and_ui()

    def _on_bottom_tab_changed(self, sender, *, name: str):
        if name == "gcode":
            self.refresh_previews()
        self._save_bottom_panel()

    def _on_bottom_layout_changed(self, sender):
        self._save_bottom_panel()

    def _save_bottom_panel(self):
        get_context().config.set_bottom_panel(self.bottom_panel.to_dict())

    def _on_gcode_line_activated(self, sender, *, line_number: int):
        """
        Handles the user activating a line in the G-code previewer.
        """
        # Update the visual highlight to match the cursor, no scroll.
        self.bottom_panel.gcode_viewer.highlight_line(
            line_number, use_align=False
        )

    def _on_vertical_pane_position_changed(self, paned, param):
        # Only a position somebody set is a height to keep. One the
        # paned worked out from the dock's content is the default, and
        # remembering it would freeze the default at today's content.
        if not paned.props.position_set or not self.bottom_panel.get_visible():
            return
        panel_height = paned.get_height() - paned.get_position()
        if panel_height > 1:
            self.bottom_panel.user_height = panel_height

    def _apply_dock_height(self):
        """Give the dock the user's height, or its content's.

        A height can only be set against the paned's own, so before
        the first allocation it waits for one.
        """
        height = self.bottom_panel.user_height
        if height is None:
            # Unset, the paned sizes the dock to its content.
            self.vertical_paned.set_position(-1)
            return
        full_height = self.vertical_paned.get_height()
        if full_height > 0:
            self.vertical_paned.set_position(full_height - height)
            return
        handler_id = 0

        def on_allocated(paned, _pspec):
            paned.disconnect(handler_id)
            GLib.idle_add(self._apply_dock_height_once)

        handler_id = self.vertical_paned.connect(
            "notify::max-position", on_allocated
        )

    def _apply_dock_height_once(self):
        self._apply_dock_height()
        return GLib.SOURCE_REMOVE

    def _on_surface_transform_initiated(self, sender):
        pass

    def _on_view_stack_changed(self, stack: Gtk.Stack, param):
        """Handles view-stack visibility changes."""
        self._update_actions_and_ui()

    def _update_gcode_preview(
        self, gcode_string: str | None, op_map: MachineCodeOpMap | None
    ):
        """Updates the G-code preview panel from a pre-generated string."""
        if gcode_string is None:
            self.bottom_panel.gcode_viewer.clear()
            return

        self.bottom_panel.gcode_viewer.set_gcode(gcode_string)
        if op_map:
            self.bottom_panel.gcode_viewer.set_op_map(op_map)

    def on_zoom_to_fit(self, action, param):
        """Handler for the 'zoom_to_fit' action (Ctrl+0)."""
        self.surface.zoom_to_fit()

    def on_zoom_actual_size(self, action, param):
        """Handler for the 'zoom_actual_size' action (Ctrl+1)."""
        self.surface.zoom_to_actual_size()

    def on_zoom_in(self, action, param):
        """Handler for the 'zoom_in' action (+)."""
        self.surface.zoom_in()

    def on_zoom_out(self, action, param):
        """Handler for the 'zoom_out' action (-)."""
        self.surface.zoom_out()

    def on_toggle_pan_inertia_state_change(
        self, action: Gio.SimpleAction, value: GLib.Variant
    ):
        is_enabled = value.get_boolean()
        action.set_state(value)
        self.surface.pan_inertia_enabled = is_enabled
        config = get_context().config
        config.canvas_view.pan_inertia_enabled = is_enabled
        config.changed.send(config)

    def on_toggle_snapping_state_change(
        self, action: Gio.SimpleAction, value: GLib.Variant
    ):
        is_enabled = value.get_boolean()
        action.set_state(value)
        self.surface.object_snap_enabled = is_enabled
        config = get_context().config
        config.canvas_view.snapping_enabled = is_enabled
        config.changed.send(config)

    def on_show_workpieces_state_change(
        self, action: Gio.SimpleAction, value: GLib.Variant
    ):
        is_visible = value.get_boolean()
        self.surface.set_workpieces_visible(is_visible)
        action.set_state(value)
        config = get_context().config
        config.canvas_view.show_workpieces = is_visible
        config.changed.send(config)

    def on_toggle_travel_view_state_change(
        self, action: Gio.SimpleAction, value: GLib.Variant
    ):
        is_visible = value.get_boolean()
        self.surface.set_show_travel_moves(is_visible)
        action.set_state(value)
        config = get_context().config
        config.canvas_view.show_travel_lines = is_visible
        config.changed.send(config)

    def on_show_nogo_zones_state_change(
        self, action: Gio.SimpleAction, value: GLib.Variant
    ):
        is_visible = value.get_boolean()
        self.surface.set_show_nogo_zones(is_visible)
        action.set_state(value)
        config = get_context().config
        config.canvas_view.show_nogo_zones = is_visible
        config.changed.send(config)

    def on_show_grid_state_change(
        self, action: Gio.SimpleAction, value: GLib.Variant
    ):
        is_visible = value.get_boolean()
        action.set_state(value)
        config = get_context().config
        config.canvas_view.show_grid = is_visible
        config.changed.send(config)

    def on_haptics_state_change(
        self, action: Gio.SimpleAction, value: GLib.Variant
    ):
        is_enabled = value.get_boolean()
        action.set_state(value)
        haptics.enabled = is_enabled
        config = get_context().config
        config.canvas_view.haptics_enabled = is_enabled
        config.changed.send(config)

    def _initialize_document(self):
        """
        Adds required initial state to a new document, such as default
        steps to workpiece layers.
        """
        self.doc_editor.step.initialize_default_steps()

    def _sync_view_toggle_actions(self):
        """
        Re-triggers each persisted view toggle action so that both the
        canvas surfaces and the overlay buttons reflect the persisted
        config values at startup.
        """
        am = self.action_manager
        cv = get_context().config.canvas_view

        am.get_action("show_workpieces").set_state(
            GLib.Variant.new_boolean(not cv.show_workpieces)
        )
        self.on_show_workpieces_state_change(
            am.get_action("show_workpieces"),
            GLib.Variant.new_boolean(cv.show_workpieces),
        )

        am.get_action("toggle_travel_view").set_state(
            GLib.Variant.new_boolean(not cv.show_travel_lines)
        )
        self.on_toggle_travel_view_state_change(
            am.get_action("toggle_travel_view"),
            GLib.Variant.new_boolean(cv.show_travel_lines),
        )

        am.get_action("show_nogo_zones").set_state(
            GLib.Variant.new_boolean(not cv.show_nogo_zones)
        )
        self.on_show_nogo_zones_state_change(
            am.get_action("show_nogo_zones"),
            GLib.Variant.new_boolean(cv.show_nogo_zones),
        )

        am.get_action("show_grid").set_state(
            GLib.Variant.new_boolean(not cv.show_grid)
        )
        self.on_show_grid_state_change(
            am.get_action("show_grid"),
            GLib.Variant.new_boolean(cv.show_grid),
        )

        am.get_action("show_tabs").set_state(
            GLib.Variant.new_boolean(not cv.show_tabs)
        )
        am.on_show_tabs_state_change(
            am.get_action("show_tabs"),
            GLib.Variant.new_boolean(cv.show_tabs),
        )

        am.get_action("toggle_pan_inertia").set_state(
            GLib.Variant.new_boolean(not cv.pan_inertia_enabled)
        )
        self.on_toggle_pan_inertia_state_change(
            am.get_action("toggle_pan_inertia"),
            GLib.Variant.new_boolean(cv.pan_inertia_enabled),
        )

        am.get_action("toggle_snapping").set_state(
            GLib.Variant.new_boolean(not cv.snapping_enabled)
        )
        self.on_toggle_snapping_state_change(
            am.get_action("toggle_snapping"),
            GLib.Variant.new_boolean(cv.snapping_enabled),
        )

    def _connect_toolbar_signals(self):
        """Connects signals from the MainToolbar to their handlers.
        Most buttons are connected via Gio.Actions. Only view-state toggles
        and special widgets are connected here.
        """
        self.toolbar.machine_warning_clicked.connect(
            self.on_machine_warning_clicked
        )

    def on_zero_here_clicked(self, action, param):
        """Handler for 'zero-here' action."""
        config = get_context().config
        if not config.machine:
            return

        # 'param' is likely "all" string from the action setup
        axes_to_zero = Axis.X | Axis.Y | Axis.Z

        async def zero_func(ctx):
            # Explicitly check again to satisfy type checker
            if config.machine:
                await config.machine.set_work_origin_here(axes_to_zero)

        # Launch async zeroing
        task_mgr.add_coroutine(zero_func)

    def _on_canvas_area_click_pressed(self, gesture, n_press, x, y):
        """
        Handler for clicks on the canvas overlay area (the 'dead space').
        It unfocuses any other widget and gives focus to the surface for
        keyboard shortcuts.
        """
        logger.debug("Clicked on canvas area dead space, focusing surface.")
        self.surface.grab_focus()

    def _on_machine_status_changed(self, machine: Machine, state: DeviceState):
        """Called when the active machine's state changes."""
        config = get_context().config
        if (
            self.needs_homing
            and config.machine
            and config.machine.driver
            and state.status == DeviceStatus.IDLE
        ):
            self.needs_homing = False
            driver = config.machine.driver
            task_mgr.add_coroutine(lambda ctx: driver.home())
        self._update_actions_and_ui()

    def _on_connection_status_changed(
        self,
        machine: Machine,
        status: TransportStatus,
        message: str | None = None,
    ):
        """Called when the active machine's connection status changes."""
        self._update_actions_and_ui()

    def _on_machine_hours_changed(self, sender, **kwargs):
        """
        Called when machine hours change. Checks for maintenance notifications.
        """
        due_counters = sender.consume_due_notifications()
        for counter in due_counters:
            msg = _(
                "Maintenance Alert: {name} has reached its limit "
                "({curr} / {limit})"
            ).format(
                name=counter.name,
                curr=format_hours_to_hm(counter.value),
                limit=format_hours_to_hm(counter.notify_at),
            )
            self._on_editor_notification(
                self,
                msg,
                persistent=True,
                action_label=_("View Counters"),
                action_callback=lambda: self._open_machine_hours_dialog(),
            )

    def _open_machine_hours_dialog(self):
        """Opens the machine settings dialog on the Maintenance page."""
        config = get_context().config
        if not config.machine:
            return
        dialog = MachineSettingsDialog(
            machine=config.machine,
            transient_for=self,
            initial_page="maintenance",
            machine_cmd=self.machine_cmd,
        )
        dialog.present()

    def on_history_changed(
        self, history_manager: HistoryManager, command: Command
    ):
        self._update_actions_and_ui()
        # After undo/redo, the document state may have changed in ways
        # that require a full UI sync (e.g., layer visibility).
        self.on_doc_changed(self.doc_editor.doc)

    def _on_descendant_updated(self, sender, **kwargs):
        """
        An item changed. In a batch (a command or an undo over many
        items) each item sends its own: the window follows once, when
        the history announces the command, or at the next idle call for
        a batch outside the history (Add Cardinal Tabs on 1000 shapes
        was 1000 syncs, each a pass over every shape).
        """
        if not self.doc_editor.doc.in_batch:
            self.on_doc_changed(sender)
            return
        if not self._doc_change_due:
            self._doc_change_due = True
            idle_scheduler.call_soon(self._on_doc_change_due)

    def _on_doc_change_due(self) -> bool:
        self._doc_change_timer = None
        if not self._doc_change_due:
            return GLib.SOURCE_REMOVE
        if self.doc_editor.doc.in_batch:
            # The main loop runs inside the batch (a dialog, a progress
            # pump): look again a little later, not at once (the idle
            # calls would spin until the batch ends).
            self._doc_change_timer = GLib.timeout_add(
                50, self._on_doc_change_due
            )
            return GLib.SOURCE_REMOVE
        self.on_doc_changed(self.doc_editor.doc)
        return GLib.SOURCE_REMOVE

    def _drop_due_doc_change(self, *_args):
        """A window that goes neither syncs later nor keeps a timer."""
        self._doc_change_due = False
        if self._doc_change_timer is not None:
            GLib.source_remove(self._doc_change_timer)
            self._doc_change_timer = None

    def on_doc_changed(self, sender, **kwargs):
        self._doc_change_due = False
        self._exit_job_preview()
        # Synchronize UI elements that depend on the document model
        self.surface.update_from_doc()
        doc = self.doc_editor.doc
        if doc.active_layer and doc.active_layer.workflow:
            self.workflowview.set_workflow(doc.active_layer.workflow)

        # Sync the selectability of stock items based on active layer
        self._sync_element_selectability()

        # Update button sensitivity and other state
        self._update_actions_and_ui()

    def _sync_element_selectability(self):
        """
        Updates the 'selectable' property of StockElements on the canvas
        based on which layer is currently active and their visibility.
        """
        # Find all StockElement instances currently on the canvas
        for element in self.surface.find_by_type(StockElement):
            # Stock items are only selectable when they are visible
            element.selectable = element.visible

    def _on_active_layer_changed(self, sender):
        """
        Handles activation of a new layer. Updates the workflow view and
        resets the paste counter.
        """
        logger.debug("Active layer changed, updating UI.")
        # Reset the paste counter to ensure the next paste is in-place.
        self.doc_editor.edit.reset_paste_counter()

        # Get the newly activated layer from the document
        activated_layer = self.doc_editor.doc.active_layer
        has_workflow = activated_layer.workflow is not None

        # Show/hide the workflow view based on the layer type
        self.workflowview.set_visible(has_workflow)

        if has_workflow:
            # For regular layers, update the workflow view with the
            # new workflow
            self.workflowview.set_workflow(activated_layer.workflow)

        # The test cut uses the active layer's settings.
        self._update_test_cut_action()

    def _on_document_changed(self, sender):
        """
        Handles when a new document is set on the DocEditor.
        Reconnects signal handlers to the new document and updates the UI.
        """
        old_doc = self._old_doc
        self._exit_job_preview()
        # The old document's estimate; the new one sends its own.
        self._time_estimate_overlay.set_estimated_time(None)
        new_doc = self.doc_editor.doc

        # Disconnect from old document signals if they were connected
        # We need to track the old doc to disconnect properly
        if self._old_doc is not None:
            self._old_doc.updated.disconnect(self.on_doc_changed)
            self._old_doc.descendant_added.disconnect(self.on_doc_changed)
            self._old_doc.descendant_removed.disconnect(self.on_doc_changed)
            self._old_doc.descendant_updated.disconnect(
                self._on_descendant_updated
            )
            self._old_doc.active_layer_changed.disconnect(
                self._on_active_layer_changed
            )
            self._old_doc.history_manager.changed.disconnect(
                self.on_history_changed
            )

        # Connect to new document's signals
        new_doc.updated.connect(self.on_doc_changed)
        new_doc.descendant_added.connect(self.on_doc_changed)
        new_doc.descendant_removed.connect(self.on_doc_changed)
        new_doc.descendant_updated.connect(self._on_descendant_updated)
        new_doc.active_layer_changed.connect(self._on_active_layer_changed)
        new_doc.history_manager.changed.connect(self.on_history_changed)

        # Store reference to current doc for future disconnection
        self._old_doc = new_doc

        # Update Undo/Redo buttons to listen to the new history manager
        self.toolbar.undo_button.set_history_manager(new_doc.history_manager)
        self.toolbar.redo_button.set_history_manager(new_doc.history_manager)

        # Update child views to point to the new document
        self.bottom_panel.set_doc(new_doc)

        # No default step here: the step commands used to hold the
        # first document, so this added nothing to a new or opened one;
        # now that they follow the editor it would change what Open
        # cuts. Startup still adds it.

        # Check for missing step types and show dialog if needed
        missing_types = new_doc.missing_step_types
        if missing_types:
            dialog = MissingFeaturesDialog(self, missing_types)
            dialog.present()

        # Trigger update to sync UI with new document
        self.on_doc_changed(new_doc)

        # Update the UI with the new document's content
        self.on_doc_changed(new_doc)

        # The old document's items are gone from the canvas without a
        # selection change: the properties panel must not keep them.
        if self.item_props_widget.items:
            self._on_selection_changed(
                self.surface,
                elements=self.surface.get_selected_elements(),
                active_element=None,
            )

        # Nothing holds the old document now: taken apart, freed and
        # its pages handed back, once the new one is on screen.
        release_document(old_doc if old_doc is not new_doc else None)

    def _on_editor_notification(
        self,
        sender,
        message: str,
        persistent: bool = False,
        action_label: str | None = None,
        action_callback: Callable | None = None,
    ):
        """
        Shows a toast when requested by the DocEditor.
        If 'persistent' is True, the toast will have a dismiss button and
        remain visible until closed.
        If 'action_label' and 'action_callback' are provided, a button
        will be added to the toast that triggers the callback.
        """
        show_toast(
            self.toast_overlay,
            message,
            timeout=0 if persistent else None,  # 0 = persistent
            priority=Adw.ToastPriority.HIGH if persistent else None,
            button_label=action_label,
            on_button=action_callback,
            on_shown=self._track_toast,
        )

    def _track_toast(self, toast: Adw.Toast):
        """Tracks a toast as the overlay shows it, until dismissed."""
        self._active_toasts.append(toast)
        # Connect to dismissed signal to clean up our reference
        toast.connect("dismissed", self._on_toast_dismissed)

    def _on_toast_dismissed(self, toast):
        """Removes the toast from the tracking list when dismissed."""
        if toast in self._active_toasts:
            self._active_toasts.remove(toast)

    def _on_surface_transform_end(self, sender, *args, **kwargs):
        """Clears all active toasts from the toast overlay."""
        logger.debug("Clearing all toasts from overlay.")

        # Iterate over a copy of the list because dismiss() triggers removal
        for toast in list(self._active_toasts):
            toast.dismiss()

    def _on_assembly_for_preview_finished(
        self,
        handle: BaseArtifactHandle | None,
        error: Exception | None,
    ):
        """Callback for when the job assembly for previews is complete."""
        if error:
            if isinstance(error, NoVisibleStepsError):
                # Every preview of an empty document ends here.
                logger.debug(str(error))
            else:
                logger.error(
                    "Failed to aggregate ops for preview",
                    exc_info=error,
                )
            # Release handle on error if it exists
            if handle:
                self.doc_editor.pipeline.artifact_store.release(handle)
            handle = None

        # Schedule the UI update on the main thread, passing the handle.
        # The handle will be released in the main thread callback.
        GLib.idle_add(self._on_previews_ready, handle)

    def _on_previews_ready(self, handle: BaseArtifactHandle | None):
        """
        Main-thread callback to distribute assembled Ops to all consumers.
        This method is responsible for releasing the artifact handle.
        """
        artifact_store = self.doc_editor.pipeline.artifact_store

        with artifact_store.checkout_handle(handle) as final_artifact:
            if final_artifact is None:
                if handle is None:
                    self._update_gcode_preview(None, None)
                    return

                logger.warning("Final artifact is None, not a JobArtifact")
                return

            assert isinstance(final_artifact, JobArtifact)

            # 2. Update G-code Preview
            is_gcode_visible = self.bottom_panel.is_item_visible("gcode")

            if final_artifact and is_gcode_visible:
                self._update_gcode_preview(
                    final_artifact.machine_code, final_artifact.op_map
                )
            else:
                self._update_gcode_preview(None, None)

        return GLib.SOURCE_REMOVE

    def refresh_previews(self):
        """
        Public method to trigger a refresh of all data previews, like the
        simulator and G-code view.
        """
        if get_context().exit_after_settle:
            return

        is_gcode_visible = self.bottom_panel.is_item_visible("gcode")

        if not is_gcode_visible:
            return

        config = get_context().config
        if not config.machine:
            # Pass None to clear previews if no machine is configured
            self._on_previews_ready(None)
            return

        # Try to use existing job artifact first
        existing_handle = self.doc_editor.pipeline.get_existing_job_handle()
        if existing_handle is not None:
            # Use existing artifact without regenerating
            self._on_previews_ready(existing_handle)
        else:
            # No existing artifact, trigger generation
            self.doc_editor.file.assemble_job_in_background(
                when_done=self._on_assembly_for_preview_finished
            )

    def _on_job_generation_finished_for_preview(self, sender, **kwargs):
        """Refresh G-code preview after the pipeline finishes a
        rebuild (e.g. triggered by a machine setting change)."""
        # A job preview shows the job it was built from; a newer one
        # ends it. One still waiting is answered by this generation.
        shown = self._job_preview_handle
        if shown is not None and shown is not kwargs.get("handle"):
            self._exit_job_preview()
        if self.bottom_panel.is_item_visible("gcode"):
            self.refresh_previews()

    def _on_document_settled(self, sender):
        """
        Called when all background processing is complete. This is the main
        hook for refreshing previews that depend on the final assembled job.
        """
        self.refresh_previews()
        self._update_actions_and_ui()

    def _on_selection_changed(
        self,
        sender,
        elements: list[CanvasElement],
        active_element: CanvasElement | None,
    ):
        """Handles the 'selection-changed' signal from the WorkSurface."""
        # Get all selected DocItems (WorkPieces, Groups, etc.)
        selected_items = [
            elem.data for elem in elements if isinstance(elem.data, DocItem)
        ]

        # Get the primary active item from the signal payload
        active_item = (
            active_element.data
            if active_element and isinstance(active_element.data, DocItem)
            else None
        )

        # Reorder the list to put the active one first, if it exists
        if active_item and active_item in selected_items:
            selected_items.remove(active_item)
            selected_items.insert(0, active_item)

        # Inside a group, a typed value or a drop on a layer card moves
        # the selected items alone.
        propagate = self.surface.editing_group is None
        self.item_props_widget.set_items(selected_items, propagate=propagate)
        self.item_revealer.set_reveal_child(bool(selected_items))
        self.bottom_panel.update_position_menu_sensitivity()
        self._update_actions_and_ui()
        selected_uids = {item.uid for item in selected_items}
        self.bottom_panel.update_layer_selection(selected_uids, propagate)

    def on_config_changed(self, sender, **kwargs):
        config = get_context().config
        previous_machine = self._current_machine
        machine_changed = config.machine is not previous_machine

        if machine_changed:
            # Notices on screen were about the machine just left: the
            # ones that still apply are sent again below.
            for toast in list(self._active_toasts):
                toast.dismiss()
            self._exit_job_preview()
            self._on_machine_signals_changed(config)

        # Update the control panel to use the new machine
        self.bottom_panel.set_machine(config.machine, self.machine_cmd)

        # Update the main WorkSurface to use the new size
        self.surface.set_machine(config.machine)

        self.surface.update_from_doc()

        machine_id = config.machine.id if config.machine else ""
        self.action_manager.get_action("select-machine").set_state(
            GLib.Variant.new_string(machine_id)
        )

        # A switch to another machine: the document is checked against
        # it, and the pieces off its bed are shown, never moved.
        if machine_changed and previous_machine is not None:
            off_bed = self.doc_editor.file.check_machine_fit()
            if off_bed:
                self.surface.select_items(off_bed)

        # Check for any pending notifications from the new machine immediately
        if self._current_machine:
            self._on_machine_hours_changed(self._current_machine.machine_hours)

        self._update_actions_and_ui()
        self.apply_theme()

    def _on_machine_signals_changed(self, config):
        # Disconnect from the previously active machine, if any
        if self._current_machine:
            self._current_machine.state_changed.disconnect(
                self._on_machine_status_changed
            )
            self._current_machine.connection_status_changed.disconnect(
                self._on_connection_status_changed
            )
            self._current_machine.job_finished.disconnect(
                self._on_job_finished
            )
            self._current_machine.machine_hours.changed.disconnect(
                self._on_machine_hours_changed
            )
            # The controller signal is sourced directly from the controller
            # object rather than proxied through the machine. When the active
            # machine is removed, its controller is torn down before this
            # handler runs, so accessing ``controller`` would lazily fail
            # with a ValueError. Skip the disconnect in that case: the
            # controller (and its signal) is already gone, so there is
            # nothing left to detach.
            if self._current_machine.has_controller:
                controller = self._current_machine.controller
                controller.laser_power_changed.disconnect(
                    self._on_laser_power_changed
                )

        self._current_machine = config.machine
        self.reconnect_banner.set_machine(self._current_machine)

        # Connect to the new active machine's signals
        if self._current_machine:
            self._current_machine.state_changed.connect(
                self._on_machine_status_changed
            )
            self._current_machine.connection_status_changed.connect(
                self._on_connection_status_changed
            )
            self._current_machine.job_finished.connect(self._on_job_finished)
            self._current_machine.machine_hours.changed.connect(
                self._on_machine_hours_changed
            )
            self._current_machine.controller.laser_power_changed.connect(
                self._on_laser_power_changed
            )

    def apply_theme(self):
        """Reads the theme from config and applies it to the UI."""
        style_manager = Adw.StyleManager.get_default()
        config = get_context().config
        if config.theme == "light":
            style_manager.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        elif config.theme == "dark":
            style_manager.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        else:  # "system" or any other invalid value
            style_manager.set_color_scheme(Adw.ColorScheme.DEFAULT)
        get_context().theme.bind(self)

    #: Shortest time between two refreshes of the actions and the status
    #: line for task progress.
    TASKS_UI_INTERVAL_MS = 100
    #: A batch of elements and rows made in idle slices that takes
    #: longer than this shows its progress.
    VIEW_PROGRESS_DELAY_MS = 250

    def on_running_tasks_changed(self, sender, tasks, progress):
        """
        Task progress arrives on every step of every task, thousands of
        times while an import of many shapes settles: the actions and
        the status line follow the latest of it, at most once per
        TASKS_UI_INTERVAL_MS (the first refresh of a burst at the next
        idle, the last one when the window ends, so the final state is
        always shown).
        """
        self._latest_tasks = tasks
        if self._tasks_update_pending:
            return
        self._tasks_update_pending = True
        wait_ms = self.TASKS_UI_INTERVAL_MS - 1000 * (
            time.monotonic() - self._tasks_ui_last
        )
        if wait_ms <= 0:
            GLib.idle_add(self._on_tasks_changed_idle)
        else:
            GLib.timeout_add(int(wait_ms) + 1, self._on_tasks_changed_idle)

    def _on_view_busy_changed(self, sender, busy: bool):
        """
        While the canvas and the panels make their elements and rows in
        idle slices, the editor is busy (as while the pipeline works),
        and a long batch shows its progress like a task.
        """
        if busy:
            if self._view_busy_editor is None:
                self._view_busy_editor = self.doc_editor
                self.doc_editor.notify_task_started()
            self._view_busy_period += 1
            GLib.timeout_add(
                self.VIEW_PROGRESS_DELAY_MS,
                self._show_view_progress,
                self._view_busy_period,
            )
        elif self._view_busy_editor is not None:
            editor, self._view_busy_editor = self._view_busy_editor, None
            editor.notify_task_ended()

    def _show_view_progress(self, period: int) -> bool:
        # Only for a busy period that has lasted the delay.
        if (
            period == self._view_busy_period
            and idle_scheduler.busy
            and not self._view_progress_shown
        ):
            self._view_progress_shown = True
            task_mgr.add_coroutine(self._view_progress)
        return GLib.SOURCE_REMOVE

    async def _view_progress(self, context):
        """The progress of the elements and rows being made."""
        try:
            while idle_scheduler.busy:
                done, total = idle_scheduler.progress()
                context.set_progress(done / total if total else 0.0)
                await asyncio.sleep(0.1)
        finally:
            self._view_progress_shown = False

    def _on_tasks_changed_idle(self):
        self._tasks_update_pending = False
        self._update_actions_and_ui()
        self._update_status_message(self._latest_tasks)
        self._tasks_ui_last = time.monotonic()
        return GLib.SOURCE_REMOVE

    def _update_status_message(self, tasks):
        if not tasks:
            self._status_message_label.set_visible(False)
            return

        oldest_task = tasks[0]
        message = oldest_task.get_message()
        status_text = message if message is not None else ""

        if status_text and len(tasks) > 1:
            status_text += _(" (+{tasks} more)").format(tasks=len(tasks) - 1)
        elif len(tasks) > 1:
            status_text = _("{tasks} tasks").format(tasks=len(tasks))

        self._status_message_label.set_text(status_text)
        self._status_message_label.set_visible(bool(status_text))

    def _update_actions_and_ui(self):
        config = get_context().config
        active_machine = config.machine
        am = self.action_manager
        doc = self.doc_editor.doc

        if not active_machine:
            am.get_action("machine-settings").set_enabled(False)
            am.get_action("machine-home").set_enabled(False)
            am.get_action("machine-frame").set_enabled(False)
            am.get_action("machine-send").set_enabled(False)
            am.get_action("machine-hold").set_enabled(False)
            am.get_action("machine-cancel").set_enabled(False)
            am.get_action("machine-focus-z").set_enabled(False)
            am.get_action("zero-here").set_enabled(False)
            am.get_action("select-machine").set_enabled(False)

            self.toolbar.machine_warning_box.set_visible(False)
            self.surface.set_laser_dot_visible(False)
        else:
            device_status = active_machine.device_state.status
            conn_status = active_machine.connection_status
            state = active_machine.device_state
            active_driver = active_machine.driver
            is_dummy = isinstance(active_driver, NoDeviceDriver)

            if active_driver and active_driver.state.error:
                self.toolbar.set_machine_warning(
                    active_driver.state.error.title,
                    active_driver.state.error.code,
                    active_driver.state.error.description,
                )
                self.toolbar.machine_warning_box.set_visible(True)
            else:
                self.toolbar.machine_warning_box.set_visible(False)
            am.get_action("machine-settings").set_enabled(True)

            # A job/task is running if the machine is not idle or a UI task is
            # active.
            machine_processing = (
                conn_status == TransportStatus.CONNECTED
                and device_status != DeviceStatus.IDLE
            )

            is_job_or_task_active = (
                machine_processing
                or task_mgr.has_tasks()
                or self.machine_cmd.is_job_running
            )

            am.get_action("machine-home").set_enabled(
                not is_job_or_task_active
            )
            # A switch disconnects the driver: never mid-job or mid-task.
            am.get_action("select-machine").set_enabled(
                not is_job_or_task_active
            )

            can_frame = (
                active_machine.can_frame()
                and doc.has_result()
                and not is_job_or_task_active
            )
            am.get_action("machine-frame").set_enabled(can_frame)

            send_sensitive = (
                not isinstance(active_driver, NoDeviceDriver)
                and (active_driver and not active_driver.state.error)
                and conn_status == TransportStatus.CONNECTED
                and doc.has_result()
                and not is_job_or_task_active
                and not self.doc_editor.pipeline.is_data_stale
            )
            am.get_action("machine-send").set_enabled(send_sensitive)
            if self.machine_cmd.is_job_running:
                self.toolbar.send_button.set_tooltip_text(_("Job running"))
            elif self.doc_editor.pipeline.is_data_stale:
                self.toolbar.send_button.set_tooltip_text(
                    _(
                        "Pipeline needs recalculation before sending. "
                        "Press F5 to recalculate."
                    )
                )
            else:
                self.toolbar.send_button.set_tooltip_text(_("Send to machine"))

            hold_sensitive = device_status in (
                DeviceStatus.RUN,
                DeviceStatus.HOLD,
                DeviceStatus.CYCLE,
            )
            is_holding = device_status == DeviceStatus.HOLD
            am.get_action("machine-hold").set_enabled(hold_sensitive)
            am.get_action("machine-hold").set_state(
                GLib.Variant.new_boolean(is_holding)
            )
            if is_holding:
                self.toolbar.hold_button.set_child(self.toolbar.hold_on_icon)
                self.toolbar.hold_button.set_tooltip_text(_("Resume machine"))
            else:
                self.toolbar.hold_button.set_child(self.toolbar.hold_off_icon)
                self.toolbar.hold_button.set_tooltip_text(_("Pause machine"))

            cancel_sensitive = conn_status == TransportStatus.CONNECTED
            am.get_action("machine-cancel").set_enabled(cancel_sensitive)

            # Update focus button sensitivity
            head = active_machine.get_default_laser_head()
            can_focus = (
                head is not None
                and head.focus_power_percent > 0
                and not is_job_or_task_active
            )
            am.get_action("toggle-focus").set_enabled(can_focus)

            connected = conn_status == TransportStatus.CONNECTED
            am.get_action("machine-focus-z").set_enabled(
                connected
                and bool(active_driver and active_driver.can_focus_z())
                and not is_job_or_task_active
            )
            # Nothing reads the head while a job runs, so the dot
            # would sit where the job started: it is hidden instead.
            show_dot = connected and not self.machine_cmd.is_job_running
            self.surface.set_laser_dot_visible(show_dot)
            if state and show_dot:
                x, y = state.machine_pos[:2]
                if x is not None and y is not None:
                    self.surface.set_laser_dot_position(x, y)

            # WCS UI
            is_g53 = (
                active_machine.active_wcs == active_machine.machine_space_wcs
            )

            # Allow zeroing if connected OR if it's the dummy driver
            can_zero = (
                (connected or is_dummy)
                and not is_g53
                and not is_job_or_task_active
            )
            am.get_action("zero-here").set_enabled(can_zero)

        self._update_scale_actions()
        self._update_test_cut_action()

        # Update actions that don't depend on the machine state
        selected_elements = self.surface.get_selected_elements()
        has_selection = len(selected_elements) > 0

        am.get_action("undo").set_enabled(
            self.doc_editor.history_manager.can_undo()
        )
        am.get_action("redo").set_enabled(
            self.doc_editor.history_manager.can_redo()
        )
        am.get_action("cut").set_enabled(has_selection)
        am.get_action("copy").set_enabled(has_selection)
        am.get_action("paste").set_enabled(self.doc_editor.edit.can_paste())
        am.get_action("asset-paste").set_enabled(
            self.bottom_panel.asset_browser.can_paste_assets()
        )
        am.get_action("select_all").set_enabled(doc.has_workpiece())
        am.get_action("duplicate").set_enabled(has_selection)
        am.get_action("remove").set_enabled(has_selection)
        am.get_action("clear").set_enabled(doc.has_workpiece())

        # Update sensitivity for Grouping actions: Group takes two or
        # more units (an item, or the outermost group it is in); Combine
        # two or more items sharing one parent, none in a group; Ungroup
        # a group, else a Group container or a shape of several paths
        # (counted, not joined at their ends: this runs on every change,
        # and joining thousands of lines takes long). None of them while
        # editing inside a group.
        selected_items = self.surface.get_selected_items()
        item_groups = doc.item_groups
        units = item_groups.units(selected_items)
        editing = self.surface.editing_group is not None
        am.get_action("group").set_enabled(len(units) >= 2 and not editing)

        can_combine = (
            not editing
            and len(selected_items) >= 2
            and len({item.parent for item in selected_items}) == 1
            and not any(
                item_groups.parent_of(item.uid) for item in selected_items
            )
        )
        am.get_action("combine").set_enabled(can_combine)

        can_ungroup = any(
            isinstance(unit, ItemGroup) for unit in units
        ) or any(
            isinstance(item, Group)
            or (
                isinstance(item, WorkPiece)
                and item.boundaries is not None
                and len(item.boundaries.split_into_contours()) > 1
            )
            for item in selected_items
        )
        am.get_action("ungroup").set_enabled(can_ungroup and not editing)

        # Update sensitivity for Layer actions
        can_move_layers = has_selection and len(doc.layers) > 1
        am.get_action("layer-move-up").set_enabled(can_move_layers)
        am.get_action("layer-move-down").set_enabled(can_move_layers)
        am.get_action("move-to-layer").set_enabled(can_move_layers)

        # Update sensitivity for Arrangement actions
        can_distribute = len(self.surface.get_selected_workpieces()) >= 2
        am.get_action("align-h-center").set_enabled(has_selection)
        am.get_action("align-v-center").set_enabled(has_selection)
        am.get_action("align-left").set_enabled(has_selection)
        am.get_action("align-right").set_enabled(has_selection)
        am.get_action("align-top").set_enabled(has_selection)
        am.get_action("align-bottom").set_enabled(has_selection)
        am.get_action("spread-h").set_enabled(can_distribute)
        am.get_action("spread-v").set_enabled(can_distribute)
        self.toolbar.arrange_menu_button.set_sensitive(has_selection)

        # Update sensitivity for Tab buttons
        show_tabs_action = am.get_action("show_tabs")
        has_any_tabs = any(wp.tabs for wp in doc.iter_workpieces())
        show_tabs_action.set_enabled(has_any_tabs)

    def on_machine_warning_clicked(self, sender):
        """Opens the machine settings dialog for the current machine."""
        config = get_context().config
        if not config.machine:
            return
        dialog = MachineSettingsDialog(
            machine=config.machine,
            transient_for=self,
            machine_cmd=self.machine_cmd,
        )
        dialog.present()

    def on_status_bar_clicked(self, sender):
        action = self.action_manager.get_action("toggle_bottom_panel")
        state = action.get_state()
        if state:
            new_state = not state.get_boolean()
            action.change_state(GLib.Variant.new_boolean(new_state))
        else:
            action.change_state(GLib.Variant.new_boolean(True))

    def on_toggle_bottom_panel_state_change(
        self, action: Gio.SimpleAction, value: GLib.Variant
    ):
        is_visible = value.get_boolean()
        action.set_state(value)

        if is_visible:
            self.bottom_panel.set_visible(True)
            self._apply_dock_height()
        else:
            self.bottom_panel.set_visible(False)

        self._save_bottom_panel()

    def _on_narrow_changed(self, _breakpoint, narrow: bool):
        """
        Collapse the sidebar on a narrow window and restore it after.

        Only the view changes: widening again shows the sidebar if,
        and only if, the user had it shown.
        """
        self._narrow = narrow
        visible = not narrow and get_context().config.right_panel_visible
        self._right_pane.set_visible(visible)
        action = self.lookup_action("toggle_right_panel")
        if isinstance(action, Gio.SimpleAction):
            action.set_state(GLib.Variant.new_boolean(visible))

    def _keep_toggles_clear_of_right_pane(self, *_args):
        """The canvas toggles stand beside the right pane, or at the edge."""
        beside = OVERLAY_PANEL_WIDTH + SPACE_GROUP
        self._surface_vis_overlay.set_margin_end(
            SPACE_GROUP + (beside if self._right_pane.get_visible() else 0)
        )

    def _on_canvas_overlay_child_position(
        self, overlay: Gtk.Overlay, child: Gtk.Widget, allocation
    ) -> bool:
        """
        Cap each floating panel at a share of the canvas height.

        The sidebar gets the canvas down to the Preview box's row, and
        its own alignment places it at the top right at its natural size
        inside that. Each panel
        in it is capped at the share and scrolls inside its own card
        past it; the sidebar scrolls only when the two capped panels
        together still overrun the canvas. Every other overlay keeps
        the default placement.
        """
        if child is not self._right_pane:
            return False
        allocation.x = 0
        allocation.y = 0
        allocation.width = overlay.get_width()
        allocation.height = max(
            overlay.get_height() - PREVIEW_ROW, overlay.get_height() // 2
        )
        cap = round(overlay.get_height() * OVERLAY_PANEL_HEIGHT_FRACTION)
        if cap != self._panel_height_cap:
            self._panel_height_cap = cap
            # This runs inside layout: resize the panels after it.
            GLib.idle_add(self._set_panel_height_cap, cap)
        return True

    def _set_panel_height_cap(self, cap: int) -> bool:
        self.workflowview.set_max_height(cap)
        self.item_props_widget.set_max_height(cap)
        return GLib.SOURCE_REMOVE

    def on_toggle_right_panel_state_change(
        self, action: Gio.SimpleAction, value: GLib.Variant
    ):
        """
        Shows or hides the sidebar. On a narrow window, which hides it
        by itself, that is for now and not the user's preference.
        """
        is_visible = value.get_boolean()
        action.set_state(value)
        self._right_pane.set_visible(is_visible)
        if not self._narrow:
            get_context().config.set_right_panel_visible(is_visible)

    def _on_dialog_notification(self, sender, message: str = ""):
        """Shows a toast when requested by a child dialog."""
        show_toast(self.toast_overlay, message, on_shown=self._track_toast)

    def on_quit_action(self, action, parameter):
        self.close()

    def _restore_geometry(self):
        """
        Open at the size this monitor last had, or at the default one.

        The position can only be put back once there is a native
        window to move, so it waits for the first map.
        """
        monitor = get_active_monitor()
        if monitor is None:
            self.set_default_size(1100, 800)
            return
        config = get_context().config
        saved = config.window_geometry.get(
            window_geometry.monitor_key(monitor)
        )
        self.set_default_size(
            *window_geometry.restore_size(
                saved, window_geometry.monitor_workarea(monitor)
            )
        )
        if not saved:
            return
        if saved.get("maximized"):
            self.maximize()
        if "x" in saved and "y" in saved:
            handler_id = 0

            def on_map(_window):
                self.disconnect(handler_id)
                window_geometry.move_window(self, saved["x"], saved["y"])

            handler_id = self.connect("map", on_map)

    def _save_geometry(self):
        """Remember this window's geometry on the monitor it is on."""
        captured = window_geometry.capture(self)
        if captured:
            get_context().config.set_window_geometry(*captured)

    def do_close_request(self):
        """
        Handles the 'close-request' signal to check for unsaved changes.
        For GTK signals, returning True PREVENTS the default handler from
        running (i.e., stops the close). Returning False allows it.
        """
        try:
            self._save_geometry()
            self._save_bottom_panel()
        except OSError:
            logger.exception("Could not save the window's settings")
        if self.doc_editor.is_saved:
            return False  # Allow the window to close

        self.project_cmd.show_unsaved_changes_dialog(
            self._on_close_request_dialog_response
        )
        return True  # Prevent the window from closing until user responds

    def _on_close_request_dialog_response(self, response):
        """Callback for unsaved changes dialog in do_close_request."""
        if response == "cancel":
            return  # Do nothing, window remains open.

        if response == "discard":
            self.destroy()
            return

        if response == "save":
            self.project_cmd.on_save_project(None, None)
            if self.doc_editor.is_saved:
                self.destroy()

    def on_menu_import(self, action, param=None):
        start_interactive_import(self, self.doc_editor)

    def on_open_clicked(self, sender):
        self.on_menu_import(sender)

    def on_clear_clicked(self, action, param):
        self.doc_editor.edit.clear_all_items()

    def on_recalculate_clicked(self, action, param):
        self.doc_editor.pipeline.recalculate()

    def on_force_recalculate_clicked(self, action, param):
        self.doc_editor.pipeline.recalculate(force=True)

    def _run_sanity_check_and_proceed(self, proceed_callback):
        config = get_context().config
        machine = config.machine
        if not machine:
            proceed_callback()
            return

        checker = SanityChecker(machine)

        def _handle_ops(ops):
            report = checker.check(ops, mode=CheckMode.FAST)
            if report.is_clean:
                proceed_callback()
            else:
                dialog = SanityCheckDialog(
                    parent=self,
                    report=report,
                    on_proceed=proceed_callback,
                )
                dialog.present()

        existing = self.doc_editor.pipeline.get_existing_job_handle()
        if existing is not None:
            artifact_store = self.doc_editor.pipeline.artifact_store
            try:
                with artifact_store.checkout_handle(existing) as artifact:
                    if isinstance(artifact, JobArtifact):
                        _handle_ops(artifact.ops)
                        return
            except (OSError, KeyError, ValueError, AttributeError):
                logger.warning("Failed to run sanity check", exc_info=True)
            proceed_callback()
            return

        def _on_artifact_ready(handle, error):
            if error or not handle:
                proceed_callback()
                return
            try:
                artifact_store = self.doc_editor.pipeline.artifact_store
                with artifact_store.checkout_handle(handle) as artifact:
                    if isinstance(artifact, JobArtifact):
                        _handle_ops(artifact.ops)
                        return
            except (OSError, KeyError, ValueError, AttributeError):
                logger.warning("Failed to run sanity check", exc_info=True)
            proceed_callback()

        self.doc_editor.file.assemble_job_in_background(
            when_done=_on_artifact_ready
        )

    def on_export_rd_clicked(self, action, param=None):
        def _proceed():
            initial_name = None
            if self.doc_editor.file_path:
                initial_name = f"{self.doc_editor.file_path.stem}.rd"
            file_dialogs.show_export_rd_dialog(
                self, self._on_export_rd_response, initial_name
            )

        self._run_sanity_check_and_proceed(_proceed)

    def _on_export_rd_response(self, dialog, result, user_data):
        try:
            file = dialog.save_finish(result)
            if not file:
                return
            file_path = Path(file.get_path())
        except GLib.Error as e:
            file_dialogs.log_dialog_error(e, "Error saving file")
            return

        # This is a non-blocking call.
        self.doc_editor.file.export_rd_to_path(file_path)

    def on_export_document_clicked(self, action, param=None):
        initial_name = "document.svg"
        if self.doc_editor.file_path:
            initial_name = f"{self.doc_editor.file_path.stem}.svg"
        file_dialogs.show_export_document_dialog(
            self, self._on_export_document_response, initial_name
        )

    def on_export_object_clicked(self, action, param=None):
        selected = self.surface.get_selected_workpieces()
        if len(selected) == 1:
            file_dialogs.show_export_object_dialog(
                self, self._on_export_object_response, selected[0]
            )
        else:
            self._on_editor_notification(
                self, _("Please select a single object to export.")
            )

    def _on_export_object_response(self, dialog, result, user_data):
        try:
            file = dialog.save_finish(result)
            if not file:
                return
            file_path = Path(file.get_path())

            selected = self.surface.get_selected_workpieces()
            if len(selected) != 1:
                return

            self.doc_editor.file.export_object_to_path(file_path, selected[0])

        except GLib.Error as e:
            file_dialogs.log_dialog_error(e, "Error exporting object")

    def _on_export_document_response(self, dialog, result, user_data):
        try:
            file = dialog.save_finish(result)
            if not file:
                return
            file_path = Path(file.get_path())
        except GLib.Error as e:
            file_dialogs.log_dialog_error(e, "Error exporting document")
            return

        self.doc_editor.file.export_document_to_path(file_path)

    def on_home_clicked(self, action, param):
        config = get_context().config
        if not config.machine:
            return

        # Disable focus mode when homing
        focus_action = self.action_manager.get_action("toggle-focus")
        focus_state = focus_action.get_state()
        if focus_state and focus_state.get_boolean():
            focus_action.change_state(GLib.Variant.new_boolean(False))

        self.machine_cmd.home(config.machine)

    def _run_machine_job(self, job_coroutine: Coroutine):
        """
        Wraps a machine job coroutine in an asyncio.Task and handles
        its completion or failure.
        """
        fut = asyncio.run_coroutine_threadsafe(job_coroutine, task_mgr.loop)
        # Handle the result (or exception) of the task on the main
        # thread: the done callback runs on the task thread, and the
        # handler updates actions and widgets.
        fut.add_done_callback(
            lambda f: task_mgr.schedule_on_main_thread(
                self._on_job_future_done, f
            )
        )

    def on_frame_clicked(self, action, param):
        config = get_context().config
        if not config.machine:
            return

        # Disable focus mode when framing
        focus_action = self.action_manager.get_action("toggle-focus")
        focus_state = focus_action.get_state()
        if focus_state and focus_state.get_boolean():
            focus_action.change_state(GLib.Variant.new_boolean(False))

        # Get the coroutine object for the framing job
        job_coro = self.machine_cmd.frame_job(
            config.machine, on_progress=self._on_job_progress_updated
        )
        # Run the job using the helper
        self._run_machine_job(job_coro)

    def on_go_scale_clicked(self, action, param):
        # The jog panel's button owns Go Scale, including the Stop it
        # turns into while a scale runs.
        self.bottom_panel.jog_widget.go_scale_btn.emit("clicked")

    def on_cut_scale_clicked(self, action, param):
        # Pressing the panel's button asks for confirmation there.
        self.bottom_panel.jog_widget.cut_scale_btn.emit("clicked")

    def _update_scale_actions(self, *args):
        """
        Enable the Go Scale and Cut Scale actions exactly when the jog
        panel's buttons are, and say why when they are not.
        """
        jog = self.bottom_panel.jog_widget
        if not jog.machine or not jog.machine.is_connected():
            reason = _("{name}: connect to the machine first")
        elif not self.machine_cmd.has_job_ops:
            reason = _("{name}: the job has no operations")
        elif jog.go_scale_btn.get_sensitive():
            # Only a running scale, whose Go Scale is its Stop, leaves
            # Go Scale enabled and Cut Scale not.
            reason = _("{name}: a scale is already running")
        else:
            reason = _("{name}: not available right now")
        for action_name, name, panel_button, button in (
            (
                "machine-go-scale",
                _("Go Scale"),
                jog.go_scale_btn,
                self.toolbar.go_scale_button,
            ),
            (
                "machine-cut-scale",
                _("Cut Scale"),
                jog.cut_scale_btn,
                self.toolbar.cut_scale_button,
            ),
        ):
            enabled = panel_button.get_sensitive()
            self.action_manager.get_action(action_name).set_enabled(enabled)
            if enabled:
                button.set_tooltip_text(panel_button.get_tooltip_text())
            else:
                button.set_tooltip_text(reason.format(name=name))

    def _test_cut_step(self):
        """
        The step a test cut takes its settings from: the first visible
        step with a power on the active layer, or None.
        """
        workflow = self.doc_editor.doc.active_layer.workflow
        if workflow is None:
            return None
        for step in workflow.steps:
            if step.visible and getattr(step, "power", None) is not None:
                return step
        return None

    def _update_test_cut_action(self):
        """Enable Test Cut when it can run, and say why when not."""
        machine = get_context().config.machine
        if not machine or not machine.is_connected():
            reason = _("Test Cut: connect to the machine first")
        elif not self.machine_cmd.has_job_ops:
            reason = _("Test Cut: the job has no operations")
        elif self._test_cut_step() is None:
            reason = _("Test Cut: the active layer has no visible laser step")
        elif machine.driver is not None and machine.driver.state.error:
            reason = _("Test Cut: the machine reports an error")
        elif (
            self.machine_cmd.is_job_running
            or task_mgr.has_tasks()
            or machine.device_state.status != DeviceStatus.IDLE
        ):
            reason = _("Test Cut: the machine is busy")
        else:
            reason = None
        self.action_manager.get_action("machine-test-cut").set_enabled(
            reason is None
        )
        self.toolbar.test_cut_button.set_tooltip_text(
            reason or _("Cut a test square at the active layer's settings")
        )

    def on_test_cut_clicked(self, action, param):
        """Ask before a test cut, showing where it goes."""
        # Pressed again while a spot is being picked: start over.
        self.surface.set_test_cut_pick_mode(False)
        machine = get_context().config.machine
        step = self._test_cut_step()
        # Also reached from a picked spot, which no action guards.
        test_cut = self.action_manager.get_action("machine-test-cut")
        if not machine or step is None or not test_cut.get_enabled():
            self.surface.hide_test_cut_marker()
            return
        offset = self._test_cut_offset or default_test_cut_offset(
            machine.start_corner
        )
        self.surface.show_test_cut_marker(offset)
        # The sheet shows this copy and Cut cuts it, so what is cut is
        # what was shown, whatever changes while the sheet is up.
        _doc, confirmed = snapshot_for_test_cut(step)

        def cut():
            # Locked from Cut, not from job_started, which comes only
            # after the head has moved to the spot.
            self._set_inspector_locked(True)
            self.machine_cmd.run_test_cut(
                machine,
                confirmed,
                offset,
                self.bottom_panel.jog_widget.jog_speed_base,
                on_done=self._on_send_done,
            )

        dialog = TestCutDialog(
            self.doc_editor.doc.active_layer.name,
            confirmed.cut_speed,
            confirmed.power,
            confirmed.min_power,
            on_cut=cut,
            on_pick=lambda: self.surface.set_test_cut_pick_mode(True),
            transient_for=self,
        )
        dialog.connect("response", self._on_test_cut_response)
        dialog.present()

    def _on_test_cut_response(self, dialog, response):
        """The marker stays up only while a spot is being picked."""
        if response != "pick":
            self.surface.hide_test_cut_marker()

    def _on_test_cut_spot_picked(self, sender, *, offset):
        """Remember the picked spot and ask again, with it."""
        self._test_cut_offset = offset
        self.on_test_cut_clicked(None, None)

    def _on_test_cut_pick_cancelled(self, sender):
        """No spot picked: no test cut."""
        self.surface.set_test_cut_pick_mode(False)
        self.surface.hide_test_cut_marker()

    def on_send_clicked(self, action, param):
        config = get_context().config
        machine = config.machine
        if not machine:
            return

        def _run(start_at: tuple[float, float] | None):
            focus_action = self.action_manager.get_action("toggle-focus")
            focus_state = focus_action.get_state()
            if focus_state and focus_state.get_boolean():
                focus_action.change_state(GLib.Variant.new_boolean(False))

            # Crawford mode's "last job's start position" adds the
            # move there; the jog panel's speed, as Go Scale uses.
            premove = {}
            if start_at is not None:
                jog = self.bottom_panel.jog_widget
                premove = {
                    "start_at": start_at,
                    "premove_speed": jog.jog_speed_base,
                }
            # The panel's Start goes the same way, so one guard
            # refuses a second Start from either.
            self.machine_cmd.run_send_job(
                machine,
                on_progress=self._on_job_progress_updated,
                on_done=self._on_send_done,
                **premove,
            )

        def _proceed():
            request_start(self, machine, _run)

        self._run_sanity_check_and_proceed(_proceed)

    def on_hold_state_change(
        self, action: Gio.SimpleAction, value: GLib.Variant
    ):
        """
        Handles the 'change-state' signal for the 'hold' action.
        This is the correct handler for a stateful action.
        """
        config = get_context().config
        if not config.machine:
            return
        is_requesting_hold = value.get_boolean()
        self.machine_cmd.set_hold(config.machine, is_requesting_hold)
        action.set_state(value)

    def on_cancel_clicked(self, action, param):
        config = get_context().config
        if not config.machine:
            return
        self.machine_cmd.cancel_job(config.machine)

    def on_focus_z_clicked(self, action, param):
        config = get_context().config
        if not config.machine:
            return

        # Disable focus mode when focusing, as Home does
        focus_action = self.action_manager.get_action("toggle-focus")
        focus_state = focus_action.get_state()
        if focus_state and focus_state.get_boolean():
            focus_action.change_state(GLib.Variant.new_boolean(False))

        self.machine_cmd.focus_z(config.machine)

    def on_toggle_focus_state_change(
        self, action: Gio.SimpleAction, value: GLib.Variant
    ):
        """
        Handles the 'change-state' signal for the 'toggle-focus' action.
        This toggles the laser focus mode on/off.
        """
        config = get_context().config
        if not config.machine:
            return

        is_focus_on = value.get_boolean()
        head = config.machine.get_default_laser_head()
        if head is None:
            action.set_state(GLib.Variant.new_boolean(False))
            return

        if is_focus_on:
            self.machine_cmd.set_focus_power(head, head.focus_power_percent)
        else:
            self.machine_cmd.set_focus_power(head, 0)
        action.set_state(value)

    def _on_laser_power_changed(self, sender, *, head, percent):
        focus_action = self.action_manager.get_action("toggle-focus")
        if focus_action is None:
            return
        is_on = percent > 0
        focus_action.set_state(GLib.Variant.new_boolean(is_on))

    def on_elements_deleted(self, sender, elements: list[CanvasElement]):
        """Handles the deletion signal from the WorkSurface."""
        items_to_delete = [
            elem.data for elem in elements if isinstance(elem.data, DocItem)
        ]
        if items_to_delete:
            self.doc_editor.edit.remove_items(
                items_to_delete, "Delete item(s)"
            )

    def on_cut_requested(self, sender, items: list[DocItem]):
        """Handles the 'cut-requested' signal from the WorkSurface."""
        self.doc_editor.edit.cut_items(items)
        self.drag_drop_cmd.claim_clipboard()
        self._update_actions_and_ui()

    def on_copy_requested(self, sender, items: list[DocItem]):
        """
        Handles the 'copy-requested' signal from the WorkSurface.
        """
        self.doc_editor.edit.copy_items(items)
        self.drag_drop_cmd.claim_clipboard()
        self._update_actions_and_ui()

    def on_paste_requested(self, sender, *args):
        """
        Handles the 'paste-requested' signal from the WorkSurface.
        Checks for image data on system clipboard first, then falls back
        to workpiece paste.
        """
        # Priority 1: Check if system clipboard contains image data. A
        # hidden layer takes nothing: paste_items below says so.
        if (
            self.doc_editor.doc.active_layer.visible
            and self.drag_drop_cmd.handle_clipboard_paste()
        ):
            return

        # Priority 2: Standard workpiece paste
        newly_pasted = self.doc_editor.edit.paste_items()
        if newly_pasted:
            self.surface.select_items(newly_pasted)
        self._update_actions_and_ui()

    def on_select_all(self, action, param):
        """
        Selects all top-level items (workpieces and groups) in the document.
        """
        self.surface.select_all()

    def on_duplicate_requested(self, sender, items: list[DocItem]):
        """
        Handles the 'duplicate-requested' signal from the WorkSurface.
        """
        newly_duplicated = self.doc_editor.edit.duplicate_items(items)
        if newly_duplicated:
            self.surface.select_items(newly_duplicated)

    def on_menu_cut(self, action, param):
        selection = self.surface.get_selected_items()
        if selection:
            self.doc_editor.edit.cut_items(list(selection))
            self.drag_drop_cmd.claim_clipboard()
            self._update_actions_and_ui()

    def on_menu_copy(self, action, param):
        selection = self.surface.get_selected_items()
        if selection:
            self.doc_editor.edit.copy_items(list(selection))
            self.drag_drop_cmd.claim_clipboard()
            self._update_actions_and_ui()

    def on_menu_duplicate(self, action, param):
        selection = self.surface.get_selected_items()
        if selection:
            newly_duplicated = self.doc_editor.edit.duplicate_items(
                list(selection)
            )
            if newly_duplicated:
                self.surface.select_items(newly_duplicated)

    def on_menu_remove(self, action, param):
        items = self.surface.get_selected_items()
        if items:
            self.doc_editor.edit.remove_items(list(items))

    def show_about_dialog(self, action, param):
        dialog = AboutDialog(transient_for=self)
        dialog.present()

    def show_job_history(self, action, param):
        """Opens Machine > Job History for the active machine."""
        JobHistoryWindow(self, transient_for=self).present()

    def _on_stop_pressed(self, *args):
        self.job_history_recorder.stop_pressed()

    def start_when_settled(self):
        """
        Starts the document once its job is ready, through
        win.machine-send like Start: its checks, the sanity check and,
        in Crawford mode, the Start sheet all come first. Job
        history's Run Again, right after a load.
        """
        editor = self.doc_editor
        doc = editor.doc

        def on_settled(sender):
            editor.document_settled.disconnect(on_settled)
            # After every other settled handler has updated Start.
            GLib.idle_add(self._start_settled_doc, doc)

        if editor.is_processing:
            editor.document_settled.connect(on_settled, weak=False)
        else:
            GLib.idle_add(self._start_settled_doc, doc)

    def _start_settled_doc(self, doc):
        if self.doc_editor.doc is not doc:
            return GLib.SOURCE_REMOVE
        if self.action_manager.get_action("machine-send").get_enabled():
            self.activate_action("win.machine-send", None)
        else:
            self._on_editor_notification(
                self,
                message=_(
                    "The job is loaded, but the machine cannot start it "
                    "now."
                ),
            )
        return GLib.SOURCE_REMOVE

    def show_getting_started(self, action, param):
        """Opens the first-run guide, whether or not it was seen."""
        guide = self._getting_started
        if guide is None or not guide.get_visible():
            guide = GettingStartedWindow(transient_for=self)
            self._getting_started = guide
        guide.present()

    def maybe_show_getting_started(self, scripted: bool):
        """
        Opens the first-run guide if it has never been closed. Closing
        it plays 'Your first cut', unless that tour has ended before.
        """
        if should_show_getting_started(get_context().config, scripted):
            self.show_getting_started(None, None)
            self._getting_started.connect(
                "close-request", self._on_first_guide_closed
            )

    def _on_first_guide_closed(self, guide) -> bool:
        # After the guide is gone, not while it is still closing.
        GLib.idle_add(self._play_first_tour)
        return False

    def _play_first_tour(self) -> bool:
        if (
            self.get_mapped()
            and self.tour is None
            and FIRST_CUT.id not in get_context().config.tours
        ):
            TourRunner(self, FIRST_CUT).start()
        return GLib.SOURCE_REMOVE

    def show_tours(self, action, param):
        """Opens Help > Tours, the list of guided tours."""
        ToursWindow(self, transient_for=self).present()

    def start_tour(self, action, param):
        """Plays the guided tour whose id param holds."""
        tour = TOURS.get(param.get_string())
        if tour is not None:
            TourRunner(self, tour).start()

    def on_save_debug_log(self, action, param):
        DebugLogDialog(
            parent=self,
            editor=self.doc_editor,
            on_saved=lambda name: self._on_editor_notification(
                self,
                _("Debug log saved to {path}").format(path=name),
            ),
            on_error=lambda msg: self._on_editor_notification(self, msg),
        ).present()

    def show_settings(self, action, param):
        dialog = SettingsWindow(transient_for=self)
        dialog.present()
        dialog.connect("close-request", self._on_settings_dialog_closed)

    def show_machine_settings(self, action, param):
        """Opens the machine settings dialog for the current machine."""
        config = get_context().config
        if not config.machine:
            return
        dialog = MachineSettingsDialog(
            machine=config.machine,
            transient_for=self,
            machine_cmd=self.machine_cmd,
        )
        dialog.present()

    def _on_settings_dialog_closed(self, dialog):
        logger.debug("Settings dialog closed")
        self.surface.grab_focus()  # re-enables keyboard shortcuts

    def _on_job_time_updated(self, sender, *, total_seconds):
        self._time_estimate_overlay.set_estimated_time(total_seconds)

    def _exit_job_preview(self):
        """Leave the job preview, if it is on; the bar resets with it."""
        self._time_estimate_overlay.preview_bar.reset()

    def _on_job_preview_toggled(self, sender, *, active: bool):
        # Whatever was shown or asked for before is over.
        self._job_preview_request += 1
        self._job_preview_handle = None
        self.surface.clear_job_preview()
        if active:
            # The same job a Start checks out: same handle, same ops.
            self.doc_editor.pipeline.generate_job_artifact(
                when_done=partial(
                    self._on_job_preview_artifact, self._job_preview_request
                )
            )

    def _on_job_preview_artifact(
        self,
        request: int,
        handle: BaseArtifactHandle | None,
        error: Exception | None,
    ):
        """
        The job is ready: preview its ops. Runs on the main thread,
        from the pipeline's job generation or straight from the
        request when the job is current.
        """
        if request != self._job_preview_request:
            # The preview was left, or asked for again, since.
            return
        if handle is None:
            logger.info(f"No job to preview: {error}")
            self._exit_job_preview()
            return
        pipeline = self.doc_editor.pipeline
        try:
            with pipeline.artifact_store.checkout_handle(handle) as artifact:
                assert isinstance(artifact, JobArtifact)
                model = JobPreviewModel.from_ops_lazily(
                    artifact.ops, pipeline.machine, artifact.time_estimate
                )
            # All of a big job's segments at once would hold the main
            # thread for a third of a second: a slice now, the rest in
            # idle time, and whatever playback reaches first on demand.
            building = model.build(_JOB_PREVIEW_SLICE)
        except Exception:
            # This runs inside the pipeline's job_generation_finished:
            # a raise here would skip the listeners after it, a waiting
            # Start among them.
            logger.exception("Job preview failed")
            self._exit_job_preview()
            return
        self._job_preview_handle = handle
        self.surface.set_job_preview(model)
        self._time_estimate_overlay.preview_bar.load(
            model.total_time, model.start_time
        )
        if building:
            GLib.idle_add(self._on_job_preview_build, request, model)

    def _on_job_preview_build(
        self, request: int, model: JobPreviewModel
    ) -> bool:
        """One slice of a shown preview's build, in idle time."""
        if request != self._job_preview_request:
            # The preview was left, or asked for again, since.
            return GLib.SOURCE_REMOVE
        if model.build(_JOB_PREVIEW_SLICE):
            return GLib.SOURCE_CONTINUE
        return GLib.SOURCE_REMOVE

    def _on_job_preview_time_changed(self, sender, *, time: float):
        self.surface.set_job_preview_time(time)

    def _on_job_preview_playing_changed(self, sender, *, playing: bool):
        """Playback runs on the canvas' frame clock."""
        if playing and self._job_preview_tick_id is None:
            self._job_preview_frame_us = None
            self._job_preview_tick_id = self.surface.add_tick_callback(
                self._on_job_preview_tick
            )
        elif not playing and self._job_preview_tick_id is not None:
            self.surface.remove_tick_callback(self._job_preview_tick_id)
            self._job_preview_tick_id = None

    def _on_job_preview_tick(self, widget, frame_clock) -> bool:
        """One frame of playback: the time since the last one, played."""
        now = frame_clock.get_frame_time()
        last, self._job_preview_frame_us = self._job_preview_frame_us, now
        if last is not None:
            self._time_estimate_overlay.preview_bar.advance(
                (now - last) / 1_000_000
            )
        return GLib.SOURCE_CONTINUE
