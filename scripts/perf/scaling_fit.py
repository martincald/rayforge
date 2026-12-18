"""Fits time ~ c * N^k per action and ranks the actions.

    python scripts/perf/scaling_fit.py [docs/perf/many-shapes-baseline.json]
    python scripts/perf/scaling_fit.py --markdown > tables.md

Reads the JSON scripts/perf/scaling.py writes. For each action it takes
one cost, in ms (COST below: the action's time until the editor was
quiet, or for the frame-driven gestures the p95 frame time) and fits
log(cost) = log(c) + k log(N) by least squares over the N that
completed, twice: k over every N, and k_tail over N >= 1000, where the
fixed floors (the debounce, the settle polling) stop hiding growth.

The longest main-thread stall is fitted the same way.

An action is a TARGET when
  - its k_tail is above 1.25 and it costs more than 50 ms at the
    largest N it completed at or above 1000, or
  - its longest stall at N = 1000 is over 100 ms (250 ms at 3000), or
  - a frame-driven gesture's p95 frame time at 3000 is over 1.5x its
    value at 100.
"""

import json
import math
import sys
from pathlib import Path

DEFAULT_JSON = (
    Path(__file__).resolve().parent.parent.parent
    / "docs"
    / "perf"
    / "many-shapes-baseline.json"
)
#: The cost, in ms, of each action; the field of its record.
COST = {
    "import": "settled_ms",
    "idle_cpu": "cpu_pct",
    "select_all": "settled_ms",
    "drag_all": "frame_ms_p95",
    "nudge": "settled_ms",
    "pan_selected": "frame_ms_p95",
    "pan": "frame_ms_p95",
    "zoom": "frame_ms_p95",
    "rubber_band": "frame_ms_p95",
    "layer_step_change": "settled_ms",
    "layer_hide": "settled_ms",
    "layer_show": "settled_ms",
    "job_ready_recalculate": "job_ready_ms",
    "job_ready_after_edit": "job_ready_ms",
    "ruida_encode": "encode_ms",
    "preview_ready": "preview_ready_ms",
    "group_all": "settled_ms",
    "ungroup_all": "settled_ms",
    "copy_100": "call_ms",
    "paste_100": "settled_ms",
    "array_5x5": "settled_ms",
    "delete_all": "settled_ms",
    "undo_delete": "settled_ms",
    "redo_delete": "settled_ms",
    "save_ryp": "settled_ms",
    "load_ryp": "settled_ms",
    "auto_layout": "settled_ms",
}
GESTURES = ("drag_all", "pan_selected", "pan", "zoom", "rubber_band")
#: ms values below this are clamped before the log.
FLOOR = 0.5
K_TARGET = 1.25
MIN_COST_MS = 50.0
STALL_LIMIT_MS = {1000: 100.0, 3000: 250.0}
FRAME_RATIO = 1.5


def fit_exponent(points):
    """(k, c) of y = c * N^k over [(N, y)], None under two points."""
    pts = [(math.log(n), math.log(max(y, FLOOR))) for n, y in points]
    if len({x for x, _ in pts}) < 2:
        return None
    mx = sum(x for x, _ in pts) / len(pts)
    my = sum(y for _, y in pts) / len(pts)
    sxx = sum((x - mx) ** 2 for x, _ in pts)
    k = sum((x - mx) * (y - my) for x, y in pts) / sxx
    return k, math.exp(my - k * mx)


def values(data, action, field):
    """{N: value} of an action's field over the N that completed it."""
    out = {}
    for n, entry in data["by_n"].items():
        rec = entry["actions"].get(action, {})
        value = rec.get(field)
        if (
            isinstance(value, (int, float))
            and not rec.get("missing")
            and "error" not in rec
        ):
            out[int(n)] = float(value)
    return dict(sorted(out.items()))


def analyse(data):
    """Per action: its series, exponents and target reasons."""
    rows = []
    for action, field in COST.items():
        cost = values(data, action, field)
        stall = values(data, action, "stall_ms")
        rss = values(data, action, "rss_peak_mb")
        both = fit_exponent(list(cost.items()))
        tail = fit_exponent([(n, v) for n, v in cost.items() if n >= 1000])
        stall_k = fit_exponent([(n, v) for n, v in stall.items() if n >= 300])
        reasons = []
        big = [n for n in cost if n >= 1000]
        if (
            tail
            and tail[0] > K_TARGET
            and big
            and cost[max(big)] > MIN_COST_MS
        ):
            reasons.append(
                f"k_tail {tail[0]:.2f} and {cost[max(big)]:.0f} ms at "
                f"N={max(big)}"
            )
        for n, limit in STALL_LIMIT_MS.items():
            if stall.get(n, 0.0) > limit:
                reasons.append(f"stall {stall[n]:.0f} ms at N={n}")
        if (
            action in GESTURES
            and 100 in cost
            and 3000 in cost
            and cost[3000] > FRAME_RATIO * max(cost[100], FLOOR)
        ):
            reasons.append(
                f"frame p95 {cost[3000]:.1f} ms at 3000 vs "
                f"{cost[100]:.1f} at 100"
            )
        rows.append(
            {
                "action": action,
                "field": field,
                "cost": cost,
                "stall": stall,
                "rss": rss,
                "k": both[0] if both else None,
                "k_tail": tail[0] if tail else None,
                "stall_k": stall_k[0] if stall_k else None,
                "targets": reasons,
            }
        )
    return rows


def _f(v, fmt="{:.0f}"):
    return "-" if v is None else fmt.format(v)


def _series(series, sizes, fmt="{:.0f}"):
    return " | ".join(_f(series.get(n), fmt) for n in sizes)


def markdown(data):
    sizes = sorted(int(n) for n in data["by_n"])
    rows = analyse(data)
    head = " | ".join(f"N={n}" for n in sizes)
    sep = "|".join(["---"] * (len(sizes) + 4))
    out = []

    def table(title, key, fmt):
        out.append(f"### {title}\n")
        out.append(f"| action (field) | {head} | k | k_tail |")
        out.append(f"|{sep}|")
        for r in rows:
            series = r[key]
            if not series:
                continue
            label = f"{r['action']} ({r['field'] if key == 'cost' else key})"
            k = r["k"] if key == "cost" else r["stall_k"]
            kt = r["k_tail"] if key == "cost" else None
            out.append(
                f"| {label} | {_series(series, sizes, fmt)} | "
                f"{_f(k, '{:.2f}')} | {_f(kt, '{:.2f}')} |"
            )
        out.append("")

    table("Cost per action (ms; idle_cpu in %)", "cost", "{:.0f}")
    table("Longest main-thread stall (ms)", "stall", "{:.0f}")
    table("Peak RSS during the action (MB)", "rss", "{:.0f}")

    out.append("### Ranking by growth exponent (k_tail, N >= 1000)\n")
    out.append("| rank | action | k_tail | k | ms @1000 | ms @3000 |")
    out.append("|---|---|---|---|---|---|")
    ranked = sorted(
        (r for r in rows if r["k_tail"] is not None),
        key=lambda r: -r["k_tail"],
    )
    for i, r in enumerate(ranked, 1):
        out.append(
            f"| {i} | {r['action']} | {r['k_tail']:.2f} | "
            f"{_f(r['k'], '{:.2f}')} | {_f(r['cost'].get(1000))} | "
            f"{_f(r['cost'].get(3000))} |"
        )
    out.append("")
    for n in (1000, 3000):
        out.append(f"### Ranking by absolute cost at N={n}\n")
        out.append("| rank | action | cost ms | stall ms | k_tail |")
        out.append("|---|---|---|---|---|")
        have = [
            r for r in rows if n in r["cost"] and r["action"] != "idle_cpu"
        ]
        for i, r in enumerate(sorted(have, key=lambda r: -r["cost"][n]), 1):
            out.append(
                f"| {i} | {r['action']} | {r['cost'][n]:.0f} | "
                f"{_f(r['stall'].get(n))} | {_f(r['k_tail'], '{:.2f}')} |"
            )
        out.append("")
    out.append("### Targets\n")
    targets = [r for r in rows if r["targets"]]
    if not targets:
        out.append("None.")
    for r in targets:
        out.append(f"- **{r['action']}**: " + "; ".join(r["targets"]))
    out.append("")
    linear = [
        r
        for r in rows
        if r["k_tail"] is not None
        and r["k_tail"] <= K_TARGET
        and not r["targets"]
    ]
    out.append(
        "Actions without a target: "
        + (", ".join(r["action"] for r in linear) or "none")
        + "\n"
    )
    return "\n".join(out)


def main(argv):
    args = [a for a in argv[1:] if not a.startswith("--")]
    path = Path(args[0]) if args else DEFAULT_JSON
    data = json.loads(path.read_text(encoding="utf-8"))
    print(markdown(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
