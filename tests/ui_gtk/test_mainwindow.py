# flake8: noqa: E402
import asyncio
import copy
import logging
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, PropertyMock, call, patch

import pytest
import yaml
from raygeo.ops import Ops

# Platform-Specific Setup
if sys.platform.startswith("linux"):
    if not os.environ.get("DISPLAY"):
        pytest.skip(
            "DISPLAY not set on Linux, skipping UI tests. Run with xvfb-run.",
            allow_module_level=True,
        )


# Gtk imports must happen AFTER the platform setup and display check.
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, GLib, Gtk

from swiftcut.context import get_context
from swiftcut.machine.cmd import MachineCmd, default_test_cut_offset
from swiftcut.machine.driver.driver import (
    DeviceError,
    DeviceState,
    DeviceStatus,
)
from swiftcut.machine.transport import TransportStatus
from swiftcut.shared.tasker import task_mgr
from swiftcut.ui_gtk.canvas2d.elements.testcut_marker import (
    square_from_corner,
)
from swiftcut.ui_gtk.layout import OVERLAY_PANEL_WIDTH
from swiftcut.ui_gtk.mainwindow import MainWindow

logger = logging.getLogger(__name__)


# Helper functions adapted for robust testing


def process_events_for_duration(duration_sec: float):
    """
    Processes all pending GTK events for a given duration without blocking.
    """
    end_time = time.monotonic() + duration_sec
    context = GLib.main_context_default()
    while time.monotonic() < end_time:
        while context.pending():
            context.iteration(False)
        time.sleep(0.01)


def wait_for_document_to_settle(window: MainWindow, timeout: int = 45) -> bool:
    """
    Waits for the 'document_settled' signal in a thread-safe manner.
    """
    settled_event = threading.Event()

    def on_settled(sender):
        logger.info("Received 'document_settled' signal.")
        settled_event.set()

    handler_id = window.doc_editor.document_settled.connect(on_settled)

    logger.info("Waiting for document to settle...")
    start_time = time.monotonic()

    while not settled_event.is_set():
        process_events_for_duration(0.1)
        if time.monotonic() - start_time > timeout:
            logger.error("Timeout waiting for document_settled signal.")
            window.doc_editor.document_settled.disconnect(handler_id)
            return False

    window.doc_editor.document_settled.disconnect(handler_id)
    return window.doc_editor.doc.has_result()


@pytest.fixture
def assets_path() -> Path:
    return Path(__file__).parent.parent


@pytest.fixture
def test_file_path(assets_path: Path) -> Path:
    path = assets_path / "image" / "png" / "color.png"
    assert path.exists()
    return path


@pytest.fixture
def app_and_window(ui_context_initializer, request):
    """Sets up the Adw.Application and MainWindow without blocking."""
    win = None

    class TestApp(Adw.Application):
        def do_activate(self):
            nonlocal win
            win = MainWindow(application=self)
            win.set_default_size(1280, 800)
            self.win = win

    test_name = request.node.name.replace("_", "-")
    app_id = f"org.swiftcut.swiftcut.test.{test_name}"
    app = TestApp(application_id=app_id)
    app.register(None)
    app.activate()
    process_events_for_duration(0.5)

    assert hasattr(app, "win") and app.win is not None
    win = app.win
    win.present()
    process_events_for_duration(0.5)

    yield app, win

    # Teardown
    if win:
        win.doc_editor.cleanup()
        win.destroy()
        app.quit()
    process_events_for_duration(0.2)


# The toolbar's machine controls. Go Scale and Cut Scale press the jog
# panel's buttons, so the toolbar follows their state rather than
# deciding it again.


def _toolbar_action_names(toolbar) -> list[str]:
    """The action names of the toolbar's buttons, left to right."""
    names = []
    child = toolbar.get_first_child()
    while child is not None:
        if isinstance(child, Gtk.Actionable) and child.get_action_name():
            names.append(child.get_action_name())
        child = child.get_next_sibling()
    return names


def _icon_file(button) -> str:
    """The icon file an icon-only button shows."""
    image = button.get_child()
    assert isinstance(image, Gtk.Image)
    return image.get_gicon().get_file().get_basename()


@contextmanager
def _connected(machine, has_ops: bool):
    """Present the machine as connected, with or without job ops."""
    status = machine.connection_status
    machine.connection_status = TransportStatus.CONNECTED
    try:
        with (
            patch.object(type(machine), "is_connected", return_value=True),
            patch.object(
                MachineCmd,
                "has_job_ops",
                new_callable=PropertyMock,
                return_value=has_ops,
            ),
        ):
            yield
    finally:
        machine.connection_status = status


def _refresh(win: MainWindow):
    """Run the jog panel's state pass, then the window's."""
    win.bottom_panel.jog_widget._update_button_sensitivity()
    win._update_actions_and_ui()


@pytest.mark.ui
def test_toolbar_has_no_laser_pulse_button(app_and_window):
    _app, win = app_and_window

    assert not hasattr(win.toolbar, "focus_button")
    assert "win.toggle-focus" not in _toolbar_action_names(win.toolbar)


@pytest.mark.ui
def test_the_canvas_toggles_stay_off_the_top_ruler(app_and_window):
    _app, win = app_and_window
    ruler = win.surface._axis_renderer.get_x_axis_height()

    assert win._surface_vis_overlay.get_margin_top() >= ruler


@pytest.mark.ui
def test_a_toast_stays_off_the_machine_controls(app_and_window):
    _app, win = app_and_window
    if not win.bottom_panel.get_visible():
        win.activate_action("win.toggle_bottom_panel", None)
        process_events_for_duration(0.3)

    win._on_editor_notification(win, "A message as long as they get here.")
    process_events_for_duration(0.6)

    def find_toast(widget):
        if widget.get_css_name() == "toast":
            return widget
        child = widget.get_first_child()
        while child is not None:
            if found := find_toast(child):
                return found
            child = child.get_next_sibling()
        return None

    toast = find_toast(win.toast_overlay)
    assert toast is not None
    _ok, shown = toast.compute_bounds(win)
    _ok, panel = win.bottom_panel.compute_bounds(win)
    assert panel.get_height() > 0
    assert shown.get_y() + shown.get_height() <= panel.get_y()


@pytest.mark.ui
def test_the_progress_text_stays_off_the_machine_controls(app_and_window):
    """It lay on the head's position and took the clicks of a button."""
    _app, win = app_and_window
    if not win.bottom_panel.get_visible():
        win.activate_action("win.toggle_bottom_panel", None)
        process_events_for_duration(0.3)

    task = MagicMock()
    task.get_message.return_value = "Generating machine code"
    win._update_status_message([task])
    process_events_for_duration(0.3)

    label = win._status_message_label
    assert label.get_mapped()
    assert not label.get_can_target()
    _ok, shown = label.compute_bounds(win)
    _ok, panel = win.bottom_panel.compute_bounds(win)
    assert panel.get_height() > 0
    assert shown.get_y() + shown.get_height() <= panel.get_y()
    # The other corner is the Preview box's.
    assert shown.get_x() + shown.get_width() < win.get_width() / 2
    for opacity in (1, 0):
        win.progress_bar.set_opacity(opacity)
        assert label.get_opacity() == opacity
    win._update_status_message([])
    assert not label.get_visible()


def _toggles_and_pane_agree(win) -> bool:
    """The button, the pane and the room left for it say the same."""
    shown = win._right_pane.get_visible()
    beside = win._surface_vis_overlay.get_margin_end() > OVERLAY_PANEL_WIDTH
    button = win._surface_vis_overlay.side_panel_button
    return shown == beside == button.get_active()


@pytest.mark.ui
def test_the_side_panel_has_a_button_on_the_canvas(app_and_window):
    _app, win = app_and_window
    config = get_context().config
    preference = config.right_panel_visible
    button = win._surface_vis_overlay.side_panel_button
    assert _toggles_and_pane_agree(win)

    # Collapsed by a small window, the button brings the panel back,
    # and what is done there is not the preference for a big one.
    win._on_narrow_changed(None, True)
    assert not win._right_pane.get_visible()
    assert _toggles_and_pane_agree(win)
    for _press in range(2):
        shown = win._right_pane.get_visible()
        button.activate_action("win.toggle_right_panel", None)
        assert win._right_pane.get_visible() is not shown
        assert _toggles_and_pane_agree(win)
        assert config.right_panel_visible is preference

    win._on_narrow_changed(None, False)
    assert win._right_pane.get_visible() is preference
    assert _toggles_and_pane_agree(win)


@pytest.mark.ui
def test_a_hidden_side_panel_stays_hidden_at_launch(
    ui_context_initializer, request
):
    get_context().config.set_right_panel_visible(False)
    try:
        _app, win = request.getfixturevalue("app_and_window")

        assert not win._right_pane.get_visible()
        assert _toggles_and_pane_agree(win)
    finally:
        get_context().config.set_right_panel_visible(True)


@pytest.mark.ui
def test_scale_buttons_take_the_frame_slot(app_and_window):
    _app, win = app_and_window

    names = _toolbar_action_names(win.toolbar)

    assert names[names.index("win.machine-home") :] == [
        "win.machine-home",
        "win.machine-go-scale",
        "win.machine-cut-scale",
        "win.machine-test-cut",
        "win.machine-send",
        "win.machine-hold",
        "win.machine-cancel",
    ]
    # Frame keeps its action for the Machine menu.
    assert win.action_manager.get_action("machine-frame") is not None


@pytest.mark.ui
def test_toolbar_control_icons(app_and_window):
    """
    Go Scale and Cut Scale are icon-only, with the jog panel's glyphs;
    Home, Start, Pause and Stop keep theirs.
    """
    _app, win = app_and_window
    toolbar = win.toolbar

    assert _icon_file(toolbar.home_button) == "home-symbolic.svg"
    assert _icon_file(toolbar.go_scale_button) == "frame-symbolic.svg"
    assert _icon_file(toolbar.cut_scale_button) == "laser-on-symbolic.svg"
    assert _icon_file(toolbar.send_button) == "send-symbolic.svg"
    assert _icon_file(toolbar.hold_button) == "pause-symbolic.svg"
    assert _icon_file(toolbar.cancel_button) == "stop-symbolic.svg"


@pytest.mark.ui
def test_scale_actions_say_why_they_are_disabled(app_and_window):
    _app, win = app_and_window
    am = win.action_manager
    toolbar = win.toolbar
    machine = win.bottom_panel.jog_widget.machine
    assert machine is not None

    assert not am.get_action("machine-go-scale").get_enabled()
    assert not am.get_action("machine-cut-scale").get_enabled()
    assert not toolbar.go_scale_button.get_sensitive()
    assert not toolbar.cut_scale_button.get_sensitive()
    assert toolbar.go_scale_button.get_tooltip_text() == (
        "Go Scale: connect to the machine first"
    )
    assert toolbar.cut_scale_button.get_tooltip_text() == (
        "Cut Scale: connect to the machine first"
    )

    # The panel buttons stay insensitive here; only the reason moves.
    with _connected(machine, has_ops=False):
        _refresh(win)

        assert not am.get_action("machine-go-scale").get_enabled()
        assert not am.get_action("machine-cut-scale").get_enabled()
        assert toolbar.go_scale_button.get_tooltip_text() == (
            "Go Scale: the job has no operations"
        )
        assert toolbar.cut_scale_button.get_tooltip_text() == (
            "Cut Scale: the job has no operations"
        )

    # A panel that has not caught up yet is not a running scale.
    with _connected(machine, has_ops=True):
        win._update_scale_actions()

        assert not am.get_action("machine-go-scale").get_enabled()
        assert toolbar.go_scale_button.get_tooltip_text() == (
            "Go Scale: not available right now"
        )
        assert toolbar.cut_scale_button.get_tooltip_text() == (
            "Cut Scale: not available right now"
        )


@pytest.mark.ui
def test_go_scale_action_runs_and_then_stops_the_panel_scale(
    app_and_window,
):
    _app, win = app_and_window
    am = win.action_manager
    toolbar = win.toolbar
    machine = win.bottom_panel.jog_widget.machine

    with (
        _connected(machine, has_ops=True),
        patch.object(win.machine_cmd, "run_go_scale") as run_go_scale,
        patch.object(win.machine_cmd, "cancel_job") as cancel_job,
    ):
        _refresh(win)
        assert am.get_action("machine-go-scale").get_enabled()
        assert am.get_action("machine-cut-scale").get_enabled()
        assert toolbar.go_scale_button.get_tooltip_text() == (
            "Traverse the job outline with the laser off"
        )
        assert toolbar.cut_scale_button.get_tooltip_text() == (
            "Cut a rectangle around the job outline"
        )

        toolbar.go_scale_button.emit("clicked")

        run_go_scale.assert_called_once()
        assert run_go_scale.call_args.args[0] is machine
        # While it runs, Go Scale is the panel's Stop.
        assert am.get_action("machine-go-scale").get_enabled()
        assert toolbar.go_scale_button.get_tooltip_text() == (
            "Stop the running scale"
        )
        assert not am.get_action("machine-cut-scale").get_enabled()
        assert toolbar.cut_scale_button.get_tooltip_text() == (
            "Cut Scale: a scale is already running"
        )

        toolbar.go_scale_button.emit("clicked")

        cancel_job.assert_called_once_with(machine)
        assert run_go_scale.call_count == 1


@pytest.mark.ui
def test_cut_scale_action_asks_for_confirmation_first(app_and_window):
    _app, win = app_and_window
    machine = win.bottom_panel.jog_widget.machine

    with (
        _connected(machine, has_ops=True),
        patch.object(win.machine_cmd, "run_cut_scale") as run_cut_scale,
        patch(
            "swiftcut.ui_gtk.machine.jog_widget.CutScaleDialog"
        ) as dialog_cls,
    ):
        _refresh(win)

        win.toolbar.cut_scale_button.emit("clicked")

        dialog_cls.return_value.present.assert_called_once()
        run_cut_scale.assert_not_called()

        confirm = dialog_cls.call_args.args[1]
        confirm(1200, 0.5)

        run_cut_scale.assert_called_once()
        assert run_cut_scale.call_args.args[:3] == (machine, 1200, 0.5)


@pytest.mark.ui
def test_start_is_disabled_while_a_job_runs(app_and_window):
    """Both Starts, toolbar and panel, follow MachineCmd's job state."""
    _app, win = app_and_window
    jog = win.bottom_panel.jog_widget
    machine = jog.machine
    send = win.action_manager.get_action("machine-send")

    with (
        _connected(machine, has_ops=True),
        patch.object(
            MachineCmd,
            "is_job_running",
            new_callable=PropertyMock,
            return_value=True,
        ),
    ):
        win.machine_cmd.job_state_changed.send(win.machine_cmd)

        assert not send.get_enabled()
        assert win.toolbar.send_button.get_tooltip_text() == "Job running"
        assert not jog.start_btn.get_sensitive()
        assert jog.start_btn.get_tooltip_text() == "Job running"

    with _connected(machine, has_ops=True):
        win.machine_cmd.job_state_changed.send(win.machine_cmd)

        assert win.toolbar.send_button.get_tooltip_text() != "Job running"
        assert jog.start_btn.get_sensitive()
        assert jog.start_btn.get_tooltip_text() == "Start job"


@pytest.mark.ui
def test_both_starts_go_through_one_guarded_method(app_and_window):
    """The toolbar's Send and the panel's Start reach run_send_job."""
    _app, win = app_and_window
    jog = win.bottom_panel.jog_widget
    machine = get_context().config.machine
    assert jog.machine is machine

    with (
        patch.object(
            win,
            "_run_sanity_check_and_proceed",
            side_effect=lambda proceed: proceed(),
        ),
        patch.object(win.machine_cmd, "run_send_job") as run_send_job,
    ):
        win.on_send_clicked(None, None)
        jog.start_btn.emit("clicked")

    assert [c.args for c in run_send_job.call_args_list] == [
        (machine,),
        (machine,),
    ]


@pytest.mark.ui
def test_with_crawford_mode_both_starts_ask_where_to_start(app_and_window):
    """
    Both Starts open the sheet; its answers reach the one guarded
    run_send_job, "current" exactly as a Start without the mode.
    """
    _app, win = app_and_window
    jog = win.bottom_panel.jog_widget
    machine = get_context().config.machine
    get_context().config.set_crawford_mode(True)
    machine.last_job_start = (120.0, 80.0)
    jog.jog_speed_base = 3000

    with (
        patch.object(
            win,
            "_run_sanity_check_and_proceed",
            side_effect=lambda proceed: proceed(),
        ),
        patch.object(win.machine_cmd, "run_send_job") as run_send_job,
        patch(
            "swiftcut.ui_gtk.machine.start_position_dialog."
            "StartPositionDialog"
        ) as dialog_cls,
    ):
        win.on_send_clicked(None, None)
        jog.start_btn.emit("clicked")

        assert run_send_job.call_count == 0
        assert [c.args[0] for c in dialog_cls.call_args_list] == [
            (120.0, 80.0),
            (120.0, 80.0),
        ]
        toolbar_run, panel_run = (
            c.args[1] for c in dialog_cls.call_args_list
        )
        toolbar_run(None)
        panel_run(None)
        toolbar_run((120.0, 80.0))
        panel_run((120.0, 80.0))

    progress = win._on_job_progress_updated
    done = win._on_send_done
    assert run_send_job.call_args_list == [
        call(machine, on_progress=progress, on_done=done),
        call(machine),
        call(
            machine,
            on_progress=progress,
            on_done=done,
            start_at=(120.0, 80.0),
            premove_speed=3000,
        ),
        call(machine, start_at=(120.0, 80.0), premove_speed=3000),
    ]


@pytest.mark.ui
def test_both_stop_buttons_cancel_through_one_method(app_and_window):
    """The toolbar's Stop and the jog panel's reach one cancel_job."""
    _app, win = app_and_window
    jog = win.bottom_panel.jog_widget
    machine = jog.machine
    assert jog.machine_cmd is win.machine_cmd

    with (
        _connected(machine, has_ops=True),
        patch.object(win.machine_cmd, "cancel_job") as cancel_job,
    ):
        _refresh(win)
        assert win.action_manager.get_action("machine-cancel").get_enabled()

        win.toolbar.cancel_button.emit("clicked")
        jog.stop_btn.emit("clicked")

        assert cancel_job.call_args_list == [
            ((machine,),),
            ((machine,),),
        ]


@pytest.mark.ui
def test_the_head_dot_hides_while_a_job_runs(app_and_window):
    """
    Nothing reads the head while a job runs (MOTION_AUDIT.md,
    2026-10-29), so the canvas hides the dot rather than leave it
    where the job started, does not move it, and shows it again at
    the head afterwards.
    """
    _app, win = app_and_window
    machine = win.bottom_panel.jog_widget.machine
    surface = win.surface
    before = DeviceState(machine_pos=(10.0, 20.0, 0.0))
    after = DeviceState(machine_pos=(40.0, 30.0, 0.0))

    with (
        _connected(machine, has_ops=True),
        patch.object(machine, "device_state", before),
    ):
        win.machine_cmd.job_state_changed.send(win.machine_cmd)
        assert surface._laser_dot.visible
        assert surface._laser_dot_pos_mm == (10.0, 20.0)

        with (
            patch.object(
                MachineCmd,
                "is_job_running",
                new_callable=PropertyMock,
                return_value=True,
            ),
            patch.object(machine, "device_state", after),
        ):
            win.machine_cmd.job_state_changed.send(win.machine_cmd)
            assert not surface._laser_dot.visible
            surface._on_machine_state_changed(machine, after)
            win._update_actions_and_ui()
            assert not surface._laser_dot.visible
            assert surface._laser_dot_pos_mm == (10.0, 20.0)

        with patch.object(machine, "device_state", after):
            win.machine_cmd.job_state_changed.send(win.machine_cmd)
            assert surface._laser_dot.visible
            assert surface._laser_dot_pos_mm == (40.0, 30.0)


# The test cut: a 10 mm square at the active layer's settings, asked
# for first, where the canvas marks it.


def _with_laser_step(win):
    """Give the active layer one contour step, 45%/20% at 20 mm/s."""
    from swiftcut.core.step_registry import step_registry

    step = step_registry.get("ContourStep").create(get_context(), name="cut")
    step.set_power(0.45)
    step.set_min_power(0.2)
    step.set_cut_speed(1200)
    win.doc_editor.doc.active_layer.workflow.set_steps([step])
    return step


@contextmanager
def _test_cut_ready(machine):
    """Connected, idle, with ops, and no task running."""
    with (
        _connected(machine, has_ops=True),
        patch.object(
            machine, "device_state", DeviceState(status=DeviceStatus.IDLE)
        ),
        patch(
            "swiftcut.ui_gtk.mainwindow.task_mgr.has_tasks",
            return_value=False,
        ),
    ):
        yield


@contextmanager
def _test_cut_sheets(win, start=(60.0, 80.0)):
    """
    Record the real sheets the test cut opens, without showing them,
    on a job whose start corner is at start.
    """
    from swiftcut.ui_gtk.machine import testcut_dialog

    real = testcut_dialog.TestCutDialog
    sheets = []

    def make(*args, **kwargs):
        sheets.append(real(*args, **kwargs))
        return sheets[-1]

    with (
        patch("swiftcut.ui_gtk.mainwindow.TestCutDialog", side_effect=make),
        patch.object(real, "present"),
        patch.object(win.surface, "job_start_corner", return_value=start),
    ):
        yield sheets


@pytest.mark.ui
def test_test_cut_says_why_it_is_disabled(app_and_window):
    _app, win = app_and_window
    action = win.action_manager.get_action("machine-test-cut")
    button = win.toolbar.test_cut_button
    machine = win.bottom_panel.jog_widget.machine
    step = _with_laser_step(win)
    _refresh(win)

    assert not action.get_enabled()
    assert button.get_tooltip_text() == (
        "Test Cut: connect to the machine first"
    )

    with _connected(machine, has_ops=False):
        _refresh(win)
        assert not action.get_enabled()
        assert button.get_tooltip_text() == (
            "Test Cut: the job has no operations"
        )

    with _test_cut_ready(machine):
        step.set_visible(False)
        _refresh(win)
        assert not action.get_enabled()
        assert button.get_tooltip_text() == (
            "Test Cut: the active layer has no visible laser step"
        )

        step.set_visible(True)
        with patch.object(
            MachineCmd,
            "is_job_running",
            new_callable=PropertyMock,
            return_value=True,
        ):
            win.machine_cmd.job_state_changed.send(win.machine_cmd)
            assert not action.get_enabled()
            assert button.get_tooltip_text() == (
                "Test Cut: the machine is busy"
            )

        # Like Start: not while the controller is busy on its own.
        with patch.object(
            machine, "device_state", DeviceState(status=DeviceStatus.RUN)
        ):
            _refresh(win)
            assert not action.get_enabled()
            assert button.get_tooltip_text() == (
                "Test Cut: the machine is busy"
            )

        # Like Start: not while the driver reports an error.
        error = DeviceError(1, "Door open", "Close the lid.")
        with patch.object(
            machine.driver,
            "state",
            DeviceState(status=DeviceStatus.IDLE, error=error),
        ):
            _refresh(win)
            assert not action.get_enabled()
            assert button.get_tooltip_text() == (
                "Test Cut: the machine reports an error"
            )

        win.machine_cmd.job_state_changed.send(win.machine_cmd)
        assert action.get_enabled()
        assert button.get_tooltip_text() == (
            "Cut a test square at the active layer's settings"
        )

        win.doc_editor.doc.active_layer.workflow.set_steps([])
        _refresh(win)
        assert not action.get_enabled()


@pytest.mark.ui
def test_test_cut_asks_first_then_cuts_at_the_default_spot(app_and_window):
    """
    Not a Start: the sheet's Cut goes to run_test_cut, never to the
    Start path, at the default spot and the jog panel's speed.
    """
    _app, win = app_and_window
    jog = win.bottom_panel.jog_widget
    machine = jog.machine
    step = _with_laser_step(win)
    jog.jog_speed_base = 3000
    offset = default_test_cut_offset(machine.start_corner)
    marker = win.surface._test_cut_marker

    with (
        _test_cut_ready(machine),
        _test_cut_sheets(win) as sheets,
        patch.object(win.machine_cmd, "run_test_cut") as run_test_cut,
        patch.object(win.machine_cmd, "run_send_job") as run_send_job,
        patch("swiftcut.ui_gtk.mainwindow.request_start") as request_start,
    ):
        _refresh(win)
        win.toolbar.test_cut_button.emit("clicked")

        (sheet,) = sheets
        assert win.doc_editor.doc.active_layer.name in sheet.get_body()
        assert "20.0 mm/s" in sheet.get_body()
        assert "Max Power 45%" in sheet.get_body()
        assert "Min Power 20%" in sheet.get_body()
        assert marker.visible
        assert win._right_pane.get_sensitive()
        run_test_cut.assert_not_called()

        sheet.response("cut")

        # Locked at Cut, before the head moves to the spot.
        assert not win._right_pane.get_sensitive()

    ((sent_machine, confirmed, sent_offset, speed),) = [
        c.args for c in run_test_cut.call_args_list
    ]
    assert (sent_machine, sent_offset, speed) == (machine, offset, 3000)
    assert run_test_cut.call_args.kwargs == {"on_done": win._on_send_done}
    # A copy of the step, as the sheet showed it.
    assert confirmed is not step
    assert confirmed.uid == step.uid
    assert (confirmed.power, confirmed.min_power, confirmed.cut_speed) == (
        0.45,
        0.2,
        1200,
    )
    run_send_job.assert_not_called()
    request_start.assert_not_called()
    assert not marker.visible


@pytest.mark.ui
def test_test_cut_cuts_what_the_sheet_showed(app_and_window):
    """A step edited while the sheet is up: the shown values are cut."""
    _app, win = app_and_window
    machine = win.bottom_panel.jog_widget.machine
    step = _with_laser_step(win)

    with (
        _test_cut_ready(machine),
        _test_cut_sheets(win) as sheets,
        patch.object(win.machine_cmd, "run_test_cut") as run_test_cut,
    ):
        _refresh(win)
        win.toolbar.test_cut_button.emit("clicked")
        step.set_power(0.9)
        step.set_min_power(0.8)
        step.set_cut_speed(3000)

        sheets[0].response("cut")

    confirmed = run_test_cut.call_args.args[1]
    assert "Max Power 45%" in sheets[0].get_body()
    assert (confirmed.power, confirmed.min_power, confirmed.cut_speed) == (
        0.45,
        0.2,
        1200,
    )


@pytest.mark.ui
def test_test_cut_pressed_while_picking_starts_over(app_and_window):
    """Pick mode ends on entry, whatever happens next."""
    _app, win = app_and_window
    machine = win.bottom_panel.jog_widget.machine
    _with_laser_step(win)
    surface = win.surface

    with (
        _test_cut_ready(machine),
        _test_cut_sheets(win) as sheets,
        patch.object(win.machine_cmd, "run_test_cut"),
    ):
        _refresh(win)
        win.toolbar.test_cut_button.emit("clicked")
        sheets[0].response("pick")
        assert surface._test_cut_pick_mode

        win.toolbar.test_cut_button.emit("clicked")

        assert not surface._test_cut_pick_mode
        assert len(sheets) == 2


@pytest.mark.ui
def test_cancel_cuts_nothing_and_hides_the_marker(app_and_window):
    _app, win = app_and_window
    machine = win.bottom_panel.jog_widget.machine
    _with_laser_step(win)

    with (
        _test_cut_ready(machine),
        _test_cut_sheets(win) as sheets,
        patch.object(win.machine_cmd, "run_test_cut") as run_test_cut,
    ):
        _refresh(win)
        win.toolbar.test_cut_button.emit("clicked")
        assert win.surface._test_cut_marker.visible

        sheets[0].response("cancel")

    run_test_cut.assert_not_called()
    assert not win.surface._test_cut_marker.visible


@pytest.mark.ui
def test_a_picked_spot_is_cut_and_kept_for_the_session(app_and_window):
    _app, win = app_and_window
    machine = win.bottom_panel.jog_widget.machine
    _with_laser_step(win)
    surface = win.surface
    marker = surface._test_cut_marker
    picked = (5.0, -40.0)

    with (
        _test_cut_ready(machine),
        _test_cut_sheets(win) as sheets,
        patch.object(win.machine_cmd, "run_test_cut") as run_test_cut,
    ):
        _refresh(win)
        win.toolbar.test_cut_button.emit("clicked")
        sheets[0].response("pick")

        # The sheet is gone, the marker stays while a spot is picked.
        assert surface._test_cut_pick_mode
        assert marker.visible
        run_test_cut.assert_not_called()

        surface.test_cut_spot_picked.send(surface, offset=picked)

        assert not surface._test_cut_pick_mode
        assert len(sheets) == 2
        # The start corner is at (60, 80): the square's is at (65, 40).
        assert marker.visible
        assert marker.rect() == pytest.approx(
            square_from_corner((65.0, 40.0), machine.start_corner, 10.0)
        )
        sheets[1].response("cut")
        assert run_test_cut.call_args.args[2] == picked

        win.toolbar.test_cut_button.emit("clicked")
        assert len(sheets) == 3
        sheets[2].response("cut")

    assert run_test_cut.call_count == 2
    assert run_test_cut.call_args.args[2] == picked


@pytest.mark.ui
def test_giving_up_on_a_spot_cuts_nothing(app_and_window):
    _app, win = app_and_window
    machine = win.bottom_panel.jog_widget.machine
    _with_laser_step(win)
    surface = win.surface

    with (
        _test_cut_ready(machine),
        _test_cut_sheets(win) as sheets,
        patch.object(win.machine_cmd, "run_test_cut") as run_test_cut,
    ):
        _refresh(win)
        win.toolbar.test_cut_button.emit("clicked")
        sheets[0].response("pick")

        surface.test_cut_pick_cancelled.send(surface)

        assert len(sheets) == 1

    run_test_cut.assert_not_called()
    assert not surface._test_cut_pick_mode
    assert not surface._test_cut_marker.visible
    assert win._test_cut_offset is None


# Focus Z runs from the dock's Laser tab, which offers nothing else.


@pytest.mark.ui
def test_laser_tab_focus_runs_only_when_connected_and_idle(app_and_window):
    _app, win = app_and_window
    action = win.action_manager.get_action("machine-focus-z")
    laser = win.bottom_panel.laser_control
    focus = laser._focus_btn
    machine = laser.machine
    assert focus.get_action_name() == "win.machine-focus-z"

    with (
        patch.object(type(machine.driver), "can_focus_z", return_value=True),
        patch(
            "swiftcut.ui_gtk.mainwindow.task_mgr.has_tasks",
            return_value=False,
        ),
    ):
        win._update_actions_and_ui()
        assert not action.get_enabled()
        assert not focus.get_sensitive()

        idle = DeviceState(status=DeviceStatus.IDLE)
        with (
            _connected(machine, has_ops=False),
            patch.object(machine, "device_state", idle),
        ):
            win._update_actions_and_ui()
            assert action.get_enabled()
            assert focus.get_sensitive()

            with patch.object(
                MachineCmd,
                "is_job_running",
                new_callable=PropertyMock,
                return_value=True,
            ):
                win._update_actions_and_ui()
                assert not action.get_enabled()
                assert not focus.get_sensitive()

            win._update_actions_and_ui()
            with patch.object(win.machine_cmd, "focus_z") as focus_z:
                focus.emit("clicked")
            focus_z.assert_called_once_with(machine)


@pytest.mark.ui
def test_focus_z_turns_the_focus_laser_off_first(app_and_window):
    _app, win = app_and_window
    machine = win.bottom_panel.laser_control.machine
    head = machine.get_default_laser_head()
    toggle_focus = win.action_manager.get_action("toggle-focus")
    sent = MagicMock()

    with (
        patch.object(
            win.machine_cmd, "set_focus_power", sent.set_focus_power
        ),
        patch.object(win.machine_cmd, "focus_z", sent.focus_z),
    ):
        toggle_focus.set_state(GLib.Variant.new_boolean(True))
        win.on_focus_z_clicked(
            win.action_manager.get_action("machine-focus-z"), None
        )

    assert not toggle_focus.get_state().get_boolean()
    assert sent.mock_calls == [
        call.set_focus_power(head, 0),
        call.focus_z(machine),
    ]


@pytest.mark.ui
def test_laser_tab_focus_needs_a_driver_that_can_focus(app_and_window):
    _app, win = app_and_window
    machine = win.bottom_panel.laser_control.machine
    idle = DeviceState(status=DeviceStatus.IDLE)

    with (
        patch.object(type(machine.driver), "can_focus_z", return_value=False),
        _connected(machine, has_ops=False),
        patch.object(machine, "device_state", idle),
    ):
        win._update_actions_and_ui()

        assert not win.action_manager.get_action(
            "machine-focus-z"
        ).get_enabled()


def _menu_actions(menu) -> list[str]:
    """Every action name in a menu model, including submenus/sections."""
    actions = []
    for i in range(menu.get_n_items()):
        action = menu.get_item_attribute_value(
            i, "action", GLib.VariantType.new("s")
        )
        if action is not None:
            actions.append(action.get_string())
        for link in ("submenu", "section"):
            child = menu.get_item_link(i, link)
            if child is not None:
                actions.extend(_menu_actions(child))
    return actions


def _submenu(menu, label: str):
    """The submenu of a top-level menu entry, by its label."""
    for i in range(menu.get_n_items()):
        title = menu.get_item_attribute_value(
            i, "label", GLib.VariantType.new("s")
        )
        if title is not None and title.get_string() == label:
            return menu.get_item_link(i, "submenu")
    raise AssertionError(f"no {label} menu")


@pytest.mark.ui
def test_machine_menu_offers_only_what_ruida_runs(app_and_window):
    """No macros, no clear alarm: the Ruida driver runs neither."""
    _app, win = app_and_window

    machine_menu = _submenu(win.menu_model, "_Machine")
    entries = [
        a for a in _menu_actions(machine_menu) if a.startswith("win.machine")
    ]

    assert entries == [
        "win.machine-home",
        "win.machine-frame",
        "win.machine-test-cut",
        "win.machine-send",
        "win.machine-hold",
        "win.machine-cancel",
        "win.machine-settings",
    ]


@pytest.mark.ui
def test_export_means_the_ruida_job(app_and_window):
    """The File menu, the toolbar's export button and the primary+E
    shortcut all export the .rd job; there is no G-code export."""
    from swiftcut.ui_gtk.actions import SHORTCUTS
    from swiftcut.ui_gtk.shared.keyboard import PRIMARY_ACCEL

    _app, win = app_and_window

    file_menu = _submenu(win.menu_model, "_File")
    entries = [
        a
        for a in _menu_actions(file_menu)
        if not a.startswith("win.open-recent")
    ]
    assert entries == [
        "win.new",
        "win.open",
        "win.save",
        "win.save-as",
        "win.import",
        "win.export-rd",
        "win.export_document",
        "win.quit",
    ]
    assert win.toolbar.export_button.get_action_name() == "win.export-rd"
    assert win.toolbar.export_button.get_tooltip_text() == (
        "Export Ruida job (.rd)"
    )
    assert [
        name
        for name, accel in SHORTCUTS.items()
        if accel == f"{PRIMARY_ACCEL}e"
    ] == ["win.export-rd"]


@pytest.mark.ui
def test_laser_tab_holds_only_focus_z(app_and_window):
    """No pulse controls: the Ruida driver cannot fire a pulse."""
    _app, win = app_and_window
    laser = win.bottom_panel.laser_control

    rows = []
    child = laser._group.get_first_child()
    stack = [child] if child is not None else []
    while stack:
        widget = stack.pop()
        if isinstance(widget, Adw.PreferencesRow):
            rows.append(widget.get_title())
        nxt = widget.get_next_sibling()
        if nxt is not None:
            stack.append(nxt)
        inner = widget.get_first_child()
        if inner is not None:
            stack.append(inner)

    assert rows == ["Focus Z"]


@pytest.mark.ui
def test_console_is_a_log_with_no_command_line(app_and_window):
    """RuidaDriver.run_raw sends nothing, so there is nothing to type."""
    _app, win = app_and_window
    console = win.bottom_panel.console

    editable = []
    stack = [console.get_first_child()]
    while stack:
        widget = stack.pop()
        if widget is None:
            continue
        if isinstance(widget, Gtk.TextView) and widget.get_editable():
            editable.append(widget)
        stack.append(widget.get_next_sibling())
        stack.append(widget.get_first_child())

    assert editable == []
    assert not console.terminal.get_editable()


@pytest.mark.ui
def test_zero_axes_row_has_no_z(app_and_window):
    """The Ruida driver ignores a Z work offset."""
    _app, win = app_and_window
    panel = win.bottom_panel

    labels = []
    stack = [panel.zero_row.get_first_child()]
    while stack:
        widget = stack.pop()
        if widget is None:
            continue
        if isinstance(widget, Gtk.Button) and widget.get_label():
            labels.append(widget.get_label())
        stack.append(widget.get_next_sibling())
        stack.append(widget.get_first_child())

    assert "X" in labels and "Y" in labels
    assert "Z" not in labels


@pytest.mark.ui
def test_help_menu_has_no_donate_entry(app_and_window):
    _app, win = app_and_window

    actions = _menu_actions(win.menu_model)
    assert "win.about" in actions
    assert "win.donate" not in actions

    assert win.lookup_action("about") is not None
    assert win.lookup_action("donate") is None


@pytest.mark.ui
def test_window_title_tooltip_credits_the_author_and_names_about(
    app_and_window,
):
    _app, win = app_and_window

    title = win.header_bar.get_title_widget()

    assert isinstance(title, Adw.WindowTitle)
    assert title.get_tooltip_text() == (
        "SwiftCut, made by Martín Calderón. Press F1 for About."
    )


# The machine switcher. Both bundled profiles are put on the inert
# NoDeviceDriver, so a switch runs end to end with no hardware.


@pytest.fixture
def bundled_machines(ui_context_initializer):
    """ilab-614 and ilab-626 on the NoDeviceDriver, ilab-614 active."""
    from swiftcut.machine.models.default_profile import (
        ILAB_614_PROFILE,
        ILAB_626_PROFILE,
    )
    from swiftcut.machine.models.machine import Machine

    context = ui_context_initializer
    machines = []
    for profile in (ILAB_614_PROFILE, ILAB_626_PROFILE):
        data = copy.deepcopy(profile)
        data["machine"]["driver"] = "NoDeviceDriver"
        data["machine"]["auto_connect"] = False
        machine = Machine.from_dict(data, context=context)
        context.machine_mgr.add_machine(machine)
        machines.append(machine)
    context.config.set_machine(machines[0])
    return machines


def _wait_for(condition, timeout_sec: float = 10.0):
    end_time = time.monotonic() + timeout_sec
    while not condition():
        assert time.monotonic() < end_time, "timed out"
        process_events_for_duration(0.05)


def _settled():
    return not task_mgr.has_tasks()


def _menu_labels(menu) -> list[str]:
    return [
        menu.get_item_attribute_value(
            i, "label", GLib.VariantType.new("s")
        ).get_string()
        for i in range(menu.get_n_items())
    ]


@pytest.mark.ui
def test_machine_menu_and_panel_list_exactly_the_two_machines(
    bundled_machines, app_and_window
):
    """The inert placeholder machine is never offered."""
    _app, win = app_and_window
    ilab_614, ilab_626 = bundled_machines
    section = win.menu_model.machines_section

    assert _menu_labels(section) == ["ilab-614", "ilab-626"]
    assert [
        section.get_item_attribute_value(
            i, "target", GLib.VariantType.new("s")
        ).get_string()
        for i in range(section.get_n_items())
    ] == [ilab_614.id, ilab_626.id]
    machine_menu = _submenu(win.menu_model, "_Machine")
    assert _menu_actions(machine_menu).count("win.select-machine") == 2

    button = win.bottom_panel.machine_button
    assert button.get_menu_model() is section
    assert button.get_visible()
    assert button.get_label() == "ilab-614"
    assert win.bottom_panel.wcs_group.get_title() == "Machine"
    assert win.action_manager.get_action(
        "select-machine"
    ).get_state().get_string() == (ilab_614.id)


@pytest.mark.ui
def test_without_bundled_machines_the_switcher_is_hidden(app_and_window):
    _app, win = app_and_window

    assert win.menu_model.machines_section.get_n_items() == 0
    assert not win.bottom_panel.machine_button.get_visible()


@pytest.mark.ui
def test_select_machine_switches_the_machine_bed_and_header(
    bundled_machines, app_and_window
):
    _app, win = app_and_window
    ilab_614, ilab_626 = bundled_machines
    context = get_context()
    action = win.action_manager.get_action("select-machine")
    assert win.surface._tracked_axis_extents == (1400.0, 900.0)
    _wait_for(_settled)
    win._update_actions_and_ui()
    assert action.get_enabled()

    win.activate_action(
        "win.select-machine", GLib.Variant.new_string(ilab_626.id)
    )
    _wait_for(lambda: context.config.machine is ilab_626 and _settled())

    assert win.surface._tracked_axis_extents == (900.0, 900.0)
    assert win.bottom_panel.machine_button.get_label() == "ilab-626"
    assert action.get_state().get_string() == ilab_626.id
    assert win.doc_editor.pipeline.machine is ilab_626
    # The old machine is released, and nothing listens to it any more.
    assert not context.machine_mgr.controllers[ilab_614.id].driver.did_setup
    assert ilab_614.connection_status == TransportStatus.DISCONNECTED
    assert win.doc_editor._on_machine_changed not in list(
        ilab_614.changed.receivers_for(ilab_614)
    )
    with open(context.config_mgr.filepath) as f:
        assert yaml.safe_load(f)["machine"] == ilab_626.id


@pytest.mark.ui
def test_select_machine_is_disabled_while_a_job_or_task_runs(
    bundled_machines, app_and_window
):
    """A switch disconnects the driver: never under a job or a task."""
    _app, win = app_and_window
    _ilab_614, ilab_626 = bundled_machines
    action = win.action_manager.get_action("select-machine")
    machine_mgr = get_context().machine_mgr
    _wait_for(_settled)

    with patch.object(
        MachineCmd,
        "is_job_running",
        new_callable=PropertyMock,
        return_value=True,
    ):
        win._update_actions_and_ui()
        assert not action.get_enabled()

        with patch.object(machine_mgr, "set_active_machine") as switch:
            win.on_select_machine(
                action, GLib.Variant.new_string(ilab_626.id)
            )
            switch.assert_not_called()

    with patch.object(task_mgr._instance, "has_tasks", return_value=True):
        win._update_actions_and_ui()
        assert not action.get_enabled()

    win._update_actions_and_ui()
    assert action.get_enabled()


# The document and the machine it meets.


def _bed_notices(editor):
    """Records the machine and bed notices the editor sends."""
    notices = []

    def on_notice(sender, message, persistent=False, **kwargs):
        if "bed" in message or message.startswith("Last run on"):
            notices.append((message, persistent))

    editor.notification_requested.connect(on_notice, weak=False)
    return notices


def _add_piece(doc, name, size, pos):
    from swiftcut.core.workpiece import WorkPiece

    wp = WorkPiece(name=name)
    wp.set_size(*size)
    wp.pos = pos
    doc.active_layer.add_child(wp)
    return wp


@pytest.mark.ui
def test_a_job_start_records_the_machine_on_the_document(app_and_window):
    _app, win = app_and_window
    editor = win.doc_editor
    machine = get_context().config.machine
    editor.mark_as_saved()
    assert editor.doc.last_machine is None

    win._on_job_started(win.machine_cmd)

    assert editor.doc.last_machine == machine.name
    assert not editor.is_saved

    # Run again on the same machine: nothing to save.
    editor.mark_as_saved()
    win._on_job_started(win.machine_cmd)
    assert editor.is_saved
    win._on_send_done()


@pytest.mark.ui
def test_a_switch_to_the_smaller_bed_flags_the_pieces_off_it(
    bundled_machines, app_and_window
):
    """Nothing is scaled or moved; the pieces off the bed are selected."""
    _app, win = app_and_window
    _ilab_614, ilab_626 = bundled_machines
    doc = win.doc_editor.doc
    wide = _add_piece(doc, "Wide", (1200.0, 100.0), (100.0, 100.0))
    _add_piece(doc, "Small", (100.0, 100.0), (100.0, 300.0))
    wide_matrix = wide.matrix.copy()
    notices = _bed_notices(win.doc_editor)
    _wait_for(_settled)
    win._update_actions_and_ui()

    win.activate_action(
        "win.select-machine", GLib.Variant.new_string(ilab_626.id)
    )
    _wait_for(
        lambda: get_context().config.machine is ilab_626 and _settled()
    )

    assert notices == [
        ("1 shape lies outside the ilab-626 bed (900 x 900 mm).", True)
    ]
    assert win.surface.get_selected_workpieces() == [wide]
    assert wide.matrix == wide_matrix


@pytest.mark.ui
def test_a_machine_notice_is_dismissed_when_the_machine_changes(
    bundled_machines, app_and_window
):
    """ "Last run on ilab-614; this is ilab-626." must not outlive the
    machine it was about."""
    _app, win = app_and_window
    ilab_614, ilab_626 = bundled_machines
    context = get_context()
    _wait_for(_settled)
    win.activate_action(
        "win.select-machine", GLib.Variant.new_string(ilab_626.id)
    )
    _wait_for(lambda: context.config.machine is ilab_626 and _settled())
    win._on_editor_notification(
        None, "Last run on ilab-614; this is ilab-626.", persistent=True
    )
    process_events_for_duration(0.3)
    stale = [
        t for t in win._active_toasts if t.get_title().startswith("Last run")
    ]
    assert stale

    win.activate_action(
        "win.select-machine", GLib.Variant.new_string(ilab_614.id)
    )
    _wait_for(lambda: context.config.machine is ilab_614 and _settled())
    process_events_for_duration(0.3)

    assert not [
        t for t in win._active_toasts if t.get_title().startswith("Last run")
    ]


@pytest.mark.ui
def test_a_wide_project_opened_on_ilab_626_is_flagged(
    bundled_machines, app_and_window, tmp_path
):
    """A 1200 mm-wide project last run on ilab-614, opened with
    ilab-626 active: both notices, the wide piece selected, nothing
    scaled or moved."""
    _app, win = app_and_window
    ilab_614, ilab_626 = bundled_machines
    context = get_context()
    editor = win.doc_editor
    wide = _add_piece(editor.doc, "Wide", (1200.0, 100.0), (100.0, 100.0))
    wide_matrix = wide.matrix.copy()
    editor.doc.last_machine = ilab_614.name
    path = tmp_path / "wide.ryp"
    assert editor.file.save_project_to_path(path)
    _wait_for(_settled)
    win._update_actions_and_ui()
    win.activate_action(
        "win.select-machine", GLib.Variant.new_string(ilab_626.id)
    )
    _wait_for(lambda: context.config.machine is ilab_626 and _settled())
    notices = _bed_notices(editor)

    # Not into the user's own Gtk recent files list.
    with patch.object(win.project_cmd, "add_to_recent_manager"):
        win.load_project(path)
    process_events_for_duration(0.2)

    assert notices == [
        ("Last run on ilab-614; this is ilab-626.", True),
        ("1 shape lies outside the ilab-626 bed (900 x 900 mm).", True),
    ]
    [loaded] = editor.doc.all_workpieces
    assert loaded.matrix == wide_matrix
    assert win.surface.get_selected_workpieces() == [loaded]


# Toasts asked for from the task thread.

BED_WARNINGS = 200


@pytest.mark.ui
def test_bed_warnings_from_the_task_thread_toast_on_the_main_thread(
    app_and_window,
):
    """
    A job's bed overrun warning is sent from the task thread, as a
    Start sends it. Every toast it shows is built and added to the
    overlay on the GTK main thread.
    """
    _app, win = app_and_window
    machine = get_context().config.machine
    bed_w, bed_h = machine.axis_extents
    assert bed_w > 0 and bed_h > 0
    ops = Ops()
    ops.move_to(0, 0, 0)
    ops.line_to(3 * bed_w, 3 * bed_h, 0)
    built, added, senders = [], [], []
    build = Adw.Toast.new
    overlay = win.toast_overlay
    add = overlay.add_toast

    def recording_build(message):
        built.append(threading.current_thread())
        return build(message)

    def recording_add(toast):
        added.append(threading.current_thread())
        # Off the main thread this is the crash itself: record only.
        if threading.current_thread() is threading.main_thread():
            add(toast)

    async def warn():
        senders.append(threading.current_thread())
        for _ in range(BED_WARNINGS):
            win.machine_cmd._warn_if_job_overruns_bed(ops, machine)

    with (
        patch.object(Adw.Toast, "new", side_effect=recording_build),
        patch.object(overlay, "add_toast", side_effect=recording_add),
    ):
        sent = asyncio.run_coroutine_threadsafe(warn(), task_mgr.loop)
        _wait_for(
            lambda: sent.done() and len(added) >= BED_WARNINGS,
            timeout_sec=30.0,
        )
        sent.result()
        # Let the shown toast be allocated and drawn.
        process_events_for_duration(0.5)

    main = threading.main_thread()
    assert senders and senders[0] is not main
    assert len(built) == len(added) == BED_WARNINGS
    assert sum(t is not main for t in added) == 0
    assert sum(t is not main for t in built) == 0

    win._on_surface_transform_end(None)
    process_events_for_duration(0.3)
    assert win._active_toasts == []


@pytest.mark.ui
def test_bed_warnings_from_the_task_thread_raise_no_gtk_criticals():
    """
    The same warnings in a process that aborts on any Gtk-CRITICAL,
    as the crash began with one: the toasts are shown without one.
    """
    root = Path(__file__).resolve().parents[2]
    test = (
        f"{Path(__file__).resolve()}::"
        "test_bed_warnings_from_the_task_thread_toast_on_the_main_thread"
    )
    env = dict(os.environ, G_DEBUG="fatal-criticals", PYTHONPATH=str(root))
    result = subprocess.run(
        [
            sys.executable,
            *("-m", "pytest", "-q", "-p", "no:cacheprovider", "-m", "ui"),
            test,
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.ui
def test_a_machine_job_ends_on_the_main_thread(app_and_window):
    """
    Frame runs its job on the task thread. What follows it updates
    actions and widgets, so it runs on the GTK main thread.
    """
    _app, win = app_and_window
    updated_on = []
    update = win._update_actions_and_ui

    def recording_update():
        updated_on.append(threading.current_thread())
        if threading.current_thread() is threading.main_thread():
            update()

    async def job():
        return None

    with patch.object(
        win, "_update_actions_and_ui", side_effect=recording_update
    ):
        win._run_machine_job(job())
        _wait_for(lambda: updated_on)

    assert updated_on == [threading.main_thread()]
