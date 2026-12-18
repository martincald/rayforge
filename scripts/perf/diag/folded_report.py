"""Reads the .folded files of ui_diag_t3.py (main-thread samples of
2 ms, busy only) and prints inclusive / self shares per function and
a bucket split.

    python folded_report.py FILE.folded [topN]
"""

import sys
from collections import defaultdict

BUCKETS = [
    ("pipeline: _reattach + signal fan-out", ("_reattach",)),
    ("pipeline: progress callbacks", ("_update_rebuild_progress",)),
    ("pipeline: _on_completed/_rebuild", ("_on_completed", "_rebuild:")),
    ("element creation", ("WorkPieceElement:__init__", "workpiece.py:__init__")),
    ("layer list rows", ("_rebuild_workpiece_list", "update_row_selection")),
    ("model add_child/recalc", ("add_child", "add_children", "_recalculate_natural_size")),
    ("doc load (from_dict)", ("from_dict",)),
    ("drawing/surface cairo", ("draw", "_draw_ops", "_rebuild_composited_surface", "render_to_surface")),
    ("task manager callbacks", ("_when_done", "when_done_callback", "_on_task_done")),
]


def load(path):
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            stack, _, n = line.rstrip("\n").rpartition(" ")
            rows.append((stack.split(";"), int(n)))
    return rows


def main():
    path = sys.argv[1]
    top = int(sys.argv[2]) if len(sys.argv) > 2 else 25
    rows = load(path)
    total = sum(n for _s, n in rows)
    incl, self_ = defaultdict(int), defaultdict(int)
    for stack, n in rows:
        seen = set()
        for fr in stack:
            key = ":".join(fr.split(":")[:2])
            if key not in seen:
                incl[key] += n
                seen.add(key)
        self_[":".join(stack[-1].split(":")[:2])] += n
    print(f"{path}: {total} busy samples = {total * 2 / 1000:.2f} s main-thread CPU")
    print("-- inclusive")
    for k, v in sorted(incl.items(), key=lambda kv: -kv[1])[:top]:
        print(f"{v * 2 / 1000:8.2f}s {100 * v / total:5.1f}%  {k}")
    print("-- self")
    for k, v in sorted(self_.items(), key=lambda kv: -kv[1])[:top]:
        print(f"{v * 2 / 1000:8.2f}s {100 * v / total:5.1f}%  {k}")
    print("-- by first matching bucket (outermost match wins)")
    b = defaultdict(int)
    for stack, n in rows:
        joined = ";".join(stack)
        for name, keys in BUCKETS:
            if any(f":{k}:" in joined or k in joined for k in keys):
                b[name] += n
                break
        else:
            b["other"] += n
    for k, v in sorted(b.items(), key=lambda kv: -kv[1]):
        print(f"{v * 2 / 1000:8.2f}s {100 * v / total:5.1f}%  {k}")


main()
