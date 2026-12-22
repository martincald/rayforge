# UI smoother round: report

Branch `ui/smoother`, from `fix/ruida-driver` at `783677c3a` (just after v0.4.0). Nothing pushed, `main` and the main clone's working tree untouched, no laser contacted (simulator and mocks only). One commit per fix, each with a before/after picture in `docs/screens/ui-smoother/`.

**Made with:** Claude Code 2.1.354, Claude Opus 5.6. The advisor tool (Claude Fable) was used at the start for the plan and at the end for the diff. Second pair of eyes: GPT 6.3 Astra through Codex, on the screenshots and on three recorded sessions, before and after. The full last pass saw the state of `f37d5fe9d`; for the small fixes it led to, Astra saw five more screenshots and called those it could judge clean. Three Codex adversarial reviews of the code.

## Read this first

| What | State |
|---|---|
| **Undo soon after a resize can engrave the wrong size (S4)** | **Serious, not from this branch, and still in it.** The bug hunter has since fixed it on `bughunt/0.4.x` (`8e04213c7`, UIS-04 in `BUG_HUNT_REPORT.md`); I have not tested that fix. Release the two branches together. Import a filled shape, resize it, press Undo within about a second: the canvas shows the old size, but the job, and an exported `.rd`, still hold the resized engraving. The next edit heals it. Reproduced on the unmodified app and written up for the bug hunter in `~/projects/swiftcut/BUGS_FOR_HUNTER.md`. Until that fix is in: if a pale copy of a shape stays on the canvas after Undo, that copy is what will be engraved. |
| Checked on a real Mac | **Not done.** Everything was seen on a Linux desktop at 2x with software drawing. The checks for a lab Mac are at the end, in order. |
| Imports now behave a little differently | See Risks: a file with its own layers replaces an untouched Layer 1, and a small or hidden import moves the view to it. |
| Merging with the bug hunter's branch | A trial merge with `1236d8745` conflicts in `STATUS.md` only. The merged code has not been run |

## What a student will notice

1. Text and buttons can be read: small grey text is darker and one size larger, and buttons that are off (the whole jog pad before a laser is connected) can be made out.
2. Whatever is switched on looks the same everywhere: soft blue with a blue edge.
3. Layer names fit, the layer strip shows that there is more to scroll to, and it moves to the layer being worked on.
4. The selection frame, the bed edge and the rulers stand out on the canvas. The ruler numbers stay on screen when zoomed in.
5. A small imported drawing is no longer lost in the corner of the bed.
6. In a small window a button brings the side panel back. Before, there was none.
7. Messages appear over the canvas and no longer cover the machine controls.
8. Every number has its unit, and the number fields line up.

## Findings and what happened to each

Ranked by how many students meet it. "A" is Astra, "M" is my own audit. Pictures are in `docs/screens/ui-smoother/`. Every Astra claim was checked against a full-size screenshot before anything was changed.

### Fixed

| Finding | By | Commit | Picture | Test |
|---|---|---|---|---|
| Buttons that are off could hardly be seen: 1.2:1. That is the jog pad and every machine button until a laser connects, so the first thing a student sees | A M | `200c34b7a` | `01` | `test_legible_tokens` |
| Captions, units, power and speed, field hints: 3.1:1 and about 10 px on a Mac | A M | `b8ccb1ad1` | `02`, `02-…-dialog` | `test_legible_tokens` |
| "Switched on" looked different in every place; the chosen Start Corner was grey, and an unpressed canvas button looked pressed | A M | `2d3df1a67`, `eb72cdcbe`, `f37d5fe9d`, `e6aaab549` | `03`, `21`, `27`, `28` | `test_legible_tokens` |
| Layer names cut to "Engra…", followed by a second "…". New layers appeared out of sight. Nothing showed that the strip scrolls (PT-08) | A M | `16a8c540a`, `fb2487e00` | `06` | `doceditor/test_layer_strip` |
| Selection frame grey and lost on the bed; grid as strong as the drawing; the canvas buttons covered the ruler | A M | `511a7435a` | `09` | `test_legible_tokens` |
| The − and + beside every number were 16 px wide; a value past 999 was cut off | A M | `209c3839e` | `05` | `machine/test_jog_widget_scale`, `test_dock_density` |
| Zoomed in, the ruler numbers scrolled away | A M | `b84c7b336`, `1f70dce82`, `18705c5e8`, `9ed50b6f9` | `10` | `canvas/test_canvas_axis`, `canvas/test_view_tiles`, `canvas/test_move_layers` |
| A small import was a speck on the bed, or landed out of view or behind the side panel (PT-09) | M | `8d507a4b0`, `c8f0b67de` | `11` | `canvas/test_worldsurface_pan_zoom` |
| In a window of 1100 px or less the panel with power, speed and size was gone, without a button to bring it back (PT-21) | A M | `dee0d3537` | `12` | `test_floating_panels`, `test_mainwindow` |
| Messages covered Jog Speed and Jog Distance for five seconds | A M | `6f1a6576f` | `13` | `test_mainwindow` |
| While a job was worked out, "Generating machine code" lay over the head's X and Y and took the clicks of the focus button | A | `3762f461a` | `26` | `test_mainwindow` |
| Work of a few hundredths of a second lit a blue line along the whole bottom edge for one or two frames, during a drag, a layer change or a click on a start corner | A | `07f6fd63f` | none, it is timing. Measured in the running app: work of 0.06 s and 0.2 s shows nothing now, work of 0.8 s shows bar and text together after 0.30 s. Before, the bar came at once every time | `test_mainwindow_task_updates` |
| An empty Layer 1 stayed first and active after importing a file with its own layers, so the next step went to the wrong layer (PT-16) | A M | `df3c9d00b` | `16` | `doceditor/test_import_*` |
| An empty row above X Position; an empty workflow was an empty box; nothing showed that the panel scrolls | A M | `b738c8a43` | `08` | `doceditor/test_floating_panel_rows` |
| Every file row showed GTK's missing-image picture | A M | `895412ce8` | `07` | `test_swift_cut_icons` |
| Material list: "3.00 mm MDF (Me…" was all there was to choose by (PT-15) | A M | `68f9ae9fb` | `15` | `doceditor/test_layer_strip` |
| A grey copy after undoing a resize, for about a second. The copy that stays for good is bug S4, not fixed here | A | `f92e90a66` | `17` | `canvas2d/test_drag_keeps_others_visible` |
| A hidden layer's eye looked more "on" than a shown one's | A M | `ba4bb8603`, `e6aaab549` | `20` | `doceditor/test_layer_strip` |
| Positions without mm (PT-26); Focus Power, Frame Power, Pause at Corners and array angles without a unit; number fields ending at different edges | M | `e2dc80610`, `7f80e8153`, `c8b249c47`, `979a75a90`, `4316333f6` | `14`, `19`, `22` | `machine/test_jog_widget_panel`, `machine/test_machine_settings_dialog` |
| G-code and console colours at 1.5:1 to 2:1 in the light theme; white on red and blue buttons at 3.5:1 to 3.8:1 | A M | `e9e30d45c` | `04` | `test_legible_tokens` |
| Import dialog: the operation buttons had four different widths | A | `34fb1bd63` | `24` | `doceditor/test_import_as` |
| Black acrylic invisible in the dark theme, ABS and clear acrylic in the light one | A | `4a63ea3e6` | `23` | `test_legible_tokens` |
| Keyboard focus easy to lose: 2.4:1, in two different blues | A | `fd74e7c99` | `25` | `test_legible_tokens` |
| An empty console was a blank box | M | `ff89c0362` | `18` | `test_legible_tokens` |
| The canvas glided to its place even with Reduce Motion on | M | `8f254d33a` | none, it is motion | `canvas/test_worldsurface_pan_zoom` |

Several of my own changes had faults that the checks found. All are fixed:

- ruler numbers wandering through the drawing while panning (my recording, `1f70dce82`);
- dark patches under the ruler numbers in the dark theme, a second grey edge around the blue one in the toolbar, and a hidden layer whose rows did not dim (Astra's last pass, `9ed50b6f9`, `e6aaab549`);
- the progress text, which I had first written off as a toast (Astra, `3762f461a`);
- the shadow at a scrolling edge, a black band in the dark theme (Astra, `4316333f6`);
- smaller ones from three Codex reviews and the advisor (`c8f0b67de`, `cccd25dab`, `18705c5e8`, `83f913a20`, `11992dc02`): among them a timer that outlived its window, work in every canvas frame that only some frames need, and a test that proved nothing.

### Proposed, not built

These change the layout, the workflow or something you decide. Today's state of each is in `docs/screens/ui-smoother/proposals/`, `P01` to `P11`; `P12` to `P16` show in the same pictures or only in motion.

| # | Proposal | By | Why not built |
|---|---|---|---|
| P1 | Name the object in its row. A file of 13 shapes gives 13 rows that all say `club_sign.svg`. Use the name or id the SVG has | A M | New information in the list; about half a day |
| P2 | The "Laser disconnected" bar: amber with an icon, and lower. It is grey like a heading, and it pushes the whole window down 40 px when it comes and goes. Better: show the state beside the machine's name | A M | Moves the layout, and which colour means warning is yours to decide |
| P3 | More canvas in a small window. At 1100x700 the canvas gets 318 of the 700 px; the bars and the dock take the rest (dock 233, connection bar 39). A lower dock with the same controls would give the canvas more | A M | Rearranges the jog panel |
| P4 | Larger glyphs in the toolbar and on the jog arrows (16 to 20 px in the same buttons) | A | Changes the look of the protected panel; quick to do if you want it |
| P5 | The two red start buttons, "Start from last job's start position" and "Start from current position", differ only in their last words. An icon each, and "The laser fires" on a line of its own | A | It is the job path's dialog and wording |
| P6 | A drawing of thin yellow or cyan lines is hard to see on the light bed, black fills and thin purple outlines are hard to see on the dark one. A minimum line width, or a thin halo, on the canvas only | A M | More drawing in every canvas frame; needs a speed budget |
| P7 | The import dialog shows only three layers before scrolling. Lower rows would show five or six | A | Denser than the libadwaita standard used everywhere else |
| P8 | A warning such as "The job needs 600 x 380 mm and would run past the bed" looks like any other message. Give it a warning icon and colour | A | Needs a rule for which messages are warnings |
| P9 | The Material Test Grid engraves "Speed (mm/min)" on the test piece while the whole app says mm/s | M | It changes what is cut |
| P10 | Preview shows the total time twice while playing | A | Small; the box also carries the estimate |
| P11 | Text for the chosen Start Corner that names it ("Top left") | A | Wording |
| P12 | Keep the properties panel open while a selection box is drawn. It closes when the old selection is cleared and opens again a moment later | A | The panel would show values of shapes that are no longer selected; needs care |
| P13 | X, Y, Width and Height that count along while a shape is dragged. They change when the mouse is let go | A | Work in every frame of a drag, which the last rounds took out |
| P14 | In the import dialog, a dot in the colour the preview uses beside each layer's name | A | New information in the dialog; about half a day |
| P15 | Say which layer is the active one. The active layer and the layer of the selected shape look alike, in two places | A | Needs a second look for "active", so a design decision |
| P16 | Start, when it is off, keeps a pale blue, so it can be found. Astra read it as ready to press in two passes. The other choice is plain grey like the rest | A | Your decision: which one is clearer to a student |

### Rejected, with the reason

| Claim | By | Reason |
|---|---|---|
| Set all text to 12 to 14 px | A | Astra measured on stills. Captions went up one size and to 4.5:1; more would break the one-row layout of the machine panel |
| The checkerboard behind the import preview is too bright in dark mode | A | Drawings are made for white; on a dark ground black lines would vanish |
| Tooltips get stuck or cover controls (PT-18) | A | Not reproduced. Every icon button has one, and they go when the pointer leaves |
| The material list opens off the screen | A | Not reproduced. The recording shows only the window; with the window at the bottom edge of the screen the list opens upwards |
| Windows with square corners, a double frame and no shadow | A | That is the test desktop, which has no compositor. A Mac draws its own |
| Selected page in the settings list is grey | A | libadwaita's standard look for a sidebar |
| Buttons that are off look too much like buttons (last pass; the first pass said they could not be seen) | A | They have no fill and a grey icon, at less than half the contrast of one that is on: 3.5:1 in light, 3.4:1 in dark. In its very last look Astra found them faint in dark. For Start, see P16 |
| The highlighted tab of Step Settings does not match the page (last pass) | A | My script had switched the page without the tab. A click moves both |
| "Moved 3 items to Layer 2" came 20 seconds late; Undo did nothing (last pass) | A | Both were my script: it sent two messages at once, and pressed no Undo. Undo of a layer change works, checked with real keys |
| The "+" of the workflow panel sits in a grey box (last pass) | A | GTK keeps the hover look on a button whose menu was closed with Escape, until the mouse moves. The app without my changes looks just the same after the same steps |
| The grid is fainter than before (last pass) | A | On purpose: it was as strong as the drawing |
| Resize handles are 8 px and hard to grab | A | 8 px is what is drawn; measured, each can be grabbed over 20 x 20 px. On a shape only 9 px wide on screen that shrinks to 3 px, so the shape itself can still be moved: zoom in to resize it, and a small import is zoomed to by itself now |
| Tooltips stay while the dock changes (last pass) | A | The script changed the dock and left the pointer where it was |
| Buttons of the toolbar turn grey for a moment while jogging | A | True state: they are off while the head moves |

## Contrast, before and after

Light / dark, each on the worst surface it is drawn on, worked out from the tokens by `tests/ui_gtk/test_legible_tokens.py`. The floor is 4.5:1 for text and 3:1 for edges and controls that are off.

| What | Before | After |
|---|---|---|
| Captions, units, field hints | 3.1 / 4.4 | 5.0 / 4.9 |
| Subtitles of rows, placeholder text | 3.5 / 4.2 | 5.4 / 5.8 |
| Text or icon of something switched on | 2.7 / 3.3 | 5.4 / 4.5 |
| White on the blue button | 3.8 / 3.8 | 4.6 / 4.6 |
| White on a red button | 3.5 / 3.5 | 4.8 / 4.8 |
| Stop icon | 3.1 / 3.8 | 4.8 / 4.8 |
| Faintest text in the console and the G-code | 1.5 / 4.9 | 4.8 / 6.1 |
| Control that is off | 1.2 / 1.4 | 3.5 / 3.4 |
| Keyboard focus ring | 2.4 / 2.5 | 6.3 / 5.5 |
| Edge of a colour swatch | none | 3.5 / 3.3 |

## What changed in the tokens

All in `swiftcut/ui_gtk/theme.py` and `layout.py`; `docs/design/swift-cut-tokens.md` is up to date.

| Token | Change |
|---|---|
| `sc_fg_dim` | Stronger: 60% to 80% (light), 60% to 65% (dark) |
| `--dim-opacity` (libadwaita's own) | 55% to 70%; with the system's Increase Contrast on, libadwaita's stronger value still wins |
| `sc_fg_disabled` | New. One ink for everything that is off, in place of a fade on top of a fade |
| `sc_accent_edge` | New. The blue edge of what is switched on |
| `sc_accent_fill`, `sc_danger` | New, and darker: the fills under white text. The brand blue `sc_accent` is the same |
| `sc_danger_text`, `sc_ok_text`, `sc_warn_text`, `sc_info_text` | New. Colours for text, per theme |
| `sc_accent_soft` (dark) | 28% to 20%, so blue text on it reaches 4.5:1 |
| `sc_more` | New. The shadow at an edge that has more behind it |
| Caption | 11 to 12 design px |
| Number field | 96x28 to 136x30 design px, so −1400.00 fits and the − and + are full buttons |

## Proof

All on the final code, `4316333f6`. After it came only pictures, documents and one wrapped line in a test file (`402ffc7dc`; that file ran again, 24 passed).

| Check | Result |
|---|---|
| `pixi run test` | 7904 passed, 12 skipped, 5 expected failures, 0 failed |
| Every file in `tests/ui_gtk`, one process each | All green |
| UI tests of the built-in add-ons, one process each | Two tests fail, in `test_slider_entries` and `test_smooth_group`. Both fail the same way without my changes; noted for the bug hunter as S5 |
| Job bytes for the Ruida, 100 / 300 / 1000 / 3000 shapes | Identical to `docs/perf/many-shapes-baseline.json`: `7167d957…`, `31b867e3…`, `5cc37154…`, `70b727a9…` |
| Driver, encoder, pipeline and job path | No file touched |
| Lint, formatting, types | No new lint or formatting finding, no new type finding in the app. The new tests add 17 type findings of the kind the test folder already has 578 of |
| New dependencies | None |

Speed, the app without my changes against this branch, in turns on a quiet machine with software drawing at 2x. Middle value of the rounds, p50 / p95 in ms:

| Step | Before | After |
|---|---|---|
| Pan, `large.dxf` | 6.3 / 8.5 | 6.4 / 7.4 |
| Zoom, `large.dxf` | 9.4 / 42.2 | 9.1 / 41.2 |
| Pan while zoomed in, `large.dxf` | 6.7 / 11.5 | 6.7 / 7.4 |
| Pan, 40 shapes selected | 7.5 / 8.7 | 7.4 / 8.2 |
| Zoom, 40 shapes selected | 10.5 / 42.1 | 10.7 / 42.5 |
| Pan while zoomed in, 40 shapes selected | 7.7 / 10.6 | 7.9 / 10.7 |
| Drag, `large.dxf` (500 shapes) | 12.2 / 12.9 | 12.2 / 12.9 |
| Drag, 300 shapes | 10.1 / 10.5 | 10.2 / 10.9 |

No step is slower by more than 0.2 ms (p50) or 0.4 ms (p95), about what two rounds of the same version differ by.

## Risks

1. **Imports act differently in two cases.** A file with its own layers replaces Layer 1 when the document is untouched (Undo brings it back). An import that is a speck, out of view or behind the side panel moves the view to it. One that is easy to see moves nothing.
2. **The side panel remembers less.** Opening or closing it in a small window no longer changes what a big window shows. If it was stored as hidden it is now hidden at launch; before, it showed while the menu said it did not.
3. **Ruler numbers at the edge of a zoomed canvas** go away while the view moves and return about 0.15 s after it rests. Drawing them during the move would add work to every frame.
4. **Toasts and the tour.** Toasts now belong to the canvas, so a running tour dims them with the rest.
5. **Layer cards are about 20 px wider** (200 to 220), because the names are readable. In a 1100 px window one card and most of the next fit; before, two did. The shadow at the edge shows that there is more. In the dark theme it is a compromise: Astra called it a black bar at first, and "subtle" now that it is lighter.
6. **The panel ends above the Preview box**, so in a 1100x700 window it is 52 px shorter than before, when it covered that box. Position and size need a scroll there, as they did before.
7. **Slightly wider number fields** leave less room for long labels in the machine panel. In the screenshots at 1100x700 every label fits. A longer translation may wrap.
8. **Progress shows later.** The blue line waits 0.3 s, so short work does not flash it. When the canvas has many shapes to rebuild it had a wait of its own already, and the line comes after about 0.55 s.
9. **The head's position is cut short in a wide system font.** In the app's own font the longest reading fits (118 of 133 px).
10. **Seen only on Linux.** Text on a Mac is drawn thinner by the system, so the contrast numbers hold but the impression may differ.

## NEEDS-OWNER: checks on a lab Mac, in this order

About 15 minutes, on one of the 8 GB M1 Airs. No laser is needed before step 7.

1. **Retina text.** Open the app in the light theme with no laser connected. Can you read the switched-off jog pad and "45% power, 30.0 mm/s" at arm's length? Compare with `02-captions.png` and `01-disabled-controls.png`.
2. **Dark mode.** Switch macOS to dark while the app is open, with the console and then the G-code tab in front. Everything should follow at once, with no leftover light patches. Import a file with several layers: can you see from the shadow beside the machine panel that the layer strip goes on?
3. **Trackpad.** Import a small SVG: the view should ease to it. Pinch and pan with two fingers: the ruler numbers go while you move and come back when you stop. If that bothers you, tell me; the other choice costs a little speed.
4. **Small window.** Drag the window down to about 1100x700. Open and close the side panel with the last button of the canvas row. Nothing should cover the Preview box.
5. **Menu bar.** The View menu does not list Snapping, Trackpad-Flick Inertia and Trackpad Haptics. That is old and written up as S1. Check that the Mac's own menu bar has the same gap.
6. **Reduce Motion** (System Settings, Accessibility): turn it on and use the zoom keys. The view should jump and not glide.
7. **With the laser connected,** no job: jog a few steps. X and Y show "mm", nothing covers them, and the panel does not change size as the numbers grow.
