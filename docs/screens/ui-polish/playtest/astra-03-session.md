# Astra (GPT 6.3 astra via Codex) raw answer, session 03

_Verbatim final answer. Question and attachments: the session clip and the listed full-size shots (see FINDINGS.md). Not yet verified; verification is in FINDINGS.md._

Reviewed the full 01:48 recording using sampled frames and both full-resolution screenshots. Times are approximate. I’ve separated visible defects from workflow improvements.

## BUGS

| Time / screenshot | Severity | Finding and suggested fix |
|---|---|---|
| 00:16 | Med | **Black rectangle flashes below File**, obscuring the toolbar and canvas before the file chooser opens. Check GTK popover rendering and window-manager compositing. Verify separately on macOS. |
| 01:22–01:30, `09-array-submenu.png` | Med | Opening Groups leaves the third layer card almost entirely clipped. Only its orange icon and the beginning of its name remain visible beside the **+** button. Make horizontal overflow obvious or reflow the layer cards. |
| `09-array-submenu.png` | Med | Group members are truncated to `circl…`, `nest…`, `mou…`, `mou…`, with their layer names also truncated. The two mouse entries are indistinguishable. Increase the Groups pane width and provide full-name tooltips. |
| 01:36–01:40 | Med | **Grid Array dialog covers the geometry being previewed.** The translucent blue preview extends behind the dialog and inspector. Position the dialog beside the selection and keep the complete preview visible. |
| 01:42 | High | **The applied 2×2 array is partially hidden.** The right column runs behind the properties inspector, and the bottom row reaches behind the lower dock. Fit the complete resulting selection into the unobstructed canvas. |
| 01:44–01:46, `13-after-autolayout.png` | High | **Auto Layout leaves much of its result outside the visible workspace.** The inspector reports 16 selected items and a height of 339.16 mm, but the selection continues below the dock. Automatically pan or zoom to show the complete arrangement. |
| `13-after-autolayout.png` | Med | Multiple expanded groups are all named **Group 1**. This makes selecting and identifying array copies difficult. Assign unique group names when duplicating. |
| `13-after-autolayout.png` | Med | The inspector reports **Angle −90.00°** for 16 selected items even though the visible nested rectangles have different orientations. Show a mixed-value indicator or explicitly label the angle as a selection-level transform. |
| Both screenshots | Low | The bottom of the Layer 1 item list cuts through a `mouse.svg` row. Provide a clearer scrolling affordance and avoid leaving partially visible text at the dock boundary. |
| Both screenshots | Low | Disabled machine controls are extremely faint, particularly **Home**, **Go Scale**, **Cut Scale**, and the jog arrows. Increase disabled-state contrast while retaining a clear disabled appearance. |

## IMPROVEMENTS

| Time / screenshot | Severity | Finding and suggested fix |
|---|---|---|
| 00:13–00:40 | High | Imported artwork initially occupies a tiny fraction of the bed. The mouse is particularly difficult to inspect or select. Provide **Zoom to Selection** immediately after import, with an easily discoverable shortcut. |
| 00:12–00:40 | Med | Importing the mouse, circle and nested rectangles requires repeated file chooser and import-dialog interactions. Support importing multiple files together with shared settings. |
| 00:40–01:12 | Med | The artwork remains small until the view is enlarged. Add visible zoom controls, a zoom percentage, **Fit Bed** and **Fit Selection** near the canvas. |
| 01:17–01:22 | High | **Pasted artwork overlaps the originals almost completely.** The resulting doubled outlines are difficult to interpret and could conceal duplicate cutting paths. Offer paste-at-pointer or an adjustable duplicate offset, plus an overlap warning. |
| 01:22–01:30 | Med | Grouping introduces another pane into an already crowded bottom dock. Integrate groups into the layer/object hierarchy with expandable rows and synchronized selection. |
| 01:28, `09-array-submenu.png` | Med | Frequently used arrangement commands require navigating nested menus. Provide a compact arrangement toolbar with recognizable alignment, distribution, grouping and array controls. |
| `09-array-submenu.png` | Low | **Point Rotation** and **Circular** are difficult to distinguish from their names alone. Add small diagrams or descriptive tooltips showing how copies are positioned and rotated. |
| 01:36–01:40 | High | Grid Array shows rows, columns and spacing but no visible total dimensions or resulting item count. Display **2 × 2 = 4 groups / 16 items**, overall width and height, and whether the result fits the bed. |
| 01:36–01:40 | Med | The array dialog offers **Gap** and describes displacement in small helper text. Add a diagram illustrating edge-to-edge versus center-to-center spacing, with dimension arrows. |
| 01:44, `13-after-autolayout.png` | High | Auto Layout visibly changes orientations and placement without an intervening settings dialog in the recording. Offer a preview with minimum clearance, rotation permission, packing boundary and explicit Apply/Cancel controls. |
| Both screenshots | Med | The Groups, Layers and Machine areas consume approximately **250 px of a 900 px window**, while floating inspectors occupy another substantial portion of the canvas. Provide an arrangement workspace preset that collapses machine controls and maximizes usable drawing space. |
| Throughout | Low | The persistent **Laser disconnected. Retrying…** banner consumes roughly 40 px even during offline drawing. Use a compact connection indicator that expands when intervention is required. |

**Highest priority:** Keep array and layout results fully visible, make overlapping duplicates obvious, and give students explicit control over automatic rotation and spacing.

I did not see a crash or establish that any control was dead. The recording also does not establish whether the generated geometry exceeds the physical bed or whether the black flash reproduces on macOS.
