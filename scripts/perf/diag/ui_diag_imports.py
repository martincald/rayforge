"""uiscript: what imports of small files leave behind (run by run_imports.py).

The monkey's import actions, in a loop: each round imports one or
several of the monkey's good files (scripts/monkey/pool.py) through
import_handler.import_files, as the file dialog does, answers the
dialogs (the import dialog's Import or its close, the batch dialog's
Import), waits for quiet, and every $DIAGIMP_NEW_EVERY rounds runs
File > New and records memattr.py's account against the fresh start.

Env: DIAGIMP_ROUNDS (default 40), DIAGIMP_NEW_EVERY (default 10),
DIAGIMP_MANY (share of rounds that import several files, default 0.3),
DIAGIMP_SEED, PERF_OUT (JSON).
"""

import json
import os
import random
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "monkey"))
import memattr
import pool
import uiperf
from gi.repository import Gio, Gtk
from uiperf import on_main, win

from swiftcut.ui_gtk.doceditor.import_handler import import_files

ROUNDS = int(os.environ.get("DIAGIMP_ROUNDS", "40"))
NEW_EVERY = int(os.environ.get("DIAGIMP_NEW_EVERY", "10"))
MANY = float(os.environ.get("DIAGIMP_MANY", "0.3"))
OUT = Path(os.environ["PERF_OUT"])
rng = random.Random(int(os.environ.get("DIAGIMP_SEED", "1")))
editor = win.doc_editor
result = {"rounds": [], "news": []}


def save():
    OUT.write_text(json.dumps(result, indent=1), encoding="utf-8")


def answer():
    """
    Imports through the open dialog (the window's visible dialog first,
    as the monkey does: the import dialog is not a toplevel), or
    closes it. Returns its kind, None when none is open.
    """
    d = win.get_visible_dialog()
    if d is None:
        tops = [w for w in Gtk.Window.list_toplevels() if w is not win]
        d = tops[0] if tops else None
    if d is None:
        return None
    if hasattr(d, "_on_import_clicked"):
        d._on_import_clicked(None)
    elif hasattr(d, "has_response") and d.has_response("import"):
        d.response("import")
    elif hasattr(d, "has_response") and d.has_response("scale"):
        d.response("scale")
    elif hasattr(d, "force_close"):
        d.force_close()
    else:
        d.close()
    return type(d).__name__


def live_kinds():
    import gc
    from collections import Counter

    watched = ("ImportDialog", "WorkPiece", "Doc", "AlertDialog")
    c = Counter()
    for o in gc.get_objects():
        name = type(o).__name__
        if name in watched:
            c[name] += 1
    return dict(c)


def dialog_refs():
    """Who holds the first live ImportDialog (Python referrers)."""
    import gc

    from ui_diag_mem_refs import describe

    dialogs = [
        o for o in gc.get_objects() if type(o).__name__ == "ImportDialog"
    ]
    if not dialogs:
        return None
    d = dialogs[0]
    return {
        "count": len(dialogs),
        "grefcount": d.__grefcount__,
        "parent": type(d.get_parent()).__name__,
        "referrers": describe(d),
    }


_tracker: list = []


def main():
    uiperf.settle(extra_s=1.0)
    files = pool.make_pool(Path(tempfile.mkdtemp(prefix="diagimp-")))
    fresh = on_main(memattr.snapshot)
    result["fresh"] = memattr.brief(fresh)
    save()
    for i in range(1, ROUNDS + 1):
        many = rng.random() < MANY
        chosen = (
            rng.sample(files, rng.randint(2, 4))
            if many
            else [rng.choice(files)]
        )
        on_main(
            import_files,
            win,
            editor,
            [Gio.File.new_for_path(str(f)) for f in chosen],
        )
        time.sleep(1.0)
        answered = []
        for _ in range(4):
            kind = on_main(answer)
            if kind is None:
                break
            answered.append(kind)
            time.sleep(0.5)
        uiperf.settle(extra_s=0.5, timeout_s=300)
        snap = on_main(lambda: memattr.snapshot(types=False))
        rec = {
            "round": i,
            "files": [f.name for f in chosen],
            "answered": answered,
            "workpieces": on_main(lambda: len(editor.doc.all_workpieces)),
            "held": on_main(memattr.app_holders, editor),
            **memattr.brief(snap),
        }
        result["rounds"].append(rec)
        print("[diagimp]", json.dumps(rec), flush=True)
        if i % NEW_EVERY == 0:
            on_main(win.project_cmd._do_create_new_project)
            uiperf.settle(extra_s=3.0, timeout_s=300)
            time.sleep(3.0)
            snap = on_main(memattr.snapshot)
            new = {
                "round": i,
                "brief": memattr.brief(snap),
                "diff": memattr.diff(fresh, snap),
                "held": on_main(memattr.app_holders, editor),
                "live": on_main(live_kinds),
                "toplevels": on_main(lambda: len(Gtk.Window.list_toplevels())),
                "dialog_refs": on_main(dialog_refs),
            }
            if os.environ.get("DIAGIMP_VIPS_DROP") == "1":
                # What libvips's operation cache held: emptied, trimmed.
                def drop():
                    import pyvips

                    from swiftcut.shared.util import memory

                    stats = {
                        "ops": pyvips.cache_get_size(),
                        "max_mem_mb": pyvips.cache_get_max_mem() / 2**20,
                    }
                    pyvips.cache_set_max(0)
                    pyvips.cache_set_max(100)
                    memory.trim_allocator(wait=True)
                    return stats

                new["vips_before"] = on_main(drop)
                new["after_vips_drop"] = memattr.brief(
                    on_main(memattr.snapshot)
                )
            result["news"].append(new)
            if os.environ.get("DIAGIMP_MEMRAY"):
                # memray (a pip --target directory) from the first New to
                # the second: what the rounds between kept, native too.
                sys.path.insert(0, os.environ["DIAGIMP_MEMRAY"])
                import memray

                if not _tracker:
                    path = Path(os.environ["PERF_OUT"]).with_suffix(".memray")
                    path.unlink(missing_ok=True)
                    _tracker.append(memray.Tracker(path, native_traces=True))
                    _tracker[0].__enter__()
                elif _tracker[0] is not None:
                    _tracker[0].__exit__(None, None, None)
                    _tracker[0] = None
            d = new["diff"]
            print(
                "[diagimp] NEW",
                json.dumps(
                    {
                        "round": i,
                        **new["brief"],
                        "held": new["held"],
                        "live": new["live"],
                        "regions": d["regions"],
                        "pymalloc": d["pymalloc"],
                        "glibc": d["glibc"],
                        "threads_new": len(d["threads_new"]),
                        "modules_new": d["modules_new"],
                        "dialog_refs": new["dialog_refs"],
                    }
                ),
                flush=True,
            )
            print(
                "[diagimp]   types",
                json.dumps(d["types_grew"][:15]),
                flush=True,
            )
        save()
    save()


uiperf.run(main)
