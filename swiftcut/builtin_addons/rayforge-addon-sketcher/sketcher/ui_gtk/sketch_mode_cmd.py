import logging
from gettext import gettext as _
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional, cast

from gi.repository import GLib

from swiftcut.core.undo import ListItemCommand
from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.asset_cmd import UpdateAssetCommand
from swiftcut.ui_gtk.doceditor import file_dialogs

from ..core.sketch import Sketch

if TYPE_CHECKING:
    from swiftcut.core.doc import Doc
    from swiftcut.doceditor.editor import DocEditor
    from swiftcut.ui_gtk.mainwindow import MainWindow

    from .studio import SketchStudio

logger = logging.getLogger(__name__)


def _get_sketch_studio() -> Optional["SketchStudio"]:
    """Get the SketchStudio instance, avoiding circular imports."""
    from . import get_sketch_studio

    return get_sketch_studio()


def _working_copy(sketch: Sketch) -> Sketch:
    """What the studio edits; Finish writes it back to the project."""
    return Sketch.from_dict(sketch.to_dict())


class SketchModeCmd:
    """Handles commands for entering, exiting, and managing sketch mode."""

    def __init__(self, win: "MainWindow", editor: "DocEditor"):
        self._win = win
        self._editor = editor
        self.active_sketch_workpiece: WorkPiece | None = None
        self._is_editing_new_sketch = False
        # The copy open in the studio, what it was when it was opened, and
        # its project's document.
        self._open_sketch: Sketch | None = None
        self._opened_as: dict[str, Any] = {}
        self._opened_from: Doc | None = None

    def _open_in(self, studio: "SketchStudio", sketch: Sketch):
        self._open_sketch = _working_copy(sketch)
        self._opened_from = self._editor.doc
        studio.set_sketch(self._open_sketch)
        self._opened_as = self._open_sketch.to_dict()

    def _leave_open_sketch(self, studio: "SketchStudio"):
        """
        Before another sketch is opened: what was drawn in the one still
        open is kept, as Finish does.
        """
        working = self._open_sketch
        if working is None or self._opened_from is not self._editor.doc:
            return
        studio.commit_tool()
        if working.to_dict() != self._opened_as:
            self.on_sketch_finished(studio, sketch=working)
        else:
            self.exit_sketch_mode()

    def _is_open(self, sketch: Sketch) -> bool:
        return (
            self._open_sketch is not None
            and self._open_sketch.uid == sketch.uid
            and self._opened_from is self._editor.doc
        )

    def enter_sketch_mode(
        self, workpiece: WorkPiece, is_new_sketch: bool = False
    ):
        """Switches the view to the SketchStudio to edit a workpiece."""
        sketch = None
        if workpiece.geometry_provider_uid:
            sketch = cast(
                Sketch | None,
                self._editor.doc.get_asset_by_uid(
                    workpiece.geometry_provider_uid
                ),
            )

        if not sketch:
            logger.warning("Attempted to edit a non-sketch workpiece.")
            return

        try:
            sketch_studio = _get_sketch_studio()
            if not sketch_studio:
                logger.error("SketchStudio not initialized")
                return

            if self._is_open(sketch):
                return  # It stays open, with what was drawn in it.
            self._leave_open_sketch(sketch_studio)
            self.active_sketch_workpiece = workpiece
            self._is_editing_new_sketch = is_new_sketch
            self._open_in(sketch_studio, sketch)
            self._win.open_modal_page("sketch")

            self._win.menubar.set_menu_model(sketch_studio.menu_model)
            self._win.insert_action_group("sketch", sketch_studio.action_group)
            self._attach_controller(sketch_studio.shortcut_controller)
        except Exception:
            logger.exception("Failed to load sketch for editing")

    def _attach_controller(self, controller):
        """
        Adds the studio's shortcut controller to the window once. A
        second New Sketch or Edit Sketch while a sketch is open used to
        add it again, which GTK refuses with a CRITICAL.
        """
        if controller.get_widget() is None:
            self._win.add_controller(controller)

    def exit_sketch_mode(self):
        """Returns to the main 2D/3D view from the SketchStudio."""
        sketch_studio = _get_sketch_studio()
        self._win.menubar.set_menu_model(self._win.menu_model)
        self._win.insert_action_group("sketch", None)
        if sketch_studio:
            self._win.remove_controller(sketch_studio.shortcut_controller)

        self._win.close_modal_page()
        self.active_sketch_workpiece = None
        self._is_editing_new_sketch = False
        self._open_sketch = None
        self._opened_as = {}
        self._opened_from = None

    def enter_sketch_definition_mode(self, sketch: Sketch):
        """Switches to SketchStudio to edit a sketch definition directly."""
        try:
            sketch_studio = _get_sketch_studio()
            if not sketch_studio:
                logger.error("SketchStudio not initialized")
                return

            if self._is_open(sketch):
                return  # It stays open, with what was drawn in it.
            self._leave_open_sketch(sketch_studio)
            self.active_sketch_workpiece = None
            self._is_editing_new_sketch = False
            self._open_in(sketch_studio, sketch)
            self._win.open_modal_page("sketch")

            self._win.menubar.set_menu_model(sketch_studio.menu_model)
            self._win.insert_action_group("sketch", sketch_studio.action_group)
            self._attach_controller(sketch_studio.shortcut_controller)
        except Exception:
            logger.exception("Failed to load sketch definition for editing")

    def on_sketch_definition_activated(self, sender, *, sketch: Sketch):
        """Handles activation of a sketch definition from the sketch list."""
        self.enter_sketch_definition_mode(sketch)

    def on_sketch_finished(self, sender, *, sketch: Sketch):
        """Handles the 'finished' signal from the SketchStudio."""
        cmd = UpdateAssetCommand(
            doc=self._editor.doc,
            asset_uid=sketch.uid,
            new_data=sketch.to_dict(),
        )
        self._editor.history_manager.execute(cmd)

        if self._is_editing_new_sketch:
            sketch_studio = _get_sketch_studio()
            if sketch_studio:
                center_x = sketch_studio.width_mm / 2
                center_y = sketch_studio.height_mm / 2
                self._editor.edit.add_geometry_provider_instance(
                    sketch.uid, (center_x, center_y)
                )

        self.exit_sketch_mode()

    def on_sketch_cancelled(self, sender):
        """Handles the 'cancelled' signal from the SketchStudio."""
        was_new = self._is_editing_new_sketch
        self.exit_sketch_mode()

        if was_new:
            self._editor.history_manager.undo()

    def on_new_sketch(self, action=None, param=None):
        """Action handler for creating a new sketch definition."""
        # First, so that Cancel takes back the new sketch and not this.
        if studio := _get_sketch_studio():
            self._leave_open_sketch(studio)
        new_sketch = Sketch(name=_("New Sketch"))

        command = ListItemCommand(
            owner_obj=self._editor.doc,
            item=new_sketch,
            undo_command="remove_asset",
            redo_command="add_asset",
            name=_("Create Sketch Definition"),
        )
        self._editor.history_manager.execute(command)

        self.enter_sketch_definition_mode(new_sketch)
        self._is_editing_new_sketch = True

    def on_edit_sketch(self, action, param):
        """Action handler for editing the selected sketch."""
        selected_items = self._win.surface.get_selected_workpieces()
        if len(selected_items) == 1 and isinstance(
            selected_items[0], WorkPiece
        ):
            wp = selected_items[0]
            if wp.geometry_provider_uid:
                self.enter_sketch_mode(wp)
            else:
                self._win._on_editor_notification(
                    self._win, _("Selected item is not an editable sketch.")
                )
        else:
            self._win._on_editor_notification(
                self._win, _("Please select a single sketch to edit.")
            )

    def on_edit_sketch_requested(self, sender, *, workpiece: WorkPiece):
        """Signal handler for edit sketch requests from the surface."""
        logger.debug(f"Sketch edit requested for workpiece {workpiece.name}")
        self.enter_sketch_mode(workpiece)

    def on_activate_sketch(self, action, param):
        """Action handler for activating a sketch definition."""
        asset_uid = param.get_string()
        sketch = self._editor.doc.get_asset_by_uid(asset_uid)
        if isinstance(sketch, Sketch):
            self.enter_sketch_definition_mode(sketch)

    def on_edit_sketch_item(self, action, param):
        """Action handler for editing a sketch-based workpiece."""
        item_uid = param.get_string()
        item = self._editor.doc.find_descendant_by_uid(item_uid)
        if isinstance(item, WorkPiece) and item.geometry_provider_uid:
            self.enter_sketch_mode(item)

    def on_export_object(self, action, param):
        """Action handler for exporting the selected object."""
        selected_items = self._win.surface.get_selected_workpieces()
        if len(selected_items) == 1:
            file_dialogs.show_export_object_dialog(
                self._win,
                self._on_export_object_save_response,
                selected_items[0],
            )
        else:
            self._win._on_editor_notification(
                self._win, _("Please select a single object to export.")
            )

    def _on_export_object_save_response(self, dialog, result, user_data):
        """Callback for the export object dialog."""
        try:
            file = dialog.save_finish(result)
            if not file:
                return
            file_path = Path(file.get_path())

            selected = self._win.surface.get_selected_workpieces()
            if len(selected) != 1:
                return

            self._editor.file.export_object_to_path(file_path, selected[0])

        except GLib.Error as e:
            file_dialogs.log_dialog_error(e, "Error saving file")
