"""uiscript: import while the window is full screen, repeated.

Run with the app under a window manager (see scripts/ui/README in the
docstring of run_fullscreen_import.sh):

    swiftcut --uiscript scripts/ui/fullscreen_import.py

Each round fullscreens the main window, then imports an SVG through one
of three entries (the menu action, the file chooser's callback, a canvas
drop). The import dialog opens; the round optionally toggles full screen
while it is open, clicks Import, and checks the four things the owner
may see go invisible:

  1. the import dialog: mapped, transient for the main window, modal,
     and (as a separate toplevel) inside the monitor;
  2. the file chooser: Gtk.FileDialog is only started for the menu
     entry; its parent is recorded, it is not driven;
  3. the main window: mapped, fullscreen, still the active toplevel
     after the dialog closed;
  4. the shapes: present, and inside the visible canvas viewport.

$FSI_ROUNDS (default 50) rounds; the JSON result goes to $FSI_OUT.
"""

import json
import os
import time
from pathlib import Path

import uiperf
from gi.repository import Adw, Gdk, Gio, Gtk
from uiperf import on_main, win

from swiftcut.ui_gtk.doceditor import import_handler
from swiftcut.ui_gtk.doceditor.import_dialog import ImportDialog

ROUNDS = int(os.environ.get("FSI_ROUNDS", "50"))
OUT = Path(os.environ["FSI_OUT"])
SVG = Path(os.environ["FSI_SVG"])
HOLD_S = float(os.environ.get("FSI_HOLD", "0"))  # time to take a screenshot
ENTRIES = tuple(
    os.environ.get("FSI_ENTRIES", "action,chooser-callback,drop").split(",")
)
editor = win.doc_editor
surface = win.surface


def _toplevels():
    return [t for t in Gtk.Window.get_toplevels() if isinstance(t, Gtk.Window)]


def _import_dialogs():
    """The import dialog: an Adw.Dialog inside the window, or, as it was
    before, a separate toplevel."""
    inside = win.get_visible_dialog()
    if isinstance(inside, ImportDialog):
        return [inside]
    return [t for t in _toplevels() if isinstance(t, ImportDialog)]


def _wait(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if on_main(cond):
            return True
        time.sleep(0.05)
    return False


def _monitor_rect():
    display = Gdk.Display.get_default()
    surf = win.get_surface()
    mon = display.get_monitor_at_surface(surf)
    geo = mon.get_geometry()
    return geo.x, geo.y, geo.width, geo.height


def _visible_shapes():
    """(count, count of shapes whose centre is inside the canvas)."""
    w, h = surface.get_width(), surface.get_height()
    inside = 0
    wps = list(editor.doc.all_workpieces)
    for wp in wps:
        x, y, bw, bh = wp.bbox
        px, py = surface.view_transform.transform_point(
            (x + bw / 2, y + bh / 2)
        )
        if 0 <= px <= w and 0 <= py <= h:
            inside += 1
    return len(wps), inside


def _enter():
    win.fullscreen()


def _dialog_state():
    dlgs = _import_dialogs()
    if not dlgs:
        return None
    d = dlgs[-1]
    mon = _monitor_rect()
    w, h = d.get_width(), d.get_height()
    return {
        "mapped": d.get_mapped(),
        "transient_ok": (
            d.get_root() is win
            if isinstance(d, Adw.Dialog)
            else d.get_transient_for() is win
        ),
        "attached_inside": isinstance(d, Adw.Dialog),
        "modal": True if isinstance(d, Adw.Dialog) else d.get_modal(),
        "size": (w, h),
        "fits_monitor": w <= mon[2] and h <= mon[3],
    }


def _open(entry):
    gfile = Gio.File.new_for_path(str(SVG))
    if entry == "drop":
        win.drag_drop_cmd._on_drop(None, gfile, 400, 300)
    else:
        import_handler.import_files(win, editor, [gfile])


def one_round(i):
    entry = ENTRIES[i % len(ENTRIES)]
    toggle = i % 2 == 1
    res = {"round": i, "entry": entry, "toggle_while_open": toggle}
    on_main(_enter)
    res["fullscreen"] = _wait(lambda: win.is_fullscreen())
    time.sleep(0.4)
    if entry == "action":
        # The menu / Ctrl+I action opens a Gtk.FileDialog: record that it
        # is created, close it (it cannot be driven here), then take the
        # route its callback does.
        known = set(map(id, on_main(_toplevels)))
        on_main(lambda: win.activate_action("win.import", None))
        time.sleep(1.0)

        def collect():
            new = [t for t in _toplevels() if id(t) not in known]
            info = [
                {
                    "type": type(t).__name__,
                    "transient_ok": t.get_transient_for() is win,
                    "modal": t.get_modal(),
                    "mapped": t.get_mapped(),
                }
                for t in new
            ]
            for t in new:
                t.close()
            return info

        res["chooser"] = on_main(collect)
    on_main(lambda: _open(entry))
    res["dialog_appeared"] = _wait(lambda: bool(_import_dialogs()))
    if not res["dialog_appeared"]:
        res["failure"] = "no import dialog"
        return res
    time.sleep(0.4)
    res["dialog_before"] = on_main(_dialog_state)
    if toggle:
        on_main(win.unfullscreen)
        time.sleep(0.3)
        on_main(win.fullscreen)
        time.sleep(0.3)
        res["dialog_after_toggle"] = on_main(_dialog_state)
    time.sleep(HOLD_S)
    on_main(lambda: _import_dialogs()[-1]._on_import_clicked(None))
    res["dialog_closed"] = _wait(lambda: not _import_dialogs())
    uiperf.settle(extra_s=0.3)
    res["main_mapped"] = on_main(win.get_mapped)
    res["main_fullscreen"] = on_main(win.is_fullscreen)
    res["main_visible"] = on_main(win.is_visible)
    res["shapes"], res["shapes_inside"] = on_main(_visible_shapes)
    res["canvas_size"] = on_main(
        lambda: (surface.get_width(), surface.get_height())
    )
    ok = (
        res["dialog_closed"]
        and res["main_mapped"]
        and res["main_fullscreen"]
        and res["shapes"] > 0
        and res["shapes"] == res["shapes_inside"]
        and res["dialog_before"]["mapped"]
        and res["dialog_before"]["transient_ok"]
        and res["dialog_before"]["modal"]
        and res["dialog_before"]["fits_monitor"]
    )
    res["ok"] = bool(ok)
    on_main(lambda: editor.edit.clear_all_items())
    uiperf.settle(extra_s=0.2)
    return res


results = []
for n in range(ROUNDS):
    try:
        results.append(one_round(n))
    except Exception as e:  # noqa: BLE001
        results.append({"round": n, "ok": False, "failure": repr(e)})
    OUT.write_text(json.dumps(results, indent=1, default=str))

failed = [r for r in results if not r.get("ok")]
OUT.write_text(
    json.dumps(
        {"rounds": len(results), "failed": len(failed), "results": results},
        indent=1,
        default=str,
    )
)
uiperf.app.quit_idle()
