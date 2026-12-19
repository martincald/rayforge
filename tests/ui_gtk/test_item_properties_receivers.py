"""The properties panel keeps one receiver pair per selected item: a
selection that grows or shrinks by a few items connects and disconnects
those few, not every item it holds.
"""

import weakref

import pytest

from swiftcut.core.workpiece import WorkPiece

pytestmark = pytest.mark.ui


@pytest.fixture
def panel_and_items(ui_context_initializer, ui_task_mgr, monkeypatch):
    from swiftcut.doceditor.editor import DocEditor
    from swiftcut.ui_gtk.doceditor.item_properties import (
        DocItemPropertiesWidget,
    )
    from swiftcut.ui_gtk.doceditor.property_providers import (
        property_provider_registry,
        register_builtin_providers,
    )

    monkeypatch.setattr(property_provider_registry, "_providers", [])
    monkeypatch.setattr(property_provider_registry, "_addon_map", {})
    register_builtin_providers()
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    panel = DocItemPropertiesWidget(editor)
    items = [WorkPiece(name=f"wp{i}") for i in range(30)]
    for item in items:
        editor.doc.active_layer.add_child(item)
    yield panel, items
    editor.cleanup()


def _resolve(receiver):
    # The parent's own receivers are plain references, the panel's weak.
    return receiver() if isinstance(receiver, weakref.ref) else receiver


def _connected(item, panel):
    return (
        item.updated.receivers_for(item) is not None
        and any(
            _resolve(r) == panel._on_item_data_changed
            for r in item.updated.receivers.values()
        )
        and any(
            _resolve(r) == panel._on_item_data_changed
            for r in item.transform_changed.receivers.values()
        )
    )


def test_each_selected_item_is_connected_once_and_only_those(
    panel_and_items,
):
    panel, items = panel_and_items
    panel.set_items(items[:20])
    assert all(_connected(i, panel) for i in items[:20])
    assert not any(_connected(i, panel) for i in items[20:])

    # Grows by a few, loses a few.
    panel.set_items(items[5:25])
    assert all(_connected(i, panel) for i in items[5:25])
    assert not any(_connected(i, panel) for i in items[:5])
    assert not any(_connected(i, panel) for i in items[25:])

    panel.set_items([])
    assert not any(_connected(i, panel) for i in items)


def test_the_unchanged_items_are_not_reconnected(panel_and_items, monkeypatch):
    panel, items = panel_and_items
    panel.set_items(items[:20])
    calls = []
    for item in items:
        for sig in (item.updated, item.transform_changed):
            original = sig.connect
            monkeypatch.setattr(
                sig,
                "connect",
                lambda *a, _o=original, _i=item, **k: (
                    calls.append(_i),
                    _o(*a, **k),
                )[1],
            )
    panel.set_items(items[:22])
    assert {id(i) for i in calls} == {id(items[20]), id(items[21])}
    assert len(calls) == 4
