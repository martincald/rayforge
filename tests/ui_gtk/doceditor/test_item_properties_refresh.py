# flake8: noqa: E402
"""The properties panel refreshes once per burst of item signals.

A move of N selected items sends N signals; each used to recompute the
whole selection's bounding box (O(N^2)). Now the panel notes the change
and refreshes once from the main loop.
"""

import gc

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

import pytest
from gi.repository import GLib
from raygeo.geo import Matrix

from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.editor import DocEditor
from swiftcut.ui_gtk.doceditor.item_properties import DocItemPropertiesWidget
from swiftcut.ui_gtk.doceditor.layer_column import LayerColumn
from swiftcut.ui_gtk.doceditor.property_providers import (
    register_builtin_providers,
)


@pytest.fixture(autouse=True)
def _providers():
    from swiftcut.ui_gtk.doceditor.property_providers import (
        property_provider_registry,
    )

    if not property_provider_registry.create_instances():
        register_builtin_providers()


@pytest.fixture
def editor(ui_context_initializer, ui_task_mgr):
    ui_context_initializer.config.unit_preferences["length"] = "mm"
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    yield editor
    editor.cleanup()


def _items(editor, n):
    items = []
    for i in range(n):
        wp = WorkPiece(name=f"wp{i}.svg")
        wp.matrix = Matrix.translation(10.0 * i, 0.0) @ Matrix.scale(5, 5)
        editor.doc.active_layer.add_child(wp)
        items.append(wp)
    return items


def _drain():
    ctx = GLib.MainContext.default()
    while ctx.pending():
        ctx.iteration(False)


def _count_updates(monkeypatch):
    calls = []
    orig = DocItemPropertiesWidget._update_ui

    def counted(self):
        calls.append(self)
        return orig(self)

    monkeypatch.setattr(DocItemPropertiesWidget, "_update_ui", counted)
    return calls


@pytest.mark.ui
def test_n_signals_make_one_refresh(editor, monkeypatch):
    items = _items(editor, 20)
    _panel = DocItemPropertiesWidget(editor, items)
    _drain()
    calls = _count_updates(monkeypatch)

    for item in items:
        item.matrix = Matrix.translation(1.0, 0.0) @ item.matrix
    _drain()

    assert len(calls) == 1
    # Nothing left over: no second refresh later.
    _drain()
    assert len(calls) == 1


@pytest.mark.ui
def test_panel_shows_final_bbox_after_the_idle(editor):
    items = _items(editor, 5)
    panel = DocItemPropertiesWidget(editor, items)
    _drain()
    provider = next(p for p in panel.providers if hasattr(p, "width_row"))
    before = provider.width_row.get_value_in_base_units()

    for item in items:
        item.matrix = Matrix.scale(2.0, 1.0) @ item.matrix
    _drain()

    assert provider.width_row.get_value_in_base_units() == pytest.approx(
        before * 2.0
    )


@pytest.mark.ui
def test_no_stale_refresh_after_selection_changes(editor, monkeypatch):
    items = _items(editor, 4)
    panel = DocItemPropertiesWidget(editor, items)
    _drain()
    calls = _count_updates(monkeypatch)

    items[0].matrix = Matrix.translation(3.0, 0.0) @ items[0].matrix
    assert calls == []  # deferred
    panel.set_items(items[:2])  # refreshes now; the pending one is moot
    assert len(calls) == 1
    _drain()
    assert len(calls) == 1

    # Items that left the selection no longer reach the panel.
    items[3].matrix = Matrix.translation(3.0, 0.0) @ items[3].matrix
    _drain()
    assert len(calls) == 1
    # Items that stayed do.
    items[1].matrix = Matrix.translation(3.0, 0.0) @ items[1].matrix
    _drain()
    assert len(calls) == 2


@pytest.mark.ui
def test_same_selection_keeps_one_connection(editor, monkeypatch):
    items = _items(editor, 3)
    panel = DocItemPropertiesWidget(editor, items)
    panel.set_items(list(items))
    panel.set_items(list(items))
    _drain()
    calls = _count_updates(monkeypatch)
    items[0].matrix = Matrix.translation(1.0, 0.0) @ items[0].matrix
    _drain()
    assert len(calls) == 1


@pytest.mark.ui
def test_destroyed_panel_does_not_refresh(editor, monkeypatch):
    items = _items(editor, 3)
    panel = DocItemPropertiesWidget(editor, items)
    _drain()
    calls = _count_updates(monkeypatch)

    items[0].matrix = Matrix.translation(1.0, 0.0) @ items[0].matrix
    del panel
    gc.collect()
    _drain()  # must not raise nor refresh
    assert calls == []


@pytest.mark.ui
def test_update_row_selection_keeps_only_own_uids(editor):
    items = _items(editor, 4)
    column = LayerColumn.__new__(LayerColumn)
    column._ordered_items = items[:3]
    column._selection_anchor = None
    column._row_items = {}

    class _NoRows:
        def get_first_child(self):
            return None

    column.listbox = _NoRows()
    column.update_row_selection({items[0].uid, items[2].uid, items[3].uid})

    assert column._selected_uids == {items[0].uid, items[2].uid}
    assert column._selection_anchor is items[2]
