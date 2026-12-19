# Astra (GPT 6.3 astra via Codex) raw answer, session 09

_Verbatim final answer. Question and attachments: the session clip and the listed full-size shots (see FINDINGS.md). Not yet verified; verification is in FINDINGS.md._

Reviewed the full **21.5-second recording** using sampled frames, plus both full-resolution screenshots.

## BUGS

| Time / screenshot | Severity | Finding and suggested fix |
|---|---|---|
| 00:12–00:21 | **High** | **Unsaved Changes disappears behind Job History.** The dialog is visible at 00:12, then disappears when the pointer moves to Load. History remains unchanged for the rest of the recording. Make the confirmation modal and transient for the History window, keeping it above its parent until resolved. |
| 00:00–00:21 | **High** | **Contradictory machine identification.** The machine selector shows `ilab-614`, while the toast says “Last run on ilab-614; this is ilab-626.” This makes the intended laser destination ambiguous. Synchronize the selector and warning with the active machine. |
| 00:00–00:21 | **Med** | The machine mismatch toast remains throughout the recording, obscuring the lower machine controls. Move persistent warnings into the machine panel or History window. |
| 01-job-history.png | **Med** | All three history entries show `00:00` despite the visible project preview estimating `~01:00`. The duration is unexplained. Distinguish elapsed time, estimated time and unavailable duration. |
| 01-job-history.png | **Med** | The bottom of Workpiece Properties clips the `20 commands` text beneath Vector Commands. Increase the panel height or provide a visible scrolling affordance. |
| 01-job-history.png | **Low** | The job parameters wrap awkwardly between `Max` and `45%`, separating the label from its value. Keep each parameter together and wrap at separators. |
| 01-job-history.png | **Low** | The thumbnail outlines are extremely faint against white. Increase stroke contrast and use a slightly heavier minimum preview stroke. |

## IMPROVEMENTS

| Time / screenshot | Severity | Finding and suggested fix |
|---|---|---|
| 00:01–00:09 | **High** | **All three jobs are called “Untitled.”** Two even have the same minute, thumbnail and settings. Default to the imported filename (`nested-rect.svg`), include seconds and allow job naming. |
| 00:01–00:09 | **High** | **Run Again sits directly beneath Load with identical visual treatment.** Students could confuse restoring a project with initiating machine operation. Rename the actions “Load Project” and “Run Again…” and visually distinguish the machine action. |
| 00:10–00:12 | **High** | Run Again leads to a generic Unsaved Changes prompt. It gives no indication of which historical job will replace the project or what happens afterward. Explain the pending action and identify the job and destination machine. |
| 00:10–00:12 | **Med** | The Unsaved Changes dialog leaves the underlying History buttons looking available. Dim the parent and disable background interaction while confirmation is pending. |
| 01-job-history.png | **Med** | History provides no visible indication of whether a job completed, failed or was interrupted. Add a status and actual runtime to each entry so students can identify successful cuts. |
| 01-job-history.png | **Med** | Speed, maximum power, minimum power and passes are packed into a small prose block. Use aligned parameter fields with consistent ordering for quick comparison between jobs. |
| 01-job-history.png | **Med** | The machine name and timestamp are small, light-gray secondary text. Give the machine name stronger contrast, particularly when the current machine differs. |
| 01-job-history.png | **Low** | Approximately 150 px of empty space remains below the third entry while the parameter text wraps tightly. Use a wider, shorter default History window or redistribute the available space. |

**Priority:** Fix the confirmation-window stacking and machine identity discrepancy first. Both undermine confidence in what will happen when a student presses Run Again.

The recording does not visibly establish whether a job was actually transmitted, whether the application crashed, or whether the stacking problem also occurs on macOS.
