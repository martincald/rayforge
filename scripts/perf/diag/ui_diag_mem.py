"""uiscript: who holds the memory, by phase (run by run_mem.py).

Imports $PERF_SCENE (N shapes, scripts/perf/scaling_fixture.py) at fit
zoom the way ui_scaling.py does, then runs the phases of $MEMDIAG_PHASES
(comma list, in order) and records after each one a checkpoint:

    mem       VmRSS / VmHWM / RssAnon / RssFile / RssShmem (MB) and
              glibc's mallinfo2 (in use, free in the heap, mmapped)
    holders   live counts of the app's holders: artifact store entries,
              pipeline handles, view manager entries, the ops-cache
              registry, the raygeo cache, canvas elements, live
              WorkPiece / Doc objects, history depth, GTK widgets
    types     (deep) the 25 most numerous live Python types
    traced    (deep, $MEMDIAG_TRACEMALLOC=1) tracemalloc MB by file

Phases:
    import    the scene, grouped as the fixture says (once, first)
    settle    wait for quiet
    trim      gc.collect() then malloc_trim(0): live vs allocator
    new       File > New (no prompt), then quiet
    load      save the document to a .ryp and open it
    paste     copy 100, paste
    delete    select all, delete, undo
    warm      import a 1-shape scene and File > New (the one-time
              warm-up a first import brings), then quiet
    attr      memattr.py's account of the resident memory, against the
              fresh start's (and, after "warm", the warmed one's)
    oldref    after new/load: is the previous Doc alive, and who holds
              it (referrer chain, three levels)
    ablate_*  drop one holder, then trim: ablate_render (canvas
              buffers), ablate_views (view manager), ablate_store
              (pipeline artifacts + raygeo cache), ablate_history,
              ablate_panels (layers panel + groups column on an empty
              document), ablate_canvas (canvas elements)
A phase name ending in "+" is followed by a deep checkpoint.
"""

# The phases' closures run within their own iteration of main()'s
# loop (on_main waits for them): binding the loop variables is moot.
# ruff: noqa: B023

import ctypes
import gc
import json
import mimetypes
import os
import tempfile
import time
import tracemalloc
import weakref
from collections import Counter
from pathlib import Path

if os.environ.get("MEMDIAG_TRACEMALLOC") == "1":
    tracemalloc.start(1)

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import memattr
import scaling_fixture as fixture
import uiperf
from gi.repository import GLib
from uiperf import on_main, win

from swiftcut.core.item_group import ItemGroup
from swiftcut.core.vectorization_spec import PassthroughSpec

SCENE = Path(os.environ["PERF_SCENE"])
N = int(os.environ["PERF_N"])
OUT = Path(os.environ["PERF_OUT"])
PHASES = [
    p
    for p in os.environ.get("MEMDIAG_PHASES", "import,trim,new,trim").split(
        ","
    )
    if p
]
editor = win.doc_editor
surface = win.surface
if os.environ.get("MEMDIAG_NO_RELEASE") == "1":
    # Leave the old document to the phases: no release after a swap.
    import swiftcut.ui_gtk.mainwindow as _mw

    _mw.release_document = lambda doc: None
if os.environ.get("MEMDIAG_NO_FINAL_GC") == "1":
    # The app takes the old document apart, but the collection after
    # is left to the phases (what is still garbage after the take-apart).
    import swiftcut.shared.util.memory as _memory

    _memory.release_memory = lambda: None
result = {"n": N, "phases": PHASES, "checkpoints": []}
_old = {}


def _libc():
    try:
        return ctypes.CDLL("libc.so.6")
    except OSError:
        return None


LIBC = _libc()


class _Mallinfo2(ctypes.Structure):
    _fields_ = [
        (name, ctypes.c_size_t)
        for name in (
            "arena",
            "ordblks",
            "smblks",
            "hblks",
            "hblkhd",
            "usmblks",
            "fsmblks",
            "uordblks",
            "fordblks",
            "keepcost",
        )
    ]


def mem():
    out = {}
    with open("/proc/self/status", encoding="ascii") as fh:
        for line in fh:
            key = line.split(":", 1)[0]
            if key in ("VmRSS", "VmHWM", "RssAnon", "RssFile", "RssShmem"):
                out[key] = round(int(line.split()[1]) / 1024, 1)
    if LIBC is not None and hasattr(LIBC, "mallinfo2"):
        LIBC.mallinfo2.restype = _Mallinfo2
        mi = LIBC.mallinfo2()
        mb = 1024 * 1024
        out["heap_inuse"] = round(mi.uordblks / mb, 1)
        out["heap_free"] = round(mi.fordblks / mb, 1)
        out["mmapped"] = round(mi.hblkhd / mb, 1)
    return out


def widget_count():
    count = 0
    stack = [win]
    while stack:
        w = stack.pop()
        count += 1
        child = w.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()
    return count


def holders():
    from swiftcut.core.doc import Doc
    from swiftcut.core.workpiece import WorkPiece
    from swiftcut.shared.util.render_budget import budget
    from swiftcut.ui_gtk.canvas2d.elements.workpiece import WorkPieceElement

    pipeline = editor.pipeline
    store = pipeline.artifact_store
    vm = editor.view_manager
    live = Counter()
    watched = {
        "WorkpieceRow",
        "LayerColumn",
        "WorkflowRow",
        "StepBox",
        "ListBoxRow",
        "MaterialPicker",
        "GroupsColumn",
    }
    for o in gc.get_objects():
        if (
            isinstance(o, (WorkPiece, WorkPieceElement, Doc))
            or type(o).__name__ in watched
        ):
            live[type(o).__name__] += 1
    hist = editor.history_manager
    out = {
        "doc_workpieces": len(editor.doc.all_workpieces),
        "live_WorkPiece": live["WorkPiece"],
        "live_WorkPieceElement": live["WorkPieceElement"],
        "live_Doc": live["Doc"],
        "live_rows": {k: live[k] for k in sorted(watched) if live[k]},
        "store_entries": len(store._artifacts),
        "pipeline_wp_handles": len(pipeline._wp_handles),
        "vm_view_entries": len(vm._view_entries),
        "vm_source_handles": len(vm._source_artifact_handles),
        "budget_entries": len(budget),
        "budget_mb": round(budget.total_bytes / 1e6, 1),
        "canvas_wp_elements": len(
            list(surface.find_by_type(WorkPieceElement))
        ),
        "history": len(hist.undo_stack) + len(hist.redo_stack),
        "widgets": widget_count(),
    }
    rg = getattr(pipeline, "_raygeo_pipeline", None)
    used = getattr(rg, "cache_used_bytes", None)
    if callable(used):
        used = used()
    if used is not None:
        out["raygeo_cache_mb"] = round(used / 1e6, 1)
    return out


def types_top(k=25):
    c = Counter(type(o).__name__ for o in gc.get_objects())
    return c.most_common(k)


def functions_top(k=15):
    """Where the live function objects (closures, lambdas) come from."""
    root = str(Path(__file__).resolve().parents[3])
    c = Counter()
    for o in gc.get_objects():
        if type(o).__name__ == "function":
            code = o.__code__
            site = f"{code.co_filename}:{code.co_firstlineno}"
            c[f"{site.replace(root, '')} {o.__qualname__}"] += 1
    return c.most_common(k)


def traced_top(k=25):
    if not tracemalloc.is_tracing():
        return None
    snap = tracemalloc.take_snapshot()
    stats = snap.statistics(os.environ.get("MEMDIAG_TRACE_BY", "filename"))
    root = str(Path(__file__).resolve().parents[3])
    return [
        [
            f"{s.traceback[0].filename}:{s.traceback[0].lineno}".replace(
                root, ""
            ),
            round(s.size / 1e6, 1),
        ]
        for s in stats[:k]
    ] + [["TOTAL", round(sum(s.size for s in stats) / 1e6, 1)]]


def pymalloc_mb():
    """Bytes in pymalloc's arenas (sys._debugmallocstats, to a file)."""
    import sys

    with tempfile.TemporaryFile(mode="w+") as tmp:
        saved = os.dup(2)
        try:
            os.dup2(tmp.fileno(), 2)
            sys._debugmallocstats()
        finally:
            os.dup2(saved, 2)
            os.close(saved)
        tmp.seek(0)
        text = tmp.read()
    out = {}
    for line in text.splitlines():
        for key in ("arenas allocated current", "Total"):
            if line.startswith((f"# {key}", key)):
                value = line.split("=")[-1].strip().replace(",", "")
                if value.isdigit():
                    out[key] = int(value)
    if "arenas allocated current" in out:
        out["arena_mb"] = round(out["arenas allocated current"] / 1.0, 1)
    if "Total" in out:
        out["total_mb"] = round(out.pop("Total") / 1e6, 1)
    return out


def smaps_buckets():
    """Anonymous resident memory by mapping size (MB)."""
    buckets = Counter()
    size = 0
    anon = False
    with open("/proc/self/smaps", encoding="ascii", errors="replace") as fh:
        for line in fh:
            head = line.split()
            if not head:
                continue
            if "-" in head[0] and len(head) >= 5 and ":" not in head[0]:
                lo, hi = (int(x, 16) for x in head[0].split("-"))
                size = hi - lo
                anon = len(head) == 5 or head[5] in ("[heap]", "[stack]")
                name = head[5] if len(head) > 5 else ""
                continue
            if head[0] == "Rss:" and anon:
                mb = size / (1 << 20)
                if name == "[heap]":
                    kind = "brk heap"
                elif mb < 1:
                    kind = "<1M"
                elif mb <= 1.01:
                    kind = "1M"
                elif mb < 8:
                    kind = "1-8M"
                elif mb <= 8.1:
                    kind = "8M"
                elif mb < 64:
                    kind = "8-64M"
                elif mb <= 64.1:
                    kind = "64M"
                else:
                    kind = ">64M"
                buckets[kind] += int(head[1])
    return {k: round(v / 1024, 1) for k, v in sorted(buckets.items())}


def receivers_by_class(k=25):
    """Blinker connections by (receiver class, signal owner class)."""
    from blinker import Signal

    c = Counter()
    for o in gc.get_objects():
        if not isinstance(o, Signal):
            continue
        for ref in list(o.receivers.values()):
            target = ref() if isinstance(ref, weakref.ref) else ref
            owner = getattr(target, "__self__", None)
            cls = (
                type(owner).__name__
                if owner is not None
                else (getattr(target, "__qualname__", type(target).__name__))
            )
            c[cls] += 1
    return c.most_common(k) + [["TOTAL", sum(c.values())]]


def checkpoint(label, deep=False):
    def run():
        rec = {"label": label, "t": time.time(), "mem": mem()}
        rec["holders"] = holders()
        if deep:
            rec["types"] = types_top()
            rec["functions"] = functions_top()
            rec["pymalloc"] = pymalloc_mb()
            rec["receivers"] = receivers_by_class()
            rec["smaps"] = smaps_buckets()
            rec["traced"] = traced_top()
        return rec

    rec = on_main(run)
    result["checkpoints"].append(rec)
    OUT.write_text(json.dumps(result, indent=1), encoding="utf-8")
    print("[memdiag]", label, json.dumps(rec["mem"]), flush=True)
    print("[memdiag]   ", json.dumps(rec["holders"]), flush=True)


def quiet(extra=1.0):
    uiperf.settle(extra_s=extra, timeout_s=900)


def import_scene():
    def start():
        editor.file.load_file_from_path(
            SCENE,
            mimetypes.guess_type(SCENE)[0],
            PassthroughSpec(),
            None,
            True,
        )

    on_main(start)
    quiet(2.0)

    def group():
        doc = editor.doc
        _cols, rows, _px, py = fixture.grid(N)

        def cell(wp):
            x, y = wp.pos
            w, h = wp.size
            row = int((y + h / 2 - fixture.MARGIN_MM) / py)
            return (min(max(row, 0), rows - 1), x + w / 2)

        ordered = sorted(doc.all_workpieces, key=cell)
        _layers, groups = fixture.structure(N)
        made = [
            ItemGroup(
                [ordered[i].uid for i in members if i < len(ordered)],
                name=f"Group {k + 1}",
            )
            for k, members in enumerate(groups)
        ]
        doc.item_groups.load([g.to_dict() for g in made])
        editor.history_manager.clear()

    on_main(group)
    on_main(lambda: (surface.set_zoom(1.0), surface.set_pan(0.0, 0.0)))
    quiet(2.0)


def trim():
    def run():
        prof = None
        marks = {}

        def cb(phase, info):
            marks[phase] = time.perf_counter()
            if phase == "stop":
                marks["collected"] = info.get("collected")

        if os.environ.get("MEMDIAG_PROFILE_GC") == "1":
            import cProfile

            prof = cProfile.Profile()
        gc.callbacks.append(cb)
        t = time.perf_counter()
        if prof is not None:
            prof.enable()
        gc.collect()
        if prof is not None:
            prof.disable()
        t1 = time.perf_counter()
        gc.callbacks.remove(cb)
        if "stop" in marks:
            print(
                f"[memdiag] gc collected {marks['collected']}, "
                f"start->stop {(marks['stop'] - marks['start']) * 1000:.0f} ms",
                flush=True,
            )
        if prof is not None:
            import io
            import pstats

            buf = io.StringIO()
            pstats.Stats(prof, stream=buf).sort_stats("tottime").print_stats(
                25
            )
            print(buf.getvalue(), flush=True)
        if LIBC is not None:
            LIBC.malloc_trim(0)
        t2 = time.perf_counter()
        return round((t1 - t) * 1000), round((t2 - t1) * 1000)

    gc_ms, trim_ms = on_main(run)
    print(f"[memdiag] gc {gc_ms} ms, trim {trim_ms} ms", flush=True)


def remember_old():
    doc = editor.doc
    _old["doc"] = weakref.ref(doc)
    wps = doc.all_workpieces
    _old["wp"] = weakref.ref(wps[0]) if wps else None


def file_new():
    remember_old()
    if os.environ.get("MEMDIAG_PROFILE_NEW") == "1":
        import cProfile
        import io
        import pstats

        def run():
            prof = cProfile.Profile()
            t = time.perf_counter()
            prof.enable()
            win.project_cmd._do_create_new_project()
            prof.disable()
            ms = (time.perf_counter() - t) * 1000
            buf = io.StringIO()
            st = pstats.Stats(prof, stream=buf)
            st.sort_stats("cumulative").print_stats(45)
            st.sort_stats("tottime").print_stats(30)
            return ms, buf.getvalue()

        ms, text = on_main(run)
        print(f"[memdiag] new took {ms:.0f} ms", flush=True)
        (OUT.parent / (OUT.stem + "-newprof.txt")).write_text(text)
    else:
        on_main(win.project_cmd._do_create_new_project)
    quiet(3.0)


def save_load():
    remember_old()
    path = Path(tempfile.mkdtemp(prefix="memdiag-")) / "m.ryp"
    on_main(lambda: editor.file.save_project_to_path(path))
    on_main(lambda: win.load_project(path))
    quiet(3.0)


def paste():
    def copy():
        items = []
        for layer in editor.doc.layers:
            items.extend(layer.get_content_items())
        items = items[:100]
        surface.select_items(items)
        surface.copy_requested.send(surface, items=items)

    on_main(copy)
    quiet(0.5)
    on_main(lambda: surface.paste_requested.send(surface))
    quiet(2.0)


def act(name):
    manager = win.action_manager
    try:
        gio = manager.get_action(name)
    except KeyError:
        gio = win.lookup_action(name)
    gio.activate(None)


def delete_undo():
    on_main(surface.select_all)
    quiet(0.5)
    on_main(act, "remove")
    quiet(1.0)
    on_main(act, "undo")
    quiet(2.0)


def _label(holder, held):
    """holder's type, and the key or attribute that holds `held`."""
    name = type(holder).__name__
    if name == "method":
        return f"method {holder.__func__.__qualname__}"
    if isinstance(holder, dict):
        keys = [k for k, v in holder.items() if v is held][:1]
        owners = [
            type(o).__name__
            for o in gc.get_referrers(holder)
            if getattr(o, "__dict__", None) is holder
        ]
        if owners:
            return f"{owners[0]}.{keys[0] if keys else '?'}"
        return f"dict[{str(keys[0])[:40] if keys else '?'}]"
    return name


def backref_chains(obj, max_chains=25, max_nodes=300000):
    """
    Chains from obj back to roots (modules, classes, objects nothing
    in Python refers to: held from C, such as a live widget's
    wrapper), breadth first; one chain per distinct root. Frames and
    this function's own containers are skipped.
    """
    import types
    from collections import deque

    seen = {id(obj): None}
    keep = {id(obj): obj}
    queue = deque([obj])
    frame = __import__("sys")._getframe()
    ignore = {id(seen), id(keep), id(queue), id(result), id(_old)}
    chains = []
    roots = set()
    while queue and len(seen) < max_nodes and len(chains) < max_chains:
        target = queue.popleft()
        refs = [
            r
            for r in gc.get_referrers(target)
            if id(r) not in ignore
            and not isinstance(r, types.FrameType)
            and r is not frame
        ]
        is_root = (
            not refs or isinstance(target, (types.ModuleType, type))
        ) and target is not obj
        if is_root:
            if id(target) in roots:
                continue
            roots.add(id(target))
            chain = []
            cur = target
            while seen.get(id(cur)) is not None:
                nxt = keep[seen[id(cur)]]
                chain.append(_label(cur, nxt))
                cur = nxt
            text = " -> ".join(chain[:14])
            if text not in chains:
                chains.append(text)
            continue
        for r in refs:
            if id(r) not in seen:
                seen[id(r)] = id(target)
                keep[id(r)] = r
                queue.append(r)
    return chains


def oldref():
    def run():
        gc.collect()
        out = {}
        for key in ("doc", "wp"):
            ref = _old.get(key)
            obj = ref() if ref else None
            out[f"old_{key}_alive"] = obj is not None
            if obj is not None:
                out[f"old_{key}_chains"] = backref_chains(obj)
            del obj
        return out

    rec = on_main(run)
    result.setdefault("oldref", []).append(rec)
    OUT.write_text(json.dumps(result, indent=1), encoding="utf-8")
    print("[memdiag] oldref", json.dumps(rec)[:3000], flush=True)


def ablate(what):
    from swiftcut.core.doc import Doc
    from swiftcut.ui_gtk.canvas2d.elements.workpiece import WorkPieceElement

    def run():
        if what == "render":
            for el in surface.find_by_type(WorkPieceElement):
                el.clear_all_ops_caches()
                el._surface = None
                el.surface = None
                el._artifact_cache.clear()
                el.data._view_cache.clear()
        elif what == "views":
            vm = editor.view_manager
            for cid in list(
                set(vm._view_entries) | set(vm._source_artifact_handles)
            ):
                vm._remove_view_entry(cid)
        elif what == "store":
            p = editor.pipeline
            p._release_all_handles()
            p._release_job_handle()
            p._last_aggregate_output = None
            p._raygeo_pipeline.set_cache_budget_bytes(0)
        elif what == "history":
            editor.history_manager.clear()
        elif what == "panels":
            empty = Doc()
            win.bottom_panel.set_doc(empty)
        elif what == "canvas":
            for layer_el in list(surface.root.children):
                for el in list(layer_el.get_all_children_recursive()):
                    if isinstance(el, WorkPieceElement):
                        el.remove()

    on_main(run)
    quiet(1.0)
    trim()


def attr(label):
    """memattr's snapshot, against the fresh (and warmed) one."""
    snap = on_main(memattr.snapshot)
    rec = {"label": label, "brief": memattr.brief(snap)}
    for ref in ("fresh", "warmed"):
        if ref in _attr_ref:
            rec[f"vs_{ref}"] = memattr.diff(_attr_ref[ref], snap)
    result.setdefault("attr", []).append(rec)
    OUT.write_text(json.dumps(result, indent=1), encoding="utf-8")
    print("[memdiag] attr", label, json.dumps(rec["brief"]), flush=True)
    for ref in ("fresh", "warmed"):
        if f"vs_{ref}" in rec:
            d = rec[f"vs_{ref}"]
            short = {k: d[k] for k in d if k not in ("types_grew",)}
            print(f"[memdiag]   vs {ref}", json.dumps(short), flush=True)
            print(
                f"[memdiag]   types vs {ref}",
                json.dumps(d.get("types_grew", [])[:20]),
                flush=True,
            )
    return snap


_attr_ref = {}
_memray: list = []


def tm_survivors(k=25):
    """
    The live traced blocks of pymalloc's sizes (512 bytes or less),
    by the stack that allocated them (innermost first): what keeps
    pymalloc's arenas in use after a document is gone.
    """
    snap = tracemalloc.take_snapshot()
    root = str(Path(__file__).resolve().parents[3])
    small = Counter()
    small_bytes = Counter()
    large_bytes = Counter()
    for tr in snap.traces:
        frames = tuple(
            f"{f.filename.replace(root, '')}:{f.lineno}" for f in tr.traceback
        )
        if tr.size <= 512:
            small[frames] += 1
            small_bytes[frames] += tr.size
        else:
            large_bytes[frames] += tr.size
    by_file = Counter()
    for frames, n in small.items():
        app = next(
            (f for f in frames if "/swiftcut/" in f and "/.pixi/" not in f),
            frames[0],
        )
        by_file[app] += n
    return {
        "small_blocks": sum(small.values()),
        "small_mb": round(sum(small_bytes.values()) / 1e6, 2),
        "large_mb": round(sum(large_bytes.values()) / 1e6, 2),
        "small_by_app_frame": by_file.most_common(k),
        "small_top": [
            [n, list(frames[-6:])] for frames, n in small.most_common(k)
        ],
        "large_top": [
            [round(b / 1e6, 2), list(frames[-6:])]
            for frames, b in large_bytes.most_common(10)
        ],
    }


def warm():
    scene = OUT.parent / "n1.dxf"
    if not scene.exists():
        fixture.make_dxf(scene, 1)
    on_main(
        lambda: editor.file.load_file_from_path(
            scene,
            mimetypes.guess_type(scene)[0],
            PassthroughSpec(),
            None,
            True,
        )
    )
    quiet(2.0)
    on_main(win.project_cmd._do_create_new_project)
    quiet(3.0)


def main():
    uiperf.settle(extra_s=1.0)
    checkpoint("fresh", deep=True)
    _attr_ref["fresh"] = attr("fresh")
    for phase in PHASES:
        deep = phase.endswith("+")
        name = phase.rstrip("+")
        t = time.perf_counter()
        if name == "import":
            import_scene()
        elif name == "settle":
            quiet(1.0)
        elif name == "trim":
            trim()
        elif name == "dismantle":
            # An experiment: break the old document's own cycles (its
            # items' signals, parent links) and see what the collection
            # still has to do.
            def dismantle():
                from blinker import Signal

                doc = _old["doc"]() if _old.get("doc") else None
                if doc is None:
                    return {"doc": None}
                t = time.perf_counter()
                items = [doc, *doc.get_descendants()]
                nsig = 0
                for item in items:
                    for v in list(vars(item).values()):
                        if isinstance(v, Signal):
                            v._clear_state()
                            nsig += 1
                for item in items:
                    item._parent = None
                    item.children = []
                n = len(items)
                del items, doc, item
                t1 = time.perf_counter()
                return {
                    "items": n,
                    "signals": nsig,
                    "ms": round((t1 - t) * 1000),
                }

            res = on_main(dismantle)
            print("[memdiag] dismantle " + json.dumps(res), flush=True)
        elif name == "newnow":
            # File > New, then at the first low-priority idle (where the
            # app releases memory): is the old document garbage yet, and
            # who holds it if not.
            remember_old()
            import threading as _th

            done = _th.Event()
            box = {}

            def at_idle():
                t = time.perf_counter()
                n = gc.collect()
                box["gc_ms"] = round((time.perf_counter() - t) * 1000)
                box["found"] = n
                obj = _old["doc"]()
                box["old_doc_alive"] = obj is not None
                if obj is not None:
                    box["chains"] = backref_chains(obj)
                del obj
                done.set()
                return False

            def run():
                win.project_cmd._do_create_new_project()
                GLib.idle_add(at_idle, priority=GLib.PRIORITY_LOW + 10)

            on_main(run)
            done.wait(60)
            print("[memdiag] newnow " + json.dumps(box)[:4000], flush=True)
            quiet(3.0)
        elif name in ("rgbudget", "rgintent"):
            # Is raygeo's memory after a swap live (its cache, its
            # intent) or only kept by its allocator?
            def rg():
                p = editor.pipeline
                if name == "rgbudget":
                    p._raygeo_pipeline.set_cache_budget_bytes(0)
                    p._raygeo_pipeline.set_cache_budget_bytes(
                        2 * 1024 * 1024 * 1024
                    )
                else:
                    p._intent_ctl._intent = None

            on_main(rg)
            quiet(1.0)
            trim()
        elif name == "maps":
            # The biggest anonymous mappings by resident size.
            def maps():
                rows = []
                cur = None
                for line in Path("/proc/self/smaps").read_text().splitlines():
                    parts = line.split()
                    if (
                        "-" in parts[0]
                        and len(parts) >= 5
                        and ":" not in parts[0]
                    ):
                        a, b = (int(x, 16) for x in parts[0].split("-"))
                        name = parts[5] if len(parts) > 5 else ""
                        cur = {
                            "size": (b - a) / 2**20,
                            "name": name,
                            "perm": parts[1],
                            "addr": parts[0][:12],
                            "aligned64": a % (64 * 2**20) == 0,
                        }
                        rows.append(cur)
                    elif parts[0] == "Rss:" and cur is not None:
                        cur["rss"] = int(parts[1]) / 1024
                anon = [r for r in rows if r["name"] in ("", "[heap]")]
                anon.sort(key=lambda r: -r.get("rss", 0))
                by_size = {}
                for r in anon:
                    key = (round(r["size"], 1), r["aligned64"])
                    e = by_size.setdefault(str(key), [0, 0.0])
                    e[0] += 1
                    e[1] += r.get("rss", 0)
                groups = sorted(by_size.items(), key=lambda kv: -kv[1][1])[:15]
                return {
                    "top": [
                        (
                            r["addr"],
                            round(r["size"], 1),
                            round(r.get("rss", 0), 1),
                            r["perm"],
                            r["name"],
                            r["aligned64"],
                        )
                        for r in anon[:15]
                    ],
                    "by_size": [(k, v[0], round(v[1], 1)) for k, v in groups],
                }

            res = on_main(maps)
            print("[memdiag] maps " + json.dumps(res), flush=True)
            continue
        elif name == "arenas":
            # glibc's own account, arena by arena: what each got from the
            # system and how much of it sits free in its bins.
            import re
            import tempfile as _tf

            def arenas():
                path = _tf.mktemp(suffix=".xml")
                LIBC.fopen.restype = ctypes.c_void_p
                LIBC.fopen.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
                LIBC.fclose.argtypes = [ctypes.c_void_p]
                LIBC.malloc_info.argtypes = [ctypes.c_int, ctypes.c_void_p]
                fp = LIBC.fopen(path.encode(), b"w")
                LIBC.malloc_info(0, fp)
                LIBC.fclose(fp)
                xml = Path(path).read_text()
                heaps = []
                for m in re.finditer(
                    r'<heap nr="(\d+)">(.*?)</heap>', xml, re.DOTALL
                ):
                    body = m.group(2)

                    def val(kind, typ):
                        mm = re.search(
                            rf'<{kind} type="{typ}"[^>]*size="(\d+)"', body
                        )
                        return int(mm.group(1)) / 2**20 if mm else 0.0

                    heaps.append(
                        (
                            int(m.group(1)),
                            round(val("system", "current"), 1),
                            round(val("total", "fast"), 1),
                            round(val("total", "rest"), 1),
                        )
                    )
                tail = xml[xml.rfind("</heap>") :]
                tot = {
                    k: round(int(v) / 2**20, 1)
                    for k, v in re.findall(
                        r'<(?:total|system) type="(\w+)"[^>]*size="(\d+)"',
                        tail,
                    )
                }
                heaps.sort(key=lambda h: -h[1])
                return {"n": len(heaps), "top": heaps[:12], "totals": tot}

            res = on_main(arenas)
            print("[memdiag] arenas " + json.dumps(res), flush=True)
            continue
        elif name == "gcgens":
            # Generation sizes, then each generation collected on its
            # own: where a full collection's time goes.
            def gens():
                sizes = [len(gc.get_objects(generation=i)) for i in range(3)]
                times = []
                for g in (0, 1, 2):
                    t = time.perf_counter()
                    n = gc.collect(g)
                    times.append(
                        (g, n, round((time.perf_counter() - t) * 1000))
                    )
                t = time.perf_counter()
                n = gc.collect()
                times.append(
                    ("again", n, round((time.perf_counter() - t) * 1000))
                )
                return {
                    "sizes": sizes,
                    "times": times,
                    "frozen": gc.get_freeze_count(),
                }

            res = on_main(gens)
            print("[memdiag] gcgens " + json.dumps(res), flush=True)
        elif name == "gcsplit":
            # The full collection after a swap, taken apart: finding
            # the garbage (DEBUG_SAVEALL keeps it) against freeing it,
            # and what the garbage is made of.
            def split():
                import collections

                t = time.perf_counter()
                gc.set_debug(gc.DEBUG_SAVEALL)
                gc.collect()
                gc.set_debug(0)
                t1 = time.perf_counter()
                kinds = collections.Counter(
                    type(o).__module__ + "." + type(o).__qualname__
                    for o in gc.garbage
                )
                from gi.repository import GObject

                gobjects = sum(
                    1 for o in gc.garbage if isinstance(o, GObject.Object)
                )
                n = len(gc.garbage)
                probe = {}
                for kind in (
                    "WorkPiece",
                    "Signal",
                    "Task",
                    "ViewEntry",
                    "WorkPieceArtifact",
                    "Layer",
                    "SourceAssetSegment",
                ):
                    sample = next(
                        (o for o in gc.garbage if type(o).__name__ == kind),
                        None,
                    )
                    if sample is None:
                        continue
                    refs = []
                    for r in gc.get_referrers(sample):
                        if r is gc.garbage:
                            continue
                        lab = type(r).__name__
                        if isinstance(r, dict):
                            owners = [
                                type(o).__name__
                                for o in gc.get_referrers(r)
                                if getattr(o, "__dict__", None) is r
                            ]
                            keys = [k for k, v in r.items() if v is sample][:1]
                            lab = f"{owners[:1]}.{keys}"
                        elif hasattr(r, "__dict__"):
                            keys = [
                                k for k, v in vars(r).items() if v is sample
                            ][:1]
                            lab = f"{type(r).__name__}.{keys}"
                        refs.append(lab)
                    probe[kind] = refs[:12]
                # The shortest cycle back to a sample, inside the garbage.
                cycles = {}
                ids = {id(o) for o in gc.garbage}

                def label(holder, held):
                    if isinstance(holder, dict):
                        for k, v in holder.items():
                            if v is held:
                                return f"dict[{k!r:.40}]"
                            if k is held:
                                return "dict(key)"
                        return "dict"
                    d = getattr(holder, "__dict__", None)
                    if isinstance(d, dict):
                        for k, v in d.items():
                            if v is held:
                                return f"{type(holder).__name__}.{k}"
                    return type(holder).__name__

                for kind in (
                    "WorkPiece",
                    "Layer",
                    "Task",
                    "ViewEntry",
                    "ItemGroup",
                    "Signal",
                    "SourceAssetSegment",
                ):
                    start = next(
                        (
                            o
                            for o in gc.garbage
                            if type(o).__name__ == kind
                            and getattr(o, "_parent", 0) is None
                        ),
                        None,
                    ) or next(
                        (o for o in gc.garbage if type(o).__name__ == kind),
                        None,
                    )
                    if start is None:
                        continue
                    import collections as _c

                    prev = {id(start): None}
                    keep = {id(start): start}
                    q = _c.deque([start])
                    found = None
                    while q and found is None and len(prev) < 300000:
                        cur = q.popleft()
                        for nxt in gc.get_referents(cur):
                            if nxt is start:
                                found = cur
                                break
                            if id(nxt) in ids and id(nxt) not in prev:
                                prev[id(nxt)] = id(cur)
                                keep[id(nxt)] = nxt
                                q.append(nxt)
                    if found is None:
                        cycles[kind] = None
                        continue
                    path = [found]
                    while prev[id(path[-1])] is not None:
                        path.append(keep[prev[id(path[-1])]])
                    path.reverse()  # start ... found
                    steps = [
                        label(a, b) for a, b in zip(path, [*path[1:], start])
                    ]
                    cycles[kind] = " -> ".join(steps)
                probe["cycles"] = cycles
                # The cycles themselves: strongly connected components of
                # the garbage with more than one object, by make-up.
                if os.environ.get("MEMDIAG_SCC") == "1":
                    objs = list(gc.garbage)
                    index_of = {id(o): i for i, o in enumerate(objs)}
                    edges = [
                        [
                            index_of[id(r)]
                            for r in gc.get_referents(o)
                            if id(r) in index_of
                        ]
                        for o in objs
                    ]
                    idx = [-1] * len(objs)
                    low = [0] * len(objs)
                    on = [False] * len(objs)
                    stack, sccs, counter = [], [], [0]
                    for root in range(len(objs)):
                        if idx[root] != -1:
                            continue
                        work = [(root, 0)]
                        while work:
                            v, pi = work.pop()
                            if pi == 0:
                                idx[v] = low[v] = counter[0]
                                counter[0] += 1
                                stack.append(v)
                                on[v] = True
                            recurse = False
                            for i in range(pi, len(edges[v])):
                                w = edges[v][i]
                                if idx[w] == -1:
                                    work.append((v, i + 1))
                                    work.append((w, 0))
                                    recurse = True
                                    break
                                if on[w]:
                                    low[v] = min(low[v], idx[w])
                            if recurse:
                                continue
                            if low[v] == idx[v]:
                                comp = []
                                while True:
                                    w = stack.pop()
                                    on[w] = False
                                    comp.append(w)
                                    if w == v:
                                        break
                                if len(comp) > 1:
                                    sccs.append(comp)
                            if work:
                                u = work[-1][0]
                                low[u] = min(low[u], low[v])
                    in_scc = sum(len(c) for c in sccs)
                    shapes = Counter()
                    for c in sccs:
                        kinds = Counter(type(objs[i]).__name__ for i in c)
                        key = ", ".join(
                            f"{k}x{v}" for k, v in kinds.most_common(6)
                        )
                        shapes[key] += 1

                    def brief(o):
                        t = type(o).__name__
                        if t == "function":
                            return f"function {o.__qualname__}"
                        if t == "cell":
                            try:
                                return (
                                    f"cell->{type(o.cell_contents).__name__}"
                                )
                            except ValueError:
                                return "cell(empty)"
                        if isinstance(o, dict):
                            return f"dict keys={list(o)[:4]!r:.120}"
                        if isinstance(o, weakref.ref):
                            cb = getattr(o, "__callback__", None)
                            tgt = o()
                            return (
                                f"{t} -> {type(tgt).__name__} cb="
                                f"{getattr(cb, '__qualname__', cb)}"
                            )
                        return t

                    samples = {}
                    for c in sccs:
                        kinds = Counter(type(objs[i]).__name__ for i in c)
                        key = ", ".join(
                            f"{k}x{v}" for k, v in kinds.most_common(6)
                        )
                        if key not in samples:
                            samples[key] = [brief(objs[i]) for i in c][:14]
                    probe["scc_samples"] = samples
                    probe["scc"] = {
                        "objects_in_cycles": in_scc,
                        "components": len(sccs),
                        "kinds": shapes.most_common(15),
                    }
                    del objs, edges, index_of
                t2 = time.perf_counter()
                del gc.garbage[:]
                gc.collect()
                t3 = time.perf_counter()
                return {
                    "find_ms": round((t1 - t) * 1000),
                    "free_ms": round((t3 - t2) * 1000),
                    "objects": n,
                    "gobjects": gobjects,
                    "probe": probe,
                    "top": kinds.most_common(30),
                }

            res = on_main(split)
            print("[memdiag] gcsplit " + json.dumps(res), flush=True)
        elif name == "new":
            file_new()
        elif name == "warm":
            warm()
            _attr_ref["warmed"] = attr("warmed")
        elif name == "ref":
            # The state here becomes the second reference (as "warmed"):
            # what later attr phases grew over it, cycle after cycle.
            _attr_ref["warmed"] = attr("ref")
        elif name == "tmstart":
            # Trace from here on (10 frames): what tmshow finds alive
            # was allocated after this point.
            tracemalloc.stop()
            tracemalloc.start(10)
            continue
        elif name == "tmshow":
            res = on_main(tm_survivors)
            result.setdefault("survivors", []).append(res)
            OUT.write_text(json.dumps(result, indent=1), encoding="utf-8")
            print("[memdiag] survivors " + json.dumps(res)[:6000], flush=True)
            continue
        elif name == "attr":
            attr(f"attr{len(result.get('attr', []))}")
            continue
        elif name == "load":
            save_load()
        elif name == "paste":
            paste()
        elif name == "delete":
            delete_undo()
        elif name == "rebuild_rows":
            # Every layer column rebuilds its rows, as a structure
            # change does: do the old rows die?
            def rebuild():
                cols = [
                    o
                    for o in gc.get_objects()
                    if type(o).__name__ == "LayerColumn"
                    and o.get_root() is not None
                ]
                for col in cols:
                    col._rebuild_workpiece_list()

            on_main(rebuild)
            quiet(0.5)
            trim()
        elif name == "orphans":
            # Widgets of the watched kinds alive but out of the window:
            # their GObject refcount and Python referrers.
            def orphans():
                out = Counter()
                sample = {}
                for o in gc.get_objects():
                    kind = type(o).__name__
                    if kind not in (
                        "LayerColumn",
                        "WorkflowRow",
                        "StepBox",
                        "MaterialPicker",
                        "WorkpieceRow",
                        "DocItemPropertiesWidget",
                    ):
                        continue
                    if o.get_root() is not None:
                        continue
                    out[kind] += 1
                    if kind not in sample:
                        refs = [
                            _label(r, o)
                            for r in gc.get_referrers(o)
                            if type(r).__name__ != "frame"
                        ]
                        kids = 0
                        child = o.get_first_child()
                        while child is not None:
                            kids += 1
                            child = child.get_next_sibling()
                        sample[kind] = {
                            "children": kids,
                            "controllers": o.observe_controllers().get_n_items(),
                            "grefcount": o.__grefcount__,
                            "parent": type(o.get_parent()).__name__,
                            "referrers": refs[:12],
                        }
                return {"counts": dict(out), "sample": sample}

            rec = on_main(orphans)
            result.setdefault("orphans", []).append(rec)
            print("[memdiag] orphans", json.dumps(rec), flush=True)
            continue
        elif name == "oldref":
            oldref()
            continue
        elif name.startswith("ablate_"):
            ablate(name[len("ablate_") :])
        elif name == "mrstart":
            # memray (in $MEMDIAG_MEMRAY, a pip --target directory) from
            # here to mrstop, native stacks: what was allocated and not
            # freed in between, C side too.
            sys.path.insert(0, os.environ["MEMDIAG_MEMRAY"])
            import memray

            path = OUT.parent / f"{OUT.stem}.memray"
            path.unlink(missing_ok=True)
            _memray.append(memray.Tracker(path, native_traces=True))
            _memray[-1].__enter__()
            continue
        elif name == "mrstop":
            _memray.pop().__exit__(None, None, None)
            continue
        elif name.startswith("who_"):
            # who_<Type>: the live objects of that class (by name), and
            # the chains that hold the first two.
            kind = name[len("who_") :]

            def who():
                gc.collect()
                objs = [
                    o for o in gc.get_objects() if type(o).__name__ == kind
                ]
                return {
                    "kind": kind,
                    "alive": len(objs),
                    "chains": [
                        backref_chains(o, max_chains=8, max_nodes=3000)
                        for o in objs[:2]
                    ],
                }

            res = on_main(who)
            result.setdefault("who", []).append(res)
            OUT.write_text(json.dumps(result, indent=1), encoding="utf-8")
            print("[memdiag] who " + json.dumps(res)[:6000], flush=True)
            continue
        else:
            raise ValueError(f"unknown phase {phase}")
        print(
            f"[memdiag] phase {name}: {time.perf_counter() - t:.1f} s",
            flush=True,
        )
        checkpoint(name, deep=deep)


uiperf.run(main)
