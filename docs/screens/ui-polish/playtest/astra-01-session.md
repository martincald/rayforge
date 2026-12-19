# Astra (GPT 6.3 astra via Codex) raw answer, session 01

_Verbatim final answer. Question and attachments: the session clip and the listed full-size shots (see FINDINGS.md). Not yet verified; verification is in FINDINGS.md._

Reviewed the 2:25 recording and the supplied full-resolution screenshots. Findings are specific to the recorded Linux session. Window stacking behavior especially needs verification on macOS.

## BUGS

| Time / screenshot | Severity | Finding and suggested fix |
|---|---|---|
| 00:54–01:18 | **High** | **File chooser and guided tour compete for focus.** Opening a file from Getting Started brings up the chooser, then the USB coach mark appears. The chooser subsequently appears underneath the coach mark. Suspend the tour until the chooser closes and the import finishes or is cancelled. |
| `01-launch.png`, 01:52 | **Med** | The banner says **“Laser disconnected. Retrying…”** while onboarding says **“Sleeping”** with a moon icon. These suggest different machine states. Use one connection-state description throughout the application. |
| 01:52 | **Med** | Step 1, “Connect by USB,” spotlights the disabled jog pad while the connection banner is dimmed. Highlight the connection status or machine selector instead. |
| 02:01 | **Med** | Step 3 explains the workflow and editing speed/power, but the upper-right **Layer 1 Workflow** panel containing those values remains darkened. Spotlight that panel alongside the layer card. |
| 02:16–02:19 | **Med** | Step 6, “Go Scale,” loses the visual connection to its target. The coach mark floats centrally and the entire interface is dimmed, including Go Scale. Highlight the disabled button and position the explanation beside it. |
| 02:22, `07-first-cut-7.png` | **Med** | Step 7 has the same missing spotlight for Start. The actual control is a faint, unlabeled triangular icon, making it particularly hard to identify. Highlight Start, Pause and Stop together. |
| 02:16–02:22 | **Med** | Go Scale explains that connection **and** a design are required. Start says only “It turns on once the laser is connected.” The canvas is empty. Explain the prerequisites consistently for both controls. |
| `07-first-cut-7.png` | **Med** | The connection prerequisite is tiny, pale gray text on white. It is among the least legible text in the dialog despite explaining why Start is unavailable. Increase contrast and use normal body-sized text. |
| `07-first-cut-7.png` | **Low** | The author credit appears between the Start instructions and the sentence “It turns on once the laser is connected.” This interrupts the explanation and makes “It” ambiguous. Move the credit to About or the Tours dialog. |
| `01-launch.png` | **Low** | The white floating control strip near the upper-right canvas overlaps the ruler area, crowding the 1000–1300 labels. Reserve a separate strip below the ruler for floating controls. |
| `01-launch.png`, `07-first-cut-7.png` | **Low** | Getting Started has a double rectangular outline and no background dimming, while the coach marks have a dark scrim and square white cards. Standardize onboarding container styling, borders and backdrop behavior. |

## IMPROVEMENTS

| Time / screenshot | Severity | Finding and suggested fix |
|---|---|---|
| 00:40–00:53, 00:57 | **High** | **Two overlapping onboarding experiences.** Getting Started explains USB, opening artwork, Go Scale and Start, then the seven-step tour begins by explaining USB again. Offer explicit **Take the tour**, **Open a file**, and **Explore on my own** choices at launch. |
| 01:55–02:22 | **High** | The entire first-cut tour proceeds with an empty canvas. Students never see how artwork, layers, material settings and framing relate. Provide a small sample design for an offline walkthrough. |
| `01-launch.png`, 02:16 | **High** | **“Go Scale” is unclear terminology** for a student looking for a framing or outline-preview operation. Use **Frame (Go Scale)** and explicitly distinguish it from the adjacent Cut Scale control. |
| 02:22 | **High** | The final step describes sending the job directly to the laser without a visible preflight checklist. Include a short reminder to verify the material, settings, framing, extraction and machine readiness before starting. |
| `01-launch.png`, 02:22 | **Med** | Start, Pause and Stop are small icon-only buttons in a dense machine-control area. Give the primary job controls persistent text labels and a distinct grouping that students can locate quickly. |
| `01-launch.png`, 01:55 | **Med** | Getting Started offers **Open…** and mentions Illustrator files. The tour switches to drag-and-drop, right-click **Import File…**, SVG/DXF and New Sketch. Use consistent terminology and show the same primary file-opening path in both places. |
| `01-launch.png` | **Med** | The Illustrator export section occupies roughly a quarter of the onboarding content, including 72 DPI and grouping instructions. Collapse it under **Preparing Illustrator files** so students can focus on their first job. |
| 01:45 | **Med** | The Tours dialog reports **“Skipped part way”** while offering only **Start**. Students cannot tell whether this resumes or restarts the tour. Offer **Resume at step N** and a separate **Restart** action. |
| 02:01–02:07 | **Med** | The relationship between the cyan Layer 1 card, magenta operation icon and magenta workflow step is difficult to understand at a glance. Use matching operation colors and names, and visually link the two panels during the explanation. |
| 02:07 | **Med** | “Pick a material” introduces material, thickness and recipes, but the highlighted dropdown says only **Manual**. Explain what Manual means and show an example material/thickness selection in the tour. |
| 02:10–02:13 | **Med** | “Start corner” is explained entirely in words alongside four similar arrow-and-corner icons. Add a miniature workpiece diagram showing the laser head, selected corner and resulting job extent. |
| `01-launch.png` | **Med** | The full-width **“Laser disconnected. Retrying…”** banner dominates the workspace even during offline design and onboarding. Provide a compact connection indicator with an explicit **Work offline** option. |
| `01-launch.png` | **Low** | The lower-left pane has extensive unused space while the machine panel is densely packed with small controls. Rebalance the panes or allow the lower section to collapse while designing. |
| 01:52–02:22 | **Low** | The Next button moves from bottom-right to center, left, bottom-center and back to center as the tour advances. Support consistent keyboard navigation and keep coach-mark placement predictable where possible. |

**First fixes I would prioritize:** resolve the file chooser/tour stacking conflict, unify connection states, restore the missing Go Scale and Start spotlights, and give the first-cut tour a sample design.

I did not observe a crash or establish that any disabled machine control was actually dead. The recording stays disconnected throughout the visible workflow.
