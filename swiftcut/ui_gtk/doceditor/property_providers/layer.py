import logging
import weakref
from collections.abc import Callable
from gettext import gettext as _
from typing import TYPE_CHECKING

from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from ....core.group import Group
from ....core.item import DocItem
from ....core.layer import Layer
from ....core.workpiece import WorkPiece
from ...icons import get_icon
from ...layout import COMPACT_SPACE_CONTROL, SPACE_CONTROL, stylesheet
from ...shared.gtk import apply_css
from .base import PropertyProvider

if TYPE_CHECKING:
    from ....doceditor.editor import DocEditor

logger = logging.getLogger(__name__)


def layer_chip(layer: Layer) -> Gtk.Image:
    """The layer's colour chip, as the layers panel draws it."""
    icon = get_icon("layer-symbolic")
    rgba = Gdk.RGBA()
    if not rgba.parse(layer.color):
        rgba.parse("#808080")
    dark = Adw.StyleManager.get_default().get_dark()
    alpha = 0.35 if dark else 0.9
    bg = (
        f"rgba({int(rgba.red * 255)},{int(rgba.green * 255)},"
        f"{int(rgba.blue * 255)},{alpha})"
    )
    css_class = f"layer-chip-{layer.uid[:8]}-{abs(hash(bg)):x}"
    icon.set_css_classes([css_class])
    apply_css(
        stylesheet(
            f".{css_class} "
            f"{{ background: {bg}; border-radius: $radius_chip; "
            "padding: $compact_space_control; }"
        )
    )
    return icon


def current_layers(
    items: list[DocItem], propagate: bool = True
) -> list[Layer]:
    """
    The distinct layers the move acts on, in document order. With
    propagate those of the rest of the items' groups count, as the move
    takes them along.
    """
    doc = items[0].doc if items else None
    if doc is not None and propagate:
        items = doc.item_groups.closure(items)
    found = {
        item.layer.uid: item.layer
        for item in items
        if isinstance(item, (WorkPiece, Group)) and item.layer
    }
    if doc is None:
        return list(found.values())
    return [lyr for lyr in doc.layers if lyr.uid in found]


class LayerChooser:
    """
    What a layer choice looks like. A chooser keeps its widgets between
    updates, so the focus stays where the user put it after a move.
    """

    widget: Gtk.Widget

    def __init__(self, on_pick: Callable[[Layer], None]):
        self.on_pick = on_pick

    def update(self, layers: list[Layer], current: set[str]):
        raise NotImplementedError

    def has_focus(self, root: Gtk.Root) -> bool:
        focus = root.get_focus()
        return focus is not None and focus.is_ancestor(self.widget)

    def focus(self, uid: str):
        raise NotImplementedError


def _layer_label(layer: Layer) -> Gtk.Label:
    label = Gtk.Label(label=layer.name)
    label.set_ellipsize(Pango.EllipsizeMode.END)
    label.set_max_width_chars(14)
    label.set_xalign(0)
    return label


def _tooltip(layer: Layer, is_current: bool) -> str:
    text = layer.name
    if is_current:
        text = _("{name} (current layer)").format(name=text)
    if not layer.visible:
        text = _("{name} (hidden)").format(name=text)
    return text


class ChipChooser(LayerChooser):
    """A wrapping row of layer chips; the current one is pressed in."""

    def __init__(self, on_pick):
        super().__init__(on_pick)
        self.widget = Adw.WrapBox(
            child_spacing=COMPACT_SPACE_CONTROL,
            line_spacing=COMPACT_SPACE_CONTROL,
        )
        self._signature: list[tuple] = []
        self._buttons: dict[str, Gtk.ToggleButton] = {}
        self._checks: dict[str, Gtk.Image] = {}

    def update(self, layers, current):
        signature = [(la.uid, la.name, la.color, la.visible) for la in layers]
        if signature != self._signature:
            self._signature = signature
            self._rebuild(layers)
        for layer in layers:
            button = self._buttons[layer.uid]
            is_current = layer.uid in current
            button.set_active(is_current)
            if is_current:
                button.add_css_class("accent")
            else:
                button.remove_css_class("accent")
            self._checks[layer.uid].set_visible(is_current)
            button.set_tooltip_text(_tooltip(layer, is_current))

    def _rebuild(self, layers):
        self._buttons, self._checks = {}, {}
        while child := self.widget.get_first_child():
            self.widget.remove(child)
        for layer in layers:
            button = Gtk.ToggleButton()
            box = Gtk.Box(spacing=COMPACT_SPACE_CONTROL)
            box.append(layer_chip(layer))
            box.append(_layer_label(layer))
            if not layer.visible:
                button.add_css_class("dim-label")
                box.append(get_icon("visibility-off-symbolic"))
            check = get_icon("check-symbolic")
            check.set_visible(False)
            box.append(check)
            self._checks[layer.uid] = check
            button.set_child(box)
            button.connect("clicked", self._on_clicked, layer.uid)
            self.widget.append(button)
            self._buttons[layer.uid] = button
        # Weakly: the chips outlive File > New, the old layers must not.
        self._layers = weakref.WeakValueDictionary(
            (la.uid, la) for la in layers
        )

    def focus(self, uid):
        if button := self._buttons.get(uid):
            button.grab_focus()

    def _on_clicked(self, button, uid):
        layer = self._layers.get(uid)
        if layer is not None:
            self.on_pick(layer)


class LayerPropertyProvider(PropertyProvider):
    """
    The layer of the selection, with every layer one click away. A
    selection on several layers marks none.
    """

    priority = 5

    def __init__(self):
        super().__init__()
        self._doc = None
        self._refresh_source = 0

    def can_handle(self, items: list[DocItem]) -> bool:
        handled = bool(items) and all(
            isinstance(item, (WorkPiece, Group)) for item in items
        )
        if not handled:
            # A later change of the document must not show the row.
            self.items = []
        return handled

    def create_widgets(self) -> list[Gtk.Widget]:
        self.box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=COMPACT_SPACE_CONTROL,
        )
        self.box.set_margin_top(SPACE_CONTROL)
        self.box.set_margin_bottom(SPACE_CONTROL)
        self.box.set_margin_start(SPACE_CONTROL)
        self.box.set_margin_end(SPACE_CONTROL)
        header = Gtk.Box(spacing=SPACE_CONTROL)
        title = Gtk.Label(label=_("Layer"))
        title.set_xalign(0)
        title.set_hexpand(True)
        header.append(title)
        self.caption = Gtk.Label(label=_("Several layers"))
        self.caption.add_css_class("dim-label")
        self.caption.add_css_class("caption")
        header.append(self.caption)
        self.box.append(header)
        self.chooser = self._make_chooser()
        self.box.append(self.chooser.widget)
        return [self.box]

    def _make_chooser(self) -> LayerChooser:
        return ChipChooser(self._on_pick)

    def update_widgets(self, editor: "DocEditor", items: list[DocItem]):
        self.editor = editor
        self.items = items
        self._watch(editor.doc)
        self._refresh()

    def _refresh(self):
        doc = self.editor.doc
        layers = list(doc.layers)
        # Nothing to choose between with one layer.
        self.box.set_visible(len(layers) > 1)
        current = current_layers(self.items, self.propagate)
        self.caption.set_visible(len(current) > 1)
        self.chooser.update(
            layers, {la.uid for la in current} if len(current) == 1 else set()
        )

    def _on_pick(self, layer: Layer):
        """One undo step, through the action the context menu uses."""
        if not self.items:
            return
        # The move reselects, which empties and refills the panel and
        # drops the focus: give it back to the chip, for the keyboard.
        root = self.box.get_root()
        had_focus = root is not None and self.chooser.has_focus(root)
        variant = GLib.Variant.new_string(layer.uid)
        if not self.box.activate_action("win.move-to-layer", variant):
            self.editor.layer.move_items_to_layer(
                self.items, layer, propagate=self.propagate
            )
        if had_focus:
            self.chooser.focus(layer.uid)

    # A rename, a colour, a new or removed layer, or the items moving by
    # other means: the chooser follows.
    def _watch(self, doc):
        if self._doc is not None and doc is self._doc():
            return
        # Weakly: the panel outlives File > New, the document must not.
        self._doc = weakref.ref(doc)
        doc.descendant_added.connect(self._on_doc_changed)
        doc.descendant_removed.connect(self._on_doc_changed)
        doc.descendant_updated.connect(self._on_doc_changed)

    def _on_doc_changed(self, *args, **kwargs):
        if self._refresh_source or not self.items:
            return
        self._refresh_source = GLib.idle_add(
            self._run_refresh,
            priority=GLib.PRIORITY_HIGH_IDLE,
        )

    def _run_refresh(self) -> bool:
        self._refresh_source = 0
        if self.items:
            self._refresh()
        return GLib.SOURCE_REMOVE
