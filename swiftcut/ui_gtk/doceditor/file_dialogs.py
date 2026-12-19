import logging
from collections.abc import Callable
from gettext import gettext as _
from typing import TYPE_CHECKING, Any, Optional, cast

from blinker import Signal
from gi.repository import Gio, GLib, Gtk

from ... import const
from ...image.registry import exporter_registry, importer_registry
from ..shared.gtk import file_filter_to_gtk

if TYPE_CHECKING:
    from ...core.workpiece import WorkPiece
    from ...doceditor.editor import DocEditor
    from ..mainwindow import MainWindow

logger = logging.getLogger(__name__)

# Sent with the parent window as sender and open=True as a file chooser
# opens, open=False once it has answered. The chooser may be no window
# of this process (a portal, the Mac's own panel): the tour hides
# meanwhile.
chooser_open = Signal()


def run_chooser(
    dialog: Gtk.FileDialog, method: str, win, callback, user_data=None
):
    """
    Opens the chooser with its open or save method, and says so
    (chooser_open). Every file chooser of the app opens this way.
    """
    chooser_open.send(win, open=True)

    def answered(source, result, data):
        try:
            callback(source, result, data)
        finally:
            chooser_open.send(win, open=False)

    try:
        getattr(dialog, method)(win, None, answered, user_data)
    except Exception:
        # It will never answer.
        chooser_open.send(win, open=False)
        raise


def log_dialog_error(error: GLib.Error, what: str):
    """
    Logs a failed file dialog. A user who closes the dialog is not an
    error: that is logged at debug level only.
    """
    if error.matches(
        Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED
    ) or error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.CANCELLED):
        logger.debug(f"{what}: cancelled by the user")
        return
    logger.error(f"{what}: {error.message}")


def show_import_dialog(
    win: "MainWindow",
    editor: "DocEditor",
    callback: Callable,
    user_data: Any = None,
):
    """
    Shows the file chooser dialog for importing files.

    Args:
        win: The parent Gtk.Window.
        editor: The DocEditor instance (for future extensibility).
        callback: The function to call with (dialog, result, user_data) upon
                  response.
        user_data: Custom data to pass to the callback.
    """
    dialog = Gtk.FileDialog.new()
    dialog.set_title(_("Open File"))

    filter_list = Gio.ListStore.new(Gtk.FileFilter)
    all_supported = Gtk.FileFilter()
    all_supported.set_name(_("All supported"))

    supported_types = importer_registry.get_all_filters()

    for file_type in supported_types:
        if file_type.extensions:
            for ext in file_type.extensions:
                pattern = f"*{ext}"
                all_supported.add_pattern(pattern)

        if file_type.mime_types:
            for mime_type in file_type.mime_types:
                all_supported.add_mime_type(mime_type)

    filter_list.append(all_supported)

    for file_type in supported_types:
        file_filter = file_filter_to_gtk(file_type)
        filter_list.append(file_filter)

    dialog.set_filters(filter_list)
    dialog.set_default_filter(all_supported)

    run_chooser(dialog, "open", win, callback, user_data)


def show_export_rd_dialog(
    win: "MainWindow",
    callback: Callable,
    initial_name: str | None = None,
):
    """
    Shows the save file dialog for exporting a Ruida .rd job.

    Args:
        win: The parent Gtk.Window.
        callback: The function to call with (dialog, result, user_data) upon
                  response. The window instance is passed as user_data.
        initial_name: Optional initial file name for the dialog.
    """
    initial_name = initial_name or "output.rd"
    dialog = Gtk.FileDialog.new()
    dialog.set_title(_("Save Ruida Job File"))

    dialog.set_initial_name(initial_name)

    filter_list = Gio.ListStore.new(Gtk.FileFilter)
    rd_filter = Gtk.FileFilter()
    rd_filter.set_name(_("Ruida job files"))
    rd_filter.add_pattern("*.rd")
    filter_list.append(rd_filter)

    dialog.set_filters(filter_list)
    dialog.set_default_filter(rd_filter)

    run_chooser(dialog, "save", win, callback, win)


def show_export_object_dialog(
    win: "MainWindow",
    callback: Callable,
    workpiece: Optional["WorkPiece"] = None,
):
    """
    Shows the save file dialog for exporting a workpiece.

    Available formats are dynamically populated from the exporter registry.

    Args:
        win: The parent Gtk.Window.
        callback: The function to call with (dialog, result, user_data) upon
                  response.
        workpiece: Optional workpiece to use for default export location.
                   If provided, the dialog will default to the source file
                   location and name of the workpiece.
    """
    dialog = Gtk.FileDialog.new()
    dialog.set_title(_("Export Object"))

    export_filters = exporter_registry.get_all_filters()

    if workpiece and workpiece.source_file:
        dialog.set_initial_name(workpiece.source_file.name)
        try:
            folder = Gio.File.new_for_path(str(workpiece.source_file.parent))
            dialog.set_initial_folder(folder)
        except GLib.Error:
            logger.debug(
                "Could not set initial folder for object export dialog"
            )
    elif export_filters:
        default_ext = export_filters[0].extensions[0]
        dialog.set_initial_name(f"object{default_ext}")

    filter_list = Gio.ListStore.new(Gtk.FileFilter)

    for export_filter in export_filters:
        file_filter = file_filter_to_gtk(export_filter)
        filter_list.append(file_filter)

    if filter_list.get_n_items() > 0:
        dialog.set_filters(filter_list)
        default_filter = filter_list.get_item(0)
        if default_filter:
            dialog.set_default_filter(cast(Gtk.FileFilter, default_filter))

    run_chooser(dialog, "save", win, callback, win)


def show_export_document_dialog(
    win: "MainWindow",
    callback: Callable,
    initial_name: str | None = None,
):
    """
    Shows the save file dialog for exporting a complete document.

    Supports formats:
    - SVG (.svg) - scalable vector graphics
    - DXF (.dxf) - CAD exchange format

    Args:
        win: The parent Gtk.Window.
        callback: The function to call with (dialog, result, user_data) upon
                  response.
        initial_name: Optional initial file name for the dialog.
    """
    initial_name = initial_name or "document.svg"
    dialog = Gtk.FileDialog.new()
    dialog.set_title(_("Export Document"))

    dialog.set_initial_name(initial_name)

    filter_list = Gio.ListStore.new(Gtk.FileFilter)

    svg_filter = Gtk.FileFilter()
    svg_filter.set_name(_("SVG (Scalable Vector Graphics)"))
    svg_filter.add_pattern("*.svg")
    svg_filter.add_mime_type("image/svg+xml")
    filter_list.append(svg_filter)

    dxf_filter = Gtk.FileFilter()
    dxf_filter.set_name(_("DXF (CAD Exchange Format)"))
    dxf_filter.add_pattern("*.dxf")
    dxf_filter.add_mime_type("image/vnd.dxf")
    filter_list.append(dxf_filter)

    dialog.set_filters(filter_list)
    dialog.set_default_filter(svg_filter)

    run_chooser(dialog, "save", win, callback, win)


def show_open_project_dialog(win: "MainWindow", callback: Callable):
    """
    Shows file chooser dialog for opening Rayforge project files.

    Args:
        win: The parent Gtk.Window.
        callback: The function to call with (dialog, result, user_data) upon
                  response.
    """
    dialog = Gtk.FileDialog.new()
    dialog.set_title(
        _("Open {app_name} Project").format(app_name=const.APP_NAME)
    )

    filter_list = Gio.ListStore.new(Gtk.FileFilter)
    project_filter = Gtk.FileFilter()
    project_filter.set_name(
        _("{app_name} Project").format(app_name=const.APP_NAME)
    )
    project_filter.add_pattern("*.ryp")
    filter_list.append(project_filter)

    dialog.set_filters(filter_list)
    dialog.set_default_filter(project_filter)

    run_chooser(dialog, "open", win, callback, win)


def show_save_project_dialog(
    win: "MainWindow",
    callback: Callable,
    initial_name: str | None = None,
):
    """
    Shows save file dialog for saving Rayforge project files.

    Args:
        win: The parent Gtk.Window.
        callback: The function to call with (dialog, result, user_data) upon
                  response.
        initial_name: Optional initial file name for the dialog.
    """
    dialog = Gtk.FileDialog.new()
    dialog.set_title(
        _("Save {app_name} Project").format(app_name=const.APP_NAME)
    )

    if initial_name:
        dialog.set_initial_name(initial_name)
    else:
        dialog.set_initial_name("untitled.ryp")

    filter_list = Gio.ListStore.new(Gtk.FileFilter)
    project_filter = Gtk.FileFilter()
    project_filter.set_name(
        _("{app_name} Project").format(app_name=const.APP_NAME)
    )
    project_filter.add_pattern("*.ryp")
    filter_list.append(project_filter)

    dialog.set_filters(filter_list)
    dialog.set_default_filter(project_filter)

    run_chooser(dialog, "save", win, callback, win)
