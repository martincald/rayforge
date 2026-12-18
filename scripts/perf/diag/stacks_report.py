"""Reads $DIR/prof-nN/*.stacks.json (ui_diag_t2.py, DIAG_MODE=prof) and
prints, per action, the share of main-thread samples inside each
function of interest (inclusive) and the top frames of the busiest
non-idle samples. Usage: stacks_report.py DIR N [func-substring ...]"""
import json, sys
from collections import Counter
from pathlib import Path

d, n = Path(sys.argv[1]), sys.argv[2]
extra = sys.argv[3:]
INTEREST = [
    "do_snapshot", "draw_frame", "on_workpiece_artifact_ready", "_on_wp_output",
    "_on_render_complete", "when_done_callback", "_rebuild_workpiece_list",
    "sync_with_model", "update_from_doc", "on_doc_changed", "GroupsColumn",
    "groups_column.py", "_recalculate_natural_size", "update_row_selection",
    "_reattach", "layer_column.py", "workpiece_row.py", "ItemGroups",
    "intent_controller.py", "tasker", "execute", "_on_history_changed",
    "mark_dirty", "queue_draw", "workpiece.py", "element.py", "layers_tab",
    *extra,
]
for f in sorted(d.glob(f"prof-n{n}/*.stacks.json")):
    data = json.loads(f.read_text())
    total = data["samples"]
    inc = Counter()
    leaf = Counter()
    for st, c in data["stacks"].items():
        frames = st.split(";")
        seen = set()
        for fr in frames:
            for key in INTEREST:
                if key in fr and (fr, key) not in seen:
                    seen.add((fr, key))
                    inc[fr] += c
        leaf[frames[-1]] += c
    print(f"== {f.name.split('.')[0]} N={n}: {total} samples (~{total*0.003*1.0:.1f}s at 3 ms nominal)")
    for fr, c in inc.most_common(22):
        print(f"   {100*c/total:5.1f}%  {fr}")
    print("   -- leaves")
    for fr, c in leaf.most_common(6):
        print(f"   {100*c/total:5.1f}%  {fr}")
