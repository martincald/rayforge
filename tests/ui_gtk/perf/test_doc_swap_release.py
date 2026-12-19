# flake8: noqa: E402
"""
File > New and Open let go of the old document.

The previous document (its Doc, WorkPieces, canvas elements, panel
rows and pipeline artifacts) must be unreachable once the new one is
in place: weak references to it die after a garbage collection, and
the artifact store holds none of its handles. Before the fix it stayed
alive for the rest of the session (the ops-cache registry, the action
manager, the step commands, the canvas selection, the properties
panel and the layers panel each kept a reference).
"""

import gc
import mimetypes
import os
import sys
import time
import weakref
from pathlib import Path

import pytest

if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
    pytest.skip("DISPLAY not set on Linux", allow_module_level=True)

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib

from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.shared.tasker import task_mgr
from swiftcut.shared.util.render_budget import budget
from swiftcut.ui_gtk.mainwindow import MainWindow

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts" / "perf"))
import scaling_fixture

#: The render budget's kinds keyed by a workpiece uid (see
#: WorkPieceElement, ViewManager, tiles).
RENDER_KINDS = ("base", "comp", "view", "tile")

PROJECT = ROOT / "tests" / "doceditor" / "assets" / "workpieces_project.ryp"


def pump(seconds):
    end = time.monotonic() + seconds
    ctx = GLib.main_context_default()
    while time.monotonic() < end:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.01)


def settle(win, timeout=30.0):
    """Until the pipeline and the task manager are quiet for 0.5 s."""
    end = time.monotonic() + timeout
    quiet_since = None
    while time.monotonic() < end:
        pump(0.05)
        busy = task_mgr.has_tasks() or win.doc_editor.is_processing
        if busy:
            quiet_since = None
        elif quiet_since is None:
            quiet_since = time.monotonic()
        elif time.monotonic() - quiet_since > 0.5:
            return
    raise TimeoutError("the editor did not settle")


@pytest.fixture
def ilab_614(tmp_path, monkeypatch, ui_task_mgr):
    """The bundled ilab-614 profile (the inert test machine's bed is
    too small for the bench shapes), its driver never connecting."""
    import asyncio

    from swiftcut import config
    from swiftcut import context as context_module
    from swiftcut.context import get_context
    from swiftcut.machine.driver.driver import Driver
    from swiftcut.machine.driver.ruida.ruida_driver import RuidaDriver
    from swiftcut.shared import tasker

    async def no_connection(self):
        pass

    monkeypatch.setattr(Driver, "connect", no_connection)
    monkeypatch.setattr(RuidaDriver, "_connect_implementation", no_connection)
    folder = tmp_path / "config"
    monkeypatch.setattr(config, "CONFIG_DIR", folder)
    monkeypatch.setattr(config, "DIALECT_DIR", folder / "dialects")
    monkeypatch.setattr(config, "MACHINE_DIR", folder / "machines")
    monkeypatch.setattr(config, "ADDONS_DIR", folder / "addons")
    monkeypatch.setattr(config, "CONFIG_FILE", folder / "config.yaml")
    monkeypatch.setattr(config, "AI_CONFIG_FILE", folder / "ai.yaml")
    monkeypatch.setattr(tasker.task_mgr, "_instance", ui_task_mgr)
    context = get_context()
    _ = context.addon_mgr
    context.machine_mgr.initialize_connections()
    yield context
    asyncio.run_coroutine_threadsafe(
        context.shutdown(), ui_task_mgr.loop
    ).result(timeout=10)
    context_module._context_instance = None


@pytest.fixture
def win(ilab_614, request):
    holder = {}

    class TestApp(Adw.Application):
        def do_activate(self):
            holder["win"] = MainWindow(application=self)
            holder["win"].set_default_size(1280, 800)

    name = request.node.name.replace("_", "-")
    app = TestApp(application_id=f"org.swiftcut.swiftcut.test.{name}")
    app.register(None)
    app.activate()
    w = holder["win"]
    w.present()
    pump(0.5)
    yield w
    w.doc_editor.cleanup()
    w.destroy()
    app.quit()
    pump(0.2)


def _holders(obj, max_chains=8):
    """
    Chains of references from obj back to what keeps it alive (a
    module, a class, or an object nothing in Python refers to: held
    from C), breadth first: the failure message.
    """
    import collections
    import types

    def label(holder, held):
        if type(holder).__name__ == "method":
            return f"method {holder.__func__.__qualname__}"
        if isinstance(holder, dict):
            keys = [k for k, v in holder.items() if v is held][:1]
            owners = [
                type(o).__name__
                for o in gc.get_referrers(holder)
                if getattr(o, "__dict__", None) is holder
            ]
            key = keys[0] if keys else "?"
            return f"{owners[0]}.{key}" if owners else f"dict[{key}]"
        return type(holder).__name__

    parent = {id(obj): None}
    keep = {id(obj): obj}
    queue = collections.deque([obj])
    ignore = {id(parent), id(keep), id(queue)}
    chains = []
    while queue and len(parent) < 200000 and len(chains) < max_chains:
        target = queue.popleft()
        refs = [
            r
            for r in gc.get_referrers(target)
            if id(r) not in ignore and not isinstance(r, types.FrameType)
        ]
        root = not refs or isinstance(target, (types.ModuleType, type))
        if root and target is not obj:
            chain, cur = [], target
            while parent[id(cur)] is not None:
                nxt = keep[parent[id(cur)]]
                chain.append(label(cur, nxt))
                cur = nxt
            text = " -> ".join(chain)
            if text not in chains:
                chains.append(text)
            continue
        for r in refs:
            if id(r) not in parent:
                parent[id(r)] = id(target)
                keep[id(r)] = r
                queue.append(r)
    return "\n".join(chains)


def _import_and_select(win, tmp_path):
    """30 shapes imported (the bench's generator), all selected."""
    scene = tmp_path / "shapes.dxf"
    scaling_fixture.make_dxf(scene, 30)
    win.doc_editor.file.load_file_from_path(
        scene, mimetypes.guess_type(scene)[0], PassthroughSpec(), None, True
    )
    settle(win)
    win.surface.select_all()
    settle(win)
    doc = win.doc_editor.doc
    wps = doc.all_workpieces
    assert wps, "the project has workpieces"
    keys = {h.key for h in win.doc_editor.pipeline._wp_handles.values()}
    assert keys, "the pipeline delivered artifacts"
    return weakref.ref(doc), [weakref.ref(w) for w in wps], keys


def _assert_released(win, doc_ref, wp_refs, keys):
    settle(win)
    gc.collect()
    store = win.doc_editor.pipeline.artifact_store
    alive = [r() for r in wp_refs if r() is not None]
    detail = ""
    if doc_ref() is not None:
        detail = "old Doc held by:\n" + _holders(doc_ref())
    elif alive:
        detail = "old WorkPiece held by:\n" + _holders(alive[0])
    assert doc_ref() is None, detail
    assert not alive, detail
    assert not keys & set(store._handles), "old artifacts in the store"
    current = {wp.uid for wp in win.doc_editor.doc.all_workpieces}
    stale = [
        key
        for key in budget._entries
        if isinstance(key, tuple)
        and len(key) > 1
        and key[0] in RENDER_KINDS
        and key[1] not in current
    ]
    assert not stale, f"{len(stale)} old renders in the render budget"


def _shapes_without_a_render(win):
    """Drawn again and settled, the shapes with no base render kept."""
    from swiftcut.ui_gtk.canvas2d.elements.workpiece import WorkPieceElement

    win.surface.queue_draw()
    settle(win)
    elements = list(win.surface.find_by_type(WorkPieceElement))
    assert elements
    return elements, [
        e.data.name for e in elements if ("base", e.data.uid) not in budget
    ]


@pytest.mark.ui
def test_file_new_releases_the_old_document(win, tmp_path):
    doc_ref, wp_refs, keys = _import_and_select(win, tmp_path)

    win.project_cmd._do_create_new_project()

    _assert_released(win, doc_ref, wp_refs, keys)


@pytest.mark.ui
def test_open_releases_the_old_document(win, tmp_path):
    doc_ref, wp_refs, keys = _import_and_select(win, tmp_path)

    win.project_cmd.load_project(PROJECT)

    _assert_released(win, doc_ref, wp_refs, keys)


@pytest.mark.ui
def test_the_app_frees_the_old_document_by_itself(win, tmp_path):
    # No collection here: the app's own release after the swap (the
    # old document taken apart in idle slices, then collected) must
    # free it, with the automatic collector off.
    doc_ref, wp_refs, _keys = _import_and_select(win, tmp_path)
    gc.disable()
    try:
        win.project_cmd._do_create_new_project()
        end = time.monotonic() + 20.0
        while doc_ref() is not None and time.monotonic() < end:
            pump(0.1)
        assert doc_ref() is None
        assert all(ref() is None for ref in wp_refs)
    finally:
        gc.enable()


@pytest.mark.ui
def test_a_layer_deleted_and_undone_keeps_its_renders(win, tmp_path):
    # The teardown of a removed layer's shapes may not run late: undone
    # at once, the layer comes back with new elements under the same
    # workpiece uids, whose renders a late teardown would let go of.
    _import_and_select(win, tmp_path)
    editor = win.doc_editor
    layer = next(lay for lay in editor.doc.layers if lay.all_workpieces)
    if len(editor.doc.layers) < 2:
        editor.layer.add_layer_and_set_active()
    editor.layer.delete_layer(layer)
    editor.history_manager.undo()
    settle(win)
    _elements, missing = _shapes_without_a_render(win)
    assert not missing, f"{len(missing)} shapes lost their render"


@pytest.mark.ui
def test_the_same_project_opened_twice_keeps_its_renders(win):
    # Opened again, a project brings its workpiece uids back while the
    # first copy's shapes are still being taken apart in idle slices:
    # their late teardown may not let go of the new copy's renders.
    from swiftcut.shared.util import memory

    win.project_cmd.load_project(PROJECT)
    settle(win)
    first = {wp.uid for wp in win.doc_editor.doc.all_workpieces}
    # Shapes under a pixel wide at this view have no render at all.
    _elements, unrendered = _shapes_without_a_render(win)
    win.project_cmd.load_project(PROJECT)
    settle(win)
    end = time.monotonic() + 20.0
    while memory._queue and time.monotonic() < end:
        pump(0.1)
    assert not memory._queue
    elements, missing = _shapes_without_a_render(win)
    assert {e.data.uid for e in elements} == first, "uids not reused"
    assert missing == unrendered, "shapes lost their render"
