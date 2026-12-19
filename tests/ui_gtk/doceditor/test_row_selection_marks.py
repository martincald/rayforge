"""The Layers tab marks the rows of the selection by what changed.

The window sends the selection to the tab on every history change; the
tab marked every row of every card each time and rebuilt its list of
the selected items. An action of one command per shape over N shapes
was N passes of N rows (monkey seed 61 hung 19 s in add-tabs-cardinal).
Now a selection sent again touches no row, a change touches the rows
that change, and the marks, the anchor of a Shift-click and the tab's
selected items are those of the full pass (randomized check against it).
"""

import random
import time

import pytest
from gi.repository import GLib, Gtk

from swiftcut.core.layer import Layer
from swiftcut.core.workpiece import WorkPiece
from swiftcut.doceditor.editor import DocEditor
from swiftcut.shared.util.idle_scheduler import idle_scheduler
from swiftcut.ui_gtk.doceditor.layers_tab import LayersTab
from swiftcut.ui_gtk.doceditor.row_sync import PANEL_TAG

pytestmark = pytest.mark.ui


@pytest.fixture
def tab(ui_context_initializer, ui_task_mgr):
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    yield LayersTab(editor), editor
    editor.cleanup()


def _settle(timeout=10.0):
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + timeout
    while ctx.pending():
        assert time.monotonic() < deadline
        ctx.iteration(False)


def _add(layer, n, start=0):
    items = [WorkPiece(name=f"wp{start + i}") for i in range(n)]
    with layer.doc.batch():
        for wp in items:
            layer.add_child(wp)
    return items


def _column(tab, layer):
    (column,) = [c for c in tab._columns if c.layer is layer]
    return column


def _marked(column):
    """
    The marks of the rows of the card's items (a row of an item that
    left, still there until the batch's row sync, is left as it was).
    """
    held = {id(i) for i in column._ordered_items}
    marks = {}
    for item, row in column._rows.rows.items():
        if id(item) in held:
            marks[item.uid] = row.has_css_class("selected-row")
    return marks


@pytest.fixture
def css_calls(monkeypatch):
    calls = []
    for name in ("add_css_class", "remove_css_class"):
        orig = getattr(Gtk.ListBoxRow, name)

        def counting(row, css, orig=orig, name=name):
            if css == "selected-row":
                calls.append(name)
            return orig(row, css)

        monkeypatch.setattr(Gtk.ListBoxRow, name, counting)
    return calls


def test_a_selection_sent_again_touches_no_row(tab, css_calls):
    tab, editor = tab
    layer = editor.doc.active_layer
    items = _add(layer, 200)
    _settle()
    column = _column(tab, layer)
    uids = {wp.uid for wp in items}
    tab.update_row_selection(uids)
    css_calls.clear()

    tab.update_row_selection(set(uids))

    assert css_calls == []
    assert all(_marked(column).values())

    picked = {items[3].uid, items[50].uid, items[199].uid}
    tab.update_row_selection(uids - picked)

    assert len(css_calls) == 3
    marks = _marked(column)
    assert [uid for uid, on in marks.items() if not on] == [
        wp.uid for wp in items if wp.uid in picked
    ]


class _FullPass:
    """What the tab and a card held after the old full pass."""

    def __init__(self):
        self.own = {}
        self.anchor = {}
        self.selected = []

    def update(self, tab, uids):
        everything = []
        for column in tab._columns:
            items = list(column._ordered_items)
            everything.extend(items)
            own = {i.uid for i in items if i.uid in uids}
            self.own[column] = own
            if own:
                self.anchor[column] = [i for i in items if i.uid in own][-1]
        self.selected = [i for i in everything if i.uid in uids]


@pytest.mark.parametrize("seed", range(12))
def test_marks_anchor_and_selection_equal_the_full_pass(tab, seed):
    rng = random.Random(seed)
    tab, editor = tab
    doc = editor.doc
    first = doc.active_layer
    second = Layer("Second")
    doc.add_layer(second)
    layers = [first, second]
    for layer in layers:
        _add(layer, rng.choice([5, 30, 80]))
    _settle()
    oracle = _FullPass()
    made = 1000
    for _step in range(60):
        op = rng.random()
        items = [i for layer in layers for i in layer.get_content_items()]
        if op < 0.5 and items:
            pool = items
            if rng.random() < 0.4:
                pool = rng.choice(layers).get_content_items()
            k = 0 if rng.random() < 0.2 else rng.randint(0, len(pool))
            uids = {i.uid for i in rng.sample(pool, k)}
            if rng.random() < 0.3:
                uids.add("not-in-any-layer")
            tab.update_row_selection(uids)
            oracle.update(tab, uids)
        elif op < 0.6:
            tab.update_row_selection(set().union(*oracle.own.values()))
            oracle.update(tab, set().union(*oracle.own.values()))
        elif op < 0.75:
            layer = rng.choice(layers)
            _add(layer, rng.choice([1, 3, 60]), made)
            made += 100
        elif op < 0.85 and items:
            gone = rng.sample(items, min(len(items), rng.randint(1, 4)))
            with doc.batch():
                for item in gone:
                    item.parent.remove_child(item)
        elif op < 0.9 and items:
            item = rng.choice(items)
            target = second if item.parent is first else first
            editor.layer.move_items_to_layer([item], target)
        else:
            column = rng.choice(tab._columns)
            if column._ordered_items:
                clicked = rng.choice(column._ordered_items)
                column._selection_anchor = clicked
                oracle.anchor[column] = clicked
        if rng.random() < 0.5:
            _settle()
        # The anchor and the tab's items are made when asked for: asked
        # now and then, so that changes come between a selection and
        # the question.
        for column in tab._columns:
            if column not in oracle.own:
                continue
            assert column._selected_uids == oracle.own[column]
            if rng.random() < 0.25:
                anchor = column._selection_anchor
                assert anchor is oracle.anchor.get(column)
            for uid, on in _marked(column).items():
                assert on == (uid in column._selected_uids)
        if rng.random() < 0.25:
            assert tab.get_selected_items() == oracle.selected
    _settle()
    idle_scheduler.flush(PANEL_TAG)
    for column in tab._columns:
        for uid, on in _marked(column).items():
            assert on == (uid in column._selected_uids)
