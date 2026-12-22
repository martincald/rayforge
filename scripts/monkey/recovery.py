#!/usr/bin/env python3
"""Kills the app in the middle of work, again and again, and looks at
what crash recovery gives back.

    export PIXI_NO_TELEMETRY=1
    pixi run python scripts/monkey/recovery.py --seed 1 --kills 6

The monkey (scripts/monkey/run) never reaches crash recovery: app.py
skips it for scripted runs. Here one script is both sides. As a uiscript
it turns recovery on (snapshots after 2 s instead of 60), answers the
offer to restore, then edits at random and notes a digest of every state
of the document. The runner kills it (SIGKILL) at a random moment,
starts it again on the same configuration, and compares.

A finding is any of:
* nothing offered although work was unsaved for longer than --grace;
* something offered although everything was saved, or after a clean quit;
* a restored document that is none of the states the last session had,
  or one older than --grace seconds of work;
* a restored document marked as saved;
* a bad line in the app's output (as scripts/monkey/run finds them).

Everything of a run is in --out: <n>.log, states.jsonl, result.json and
docs/, every state of the document by its digest.
Same seed, same edits; when the kill lands differs a little.
"""

import argparse
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import random
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
INTERVAL_S = 2.0
TICK_S = 1

# ---------------------------------------------------------------- in the app


def digest(data) -> str:
    """Of the document's dict, without where a geometry's pen last was:
    that is worked out again on loading and draws nothing."""

    def strip(value):
        if isinstance(value, dict):
            return {
                k: strip(v) for k, v in value.items() if k != "last_move_to"
            }
        if isinstance(value, list):
            return [strip(v) for v in value]
        return value

    text = json.dumps(strip(json.loads(json.dumps(data))), sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def app_side():
    sys.path[:0] = [str(HERE), str(HERE.parent / "perf")]
    import mimetypes

    import pool
    from uiperf import app, on_main, win

    from swiftcut.context import get_context
    from swiftcut.core.doc import Doc
    from swiftcut.core.layer import Layer
    from swiftcut.core.step_registry import step_registry
    from swiftcut.core.undo.list_cmd import ListItemCommand
    from swiftcut.core.vectorization_spec import PassthroughSpec, TraceSpec
    from swiftcut.doceditor import recovery

    out = Path(os.environ["RECOVERY_OUT"])
    session = int(os.environ["RECOVERY_SESSION"])
    quit_at = float(os.environ.get("RECOVERY_QUIT_AFTER") or 0)
    r = random.Random(f"{os.environ['RECOVERY_SEED']}:{session}")
    editor = win.doc_editor
    log = open(  # noqa: SIM115 - open until the kill
        out / "states.jsonl", "a", encoding="utf-8", buffering=1
    )

    docs = out / "docs"
    docs.mkdir(exist_ok=True)

    def note(what, **more):
        doc = editor.doc.to_dict()
        kept = docs / f"{digest(doc)}.json"
        if not kept.exists():
            kept.write_text(json.dumps(doc))
        entry = {
            "session": session,
            "t": time.time(),
            "what": what,
            "digest": digest(doc),
            "saved": editor.is_saved,
            **more,
        }
        log.write(json.dumps(entry) + "\n")
        return doc

    def changed(sender=None, **kwargs):
        note("changed")

    def follow(sender=None, **kwargs):
        # An import lands on its own, between two actions: every state
        # is noted where the autosaver sees it change.
        editor.history_manager.changed.connect(changed)

    def start():
        follow()
        editor.document_changed.connect(follow)
        recovery.TICK_S = TICK_S
        app._start_recovery()
        app.autosaver._interval = INTERVAL_S
        return app._recovery_candidate is not None

    project = out / "project.ryp"

    def offer():
        # At times a project is still opening when the offer comes up.
        if project.exists() and r.random() < 0.4:
            win.load_project(project)
        app._offer_recovery()

    offered = on_main(start)
    on_main(lambda: note("start", offered=offered, pid=os.getpid()))
    if offered:
        on_main(offer)
        answer = "restore" if r.random() < 0.85 else "discard"

        def reply():
            dialog = win.get_visible_dialog()
            if dialog is None or not hasattr(dialog, "has_response"):
                return False
            if not dialog.has_response("restore"):
                return False
            dialog.emit("response", answer)
            dialog.force_close()
            return True

        deadline = time.monotonic() + 15
        while not on_main(reply) and time.monotonic() < deadline:
            time.sleep(0.1)
        if answer == "restore":
            # Restored at once, or once the project is in.
            while time.monotonic() < deadline and on_main(
                lambda: (
                    editor.file.loading
                    or not app.recovery.snapshot_path.exists()
                )
            ):
                time.sleep(0.1)
        on_main(note, f"answered {answer}")

    files = pool.make_pool(out / "files")

    def shapes():
        return list(editor.doc.all_workpieces)

    def some():
        items = shapes()
        return r.sample(items, min(len(items), r.randint(1, 4)))

    def add():
        f = r.choice(files)
        bitmap = f.suffix == ".png"
        spec = TraceSpec() if bitmap else PassthroughSpec()
        editor.file.load_file_from_path(
            f, mimetypes.guess_type(f)[0], spec, None, r.random() < 0.5
        )

    def step():
        layer = r.choice(editor.doc.layers)
        kind = r.choice(("ContourStep", "EngraveStep"))
        new = step_registry.get(kind).create(get_context(), name=kind)
        new.set_power(round(r.uniform(0.1, 1), 3))
        editor.history_manager.execute(
            ListItemCommand(
                owner_obj=layer.workflow,
                item=new,
                undo_command="remove_step",
                redo_command="add_step",
                name="Add step",
            )
        )

    def move():
        editor.transform.nudge_items(some(), r.uniform(-9, 9), 1.0)

    def resize():
        editor.transform.set_size(some(), r.uniform(5, 90), r.uniform(5, 90))

    def turn():
        editor.transform.set_angle(some(), r.uniform(-180, 180))

    def group():
        items = some()
        if len(items) > 1:
            editor.group.group_items(items)

    def layer():
        editor.layer.add_layer_and_set_active(
            Layer(f"layer {r.randint(1, 99)}")
        )

    def save():
        editor.file.save_project_to_path(project)

    actions = [
        (5, add), (3, step), (6, move), (4, resize), (4, turn),
        (2, group), (1, layer), (2, save), (4, lambda: editor.history_manager.undo()),
        (3, lambda: editor.history_manager.redo()),
        (2, lambda: editor.edit.remove_items(some())),
    ]  # fmt: skip
    begun = time.monotonic()

    def one():
        act = r.choices([a for _, a in actions], [w for w, _ in actions])[0]
        try:
            act()
        finally:
            note(getattr(act, "__name__", "?"))

    while not quit_at or time.monotonic() - begun < quit_at:
        if len(on_main(shapes)) > 60:
            on_main(lambda: editor.edit.remove_items(shapes()[20:]))
        try:
            on_main(one)
        except Exception as e:
            print(f"Unhandled exception in a recovery action: {e!r}")
            raise
        time.sleep(r.choice((0.01, 0.05, 0.2, 0.5)))
        # Now and then the student stops to think.
        if r.random() < 0.08:
            time.sleep(r.uniform(1, 4))
    # Read back as the restore reads it, so a loss there shows here.
    doc = on_main(note, "quit")
    again = Doc.from_dict(json.loads(json.dumps(doc))).to_dict()
    if digest(again) != digest(doc):
        print("[recovery] a document is not the same after save and load")
        (out / "before.json").write_text(json.dumps(doc))
        (out / "after.json").write_text(json.dumps(again))
    on_main(app.quit)


# --------------------------------------------------------------- the runner


def _monkey_runner():
    loader = importlib.machinery.SourceFileLoader(
        "monkey_run", str(HERE / "run")
    )
    spec = importlib.util.spec_from_loader("monkey_run", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def launch(args, out, config, session, quit_after=None):
    scratch = out / "scratch"
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT),
        "PERF_GUARD_PORT": str(52600 + args.seed % 300),
        "XDG_CONFIG_HOME": str(scratch / "xdg-config"),
        "XDG_DATA_HOME": str(scratch / "xdg-data"),
        "XDG_STATE_HOME": str(scratch / "xdg-state"),
        "XDG_CACHE_HOME": str(scratch / "xdg-cache"),
        "DBUS_SESSION_BUS_ADDRESS": "disabled:",
        "PYTHONFAULTHANDLER": "1",
        "PYTHONUNBUFFERED": "1",
        "SWIFTCUT_DEBUG_THREADS": "1",
        "RECOVERY_OUT": str(out),
        "RECOVERY_SEED": str(args.seed),
        "RECOVERY_SESSION": str(session),
        "RECOVERY_QUIT_AFTER": str(quit_after or ""),
    }
    with open(out / f"{session}.log", "wb") as log:
        return subprocess.Popen(
            [
                str(ROOT / "scripts" / "with_xvfb.sh"),
                sys.executable,
                str(ROOT / "scripts" / "perf" / "launch.py"),
                "--config",
                str(config),
                "--uiscript",
                str(Path(__file__).resolve()),
            ],
            cwd=ROOT,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )


def states(out, session):
    path = out / "states.jsonl"
    lines = path.read_text().splitlines() if path.exists() else []
    entries = []
    for line in lines:
        # A kill can leave half a line, with the next session's behind it.
        with contextlib.suppress(json.JSONDecodeError):
            entries.append(json.loads(line))
    return [e for e in entries if e["session"] == session]


def check(before, after, killed_at, grace, clean):
    """What is wrong with what session `after` got of `before`."""
    if not after:
        return ["the app did not come up after the kill"]
    offered = after[0]["offered"]
    if clean:
        return ["an offer after a clean quit"] if offered else []
    unsaved_since = None
    for e in before:
        if e["saved"]:
            unsaved_since = None
        elif unsaved_since is None:
            unsaved_since = e["t"]
    waited = killed_at - unsaved_since if unsaved_since else 0.0
    if not offered:
        return (
            [f"nothing offered after {waited:.1f} s of unsaved work"]
            if waited > grace
            else []
        )
    if unsaved_since is None:
        return ["an offer although everything was saved"]
    restored = [e for e in after if e["what"] == "answered restore"]
    if not restored:
        return []
    got, problems = restored[0], []
    if got["saved"]:
        problems.append("the restored document counts as saved")
    ends = [e["t"] for e in before[1:]] + [killed_at]
    ages = [
        killed_at - end
        for e, end in zip(before, ends)
        if e["digest"] == got["digest"] and not e["saved"]
    ]
    if not ages:
        problems.append(
            "the restored document is no state of the session: "
            f"docs/{got['digest']}.json"
        )
    elif min(ages) > grace:
        problems.append(f"the restored document is {min(ages):.1f} s old")
    return problems


def run(args):
    monkey = _monkey_runner()
    out = Path(args.out) / f"recovery{args.seed}-{time.strftime('%H%M%S')}"
    out.mkdir(parents=True)
    config = monkey.fresh_config(out / "scratch", None)
    r = random.Random(args.seed)
    findings, killed_at, clean = [], 0.0, False
    for session in range(args.kills + 2):
        last = session == args.kills
        process = launch(args, out, config, session, 6 if last else None)
        deadline = time.monotonic() + 60
        while not states(out, session) and time.monotonic() < deadline:
            time.sleep(0.1)
        if last or session > args.kills:
            wait = 3 if session > args.kills else 60
        else:
            wait = r.uniform(3, args.longest)
        now = states(out, session)
        if not now:
            os.killpg(process.pid, signal.SIGTERM)
            raise SystemExit(f"nothing happened: see {out}/{session}.log")
        try:
            process.wait(wait)
        except subprocess.TimeoutExpired:
            pass
        ended = process.poll()
        if now and ended is None:
            os.kill(now[0]["pid"], signal.SIGKILL)
        moment = time.time()
        try:
            process.wait(20)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            findings.append({"session": session, "problem": "did not end"})
        if ended not in (None, 0) or (last and ended is None):
            problem = f"the app ended with {ended}"
            findings.append({"session": session, "problem": problem})
        if session:
            problems = check(
                states(out, session - 1),
                states(out, session),
                killed_at,
                args.grace,
                clean,
            )
            findings += [{"session": session, "problem": p} for p in problems]
        text = (out / f"{session}.log").read_text("utf-8", "replace")
        for f in monkey.scan_log(text):
            findings.append({"session": session, "problem": f["text"][:1500]})
        if "[recovery] a document" in text:
            problem = "a document is not the same after save and load"
            findings.append({"session": session, "problem": problem})
        killed_at, clean = moment, last and ended == 0
    offers = sum(
        bool(e.get("offered"))
        for s in range(args.kills + 2)
        for e in states(out, s)
    )
    result = {
        "seed": args.seed,
        "kills": args.kills,
        "offers": offers,
        "findings": findings,
        "out": str(out),
    }
    (out / "result.json").write_text(json.dumps(result, indent=1))
    print(json.dumps(result, indent=1))
    return 1 if findings else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--kills", type=int, default=6)
    ap.add_argument("--longest", type=float, default=14, help="s to a kill")
    ap.add_argument("--grace", type=float, default=8, help="s of work lost")
    ap.add_argument("--out", default="/tmp/monkey")
    return run(ap.parse_args())


if __name__ == "__main__":
    sys.exit(main())
elif __name__ == "__uiscript__":
    app_side()
