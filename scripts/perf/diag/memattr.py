"""Where the app's resident memory is, by owner (Linux, glibc).

snapshot() reads, in the app's process:
    status    VmRSS / RssAnon / RssFile / RssShmem (MB)
    regions   resident anonymous memory by kind of mapping (MB):
              brk        glibc's main arena ([heap])
              arenas64   glibc's thread arenas (64 MiB-aligned heaps)
              mimalloc   mappings at mimalloc's hinted addresses (2 to
                         64 TiB): raygeo's allocator (and CPython's
                         with PYTHONMALLOC=mimalloc)
              stack      thread stacks (8 MiB mappings after a guard)
              other      the rest: pymalloc's arenas, glibc's mmapped
                         chunks (large blocks), GTK / cairo mappings
    files     resident file-backed memory by path (MB)
    pymalloc  sys._debugmallocstats: arenas, bytes in allocated
              blocks, unused pools (MB)
    glibc     mallinfo2 in use and free, and malloc_info's per-arena
              system / free totals (MB)
    modules   the names in sys.modules
    types     live gc-tracked objects by type name
    threads   Python thread names and the native thread count

diff(before, after) is what changed: the numbers' deltas, the modules
and files new since before, the types that grew most.
"""

import ctypes
import gc
import os
import re
import sys
import tempfile
import threading
from collections import Counter
from pathlib import Path

MB = 1024 * 1024
_HEAP64 = 64 * MB
_MI_LO, _MI_HI = 2 << 40, 64 << 40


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


def status():
    out = {}
    with open("/proc/self/status", encoding="ascii") as fh:
        for line in fh:
            key = line.split(":", 1)[0]
            if key in ("VmRSS", "VmHWM", "RssAnon", "RssFile", "RssShmem"):
                out[key] = round(int(line.split()[1]) / 1024, 1)
    return out


def vmas():
    """Every mapping: (start, end, perms, name, rss_kb, anon_kb)."""
    rows = []
    cur = None
    with open("/proc/self/smaps", encoding="ascii", errors="replace") as fh:
        for line in fh:
            parts = line.split()
            if not parts:
                continue
            head = parts[0]
            if "-" in head and ":" not in head and len(parts) >= 5:
                lo, hi = (int(x, 16) for x in head.split("-"))
                name = " ".join(parts[5:]) if len(parts) > 5 else ""
                cur = [lo, hi, parts[1], name, 0, 0]
                rows.append(cur)
            elif head == "Rss:" and cur is not None:
                cur[4] = int(parts[1])
            elif head == "Anonymous:" and cur is not None:
                cur[5] = int(parts[1])
    return rows


def regions(rows):
    """Resident anonymous memory (MB) by kind of mapping."""
    out = Counter()
    files = Counter()
    by_start = {r[0]: r for r in rows}
    prev_end = None
    prev_perm = None
    for lo, hi, perm, name, rss, anon in rows:
        if name.startswith("/"):
            files[name] += rss
            out["file_anon"] += anon
        elif name == "[heap]":
            out["brk"] += rss
        elif name.startswith("["):
            out["named"] += rss
        elif _MI_LO <= lo < _MI_HI:
            out["mimalloc"] += rss
        elif (
            lo % _HEAP64 == 0
            and perm == "rw-p"
            and (
                hi - lo == _HEAP64
                or (
                    hi in by_start
                    and by_start[hi][2] == "---p"
                    and (by_start[hi][1] - lo) == _HEAP64
                )
            )
        ):
            out["arenas64"] += rss
        elif (
            prev_end == lo
            and prev_perm == "---p"
            and perm == "rw-p"
            and 7 * MB <= hi - lo <= 9 * MB
        ):
            out["stack"] += rss
        else:
            out["other"] += rss
        prev_end, prev_perm = hi, perm
    reg = {k: round(v / 1024, 1) for k, v in sorted(out.items())}
    return reg, {k: round(v / 1024, 1) for k, v in files.items() if v}


def pymalloc():
    """pymalloc's own account (MB), from sys._debugmallocstats."""
    with tempfile.TemporaryFile(mode="w+") as tmp:
        saved = os.dup(2)
        try:
            sys.stderr.flush()
            os.dup2(tmp.fileno(), 2)
            sys._debugmallocstats()
        finally:
            os.dup2(saved, 2)
            os.close(saved)
        tmp.seek(0)
        text = tmp.read()
    out = {}
    for key, label in (
        ("arenas allocated current", "arenas"),
        ("bytes in allocated blocks", "allocated_mb"),
        ("bytes in available blocks", "available_mb"),
    ):
        m = re.search(rf"# {key}\s*=\s*([\d,]+)", text)
        if m:
            value = int(m.group(1).replace(",", ""))
            out[label] = value if label == "arenas" else round(value / MB, 1)
    m = re.search(r"(\d+) unused pools \* (\d+) bytes", text)
    if m:
        out["unused_pools_mb"] = round(
            int(m.group(1)) * int(m.group(2)) / MB, 1
        )
    m = re.search(r"Allocated Bytes: (\d+)", text)
    if m:  # PYTHONMALLOC=mimalloc
        out["mimalloc_allocated_mb"] = round(int(m.group(1)) / MB, 1)
        m = re.search(r"Bytes Committed: (\d+)", text)
        out["mimalloc_committed_mb"] = round(int(m.group(1)) / MB, 1)
    if "arenas" in out:
        out["arena_mb"] = out["arenas"]  # 1 MiB arenas
    return out


def glibc():
    """glibc malloc's account (MB): in use, free, per-arena totals."""
    if LIBC is None or not hasattr(LIBC, "mallinfo2"):
        return {}
    LIBC.mallinfo2.restype = _Mallinfo2
    mi = LIBC.mallinfo2()
    out = {
        "in_use_mb": round(mi.uordblks / MB, 1),
        "free_mb": round(mi.fordblks / MB, 1),
        "mmapped_mb": round(mi.hblkhd / MB, 1),
    }
    fd, path = tempfile.mkstemp(suffix=".xml")
    os.close(fd)
    try:
        LIBC.fopen.restype = ctypes.c_void_p
        LIBC.fopen.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        LIBC.fclose.argtypes = [ctypes.c_void_p]
        LIBC.malloc_info.argtypes = [ctypes.c_int, ctypes.c_void_p]
        fp = LIBC.fopen(path.encode(), b"w")
        LIBC.malloc_info(0, fp)
        LIBC.fclose(fp)
        xml = Path(path).read_text()
    finally:
        os.unlink(path)
    out["arenas"] = len(re.findall(r'<heap nr="', xml))
    tail = xml[xml.rfind("</heap>") :]
    for kind, size in re.findall(
        r'<(?:total|system) type="(\w+)"[^>]*size="(\d+)"', tail
    ):
        out[f"sys_{kind}_mb"] = round(int(size) / MB, 1)
    return out


def snapshot(types=True):
    rows = vmas()
    reg, files = regions(rows)
    snap = {
        "status": status(),
        "regions": reg,
        "files": files,
        "pymalloc": pymalloc(),
        "glibc": glibc(),
        "modules": sorted(sys.modules),
        "threads": sorted(t.name for t in threading.enumerate()),
        "native_threads": len(os.listdir("/proc/self/task")),
    }
    if types:
        snap["types"] = dict(
            Counter(type(o).__name__ for o in gc.get_objects())
        )
    return snap


def _delta(a, b):
    out = {}
    for key in sorted(set(a) | set(b)):
        va, vb = a.get(key, 0), b.get(key, 0)
        if isinstance(va, (int, float)) and isinstance(vb, (int, float)):
            d = round(vb - va, 1)
            if d:
                out[key] = d
    return out


def diff(before, after, top=30):
    out = {
        "status": _delta(before["status"], after["status"]),
        "regions": _delta(before["regions"], after["regions"]),
        "pymalloc": _delta(before["pymalloc"], after["pymalloc"]),
        "glibc": _delta(before["glibc"], after["glibc"]),
        "native_threads": after["native_threads"] - before["native_threads"],
    }
    files = _delta(before["files"], after["files"])
    out["files_total"] = round(sum(files.values()), 1)
    out["files_new"] = {
        k: v for k, v in files.items() if k not in before["files"]
    }
    out["files_top"] = sorted(files.items(), key=lambda kv: -kv[1])[:15]
    new_mods = sorted(set(after["modules"]) - set(before["modules"]))
    out["modules_new"] = len(new_mods)
    out["modules_new_roots"] = Counter(m.split(".")[0] for m in new_mods)
    out["threads_new"] = sorted(
        (Counter(after["threads"]) - Counter(before["threads"])).elements()
    )
    if "types" in before and "types" in after:
        grew = Counter(after["types"])
        grew.subtract(before["types"])
        out["types_grew"] = [kv for kv in grew.most_common(top) if kv[1] > 0]
        out["objects"] = sum(after["types"].values()) - sum(
            before["types"].values()
        )
    return out


def app_holders(editor):
    """What the app's caches hold: the render budget, raygeo's cache."""
    from swiftcut.shared.util.render_budget import budget

    out = {
        "budget_mb": round(budget.total_bytes / MB, 1),
        "budget_entries": len(budget),
        "budget_stats": budget.stats(),
    }
    rg = getattr(editor.pipeline, "_raygeo_pipeline", None)
    if rg is not None:
        used = rg.cache_used_bytes
        out["raygeo_cache_mb"] = round(
            (used() if callable(used) else used) / MB, 1
        )
    return out


def brief(snap):
    """The headline numbers of a snapshot, for a log line."""
    return {
        **snap["status"],
        **{f"r_{k}": v for k, v in snap["regions"].items()},
        "py_arenas": snap["pymalloc"].get("arenas"),
        "py_alloc": snap["pymalloc"].get("allocated_mb"),
        "g_inuse": snap["glibc"].get("in_use_mb"),
        "g_free": snap["glibc"].get("free_mb"),
        "g_arenas": snap["glibc"].get("arenas"),
        "files": round(sum(snap["files"].values()), 1),
        "modules": len(snap["modules"]),
        "threads": snap["native_threads"],
    }
