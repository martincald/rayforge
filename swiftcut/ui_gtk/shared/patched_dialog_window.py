from gi.repository import Adw, Gdk, Gtk

from .keyboard import is_primary_modifier

# PatchedDialogWindow:
# A replacement for Adw.Window that fixes wrong window
# being focused when a dialog is closed on windows.
# See:
# https://bugzilla.gnome.org/show_bug.cgi?id=112404
# & https://gitlab.gnome.org/GNOME/gtk/-/issues/7313


# The most of its parent's width and height a dialog window takes.
MAX_PARENT_SHARE = 0.95


class PatchedDialogWindow(Adw.Window):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        key_controller = Gtk.EventControllerKey()
        key_controller.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_controller)

    def present(self):
        self._fit_to_parent()
        super().present()

    def _fit_to_parent(self):
        """
        Keeps the window inside the one it belongs to. A window sized
        for a roomy desktop can be taller than a laptop screen in full
        screen, which puts its title bar and buttons off screen.
        """
        parent = self.get_transient_for()
        if parent is None:
            return
        max_w = int(parent.get_width() * MAX_PARENT_SHARE)
        max_h = int(parent.get_height() * MAX_PARENT_SHARE)
        width, height = self.get_default_size()
        new_w = min(width, max_w) if width > 0 and max_w > 0 else width
        new_h = min(height, max_h) if height > 0 and max_h > 0 else height
        if (new_w, new_h) != (width, height):
            self.set_default_size(new_w, new_h)

    def _on_key_pressed(self, controller, keyval, keycode, state):
        if keyval == Gdk.KEY_Escape or (
            is_primary_modifier(state) and keyval == Gdk.KEY_w
        ):
            self.close()
            return True
        return False

    def do_close_request(self, *args) -> bool:
        parent = self.get_transient_for()
        # Focus the original parent
        if parent:
            parent.present()
        # Let GTK close the window
        return False


class PatchedMessageDialog(Adw.MessageDialog):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
