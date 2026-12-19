# Astra (GPT 6.3 astra via Codex) raw answer, session 04

_Verbatim final answer. Question and attachments: the session clip and the listed full-size shots (see FINDINGS.md). Not yet verified; verification is in FINDINGS.md._

Reviewed the full 01:18 recording using sampled frames, plus both full-resolution screenshots. Findings are based on the Linux UI at 1440×900.

## BUGS

| Time / screenshot | Severity | Finding and suggested fix |
|---|---|---|
| 00:35 · `06-step-click.png` | Med | Renaming the layer to **Cut outline** immediately truncates it to **Cut o…**, followed by another ellipsis. Give the name more space and consolidate secondary actions into a menu. |
| 00:37–00:45 · `06-step-click.png` | High | The step named **Scan** displays **Cut Settings**, “Trace the outline of the selected shapes,” Cut Side, Overcut and Remove Inner Paths. Resolve the mismatch between the operation name and settings, and display the actual operation type explicitly. |
| `06-step-click.png` | Med | The step editor is open while the highlighted layer says **No Operations** and the workflow says **0 steps**. Identify the owning layer in the dialog title and synchronize layer selection when opening a step. |
| `06-step-click.png` | Low | The disabled Offset explanation is extremely faint against white. Keep explanatory text readable even when its associated input is disabled. |
| 01:00–01:05 | Med | Adding a layer changes the workflow heading to **Layer 1 Workflow**, but the new layer card is outside the visible strip. Automatically scroll the newly created layer into view. |
| 01:06–01:18 · `12-menu-move-above.png` | Med | Only a thin blue edge of the selected Layer 1 card is visible beside the add button. The workflow references a layer whose name and controls cannot be seen. Ensure the active card is fully visible after scrolling. |
| 01:07–01:08 | High | After **Move Selection to Layer Above**, both selected objects disappear from the canvas. The hidden Engrave layer gains two entries, with no visible warning or explanation. Warn before moving into a hidden layer or offer an immediate **Show layer / Undo** action. |
| 01:06–01:08 | High | The preview estimate jumps from **~02:22** to **~04:14** while the canvas becomes completely blank. This makes it unclear whether hidden geometry will be processed. Explicitly distinguish visibility from output enablement and indicate which layers contribute to the estimate. |
| `12-menu-move-above.png` | Low | Layer cards use **No Operations** while the workflow panel uses **0 steps** for the same empty state. Standardize terminology throughout. |

## IMPROVEMENTS

| Time / screenshot | Severity | Finding and suggested fix |
|---|---|---|
| 00:10–00:15 | Med | Imported artwork occupies a tiny area in the center of the bed. Provide an obvious **Zoom to selection** action or fit imported artwork automatically. |
| 00:25–00:35 | Med | Renaming requires opening Layer Settings and locating the pencil beside the name. Support double-clicking the layer name and F2 to rename inline. |
| 00:35–00:50 | High | Hidden Engrave looks almost identical to visible layers apart from the small crossed-out eye. Dim the entire card and show a **Hidden** indicator. |
| `06-step-click.png` | High | The layer strip exposes no immediately readable speed, power or operation summary. RDWorks users need to compare these quickly. Display something like **Scan · 300 mm/s · 25%** on each step. |
| `06-step-click.png` | Med | Laser settings are behind a separate tab, while the initial page devotes substantial space to geometry settings. Surface speed and power prominently when opening a step. |
| 00:50–00:58 | Med | Steps are represented by small, unlabeled glyphs with black or magenta borders. Add operation names, a recognizable drag handle and a clear destination highlight during dragging. |
| 01:07 | High | **Move Selection to Layer Above/Below** uses vertical directions for a horizontal layer strip. Use **Move to Layer → Engrave / Score / Cut outline**, with color swatches and visibility indicators. |
| `12-menu-move-above.png` | Med | Four identical `inkscape_ids.svg` entries appear under Engrave. Students cannot distinguish the individual shapes by filename. Show object thumbnails, shape types or distinct object names. |
| `12-menu-move-above.png` | Med | Three different plus buttons are visible for adding a layer, adding an operation and adding a workflow step. Give the layer button a visible **+ Layer** label and clarify the others with tooltips. |
| 01:08–01:18 | Med | The selected empty workflow occupies a large blank panel while the populated layer is elsewhere. Add an actionable empty state such as **Add a step to Layer 1**. |
| Throughout | Med | The disconnected machine controls consume nearly half the bottom dock while the layer strip requires horizontal scrolling. Allow the machine panel to collapse so students can use the full width for layer editing. |

**Highest priority:** resolve the Scan/Cut settings mismatch, clarify hidden-layer output behavior, and keep the active layer visible. Those three issues create the greatest uncertainty about what the laser will actually do.

I did not see a crash or enough evidence to confirm a dead control or failed drag-and-drop.
