# Astra (GPT 6.3 astra via Codex) raw answer, session 12

_Verbatim final answer. Question and attachments: the session clip and the listed full-size shots (see FINDINGS.md). Not yet verified; verification is in FINDINGS.md._

Reviewed the 54-second recording using sampled frames across the full clip, plus both full-resolution screenshots. The biggest issues are the machine identity mismatch, the persistent notification covering controls, and how little drawing space remains at small window sizes.

## BUGS

| Time / screenshot | Severity | Finding and suggested fix |
|---|---|---|
| 00:00–00:54 | **High** | **Contradictory machine identity.** The Machine selector reads `ilab-614`, while the notification says “Last run on ilab-614; this is ilab-626.” A student cannot confidently identify the target cutter. Show the selected and connected machines explicitly, and resolve the mismatch before enabling Run. |
| `01-900x600.png` | **High** | **Notification obscures machine controls.** The dark toast covers the Jog Speed and Jog Distance labels and portions of their values. Anchor notifications inside the canvas or reserve a dedicated status area. |
| 00:00–00:54 | **Med** | The machine warning remains visible throughout the recording, including after resizing and returning from the file chooser. Move persistent warnings into the Machine panel beside the machine selector. |
| `04-fullscreen-wmctrl.png` | **Med** | **Workpiece Properties ends halfway through the Tab Width row.** The numeric field and buttons are visibly cut off, despite roughly 75 px of available space before Preview. Increase the panel's maximum height and provide a visible scrolling affordance. |
| 00:00–00:06 | **Med** | The selected rectangle retains selection handles, but both Layer Workflow and Workpiece Properties disappear at smaller sizes. There is no clearly labeled replacement for accessing them. Provide a collapsed inspector button or drawer. |
| `04-fullscreen-wmctrl.png` | **Med** | The floating inspector covers the right side of the red machine-bed boundary. The bed extends underneath the Workflow and Properties panels. Calculate Fit to Bed using the unobstructed canvas area. |
| `04-fullscreen-wmctrl.png` | **Low** | Tabs is switched on, the count says `0 tabs`, and Tab Width appears disabled. The combination gives conflicting state cues. Explain that tabs must be placed first or provide an explicit Add Tabs action. |
| Both screenshots | **Low** | Machine coordinates `X 44.0 Y 84.6` and reference coordinates `X 0.0 Y 0.0 Z 0.0` have no visible units, while adjacent dimensions and jog settings do. Add `mm` consistently. |
| Both screenshots | **Low** | The toolbar and Machine panel use different visual treatments for run, pause and stop. In particular, the toolbar has a black square and a circled stop symbol, while the lower panel uses a red circled square. Standardize shared actions and distinguish different stop operations with labels. |

## IMPROVEMENTS

| Time / screenshot | Severity | Finding and suggested fix |
|---|---|---|
| 00:03–00:06 | **High** | **The canvas becomes extremely shallow.** At the smallest size, approximately 130 px remain for drawing, while the bottom dock still occupies approximately 250 px. Allow the dock to collapse or switch to a compact layout automatically. |
| `01-900x600.png` | **High** | The selected nested rectangles occupy only about 35 × 32 px, with selection handles competing with the actual geometry. Add a prominent Zoom to Selection action and an accessible zoom percentage. |
| `04-fullscreen-wmctrl.png` | **Med** | **Large amounts of wasted dock space.** A roughly 190 px-wide layer card sits inside an approximately 890 px-wide area, mostly empty, while the inspector clips its contents. Make the dock resizable or use the spare space for properties. |
| Both screenshots | **Med** | `Go Scale` and `Cut Scale` are difficult to interpret for a student familiar with framing a job. Use explicit descriptions such as “Frame without laser” and “Frame with laser” if those match the operations. Visually distinguish any laser-firing action. |
| Both screenshots | **Med** | Move To, Start Corner and Zero Axes contain several very similar corner, crosshair and origin symbols. Add descriptive tooltips and highlight the chosen origin directly on the bed. |
| Both screenshots | **Med** | The red dot near the bed's upper-left corner has no visible explanation. A student could interpret it as the laser head, job origin or starting point. Label the marker and distinguish these concepts visually. |
| Both screenshots | **Med** | The top toolbar is almost entirely unlabeled, including several similar disk, arrow, square and target icons. Group file, layout and machine operations more distinctly, and label the machine actions. |
| `04-fullscreen-wmctrl.png` | **Med** | Cut settings are relegated to small gray text (`45% power, 30.0 mm/s`) inside the workflow card. Make speed and power prominent and directly editable so students can verify them before running. |
| `04-fullscreen-wmctrl.png` | **Low** | Workpiece position, natural dimensions, source filename and other secondary information are small and faint against a translucent panel with grid lines showing through. Increase text contrast and panel opacity. |
| Both screenshots | **Low** | Preview displays `~01:00` without indicating the time format. Use `~1 min` or explicitly identify minutes and seconds. |
| 00:07–00:40 | **Low** | Even when filling the screen, the application retains the full title bar, menus, toolbar and bottom dock. Offer a canvas-focused mode that temporarily hides auxiliary controls for inspecting artwork. |

**Verification limits:** I saw no crash in the sampled footage. The recording does not establish whether hidden controls are unreachable, whether buttons are dead, or which physical cutter would actually receive a job. The machine mismatch is a visible UI inconsistency requiring investigation. Linux window decorations also should not be treated as evidence of a macOS-specific defect.
