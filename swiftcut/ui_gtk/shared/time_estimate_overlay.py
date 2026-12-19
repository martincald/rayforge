from gi.repository import Gtk

from ...shared.util.time_format import format_clock
from ..layout import SPACE_CONTROL, SPACE_TIGHT, stylesheet
from .gtk import apply_css
from .job_preview_bar import JobPreviewBar

# The radius and material come from the theme's .sc-overlay.
css = stylesheet("""
.time-estimate-overlay {
    padding: $space_tight $space_control;
}
""")


class TimeEstimateOverlay(Gtk.Box):
    def __init__(self, **kwargs):
        super().__init__(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=SPACE_TIGHT,
            **kwargs,
        )
        apply_css(css)
        self.add_css_class("time-estimate-overlay")
        self.add_css_class("sc-overlay")
        self.set_halign(Gtk.Align.END)
        self.set_valign(Gtk.Align.END)
        self.set_margin_bottom(SPACE_CONTROL)
        self.set_margin_end(SPACE_CONTROL)

        # The job preview's transport rides on the same surface, and
        # only while there is a job to preview.
        self.preview_bar = JobPreviewBar()
        self.preview_bar.set_visible(False)
        self.append(self.preview_bar)

        self._label = Gtk.Label()
        self._label.set_visible(False)
        self.append(self._label)
        # Empty, its padding and background would show as a sliver.
        self.set_visible(False)

    def set_estimated_time(self, time_seconds: float | None):
        if time_seconds is None or time_seconds <= 0:
            self._label.set_visible(False)
        else:
            self._label.set_text("~" + format_clock(time_seconds))
            self._label.set_visible(True)
        self.preview_bar.set_visible(self._label.get_visible())
        self.set_visible(self._label.get_visible())
