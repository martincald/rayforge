"""Who refers to an object: its Python referrers, two levels up."""

import gc
import sys


def _label(holder, held):
    name = type(holder).__name__
    if isinstance(holder, dict):
        for k, v in holder.items():
            if v is held:
                owners = [
                    type(o).__name__
                    for o in gc.get_referrers(holder)
                    if getattr(o, "__dict__", None) is holder
                ]
                return f"dict[{k!r}] of {owners or '?'}"
        return "dict"
    if isinstance(holder, (list, tuple, set)):
        return f"{name}(len={len(holder)})"
    if name == "cell":
        return "cell"
    if name == "function":
        return f"function {holder.__qualname__}"
    if name == "method":
        return f"method {holder.__qualname__}"
    return name


def describe(obj, depth=2, limit=12):
    """Referrers of obj (frames left out), and theirs, as labels."""
    here = sys._getframe()
    out = []
    for r in gc.get_referrers(obj):
        if r is here or type(r).__name__ == "frame":
            continue
        entry = {"ref": _label(r, obj)}
        if depth > 1 and not isinstance(r, type):
            entry["up"] = [e["ref"] for e in describe(r, depth - 1, limit)][
                :limit
            ]
        out.append(entry)
        if len(out) >= limit:
            break
    return out
