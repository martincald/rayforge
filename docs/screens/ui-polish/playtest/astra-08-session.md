# Astra (GPT 6.3 astra via Codex) raw answer, session 08

_Verbatim final answer. Question and attachments: the session clip and the listed full-size shots (see FINDINGS.md). Not yet verified; verification is in FINDINGS.md._

Reviewed the full 22-second recording and `01-ilab626.png`.

## BUGS

| Time / screenshot | Severity | Issue | Suggested fix |
|---|---|---|---|
| 00:18–00:22 | **High** | Stale machine warning. The selector shows **ilab-614**, but the toast still says “Last run on ilab-614; this is ilab-626.” This directly contradicts the active machine. | Dismiss or recompute the warning whenever the selected machine changes. |
| 00:10 | **High** | **Home** appears enabled in the Machine menu while the laser is disconnected and the equivalent Home button in the jog pad is disabled. | Bind both controls to the same connection-dependent action state. |
| 00:18 | **Med** | The bottom of Workpiece Properties clips the “20 commands” text under Vector Commands. | Size the panel to complete rows or provide a clearly visible scrollbar. |
| 00:02–00:22 | **Med** | The machine warning toast overlaps the Jog Speed and Jog Distance labels. It remains there for most of the recording. | Position notifications over unused canvas space or reserve a notification area. |
| 00:16–00:18 | **Med** | The disconnected banner disappears while the selector still shows ilab-626, the controls remain disabled, and coordinates are unavailable. The transition has no explanatory status. | Show “Connecting to ilab-614…” until the new machine state is established. |
| `01-ilab626.png` | **Low** | The floating canvas toolbar obscures part of the horizontal ruler around the 800–900 mm marks. | Offset the floating toolbar below the ruler. |
| `01-ilab626.png` | **Low** | Disabled jog arrows, Home, Go Scale and Cut Scale are extremely faint against the white background. | Increase disabled-state contrast while retaining a clear distinction from enabled controls. |
| 00:10 / 00:18 | **Low** | The Machine menu uses “Frame,” while the jog area uses “Go Scale” with the same dashed-rectangle icon. | Use consistent terminology across both locations, or distinguish the operations if they differ. |

## IMPROVEMENTS

| Time / screenshot | Severity | Student-facing friction | Suggested fix |
|---|---|---|---|
| 00:00–00:22 | **High** | The active cutter name is relatively inconspicuous in the bottom-right panel. The prominent disconnected banner doesn't identify which cutter is disconnected. | Display the active machine name and connection status together prominently, e.g. **ilab-626 · Disconnected**. |
| 00:02–00:18 | **High** | Switching between the 1400 × 900 and 900 × 900 beds substantially changes the apparent placement of the artwork. The selector provides no indication of bed dimensions. | Include bed dimensions in the machine picker and show a brief placement check after switching. |
| 00:00 / 00:10 | **Med** | Both machine pickers show only machine names and selection indicators. Students cannot tell which cutter is available before choosing it. | Add connection status beside each machine name when known. |
| 00:02–00:14 | **Med** | “Laser disconnected. Retrying…” occupies a full-width strip without offering an obvious recovery action. | Add **Retry now**, **Switch machine**, and access to connection details. |
| 00:02 / 00:18 | **Med** | The connection banner appearing and disappearing shifts the toolbar, ruler and canvas vertically during machine changes. | Keep connection status in a stable header or fixed-height status area. |
| 00:18 | **Med** | The floating Workflow and Workpiece Properties panels cover the right-hand portion of the ilab-614 bed, making that area difficult to inspect. | Fit the bed within the unobstructed viewport or provide a collapsible dock. |
| `01-ilab626.png` | **Med** | “REF0,” “Move To,” “Start Corner,” and “Zero Axes” are packed together with several similar corner and crosshair icons. Their different effects are difficult to infer visually. | Use descriptive origin names, labelled controls and a small bed diagram showing the selected start corner. |
| 00:18 | **Med** | The prominent blue paper-plane button has no visible text identifying its action. Nearby machine controls are also predominantly icon-only. | Label the primary action **Send Job** and include the destination machine in its tooltip or confirmation. |
| `01-ilab626.png` | **Low** | The bottom-left layer area contains one narrow layer card and a large amount of empty space, while the machine controls are densely packed. | Allow resizing the lower panes and give the machine controls more horizontal space. |

**First priority:** fix the stale machine warning and inconsistent Home availability. Both affect a student's confidence about which physical cutter they are controlling. The recording does not establish whether the enabled-looking Home command actually executes while disconnected.
