from gi.repository import GLib, Gtk

from ..layout import stylesheet
from .gtk import apply_css

# Work that is done sooner shows nothing: a bar that comes and goes
# within a few frames reads as a glitch.
SHOW_AFTER_MS = 300


class ProgressBar(Gtk.ProgressBar):
    """
    A simple, self-contained progress bar that automatically reflects the
    status of a TaskManager. It is a single thin bar that shows once
    tasks have been running for SHOW_AFTER_MS and hides when idle.
    """

    def __init__(self, task_manager):
        super().__init__(
            hexpand=True,
            halign=Gtk.Align.FILL,
            valign=Gtk.Align.CENTER,
        )
        self.task_manager = task_manager

        self.add_css_class("thin-progress-bar")
        apply_css(
            stylesheet("""
            progressbar.thin-progress-bar {
                min-height: $progress_bar;
            }
            """)
        )

        self._show_timer = 0
        self.set_opacity(0)
        self.task_manager.tasks_updated.connect(self._on_tasks_updated)

    def _on_tasks_updated(self, sender, tasks, progress):
        """
        Updates the progress bar's fraction and visibility based on the
        state of the TaskManager.
        """
        if not tasks:
            self._cancel_show()
            self.set_opacity(0)
            return
        self.set_fraction(progress)
        if not self._show_timer and self.get_opacity() == 0:
            self._show_timer = GLib.timeout_add(SHOW_AFTER_MS, self._show)

    def do_unrealize(self):
        # Its window closed while the wait was running.
        self._cancel_show()
        Gtk.ProgressBar.do_unrealize(self)

    def _cancel_show(self):
        if self._show_timer:
            GLib.source_remove(self._show_timer)
            self._show_timer = 0

    def _show(self) -> bool:
        self._show_timer = 0
        self.set_opacity(1)
        return GLib.SOURCE_REMOVE
