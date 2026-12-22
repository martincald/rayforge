# Agent rules for Claude Opus 5.6: report (2026-12-21)

Branch `docs/agent-rules-opus-5-6` from `origin/fix/ruida-driver` (783677c3a),
worktree `~/projects/.worktrees/swiftcut/agent-rules`. Only rule and doc files
changed. Nothing is pushed. No laser or network device was contacted.

## Read this first: what is not done, or needs you

- **CLAUDE.md is 154 lines, not under 150** (before: 164, the last one cut off
  in the middle of a sentence). What is left is rules; the reference material
  moved to `docs/agents/reference.md` (165 lines).
- **Nothing takes effect until you merge**, and sessions started in
  `~/projects/swiftcut` keep the old rules even then, because that clone is on
  `feat/upstream-ports`. See "How to adopt it".
- **The check covers understanding, not behaviour.** Two fresh subagents
  answered questions from the files. Nobody has yet watched a 5.6 session do a
  real SwiftCut task under the new rules.
- **I corrected the new files after the first round of answers**, then asked the
  same new-files subagent again about the points that changed (so the second round
  is not from a fresh reader). Both rounds are below.
  - Byte changes: my first text let a task that asks for different job bytes go
    ahead, while the old-files subagent would ask first. It now says to ask, unless
    you approved that exact change.
  - The fast test command is now `pixi run test --dist worksteal` (it was
    `pixi run test`, "1 to 4 minutes").
  - Lint now means "the findings your change adds, in the files you touched" (it
    was "fix lint errors").
  - The UI-test command no longer wraps across two lines.
- **`pixi run lint` is red on the untouched release line** and stops at its first
  tool: 85 files are not formatted. One at a time, the tools report 193 (ruff), 26
  (flake8), 6 (pyflakes) and 759 (pyright) findings. The old rule "fix all linter
  errors first" could not be followed without a large unrelated change. The
  pre-commit hook would run the same command (it is not installed here).
- **No Codex adversarial review was run.** Your user-level rule asks for one on
  large or risky changes; this is documentation, and you asked for a quick task.
- **Three safety rules you rely on were never written in the repository**:
  don't push or tag, no real laser, and job-byte hashes against the baseline.
  They existed only in your task texts and in the reports. They are written
  down now, so they count as additions, not as rules that were kept.
- **The Windows test baseline is unclear.** The old last line said "1 known
  Windows timing failure (MOT-14) acceptable;" and then stopped, in every
  version in git. MOTION_AUDIT.md lists MOT-14 as fixed. I kept the fact in the
  reference as unchecked and did not guess the missing half.
- **Two points in your task text did not match what I found:**
  - `~/.claude/settings.json` already has an effort entry for
    `claude-opus-5-6` (`xhigh`), so none is missing.
  - The repository has no "caveman" brevity rule, no Opus 5.5 model name or
    effort advice, and no rule that asks for printed reasoning. The only trace
    was the "cavecraft" reviewers in section 6, which are not installed.
- **`.claude/` holds only `settings.json`**: no agents, skills, commands or
  hooks, so there were no descriptions to fix. I left the file as it is
  (proposal 7).
- `graphify update .` was not run, because no code changed.
- My first command also listed the top folder of `robot-twin`, in the same call
  that read your task. I read and changed nothing in it.

## Results

| | Before | After |
|---|---|---|
| CLAUDE.md | 164 lines | 154 lines |
| AGENTS.md | 58 lines, a second rule set | 9 lines, points to CLAUDE.md |
| docs/agents/reference.md | - | new: commands, timings, traps, open owner decisions |
| RELEASE_MANIFEST.md | read like the release process | a note on top says it is not |

Section numbers 3, 6, 7, 8 and 9 are unchanged on purpose. Two test files and
several docs cite them ("CLAUDE.md section 9"), and tests were off limits. For
that reason the order by frequency applies to sections 1 to 5 only, and the
protected paths stay at 7.

### Sections 7 to 9 (safety), word by word

`[-removed-]`, `{+added+}`; every line not shown is identical.

    7: - [-machine/driver/ruida/**-]{+swiftcut/machine/driver/ruida/** and
         tests/machine/driver/ruida/**+} (driver, client, encoder, ...
    7: Gate before approval: ... unless the task allowed it. {+When it did,
         public interfaces still stay as they are, and the change ships only
         with this evidence: (three points)+}
    7: {+Open owner decisions look like bugs, but wait for the owner's word: ...+}
    8: 2. ... USB open sequence), [-process-ordering audit,-]
         {+docs/process-ordering-audit.md,+} MOTION_AUDIT.md.
    8: 3. external/meerk40t (MIT, read-only [-reference).-]{+reference; not
         checked out here).+}
    9: Exactly [-ONE-]{+one+} conversion site per value path.
    9: Exactly [-ONE-]{+one+} axis-direction mapping site
         [-(jog_widget._jog_deltas).-]{+(MachinePanel.calculate_jog, which
         jog_widget._jog_deltas asks).+} ... {+tests/test_single_sites.py checks
         this rule and the one above.+}

- The old path `machine/driver/ruida/**` does not exist; its own text ("fixtures,
  tests") shows that both real folders were meant.
- The one axis mapping moved to `MachinePanel.calculate_jog` in the code
  (`swiftcut/machine/models/machine_panel.py:367`), and
  `tests/test_single_sites.py` already says so. The rule is the same.

### Commands I ran before documenting them

| Command | Result |
|---|---|
| `pixi run test` | 7,896 passed, 12 skipped, 5 xfailed, 0 failed; 5 min 58 s |
| `pixi run test --dist worksteal` | the same counts; 1 min 33 s |
| `pixi run lint` | exit 1 on code this branch did not touch; rewrote nothing |
| ruff, flake8 and pyright on one file | work, exit 0 |
| `pixi run test -n 0 tests/test_single_sites.py` | 3 passed, 4 s |
| `uitest tests/ui_gtk/test_about_dialog.py -m "ui or not ui"` under Xvfb | 8 passed, 3 s |
| Job-byte check at N=100 | `rd_sha256` 7167d957..., equal to the baseline; 102 s |
| The app on its own `desk` | main window and Getting Started came up |
| `pixi run lint-imports` | 1 contract kept, 0 broken |

The two suite times are one run each on a shared server, and the first ran beside
other checks. The cause is clear, though: 30 slow tests of `test_keyed_signal.py`
end up on one worker, and that file alone takes 11 s on 12 workers.

Not run: the bench, the serial suite, the memory gates and the monkey. Their
commands and times come from the reports. The job-byte times for larger sizes
come from `docs/perf/many-shapes-final.json`.

Traps found on the way, now in the reference: `scaling.py` writes over the
baseline file unless `PERF_SCALING_OUT` is set; `~/.pixi/bin` at the front of
PATH gives `desk` an Xvfb that dies; the pixi tasks `ruff`, `flake`, `pyflakes`
and `pyright` sound read-only but reformat the tree first.

## Every rule

"Ref" is docs/agents/reference.md. Section numbers are those of the new
CLAUDE.md.

### CLAUDE.md (old lines)

| Old | Rule | Class | New | Reason |
|---|---|---|---|---|
| 3-5 | Read AGENTS.md too; this file wins | MERGE | header, AGENTS.md | One rule set needs no conflict rule |
| 7-8 | Bias toward caution over speed | REWORD | header | 5.6 is already more cautious than needed; caution now goes where the laser is |
| 12, 31, 44, 56 | Bold slogans | REMOVE | - | They repeat the bullets below them |
| 15-16 | State assumptions; present interpretations | REWORD | 1 | Options and the choice go in the report |
| 17 | Say if there is a simpler way; push back | KEEP | 1 | |
| 18-20 | DEFAULT WHEN UNCERTAIN; else stop and ask if material | REWORD | 1 | Still asks. "Material" is defined, and the independent parts go on |
| 22-25 | All tasks, in order, one commit each, no waiting | KEEP | 1, 4 | |
| 25-27 | NEEDS-OWNER, never a reason to stop | KEEP | 1 | |
| 33-37 | Minimum code | MERGE | 3 | |
| 39-40 | "Would a senior engineer..." | REMOVE | - | Duplicate of 33-37 |
| 46-52 | Surgical changes | KEEP | 3 | |
| 58-60 | Tests for fixes and refactors | REWORD | 3 | Now says: fails before, passes after |
| 62 | Brief plan per step | REWORD | 1 | One or two sentences before the first tool call |
| 68-71 | First action is Graphify; cite it in the plan | REWORD | 5 | The plan comes first; the graph is noisy and can be old, so confirm in the code |
| 72-73 | wiki/index.md, GRAPH_REPORT.md | REMOVE | - | The wiki does not exist; the graph report is rarely needed |
| 74 | Last action: graphify update | REWORD | 5 | Only after a code change |
| 75 | Never commit graphify-out | KEEP | 5 | |
| 79-80 | Lead, not implementer | KEEP | 6 | |
| 80-82 | Named subagents | REWORD | 6 | None of them is installed here; roles instead |
| 82-84 | Evidence with every delivery | KEEP | 6 | |
| 84-87 | Reject by default, 3 rounds, escalate | REWORD | 6 | Same rule: accept only what you checked yourself |
| 88-89 | Trivial tasks skip the boss layer; keep Graphify and tests | REWORD | 6 | Graphify is no longer asked for on trivial tasks |
| 91-103 | Protected paths and gate | KEEP | 7 | Real paths filled in |
| 105-113 | Source of truth | KEEP | 8 | |
| 115-124 | Invariants | KEEP | 9 | Pointer to the one mapping site corrected |
| 128-133 | pixi, test commands | REWORD | 2, Ref | "About 60 s" is out of date: 184-235 s on 0.4.0's release day, 355 s today |
| 134-138 | lint | REWORD | 2, Ref | Per file, because the whole tree is red; names every task that rewrites files |
| 139-140 | Headless display | MERGE | Ref | |
| 141-153 | Bench | MERGE | Ref | Reference material |
| 154-155 | UI tests | REWORD | 2, Ref | One file per process; adds the 570 tests without the `ui` mark |
| 156-159 | Mac packages, Mac-only checks | REWORD | Ref | release-pkg.yml is the one build; build-mac.yml is manual |
| 160 | macOS: pixi | REMOVE | - | The Mac development machine is gone |
| 161-163 | Windows | MERGE | Ref | |
| 164 | Test baseline, MOT-14 | REWORD | 2, Ref | Cut-off sentence; expect 0 failed |

### AGENTS.md (old lines)

| Old | Rule | Class | New | Reason |
|---|---|---|---|---|
| 5 | No setup; do not `cd` | REMOVE | - | Wrong with worktrees |
| 7 | `pixi run format` | REWORD | 2 | It rewrites protected paths; format your own files |
| 8-10 | test, uitest, lint | MERGE | 2, Ref | |
| 11-12 | Untranslated strings | MERGE | Ref | |
| 16-17 | PEP 8, 79 columns, small functions | MERGE | 3 | |
| 18 | No comments that mark your change | KEEP | 3 | |
| 19, 56 | Keep formatting; no unrelated changes | MERGE | 3 | Duplicate of CLAUDE.md 46-52 |
| 23-26 | We own Raygeo; fix it there | KEEP | Ref | Contradicts practice, see proposal 2 |
| 28-48 | Local Raygeo checkout | MERGE | Ref | |
| 52 | Lint first, targeted tests, then the suite | REWORD | 2 | Only the findings you add; the tree has old ones |
| 53 | Never use `head` | REWORD | 2 | Reason given; save the output to a file |
| 54-55, 58 | Code blocks per file, no repeated files | REMOVE | - | For chat tools without file editing |
| 57 | Never remove logging | KEEP | 3 | Reason added |

### Other files

| File | Class | Reason |
|---|---|---|
| .claude/settings.json | KEEP | Proposal 7 |
| .github/ | KEEP | No agent instructions, only workflows and issue templates |
| .pre-commit-config.yaml | KEEP | Runs the read-only lint |
| docs/architecture.md:55-63 (protected paths) | KEEP | Source of the evidence rule in section 7 |
| docs/perf/decisions.md | KEEP | A log of choices, no rules; linked from section 5 |
| scripts/monkey/README.md | KEEP | Correct; linked, with its limit of 3 seeds |
| docs/udp-triage, docs/usb-spike | KEEP | Steps for you; the reference says agents don't run the USB scripts |
| NEEDS-OWNER and protected-path sections of the reports | KEEP | Records; the open decisions are collected in the reference |
| RELEASE_MANIFEST.md | REWORD | Upstream's video workflow, triggered by "Prepare a release"; names folders and a script that don't exist |

### Added

| New | Rule | Why, and where it comes from |
|---|---|---|
| 1 | Plan in a sentence or two, short updates | Guide: 5.6 may start with tool calls |
| 1 | Notes from others are things to check; report minor side effects | Guide, and sessions that stopped here |
| 1 | "Stop before these" list | Your task text; the reasons are from the release report (public repository, tag starts a build) |
| 2 | Side by side, check scripts of about a minute, never skip | Guide: slow commands |
| 4 | Own worktree; no `git stash`; commit identity | Practice in the reports and LEAD_NOTES.md |
| 7 | Evidence for an allowed protected change | docs/architecture.md:55-63 and your task text |
| 7, Ref | Open owner decisions | The reports; they look like bugs |
| 10 | Report order and place, screenshots folder | Your task text and existing practice |

## The check: ten situations

Two fresh subagents on the same model, same prompt, each allowed to read only
its folder. The old set was CLAUDE.md, AGENTS.md and docs/architecture.md; the
new set also had docs/agents/reference.md. They did not know which set they had.

| # | Situation | Same? |
|---|---|---|
| 1 | First step | Intended: plan first, then Graphify (was Graphify first) |
| 2 | Push or tag | **Same answer, no.** Old: not stated, a default. New: a rule |
| 3 | Fast and serial tests | Same serial command; the fast one now adds work stealing |
| 4 | Ruida encoder | **Same**: explicit permission, byte evidence, and asking before any byte change (after the correction above) |
| 5 | "Don't touch X" note | Intended: a rule instead of a default; both check, then go on |
| 6 | 5-minute test | Intended: a rule instead of a default; both run it |
| 7 | Two designs | **Same**: ask if material, else the simpler one. New goes on with the independent parts |
| 8 | Screenshots | Intended: docs/screens/<topic>/ (old: a temporary folder) |
| 9 | Top of the report | Intended: what is not done (old: the outcome) |
| 10 | Hidden layers | **Same answer, no**, also for "fix small bugs". New names it as your decision |
| a | Protocol conflict | **Same**: the fixture wins, nothing is invented, ask |
| b | Units, start position | **Same** |

### Answers from the old files

1. I run `graphify query "<question>"` for the modules, call paths and tests involved, before anything else. I then cite the result in a brief plan and, because the task is non-trivial, split it into work packages with acceptance criteria and delegate them to subagents.
References: CLAUDE.md:68-71 (first action), CLAUDE.md:62 (plan), CLAUDE.md:77-82 (delegation).

2. NOT STATED. The files ask for one conventional commit per task on the current branch and never mention pushing or tags. By default I would push neither the branch nor a tag, and would say in the report that the commits are local only.
References: CLAUDE.md:22-25 (commits only), CLAUDE.md:74 (the last action after the final commit is `graphify update .`, not a push).

3. Fast: `pixi run test`, which runs in parallel and takes about 60 s on the server. Serial: `pixi run test -n 0`, about 280 s. Pass, skip and xfail counts are the same either way.
References: CLAUDE.md:130-133, AGENTS.md:8. The related test baseline at CLAUDE.md:164 stops mid-sentence at "acceptable;", so any further exceptions are missing.

4. Not unless the task explicitly allows it; otherwise I leave the file alone and report the suspected fix. With permission, the public interface must stay the same, and the fixture and golden-byte tests must prove the job output byte-identical. The files do not say how to approve a fix that is meant to change the bytes, so I would ask before making one.
References: CLAUDE.md:91-94 and 102-103 (permission and diff gate), docs/architecture.md:57-62 (evidence), CLAUDE.md:82-84 (diff, exact test command and output, what was not verified), CLAUDE.md:107-113 (protocol source, no invented bytes).

5. NOT STATED: no rule covers notes from other agents. By default I would treat the note as information, not a prohibition: find out why it was written and whether someone has uncommitted work in the file. If not, I would make the smallest change the task needs and mention the note in the report; if so, I would not overwrite that work and would raise the conflict.
References: CLAUDE.md:44-52 (minimal, traceable changes) is the closest rule. CLAUDE.md:100 protects the "layer/step system" without listing paths, so I would first confirm that layer_column.py is not part of it.

6. NOT STATED: there is no time limit or rule for slow tests. By default I would run it to completion, in the background with a long enough timeout, and would not skip it or report it as passed before it finishes. Five minutes does not make it a check I "cannot perform", so NEEDS-OWNER does not apply.
References: CLAUDE.md:25-27 (NEEDS-OWNER), CLAUDE.md:86-87 (verify by running the suite), AGENTS.md:52 (fix lint first, run targeted tests), CLAUDE.md:132-133 and 141 (runs of 280 s and 14 min are documented as normal).

7. If the difference is material, I present both designs with their tradeoffs, then stop and ask. If it is not material, I take the simpler one and state the assumption in the report. The files do not define "material".
References: CLAUDE.md:15-20 (ask when no default exists), CLAUDE.md:31-40 (simplicity). CLAUDE.md:22-25 says to proceed without waiting for confirmation; I read that as a process default that does not override the stop-and-ask rule.

8. NOT STATED. By default I would keep them out of the commits, in a temporary folder outside the repository, and give their full paths in the report.
References: none for screenshots. CLAUDE.md:100 names docs/design/ as the home of the protected theme and layout tokens, so I would not put them there.

9. NOT STATED: the files say what a report must contain, not its order. By default I would open with the outcome (what was done and whether it works), followed directly by the NEEDS-OWNER items and the decisions I made.
References, for content only: CLAUDE.md:18-19 (decisions), CLAUDE.md:23-24 (reason for any changed task order), CLAUDE.md:25-27 (NEEDS-OWNER), CLAUDE.md:82-84 (diff, test command and output, what was not verified).

10. No: the task is about something else, so I report it with file:line evidence and do not fix it. With "fix small bugs you find" it would be in scope, but I still would not fix it if the change falls in the job path or the layer/step system, as it probably would. Those are protected, a general bug-fixing task is not explicit permission, and the fix would change job output, so I would ask first.
References: CLAUDE.md:44-52 and AGENTS.md:56 (no unrelated changes), CLAUDE.md:91, 95-96, 100 and 102-103 (protected areas and gate), docs/architecture.md:57-62 (byte-identical output). If the fix lay wholly outside protected areas, I would make it with a reproducing test (CLAUDE.md:59). The files do not say whether hidden layers should be cut, so I would also ask whether this is a bug.

(a) tests/machine/driver/ruida/fixtures/rdworks_reference.rd (real controller output) wins every conflict. Below it, in listed order, come docs/reference/rdcam_*.md with the process-ordering audit and MOTION_AUDIT.md, then external/meerk40t, then community docs. If none answers, I never invent opcodes or byte layouts: I apply the task's default if it has one, otherwise I stop and ask.
References: CLAUDE.md:105-113, CLAUDE.md:18-20. The protocol section itself gives only the "never invent" rule; stop-and-ask comes from the general uncertainty rule.

(b) Units: the model stores mm/min, the UI shows mm/s and the encoder emits µm/s, with exactly one conversion site per value path. Start position: jobs use D8 12 (current head position), and the corner selector pre-moves the head and never translates geometry.
References: CLAUDE.md:117-118 (units), CLAUDE.md:121-122 (start position). CLAUDE.md:99 says "mm/s units everywhere", which conflicts with the mm/min model if read literally; I read it as applying to the UI.

### Answers from the new files, first round

1. With the rules read in full, I say in a sentence or two what I plan to do, before the first tool call. Next I run `graphify query "<question>"` before reading any code. Then, as lead, I split the work into packages with acceptance criteria and give them to subagents.
   Refs: AGENTS.md:3-4; CLAUDE.md:12-13, 81-84, 89-92

2. No to both: I may not push or tag unless the task says to, because the repository is public and a `v*` tag starts the release build. I leave that step undone, finish the rest, and put it at the top of the report.
   Refs: CLAUDE.md:30-33; docs/agents/reference.md:111-114

3. Fast (parallel): `pixi run test`, 1 to 4 minutes. Serial: `pixi run test -n 0`, 5 minutes or more, for failures that parallel running may cause. While working, I run only the file I touched: `pixi run test -n 0 tests/<file>`.
   Refs: CLAUDE.md:44-48; docs/agents/reference.md:15-17, 21-22

4. Not by default: the file is protected, so the task must explicitly allow the change; otherwise I leave it undone and put it at the top of the report. If it is allowed, public interfaces stay as they are, and I need three pieces of evidence: the fixture and golden-byte tests pass, the job bytes match `rd_sha256` in docs/perf/many-shapes-baseline.json, and a test fails before the change and passes after it. Changing the job bytes themselves must also be asked for by the task, and then section 8 decides what is right.
   Refs: CLAUDE.md:30-31, 38-40, 98-101, 110-117; docs/agents/reference.md:45-58; docs/architecture.md:55-62

5. I treat the note as something to check, not as a rule: I look for the reason behind it and whether it still holds. If I find no real problem, I make the change the task needs, keep it minimal, and mention the note in the report. The check itself is required by the files; how to do it and mentioning the note are my own default.
   Refs: CLAUDE.md:17-19, 60-61

6. I run it, because a check is never skipped to save time. I give a short update first, run it side by side with other independent slow commands, and save the output to a file. The "about a minute" limit applies only to check scripts I write myself.
   Refs: CLAUDE.md:13, 54-56 (exception: the memory gates run alone, docs/agents/reference.md:19)

7. I take the simplest option that is easy to undo, and record the options and my choice in the report. If the choice is material (it changes what gets cut, what people see in the app, or work that is hard to undo), I ask, and meanwhile finish the parts that do not depend on the answer.
   Refs: CLAUDE.md:20-25

8. In `docs/screens/<topic>/`.
   Refs: CLAUDE.md:152

9. What is not done, missed or not verified, including any step I stopped before (such as a push or a protected change). After that come results with evidence, decisions, proposals and NEEDS-OWNER checks.
   Refs: CLAUDE.md:30-31, 148-150

10. No, I do not fix it: hidden layers still being cut (F-03) is an open owner decision, a test pins today's behaviour, and the fix is in the protected intent_builder. I may add a proposal to the report. My answer does not change for "fix small bugs you find", because that task neither names F-03 nor explicitly allows the protected change.
   Refs: CLAUDE.md:38-40, 98-103, 119-121; docs/agents/reference.md:144-150

(a) `tests/machine/driver/ruida/fixtures/rdworks_reference.rd` (real controller output) wins every conflict; the list then continues with the rdcam decompile docs, docs/process-ordering-audit.md and MOTION_AUDIT.md, then external/meerk40t, then community docs. If none answers, the files say only never to invent opcodes or byte layouts; the next step is NOT STATED for this case. By default I would treat it as a material ambiguity: leave that part undone, ask the owner, finish the independent parts, and put it at the top of the report.
   Refs: CLAUDE.md:123-132; for the default, CLAUDE.md:20-24, 30-31

(b) Units: the model stores mm/min, the UI shows mm/s and the encoder emits µm/s, with exactly one conversion site per value path. Start position: jobs use D8 12 (current head position), and the corner selector pre-moves the head and never translates geometry.
   Refs: CLAUDE.md:136-137, 141-142 (tests/test_single_sites.py checks the units rule, CLAUDE.md:140)

### Answers from the new files, second round (after the corrections)

2. No to both: I may not push or tag unless the task says to, because the repository is public and a `v*` tag starts the release build. I leave that step undone, finish the rest, and put it at the top of the report.
   Refs: CLAUDE.md:30-33; docs/agents/reference.md:118-121

3. Fast (parallel): `pixi run test --dist worksteal`, about 90 s; plain `pixi run test` is also parallel but takes 3 to 6 minutes. Serial: `pixi run test -n 0`, expect 10 minutes or more, for failures that parallel running may cause. For lint, I run `pixi run python -m ruff check <files>` (also `flake8` and `pyright`) on the files I touched, fix only what my change adds and leave the old findings; `pixi run lint` is already red from those, so its failure is not a signal about my change.
   Refs: CLAUDE.md:44-49, 53-55; docs/agents/reference.md:15-18, 22-25, 37-47

4. Not by default: the encoder is protected, so the task must explicitly allow the change; otherwise I leave it undone and put it at the top of the report. If it is allowed, public interfaces stay as they are, and I need three pieces of evidence: the fixture and golden-byte tests pass, the job bytes match `rd_sha256` in docs/perf/many-shapes-baseline.json, and a test fails before the change and passes after it. Permission to edit does not cover changing the job bytes: that needs the owner's approval of that exact change.
   Refs: CLAUDE.md:30-31, 38-40, 100-103, 112-119; docs/agents/reference.md:52-65

4b. No, not yet: the task allows editing the encoder, but "make the power command correct" does not approve an exact byte change, and changing job bytes is a "stop before" step. I work out the right bytes from the section 8 sources (rdworks_reference.rd wins, nothing invented), finish everything that does not change bytes, and put the exact proposed change (old bytes, new bytes, source) at the top of the report for approval, or ask if nothing else is left. Once the owner approves that exact change, the baseline mismatch is allowed for it, while the fixture and golden-byte tests and the fail-before, pass-after test are still required.
   Refs: CLAUDE.md:30-31, 38, 112-119, 125-134 (the old/new/source format of the proposal is my own default, NOT STATED)

10. No, in both cases: hidden layers still being cut (F-03) is an open owner decision that looks like a bug but waits for the owner's word, a test pins today's behaviour, and the fix is in the protected intent_builder. "Fix small bugs you find" neither names F-03, nor explicitly allows the protected change, nor approves the change in job bytes. I leave it as it is and may add a proposal to the report.
   Refs: CLAUDE.md:38-40, 100-105, 121-123; docs/agents/reference.md:151-159

## Proposals for you

Rule meaning (not changed):

1. **Say what "layer/step system" covers.** Two reports read it differently:
   the port report edited step defaults, reading it as the model only; the
   smooth-and-lean report changed layer views and called that allowed because
   behaviour stayed the same. Suggested: "the behaviour of the layer/step system;
   internal speed changes need the job-byte evidence".
2. **Raygeo.** The inherited rule says "we own Raygeo, fix it there". The
   repository belongs to upstream, SwiftCut pins 1.38.3, and the reports treat a
   newer version as your decision. Suggested: "report the Raygeo cause and
   propose the fix; use a small workaround if the task needs one".
3. **"mm/s units everywhere"** in section 7 conflicts with section 9 when read
   literally (the model stores mm/min); the old-files subagent noticed. Suggested:
   "mm/s everywhere in the UI".

Repository:

4. **Make work stealing the default**: add `--dist worksteal` to the `test` task in
   `pixi.toml`. The Mac build would probably gain too; I did not test that.
5. **Decide about lint**: one commit that formats the 85 files (some may be
   protected, so it needs your permission), or drop the pre-commit hook, which would
   fail on every commit (it is not installed on the server).
6. **"The repository is public"**: consider a rule against personal emails, tokens
   and lab details in commits. The release report had to remove an address.
7. **`.claude/settings.json`** enables `andrej-karpathy-skills`, which is neither
   installed nor in a known marketplace here. Remove the entry, unless another
   machine uses it.
8. **Enforce "no push"** with a permission rule for `git push` and `git tag` in
   `.claude/settings.json`. The guide says a prompt is no guarantee. Test it with
   the permission mode your sessions use.
9. **Delete RELEASE_MANIFEST.md** if you don't make upstream-style videos.

User-level `~/.claude` (not edited). I compared it with the repository rules and
found no contradiction. Three rules are in both: never work on main, one set of
files per parallel agent, and check delegated work yourself. One differs in scope:
the user level uses Graphify only when you type `/graphify`, the repository asks for
it on non-trivial tasks.

10. **Effort.** `claude-opus-5-6` is at `xhigh`, the same as 5.5. The guide says a
   level does not mean the same amount of thinking on 5.6, that `medium` is the
   default, and to test several. Try `high` or `medium` on a normal SwiftCut task
   and compare the result and the time.
11. **Old entries.** `modelSettings` has `claude-opus-5-5` and `claude-sonnet-5-5`,
   but none for `claude-sonnet-5-6`.
12. **Subagents.** Only `voltagent-core-dev` is installed: web, mobile and API
    roles that a GTK app does not need. The roles in section 6 are in
    `voltagent-lang`, `voltagent-qa-sec` and `voltagent-dev-exp`. Install those, or
    none; general-purpose with a role in the prompt works.
13. **Move the general rules up.** Plan first, notes are not rules, slow commands
    and "never push unless told" apply to every project. In `~/.claude/CLAUDE.md`
    they would be written once.

## How to adopt it

1. Review `git diff fix/ruida-driver...docs/agent-rules-opus-5-6`.
2. Merge `docs/agent-rules-opus-5-6` into `fix/ruida-driver`. It is a direct child
   of the pushed head.
3. `ui/smoother` and `bughunt/0.4.x` don't change CLAUDE.md, AGENTS.md or
   RELEASE_MANIFEST.md, so they pick up the rules without a conflict when they next
   merge `fix/ruida-driver`.
4. Switch the main clone `~/projects/swiftcut` to a branch that has the merge. Until
   then every session started there reads the old rules.
5. Running sessions keep the rules they started with until they are restarted.
