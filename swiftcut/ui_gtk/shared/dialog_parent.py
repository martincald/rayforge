"""
Which window a dialog belongs to.

A dialog with no parent is a toplevel of its own. On macOS, over a
window in full screen, such a window can open on another Space or
behind the full-screen window, and the app looks frozen. Every dialog
is given a parent, resolved when the dialog opens (never remembered from
before a chooser or another dialog closed).
"""

from gi.repository import Gio, Gtk


def dialog_parent(widget: Gtk.Widget | None = None) -> Gtk.Window | None:
    """
    The window to open a dialog on: the window that holds `widget`, or
    else the application's active window, or else its first window.
    Returns None only when the app has no window at all.
    """
    if widget is not None:
        root = widget.get_root()
        if isinstance(root, Gtk.Window):
            return root
    app = Gio.Application.get_default()
    if isinstance(app, Gtk.Application):
        active = app.get_active_window()
        if active is not None:
            return active
        windows = app.get_windows()
        if windows:
            return windows[0]
    return None
