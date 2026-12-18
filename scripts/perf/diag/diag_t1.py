"""uiscript (diagnosis T1): where the time of nudge / drag release / undo
/ redo of a move of ALL shapes goes, with counters and cProfile.

Reuses scripts/perf/ui_scaling.py's helpers (its source up to the final
`uiperf.run(main)` is exec'd), then runs its own sequence on the
scaling fixture. Env: PERF_SCENE, PERF_N, PERF_OUT (as ui_scaling),
DIAG_DIR (where the .prof/.txt go), DIAG_PROFILE=0/1, DIAG_ACTIONS.
No app code is changed: counters are monkeypatches made here.
"""

import cProfile
import collections
import io
import os
import pstats
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
_src = (Path(__file__).resolve().parent.parent / "ui_scaling.py").read_text()
_src = _src.replace("uiperf.run(main)", "")
exec(compile(_src, "ui_scaling.py", "exec"), globals())  # noqa: S102

from swiftcut.core.item import _RevisionSignal  # noqa: E402
from swiftcut.ui_gtk.canvas import canvas as canvas_mod  # noqa: E402
from swiftcut.ui_gtk.doceditor import item_properties as ip  # noqa: E402

DIAG = Path(os.environ.get("DIAG_DIR", "."))
DIAG.mkdir(parents=True, exist_ok=True)
PROFILE = os.environ.get("DIAG_PROFILE", "1") == "1"
COUNTS = collections.Counter()


def count_wrap(cls, name, label=None):
    orig = getattr(cls, name)
    label = label or f"{cls.__name__}.{name}"

    def w(*a, **k):
        COUNTS[label] += 1
        return orig(*a, **k)

    if isinstance(cls.__dict__.get(name), staticmethod):
        w = staticmethod(w)
    setattr(cls, name, w)


def install_counters():
    # item signals, with the number of receivers
    orig_send = _RevisionSignal.send

    def send(self, sender=None, **kw):
        owner = self._owner_ref()
        kind = "?"
        if owner is not None:
            if self is owner.updated:
                kind = "updated"
            elif self is owner.transform_changed:
                kind = "transform_changed"
        COUNTS[f"item.{kind}.send"] += 1
        COUNTS[f"item.{kind}.receivers"] += len(self.receivers)
        return orig_send(self, sender, **kw)

    _RevisionSignal.send = send
    count_wrap(ip.DocItemPropertiesWidget, "_update_ui")
    count_wrap(ip.DocItemPropertiesWidget, "_on_item_data_changed")
    from swiftcut.doceditor.transform_cmd import TransformCmd as _TC

    count_wrap(_TC, "group_bbox_world")
    count_wrap(WorkPieceElement, "_on_transform_changed")
    count_wrap(WorkPieceElement, "_on_model_content_changed")
    count_wrap(canvas_mod.Canvas, "queue_draw")
    count_wrap(canvas_mod.Canvas, "get_selected_elements")
    from swiftcut.ui_gtk.canvas.element import CanvasElement

    count_wrap(CanvasElement, "find_by_data")
    count_wrap(CanvasElement, "mark_dirty")
    from swiftcut.core.undo.history import HistoryManager

    count_wrap(HistoryManager, "execute")
    count_wrap(HistoryManager, "add")
    count_wrap(HistoryManager, "begin_transaction")
    count_wrap(HistoryManager, "undo")
    count_wrap(HistoryManager, "redo")
    from swiftcut.pipeline.intent_controller import IntentController

    count_wrap(IntentController, "_on_doc_changed")
    count_wrap(IntentController, "_schedule_rebuild")
    count_wrap(IntentController, "_rebuild")
    # selection_changed on the canvas
    sel = surface.selection_changed
    o = sel.send

    def ssend(*a, **k):
        COUNTS["canvas.selection_changed.send"] += 1
        return o(*a, **k)

    sel.send = ssend


VARIANT = os.environ.get("DIAG_VARIANT", "base")
FLUSH = []


def install_variant():
    """
    Prototypes of fixes, as monkeypatches (the app is not changed):
      nopanel   the properties panel ignores item signals (lower bound)
      coalesce  _on_item_data_changed only marks the panel dirty; one
                _update_ui runs from flush() (what an idle callback would)
    """
    W = ip.DocItemPropertiesWidget
    if VARIANT == "real":
        # The app's own coalescing (idle refresh): capture the idle
        # callback instead of waiting for the loop, and run it in flush().
        import gi.repository.GLib as _GLib

        pending = []

        class _Shim:
            def __getattr__(self, name):
                return getattr(_GLib, name)

            def idle_add(self, fn, *args, priority=0):
                pending.append((fn, args))
                return len(pending)

            def source_remove(self, sid):
                pending.clear()

        ip.GLib = _Shim()

        def flush():
            todo = list(pending)
            pending.clear()
            for fn, args in todo:
                fn(*args)

        globals()["flush_panels"] = flush
        results["flush"] = True
    elif VARIANT == "nopanel":
        W._on_item_data_changed = lambda self, item, **kw: None
    elif VARIANT == "coalesce":
        orig_update = W._update_ui

        def changed(self, item, **kw):
            self._diag_dirty = True
            if self not in FLUSH:
                FLUSH.append(self)

        def flush():
            for w in list(FLUSH):
                if getattr(w, "_diag_dirty", False):
                    w._diag_dirty = False
                    orig_update(w)
            FLUSH.clear()

        W._on_item_data_changed = changed
        results["flush"] = True
        globals()["flush_panels"] = flush


def profiled(label, fn):
    """Runs fn on the main thread; (wall_ms, counts delta, profile text)."""

    def run():
        before = collections.Counter(COUNTS)
        pr = cProfile.Profile() if PROFILE else None
        t = time.perf_counter()
        if pr:
            pr.enable()
        try:
            value = fn()
            if VARIANT in ("coalesce", "real"):
                globals()["flush_panels"]()
        finally:
            if pr:
                pr.disable()
        ms = (time.perf_counter() - t) * 1000
        delta = {k: v - before.get(k, 0) for k, v in COUNTS.items() if v != before.get(k, 0)}
        text = ""
        if pr:
            pr.dump_stats(str(DIAG / f"{label}.prof"))
            s = io.StringIO()
            st = pstats.Stats(pr, stream=s)
            st.sort_stats("cumulative").print_stats(45)
            text = s.getvalue()
            (DIAG / f"{label}.txt").write_text(text)
        return value, ms, delta, text

    return on_main(run)


def report(label, fn):
    value, ms, delta, _text = profiled(label, fn)
    rec = {"label": label, "wall_ms": round(ms, 1), "profiled": PROFILE, "variant": VARIANT, "counts": delta}
    results.setdefault("diag", []).append(rec)
    flush()
    print(f"[diag n={N}] {json.dumps(rec)}", flush=True)
    return value


def move_sequence():
    gesture = mock_gesture(0, 0)
    state = {}

    def press_and_drag():
        elems = list(surface.find_by_type(WorkPieceElement))
        cx, cy = surface.get_width() / 2.0, surface.get_height() / 2.0
        elem = min((e for e in elems if e.selected), key=lambda e: (screen_center(e)[0]-cx)**2+(screen_center(e)[1]-cy)**2)
        x, y = screen_center(elem)
        gesture.get_start_point.return_value = (True, x, y)
        state["saved"] = surface._drag_gesture
        surface._drag_gesture = gesture
        surface.on_button_press(gesture, 1, x, y)

    def drag_steps():
        for i in range(10):
            surface.on_mouse_drag(gesture, 1.0 * (i + 1), 0.5 * (i + 1))
        state["last"] = 10.0

    def release():
        surface.on_drag_end(gesture, 10.0, 5.0)
        surface._drag_gesture = state["saved"]

    return press_and_drag, drag_steps, release


def nudge_key():
    return surface.on_key_pressed(None, Gdk.KEY_Right, 0, Gdk.ModifierType(0))


def main():
    global watchdog
    uiperf.settle(extra_s=1.0)
    watchdog = Watchdog()
    setup_machine()
    uiperf.settle(extra_s=0.5)
    # Before the import: patching a method after receivers were
    # connected to the original would double their calls.
    on_main(install_counters)
    on_main(install_variant)
    action("import", import_scene(), always=True)
    results["structure"] = build_structure()
    settle_quietly()
    on_main(lambda: surface.set_zoom(1.0))
    settle_quietly()
    on_main(surface.select_all)
    settle_quietly()
    hm = editor.history_manager
    mark = history_depth()
    # The selection of everything is the state of the baseline actions.
    report("nudge", nudge_key)
    settle_quietly()
    report("undo_nudge", hm.undo)
    settle_quietly()
    report("redo_nudge", hm.redo)
    settle_quietly()
    restore(mark)

    press, steps, release = move_sequence()
    report("drag_press", press)
    report("drag_10_steps", steps)
    report("drag_release", release)
    settle_quietly()
    report("undo_drag", hm.undo)
    settle_quietly()
    report("redo_drag", hm.redo)
    settle_quietly()
    restore(mark)
    # Unprofiled select_all and deselect, for completeness
    on_main(surface.unselect_all)
    settle_quietly()
    report("select_all", surface.select_all)
    settle_quietly()


uiperf.run(main)
