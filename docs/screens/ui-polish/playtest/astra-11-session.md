# Astra (GPT 6.3 astra via Codex) raw answer, session 11

_Verbatim final answer. Question and attachments: the session clip and the listed full-size shots (see FINDINGS.md). Not yet verified; verification is in FINDINGS.md._

Reviewed the full **00:00–00:29** recording using sampled frames, plus all six full-resolution screenshots.

## BUGS

| Time / screenshot | Severity | Finding and suggested fix |
|---|---|---|
| 00:02–00:14 · `01-settings.png` | **Med** | The machine mismatch notification is almost entirely obscured by Settings. Only the bottom of the toast and fragments of text remain visible. Hide background notifications while a dialog is open, or display important notifications above the dialog. |
| 00:00, 00:16, 00:20 · `06-about.png` | **High** | Machine selector says **ilab-614**, while the notification says **“Last run on ilab-614; this is ilab-626.”** Two conflicting machine identities are visible simultaneously. Explicitly distinguish the selected machine, connected machine and previous job's machine. |
| 00:12 · `04-settings-page.png` | **Med** | Color Rules displays **“No parameters”** when the list is empty. This looks like a generic placeholder from another component. Change it to “No color rules configured.” |
| 00:10 · `03-settings-page.png` | **Low** | Recipe thickness formatting is inconsistent within individual rows. For example, “Acrylic 3 mm · Cut” immediately repeats “3.00 mm” underneath. Use consistent precision and eliminate redundant thickness information. |
| 00:02 · `01-settings.png` | **Low** | Cache budget helper text wraps onto a second line containing only “require more,” making this row taller than neighboring settings. Shorten it to “Complex scenes may need more cache memory.” |
| 00:20 · `06-about.png` | **Low** | About's Rayforge attribution and copyright are extremely faint and small against the light background. Increase secondary text contrast and size slightly. |
| 00:00–00:29 · `06-about.png` | **Med** | The underlying Workpiece Properties panel cuts through the “20 commands” subtitle at its bottom edge. Adjust the panel height or provide a clearer scrolling affordance and bottom padding. |

## IMPROVEMENTS

| Time / screenshot | Severity | Finding and suggested fix |
|---|---|---|
| 00:02 · `01-settings.png` | **High** | **Operation Colors → Laser Color** is difficult to interpret for someone accustomed to RDWorks color-coded layers. Show a small visual example of both coloring modes and explain whether changing this affects output or only display. |
| 00:08 · `02-settings-page.png` | **High** | Core Materials contains **68 materials**, with no visible search or filtering control. Add instant search and category filters so students can find acrylic, MDF or plywood quickly. |
| 00:08 · `02-settings-page.png` | **High** | Materials such as ABS and aluminum appear alongside wood and acrylic with no visible machine compatibility or workshop approval indication. Add clear machine-specific compatibility and workshop approval badges. |
| 00:10 · `03-settings-page.png` | **High** | Recipe rows repeat material and process information without showing speed, power or passes. These are the values an RDWorks user wants to compare. Display a compact parameter summary in each row. |
| 00:10 · `03-settings-page.png` | **Med** | **Scan** and **Engrave (base)** appear as separate operations without explaining the distinction. Add plain-language descriptions of what each operation produces and when to use it. |
| 00:10 · `03-settings-page.png` | **Med** | Every built-in recipe has an unlabeled overlapping-squares icon. It is unclear from the list how to inspect or customize a preset. Provide an explicit “Duplicate and edit” action and a clear way to view parameters. |
| 00:12 · `04-settings-page.png` | **High** | Color Rules is particularly relevant to RDWorks migrants, yet the empty page offers no example. Show an example mapping such as a red swatch → Cut and a blue swatch → Engrave, with an explanation of when import rules apply. |
| 00:14 · `05-settings-page.png` | **Med** | All five add-ons have identical **R** icons, version numbers and Rayforge Team attribution, but no functional descriptions. Replace the repeated icon with feature-specific icons and explain what disabling each component affects. |
| 00:02 · `01-settings.png` | **Med** | “Auto-update operations” explains the disabled state by referring to an unidentified toolbar button. Include the actual recalculation icon and button name in the description. |
| 00:02–00:14 | **Low** | Settings occupies roughly **800 × 800 px** of a 1440 × 900 app window, with a large unused sidebar area and fairly constrained content width. Allow resizing and allocate more horizontal space to recipe and material details. |
| 00:20 · `06-about.png` | **Low** | About repeats Martín Calderón's name three times, while the version is relatively inconspicuous near the bottom. Put **SwiftCut 0.2.0** beneath the logo and consolidate developer attribution. |

**Priority:** Resolve the conflicting machine identity first, followed by recipe parameter visibility, material compatibility indicators and color-rule onboarding.

No crash or definitively dead control was observable in this recording. The session primarily demonstrates page navigation, so I could not verify individual setting changes, persistence or add-on behavior.
