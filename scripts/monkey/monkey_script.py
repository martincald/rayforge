# ruff: noqa: S110, SIM115, UP031
"""uiscript: the monkey. Started by scripts/monkey/run, not by hand.

A seeded random driver over the real app. Each step is one named action
(see ACTIONS) whose random choices come from Random(f"{seed}:{step}"),
run on the GTK main thread the way a gesture reaches it. Every step is
appended to $MONKEY_OUT/actions.jsonl before it runs, so a crash leaves
the log that replays it. Findings (a Python exception in an action, a
main thread that stalled over $MONKEY_STEP_TIMEOUT seconds) go to
$MONKEY_OUT/findings.json. The runner adds what the app printed (Gtk
CRITICALs, tracebacks from callbacks) from the log.
"""

import faulthandler
import json
import os
import random
import sys
import threading
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "perf"))

import hostile  # noqa: E402
import pool  # noqa: E402
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402
from uiperf import on_main, win  # noqa: E402

SEED = int(os.environ["MONKEY_SEED"])
STEPS = int(os.environ["MONKEY_STEPS"])
OUT = Path(os.environ["MONKEY_OUT"])
SIM = bool(os.environ.get("MONKEY_SIM"))
QUIT = bool(os.environ.get("MONKEY_QUIT"))
#: "zoom": zoom-heavy (deep zoom and pans, imports of thousands of
#: shapes, big groups ungrouped), on documents of up to 3000 shapes.
PROFILE = os.environ.get("MONKEY_PROFILE", "")
MAX_ITEMS = int(
    os.environ.get("MONKEY_MAX_ITEMS", "4000" if PROFILE == "zoom" else "150")
)
STEP_TIMEOUT = float(os.environ.get("MONKEY_STEP_TIMEOUT", "10"))
REPLAY = os.environ.get("MONKEY_REPLAY")

editor = win.doc_editor
surface = win.surface
FILES = OUT / "files"
findings = []
current = {"step": -1, "name": "(start)"}
beat = {"t": time.monotonic()}
log_file = open(OUT / "actions.jsonl", "a", encoding="utf-8", buffering=1)


def proc_stat():
    fields = {}
    for line in open("/proc/self/status"):
        k, _, v = line.partition(":")
        if k in ("Threads", "VmRSS"):
            fields[k] = v.strip()
    return f"threads {fields.get('Threads')} rss {fields.get('VmRSS')} py {threading.active_count()}"


def rss_mb():
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS"):
                return int(line.split()[1]) // 1024
    return 0


def _own_cgroup():
    try:
        with open("/proc/self/cgroup") as f:
            path = Path("/sys/fs/cgroup" + f.read().strip().split(":", 2)[2])
    except (OSError, IndexError):
        return None
    return path if (path / "memory.max").exists() else None


#: The seed's memory scope (run --memory-max), else None.
SCOPE = _own_cgroup() if os.environ.get("MONKEY_SCOPE") else None


def scope_memory():
    """
    Where the scope's memory is, in MB: all of it (what MemoryMax
    counts), anonymous, shared memory, page cache, and the resident set
    of each process in it, by name.
    """
    if SCOPE is None:
        return None
    try:
        lines = (SCOPE / "memory.stat").read_text().splitlines()
        stat = {k: int(v) for k, v in (ln.split() for ln in lines)}
        out = {
            "current": int((SCOPE / "memory.current").read_text()) >> 20,
            "anon": stat.get("anon", 0) >> 20,
            "shmem": stat.get("shmem", 0) >> 20,
            "file": stat.get("file", 0) >> 20,
        }
        procs = {}
        for pid in (SCOPE / "cgroup.procs").read_text().split():
            try:
                status = Path(f"/proc/{pid}/status").read_text().splitlines()
            except OSError:
                continue
            f = dict(ln.split(":", 1) for ln in status if ":" in ln)
            name = f.get("Name", "?").strip()
            kb = int(f.get("VmRSS", "0 kB").split()[0])
            procs.setdefault(name, []).append(kb >> 10)
        out["procs"] = procs
        return out
    except (OSError, ValueError):
        return None


DIAG_RSS_MB = int(os.environ.get("MONKEY_DIAG_MB", "3000"))
_diag_done = False


def store_counts():
    """(artifacts in the store, workpieces, artifacts nothing refers to)."""
    store = editor.pipeline.artifact_store
    held = {h.key for h in editor.pipeline._wp_handles.values()}
    vm = editor.view_manager
    held |= {h.key for h in vm._source_artifact_handles.values() if h}
    held |= {
        e.handle.key
        for e in vm._view_entries.values()
        if getattr(e, "handle", None) is not None
    }
    last = editor.pipeline._last_job_handle
    if last is not None:
        held.add(last.key)
    return (
        len(store._artifacts),
        len(editor.doc.all_workpieces),
        len(set(store._handles) - held),
        (
            len(editor.pipeline._wp_handles),
            len(vm._source_artifact_handles),
            len(vm._view_entries),
        ),
    )


def memory_diagnosis(step, name):
    """Once, when the process first passes DIAG_RSS_MB: what holds it."""
    global _diag_done
    if _diag_done or rss_mb() < DIAG_RSS_MB:
        return
    _diag_done = True
    import collections
    import gc

    lines = [f"step {step} after {name}: rss {rss_mb()} MB"]
    try:
        counts = collections.Counter(type(o).__name__ for o in gc.get_objects())
        lines += [f"{n:>9} {t}" for t, n in counts.most_common(25)]
        lines.append(f"threads: {threading.active_count()}")
        rp = editor.pipeline._raygeo_pipeline
        lines.append(
            f"raygeo cache used {rp.cache_used_bytes} "
            f"budget {rp.cache_budget_bytes}"
        )
        for t in ("Surface", "Pixbuf", "Texture", "Image", "Pipeline", "Bitmap"):
            n = sum(1 for o in gc.get_objects() if t in type(o).__name__)
            lines.append(f"objects with {t} in the type name: {n}")
        pipeline = editor.pipeline
        store = pipeline.artifact_store
        lines.append(f"store: {len(store._artifacts)} artifacts")
        sizes = collections.Counter()
        for h in list(store._artifacts.values()):
            sizes[type(h).__name__] += 1
        lines.append(f"store types: {dict(sizes)}")
        vm = editor.view_manager
        bm = [
            e.bitmap.nbytes
            for e in vm._view_entries.values()
            if getattr(e, "bitmap", None) is not None
        ]
        lines.append(
            f"view entries {len(vm._view_entries)}, bitmaps {len(bm)} "
            f"totalling {sum(bm) >> 20} MB, largest {max(bm, default=0) >> 20} MB"
        )
        # Every render cache (base, comp, view, tile, vips) lives here.
        from swiftcut.shared.util.render_budget import budget

        kinds = budget.stats()
        lines.append(
            f"render budget {sum(b for _n, b in kinds.values()) >> 20} MB "
            f"of {budget.limit_bytes >> 20} MB: "
            + ", ".join(
                f"{k} {n} / {b >> 20} MB"
                for k, (n, b) in sorted(kinds.items())
            )
        )
        surf = 0
        n_surf = 0
        for a in gc.get_objects():
            if type(a).__name__ == "ImageSurface":
                n_surf += 1
                try:
                    surf += a.get_stride() * a.get_height()
                except Exception:  # noqa: BLE001
                    pass
        lines.append(f"cairo ImageSurface: {n_surf} totalling {surf >> 20} MB")
        doc = editor.doc
        lines.append(
            f"doc: {len(doc.all_workpieces)} workpieces, "
            f"{len(getattr(doc, 'source_assets', {}) or {})} assets"
        )
        total = 0
        for a in gc.get_objects():
            if type(a).__name__ == "SourceAsset":
                total += len(getattr(a, "original_data", b"") or b"")
        lines.append(f"source asset original_data bytes: {total}")
        with open("/proc/self/smaps_rollup") as f:
            lines.append(f.read())
        with open("/proc/self/status") as f:
            lines += [ln.rstrip() for ln in f if ln.startswith(("Vm", "Rss"))]
    except BaseException:  # noqa: BLE001
        lines.append(traceback.format_exc())
    (OUT / "memory-diagnosis.txt").write_text("\n".join(lines))


#: The 8 GB Mac: past this the app is a finding (diagnosis and stacks
#: on the way, see memory_diagnosis), before a 4 GB scope kills it.
MAX_RSS_MB = int(os.environ.get("MONKEY_MAX_RSS_MB", "3500"))


def say(msg):
    print(f"[monkey] {msg}", file=sys.stderr, flush=True)


def finding(kind, text):
    entry = {
        "kind": kind,
        "step": current["step"],
        "action": current["name"],
        "text": text,
    }
    findings.append(entry)
    (OUT / "findings.json").write_text(json.dumps(findings, indent=1))
    say(f"FINDING {kind} at step {current['step']} ({current['name']})")


# ------------------------------------------------------------ watchdog


def watchdog():
    reported = False
    while True:
        time.sleep(1.0)
        if rss_mb() > MAX_RSS_MB:
            finding("memory", f"resident set over {MAX_RSS_MB} MB")
            os._exit(71)
        stale = time.monotonic() - beat["t"]
        if stale > STEP_TIMEOUT:
            if not reported:
                reported = True
                finding(
                    "hang",
                    f"main loop did not run for {stale:.0f}s; stacks "
                    "are in hang-stacks.txt",
                )
                with open(OUT / "hang-stacks.txt", "a") as f:
                    # Not faulthandler: its all-threads dump crashes on
                    # a thread that has just exited.
                    for tid, frame in sys._current_frames().items():
                        f.write(f"--- thread {tid}\n")
                        f.write("".join(traceback.format_stack(frame)))
            if stale > STEP_TIMEOUT * 3:
                os._exit(70)
        else:
            reported = False


def growth_sampler():
    """Whenever the process grows 800 MB in a second, write every
    thread's Python stack (at most 8 times): which code is allocating."""
    last = rss_mb()
    dumps = 0
    while dumps < 8:
        time.sleep(1)
        now = rss_mb()
        if now - last > 800:
            dumps += 1
            with open(OUT / "growth-stacks.txt", "a") as f:
                f.write(f"===== rss {last} -> {now} MB\n")
                for tid, frame in sys._current_frames().items():
                    f.write(f"--- thread {tid}\n")
                    f.write("".join(traceback.format_stack(frame)[-12:]))
        last = now


def heartbeat():
    beat["t"] = time.monotonic()
    return GLib.SOURCE_CONTINUE


# ------------------------------------------------------------ helpers


def items():
    return list(editor.doc.all_workpieces)


def top_items(r):
    """Random subset of the document's top-level content items."""
    pool_ = []
    for layer in editor.doc.layers:
        pool_ += list(layer.get_content_items())
    if not pool_:
        return []
    k = r.randint(1, min(len(pool_), r.choice((1, 2, 5, 30))))
    return r.sample(pool_, k)


def dialogs():
    """Open top-level windows and dialogs other than the main window."""
    out = [w for w in Gtk.Window.list_toplevels() if w is not win]
    try:
        d = win.get_visible_dialog()
    except Exception:  # noqa: BLE001
        d = None
    if d is not None:
        out.append(d)
    return out


_first_seen = {}


def too_young(d):
    """
    GTK's own file chooser (the Linux fallback; macOS has a native one)
    crashes if it is closed while still opening: leave it two seconds.
    """
    if "FileChooser" not in type(d).__name__:
        return False
    t = _first_seen.setdefault(id(d), time.monotonic())
    return time.monotonic() - t < 2.0


def close_dialogs(r=None, answer=False):
    for d in dialogs():
        if too_young(d):
            continue
        try:
            if hasattr(d, "force_close"):
                d.force_close()
            elif answer and d.__class__.__name__.endswith("MessageDialog"):
                rid = d.get_default_response() or d.get_close_response()
                d.response(rid)
            elif hasattr(d, "close"):
                d.close()
        except Exception:  # noqa: BLE001
            finding("close-dialog", traceback.format_exc())


def answer_dialogs(r):
    """Responds to question dialogs (unsaved changes, scale to fit)."""
    for d in dialogs():
        kind = d.__class__.__name__
        if too_young(d):
            continue
        try:
            # The unsaved-changes question is an Adw.AlertDialog: closed
            # without an answer it gives its close response, Cancel, so a
            # quit never went through and the quit profile never reached
            # a clean exit.
            if kind.endswith(("MessageDialog", "AlertDialog")):
                ids = [
                    i
                    for i in ("cancel", "scale", "discard", "save", "close")
                    if d.has_response(i)
                ]
                rid = r.choice(ids) if ids and r.random() < 0.7 else None
                if kind.endswith("AlertDialog"):
                    # No response() here: a button click announces the
                    # answer, then closes the dialog.
                    d.emit("response", rid or d.get_close_response())
                    d.force_close()
                else:
                    d.response(rid or d.get_close_response())
            elif hasattr(d, "_on_import_clicked") and r.random() < 0.6:
                d._on_import_clicked(None)
            elif hasattr(d, "force_close"):
                d.force_close()
            elif hasattr(d, "close"):
                d.close()
        except Exception:  # noqa: BLE001
            finding("answer-dialog", traceback.format_exc())


def gio_action(name, param=None):
    for src in (win.action_manager.actions, None):
        a = src.get(name) if src else win.lookup_action(name)
        if a is not None:
            break
    if a is None or not a.get_enabled():
        return "disabled"
    if a.get_parameter_type() is not None and param is None:
        return "needs-parameter"
    say(f"  action {name}")
    a.activate(param)
    return "ok"


# ------------------------------------------------------------ actions

PLAIN_GIO = [
    "undo",
    "redo",
    "redo_alt",
    "cut",
    "copy",
    "paste",
    "select_all",
    "duplicate",
    "remove",
    "group",
    "ungroup",
    "combine",
    "split",
    "flip-horizontal",
    "flip-vertical",
    "align-left",
    "align-right",
    "align-top",
    "align-bottom",
    "align-h-center",
    "align-v-center",
    "spread-h",
    "spread-v",
    "layer-move-up",
    "layer-move-down",
    "zoom_to_fit",
    "zoom_actual_size",
    "zoom_in",
    "zoom_out",
    "show_workpieces",
    "show_tabs",
    "show_grid",
    "show_nogo_zones",
    "toggle_travel_view",
    "toggle_bottom_panel",
    "toggle_right_panel",
    "toggle_pan_inertia",
    "toggle_snapping",
    "recalculate",
    "force-recalculate",
    "add-stock",
    "add-tabs-equidistant",
    "add-tabs-cardinal",
    "tab-add",
    "tab-remove",
    "select-inside",
    "select-similar-color",
    "select-similar-layer",
    "select-similar-size",
    "select-all-on-layer",
    "convert-to-stock",
    "layout-pixel-perfect",
    "clear",
    "new",
    "add-sketch",
    "new_sketch",
    "toggle-focus",
]
DIALOG_GIO = [
    "settings",
    "machine-settings",
    "about",
    "job-history",
    "tours",
    "getting-started",
    "save_debug_log",
    "import",
    "open",
    "save-as",
    "export-rd",
    "export_document",
    "export-object",
    "machine-test-cut",
    "array-grid",
    "array-circular",
    "array-point-rotation",
    "material_test",
    "align-workpiece",
]
MACHINE_GIO = [
    "machine-send",
    "machine-cancel",
    "machine-hold",
    "machine-home",
    "machine-frame",
    "machine-go-scale",
    "machine-cut-scale",
    "machine-focus-z",
    "zero-here",
]
KEYS = [
    Gdk.KEY_Left,
    Gdk.KEY_Right,
    Gdk.KEY_Up,
    Gdk.KEY_Down,
    Gdk.KEY_Delete,
    Gdk.KEY_BackSpace,
    Gdk.KEY_Escape,
    Gdk.KEY_Tab,
    Gdk.KEY_Return,
    Gdk.KEY_plus,
    Gdk.KEY_minus,
    Gdk.KEY_h,
    Gdk.KEY_t,
    Gdk.KEY_a,
    Gdk.KEY_Shift_L,
    Gdk.KEY_Control_L,
    Gdk.KEY_space,
]
MODS = [
    Gdk.ModifierType(0),
    Gdk.ModifierType.SHIFT_MASK,
    Gdk.ModifierType.CONTROL_MASK,
    Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK,
]

_good_files = []


def a_plain_gio(r):
    return gio_action(r.choice(PLAIN_GIO))


def a_dialog_gio(r):
    name = r.choice(DIALOG_GIO)
    res = gio_action(name)
    # Close it soon, while the next actions run, or leave it for later.
    if r.random() < 0.6:
        delay = r.choice((0, 10, 50, 200, 800))
        GLib.timeout_add(delay, lambda: (close_dialogs(), False)[1])
    return f"{name}:{res}"


def a_machine_gio(r):
    return gio_action(r.choice(MACHINE_GIO))


def a_close_dialogs(r):
    close_dialogs()


def a_answer_dialogs(r):
    answer_dialogs(r)


def a_undo_spam(r):
    hm = editor.history_manager
    for _ in range(r.randint(2, 40)):
        (hm.undo if r.random() < 0.5 else hm.redo)()


def a_undo_all(r):
    hm = editor.history_manager
    while hm.undo_stack:
        hm.undo()


def a_redo_all(r):
    hm = editor.history_manager
    while hm.redo_stack:
        hm.redo()


def a_rapid_shortcut(r):
    # The same accelerator many times in a row, as a held key repeats.
    name = r.choice(
        [
            "undo",
            "redo",
            "duplicate",
            "remove",
            "group",
            "ungroup",
            "paste",
            "select_all",
            "zoom_in",
            "zoom_out",
            "flip-horizontal",
            "layer-move-up",
            "layer-move-down",
            "copy",
            "cut",
        ]
    )
    for _ in range(r.randint(5, 60)):
        gio_action(name)


def a_key(r):
    for _ in range(r.randint(1, 20)):
        surface.on_key_pressed(None, r.choice(KEYS), 0, r.choice(MODS))


def a_select_random(r):
    sel = top_items(r)
    if sel:
        surface.select_items(sel)


def a_unselect(r):
    surface.unselect_all()


def a_zoom_pan(r):
    surface.set_zoom(r.choice((0.05, 0.5, 1.0, 3.0, 40.0, 1e-3, 1e3)))
    surface.set_pan(r.uniform(-2000, 2000), r.uniform(-2000, 2000))


def _center_on(pt):
    """Pans the view so the world point pt is at the canvas centre."""
    cx, cy = surface.get_width() / 2.0, surface.get_height() / 2.0
    for _ in range(6):
        sx, sy = surface.view_transform.transform_point(pt)
        if abs(sx - cx) < 2 and abs(sy - cy) < 2:
            return
        surface._pan_by_scroll_delta(sx - cx, sy - cy)


def a_zoom_deep(r):
    """To the deepest zoom (or near it) on a shape, then pans about."""
    cam = surface._camera
    top = cam._max_zoom if cam._max_zoom < 1e9 else 1e3
    surface.set_zoom(top * r.choice((1.0, 1.0, 0.5, 0.1)))
    wps = list(editor.doc.all_workpieces)
    if wps:
        wp = r.choice(wps)
        _center_on((wp.pos[0] + wp.size[0] / 2, wp.pos[1] + wp.size[1] / 2))
    for _ in range(r.randint(0, 12)):
        dx, dy = r.uniform(-400, 400), r.uniform(-400, 400)
        surface._pan_by_scroll_delta(dx, dy)
    if r.random() < 0.2:
        surface.zoom_to_fit()


def a_import_bulk(r):
    """An import of hundreds to thousands of shapes (the bench's DXF)."""
    import mimetypes

    import scaling_fixture

    from swiftcut.core.vectorization_spec import PassthroughSpec

    n = r.choice((300, 1000, 3000))
    path = FILES / f"bulk-{n}.dxf"
    if not path.exists():
        scaling_fixture.make_dxf(path, n)
    bulk.update(n=n, before=len(editor.doc.all_workpieces))
    editor.file.load_file_from_path(
        path, mimetypes.guess_type(path)[0], PassthroughSpec(), None, True
    )


#: The import_bulk in flight: run_step waits for it to land.
bulk = {}


def settle_bulk(timeout=120.0):
    """Until the bulk import's shapes are in the document (or it gave
    up): a later action would cancel it or clear the document first."""
    from swiftcut.shared.tasker import task_mgr

    want = bulk.pop("before", 0) + bulk.pop("n", 0)
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        time.sleep(0.25)
        on_main(_scale_to_fit)
        count, busy = on_main(
            lambda: (len(editor.doc.all_workpieces), task_mgr.has_tasks())
        )
        if count >= want or not busy:
            return count
    return -1


def _scale_to_fit():
    """
    The bench's DXF is larger than the test machine's bed: the import
    asks "Larger Than the Bed" in an Adw.AlertDialog, a sheet inside
    the window that dialogs() (top-level windows) does not list, and
    waits for the answer. Scale to fit, as the default response does.
    """
    from gi.repository import Adw

    d = win.get_visible_dialog()
    if isinstance(d, Adw.AlertDialog) and d.has_response("scale"):
        d.emit("response", "scale")
        d.force_close()


def a_ungroup_big(r):
    """
    The user's Group, Combine and Ungroup over the whole document,
    through the actions (up to 500 items selected): grouped, then
    ungrouped; or combined into one shape of many paths (a task); or
    ungrouped, which splits such a shape back into hundreds of pieces
    (what seed 44 hung in).
    """
    items = []
    for layer in editor.doc.layers:
        items += list(layer.get_content_items())
    if not items:
        return
    surface.select_items(items[:500])
    mode = r.random()
    if mode < 0.45:
        return "group:" + gio_action("group") + "," + gio_action("ungroup")
    if mode < 0.7:
        return "combine:" + gio_action("combine")
    return "ungroup:" + gio_action("ungroup")


def a_move_layer_param(r):
    layers = editor.doc.layers
    if layers:
        uid = r.choice(layers).uid
        from gi.repository import GLib as G

        gio_action("move-to-layer", G.Variant.new_string(uid))


def a_layer_ops(r):
    doc = editor.doc
    op = r.choice(
        (
            "add",
            "delete",
            "hide",
            "show",
            "rename",
            "reorder",
            "active",
            "move_items",
        )
    )
    layers = list(doc.layers)
    if op == "add":
        editor.layer.add_layer_and_set_active()
    elif not layers:
        return
    elif op == "delete" and len(layers) > 1:
        editor.layer.delete_layer(r.choice(layers))
    elif op in ("hide", "show"):
        editor.layer.set_layer_visibility(r.choice(layers), op == "show")
    elif op == "rename":
        editor.layer.rename_layer(r.choice(layers), "L" + str(r.random()))
    elif op == "reorder":
        r.shuffle(layers)
        editor.layer.reorder_layers(layers)
    elif op == "active":
        editor.layer.set_active_layer(r.choice(layers))
    elif op == "move_items":
        sel = top_items(r)
        if sel:
            editor.layer.move_items_to_layer(sel, r.choice(layers))


def a_group_ops(r):
    sel = top_items(r)
    if sel:
        editor.group.group_items(sel)


def a_array(r):
    from swiftcut.doceditor.array import (
        ArrayMode,
        ArrayParams,
        GridArrayParams,
    )

    sel = top_items(r)
    if not sel:
        return
    n = r.randint(1, 4)
    params = ArrayParams(
        mode=ArrayMode.GRID,
        grid=GridArrayParams(
            rows=n,
            cols=r.randint(1, 4),
            col_spacing_mm=r.uniform(-5, 30),
            row_spacing_mm=r.uniform(-5, 30),
        ),
    )
    created = editor.array.create_array(sel, params)
    surface.select_items(list(sel) + list(created))


def a_drag(r):
    from unittest.mock import MagicMock

    elems = [e for e in surface.get_selected_elements()]
    if not elems:
        return
    e = r.choice(elems)
    to_screen = surface.view_transform @ e.get_world_transform()
    x, y = to_screen.transform_point((e.width / 2, e.height / 2))
    g = MagicMock()
    g.get_current_event.return_value = None
    g.get_button.return_value = Gdk.BUTTON_PRIMARY
    g.get_start_point.return_value = (True, x, y)
    surface.on_button_press(g, 1, x, y)
    ox = oy = 0.0
    for _ in range(r.randint(1, 5)):
        ox += r.uniform(-60, 60)
        oy += r.uniform(-60, 60)
        g.get_offset.return_value = (True, ox, oy)
        surface.on_mouse_drag(g, ox, oy)
    if r.random() < 0.85:
        surface.on_drag_end(g, ox, oy)


def a_rubber_band(r):
    from unittest.mock import MagicMock

    w, h = surface.get_width() or 800, surface.get_height() or 600
    x, y = r.uniform(0, w), r.uniform(0, h)
    g = MagicMock()
    g.get_current_event.return_value = None
    g.get_button.return_value = Gdk.BUTTON_PRIMARY
    g.get_start_point.return_value = (True, x, y)
    surface.on_button_press(g, 1, x, y)
    ox, oy = r.uniform(-w, w), r.uniform(-h, h)
    g.get_offset.return_value = (True, ox, oy)
    surface.on_mouse_drag(g, ox, oy)
    surface.on_drag_end(g, ox, oy)


def a_import_good(r):
    from swiftcut.ui_gtk.doceditor.import_handler import import_files

    f = r.choice(_good_files)
    import_files(win, editor, [Gio.File.new_for_path(str(f))])


def a_import_many(r):
    from swiftcut.ui_gtk.doceditor.import_handler import import_files

    fs = r.sample(_good_files, min(len(_good_files), r.randint(2, 4)))
    import_files(win, editor, [Gio.File.new_for_path(str(f)) for f in fs])


def a_import_hostile(r):
    from swiftcut.ui_gtk.doceditor.import_handler import import_files

    f = r.choice(hostile_files)
    import_files(win, editor, [Gio.File.new_for_path(str(f))])


def a_import_direct(r):
    """The import dialog's Import: a spec, no dialog, as the handler does."""
    import mimetypes

    from swiftcut.core.vectorization_spec import PassthroughSpec, TraceSpec

    f = r.choice(_good_files)
    bitmap = f.suffix in (".png", ".jpg", ".bmp")
    spec = (
        PassthroughSpec() if r.random() < 0.7 and not bitmap else TraceSpec()
    )
    editor.file.load_file_from_path(
        f, mimetypes.guess_type(f)[0], spec, None, r.random() < 0.5
    )


def a_save_load(r):
    p = OUT / "doc.ryp"
    if r.random() < 0.5:
        editor.file.save_project_to_path(p)
    elif p.exists():
        editor.file.load_project_from_path(p)


def a_machine_switch(r):
    from swiftcut.context import get_context

    mm = get_context().machine_mgr
    ms = mm.get_machines()
    if ms:
        mm.set_active_machine(r.choice(ms))


def a_machine_switch_action(r):
    from swiftcut.context import get_context

    ms = get_context().machine_mgr.get_machines()
    if ms:
        gio_action("select-machine", GLib.Variant.new_string(r.choice(ms).id))


def a_wait(r):
    # let the loop and the workers run for a while
    pass


def a_resize(r):
    win.set_default_size(r.randint(400, 1600), r.randint(300, 1000))
    if r.random() < 0.3:
        (win.fullscreen if r.random() < 0.5 else win.unfullscreen)()
    if r.random() < 0.2:
        (win.maximize if r.random() < 0.5 else win.unmaximize)()


def a_empty_doc_ops(r):
    # new project, then actions that need content, on an empty document
    gio_action("new")
    answer_dialogs(r)
    for n in r.sample(PLAIN_GIO, 8):
        gio_action(n)
    for n in r.sample(MACHINE_GIO, 3):
        gio_action(n)


ACTIONS = {
    # name: (weight, fn, needs_wait_seconds)
    "plain_gio": (14, a_plain_gio),
    "dialog_gio": (7, a_dialog_gio),
    "machine_gio": (4, a_machine_gio),
    "close_dialogs": (4, a_close_dialogs),
    "answer_dialogs": (5, a_answer_dialogs),
    "undo_spam": (4, a_undo_spam),
    "undo_all": (1, a_undo_all),
    "redo_all": (1, a_redo_all),
    "rapid_shortcut": (4, a_rapid_shortcut),
    "key": (5, a_key),
    "select_random": (6, a_select_random),
    "unselect": (2, a_unselect),
    "zoom_pan": (3, a_zoom_pan),
    "move_layer_param": (2, a_move_layer_param),
    "layer_ops": (4, a_layer_ops),
    "group_ops": (3, a_group_ops),
    "array": (2, a_array),
    "drag": (4, a_drag),
    "rubber_band": (2, a_rubber_band),
    "import_good": (7, a_import_good),
    "import_many": (1, a_import_many),
    "import_hostile": (3, a_import_hostile),
    "import_direct": (3, a_import_direct),
    "save_load": (2, a_save_load),
    "machine_switch": (1, a_machine_switch),
    "machine_switch_action": (1, a_machine_switch_action),
    "resize": (1, a_resize),
    "empty_doc_ops": (1, a_empty_doc_ops),
    "wait": (6, a_wait),
    # Weight 0 outside the zoom profile, and last: the saved seeds choose
    # the same actions as before they were added.
    "zoom_deep": (0, a_zoom_deep),
    "import_bulk": (0, a_import_bulk),
    "ungroup_big": (0, a_ungroup_big),
}
if PROFILE == "zoom":
    ACTIONS.update(
        zoom_pan=(10, a_zoom_pan),
        zoom_deep=(14, a_zoom_deep),
        import_bulk=(3, a_import_bulk),
        ungroup_big=(4, a_ungroup_big),
    )
_only = {a for a in os.environ.get("MONKEY_ONLY", "").split(",") if a}
if _only:
    ACTIONS = {k: (v[0] or 1, v[1]) for k, v in ACTIONS.items() if k in _only}
NAMES = list(ACTIONS)
WEIGHTS = [ACTIONS[n][0] for n in NAMES]
hostile_files = []


def choose(step):
    r = random.Random(f"{SEED}:choose:{step}")
    return r.choices(NAMES, WEIGHTS)[0]


def run_step(step, name):
    current.update(step=step, name=name)
    r = random.Random(f"{SEED}:{step}")
    log_file.write(json.dumps({"step": step, "action": name}) + "\n")
    say(f"step {step} {name}")
    fn = ACTIONS[name][1]
    t_start = time.monotonic()
    try:
        # A document of thousands of shapes is a performance question
        # (the many-shapes bench), not a reliability one: keep it small.
        if on_main(lambda: len(editor.doc.all_workpieces)) > MAX_ITEMS:
            on_main(editor.edit.clear_all_items)
        on_main(fn, r)
        if bulk:
            say(f"  bulk import: {settle_bulk()} shapes")
    except BaseException:  # noqa: BLE001
        finding("exception", traceback.format_exc())
    if os.environ.get("MONKEY_TRIM") and step % 100 == 99:
        # Is the growth a leak, or freed memory the allocator keeps?
        import ctypes

        before = rss_mb()
        ctypes.CDLL("libc.so.6").malloc_trim(0)
        log_file.write(
            json.dumps(
                {"step": step, "trim_mb": before - rss_mb(), "rss_mb": rss_mb()}
            )
            + "\n"
        )
    try:
        counts = on_main(store_counts)
    except BaseException:  # noqa: BLE001
        counts = (-1, -1, -1, None)
    log_file.write(
        json.dumps(
            {
                "step": step,
                "after": name,
                "rss_mb": rss_mb(),
                "store": counts[0],
                "workpieces": counts[1],
                "orphans": counts[2],
                "held": counts[3] if len(counts) > 3 else None,
                "scope": scope_memory(),
            }
        )
        + "\n"
    )
    try:
        on_main(lambda: memory_diagnosis(step, name))
    except BaseException:  # noqa: BLE001
        pass
    took = time.monotonic() - t_start
    if took > 3:
        say(f"slow step {step} {name}: {took:.1f}s")
    # a short pause: the loop runs what the action queued
    time.sleep(r.choice((0, 0.005, 0.02, 0.1, 0.3)))


def drain(seconds):
    time.sleep(seconds)


def install_log_writer():
    """
    Prints the Python stack beside every GLib/Gtk CRITICAL and WARNING,
    so a finding names the app code that caused it.
    """
    bad = GLib.LogLevelFlags.LEVEL_CRITICAL | GLib.LogLevelFlags.LEVEL_WARNING

    def writer(level, fields, n_fields, user_data):
        if level & bad:
            stack = "".join(traceback.format_stack(limit=14)[:-1])
            sys.stderr.write(f"[monkey] stack of the message below:\n{stack}")
            sys.stderr.flush()
        return GLib.log_writer_standard_streams(level, fields, user_data)

    GLib.log_set_writer_func(writer, None)


def main():
    global _good_files, hostile_files
    GLib.timeout_add(200, heartbeat)
    install_log_writer()
    threading.Thread(target=watchdog, daemon=True).start()
    threading.Thread(target=growth_sampler, daemon=True).start()
    crash = open(OUT / "crash-stacks.txt", "a", buffering=1)  # noqa: SIM115
    faulthandler.enable(file=crash, all_threads=True)
    time.sleep(3)
    _good_files = pool.make_pool(FILES / "good")
    hostile_files = hostile.make_all(FILES / "hostile", small=True)
    say(
        f"seed {SEED}: {STEPS} steps, {len(_good_files)} good files, "
        f"{len(hostile_files)} hostile files"
    )
    plan = None
    if REPLAY:
        plan = [
            json.loads(line)
            for line in Path(REPLAY).read_text().splitlines()
            if '"action"' in line
        ]
    t0 = time.monotonic()
    n = len(plan) if plan else STEPS
    for i in range(n):
        step, name = (
            (plan[i]["step"], plan[i]["action"]) if plan else (i, choose(i))
        )
        run_step(step, name)
        if i % 25 == 24:
            say(f"stat {proc_stat()}")
        if i % 100 == 99:
            say(
                f"step {i + 1}/{n}, {time.monotonic() - t0:.0f}s, "
                f"{len(findings)} findings, {proc_stat()}"
            )
    # settle: nothing may be stuck once the monkey stops
    try:
        on_main(close_dialogs)
        deadline = time.monotonic() + 60
        from swiftcut.shared.tasker import task_mgr

        while time.monotonic() < deadline:
            if not on_main(
                lambda: task_mgr.has_tasks() or editor.is_processing
            ):
                break
            on_main(answer_dialogs, random.Random(0))
            time.sleep(0.5)
        else:
            finding("stuck", "tasks or processing never finished")
    except BaseException:  # noqa: BLE001
        finding("exception", traceback.format_exc())
    (OUT / "done").write_text(str(time.time()))
    if QUIT:
        current.update(step=n, name="quit")
        log_file.write(json.dumps({"step": n, "action": "quit"}) + "\n")
        r = random.Random(SEED)
        # The random answer may be Cancel: then quit again, as a person
        # would, a few times.
        for _round in range(6):
            try:
                on_main(lambda: gio_action("quit"))
                for _ in range(20):
                    time.sleep(0.25)
                    on_main(answer_dialogs, r)
            except BaseException:  # noqa: BLE001
                break
        # still here: the runner's timeout reports it
    else:
        say("monkey finished")


try:
    main()
except BaseException:  # noqa: BLE001
    finding("harness", traceback.format_exc())
    (OUT / "done").write_text("harness")
