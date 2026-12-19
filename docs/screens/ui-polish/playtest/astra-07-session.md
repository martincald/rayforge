# Astra (GPT 6.3 astra via Codex) raw answer, session 07

_Verbatim final answer. Question and attachments: the session clip and the listed full-size shots (see FINDINGS.md). Not yet verified; verification is in FINDINGS.md._

I reviewed sampled frames across the full **02:58 recording** and all three full-resolution screenshots. The recording ends with the Cut Scale dialog open. The Start rejection is visible in `20-start-prompt.png`. I couldn't verify the subsequent Home, Pause or Stop interactions.

## BUGS

| Time / screenshot | Severity | Finding | Suggested fix |
|---|---|---|---|
| `20-start-prompt.png` | **High** | The canvas shows a 1400 × 900 mm bed, the head is at X44.0 Y84.6, and a 136 × 129 mm job is rejected as exceeding the bed. The visible geometry gives no explanation for the rejection. | Display the controller-reported bed limits and highlight the actual offending boundary. Warn when profile and controller dimensions disagree. |
| `12-connected-sim.png` | **High** | Pause is visibly disabled in the top toolbar but appears enabled beside the jog pad, despite no visible running job. | Bind both controls to the same machine execution state and sensitivity rules. |
| 01:15–01:16 | **Med** | The Edit menu remains floating over the newly foregrounded simulator window. It appears to belong to the simulator. | Dismiss application menu popovers on window deactivation. Verify separately on macOS. |
| 02:26–02:30 | **Med** | The connection switches to Ethernet at `127.0.0.1` and controls become active, but the main panel still identifies the machine simply as `ilab-614`. There is no visible indication that this is a simulator connection. | Show a persistent connection status and simulator badge alongside the machine name. |
| 02:44–02:47 | **Med** | The pointer is over the right jog arrow, but the position remains X0.0 Y0.0 and the red head marker stays at the origin throughout the sampled interval. There is no visible movement feedback. | Show pressed and pending-command states, then update the reported position or display a failure. A click itself cannot be confirmed from these frames. |
| `12-connected-sim.png` | **Med** | The bottom of Workpiece Properties clips the **20 commands** line beneath Vector Commands. There is no obvious scroll affordance in the screenshot. | Increase the available height or show a scrollbar/fade indicating additional content. |
| `20-start-prompt.png` | **Med** | The bed-error toast covers the Jog Speed and Jog Distance labels precisely when the operator may need to reposition the head. | Anchor machine errors above the machine panel or within a dedicated status area. |
| `15-cut-scale.png` | **Low** | Speed has an inline `mm/s` suffix, while Power displays bare `30` with its percentage explained underneath. The two input fields also have different left edges. | Add an inline `%` and align the numeric fields and steppers. |
| `12-connected-sim.png` | **Low** | The live X/Y readout has no units, while jog distance, jog speed and workpiece coordinates explicitly display units. | Display `X 0.0 mm   Y 0.0 mm` or use a shared unit heading. |
| `12-connected-sim.png` | **Low** | Home, Go Scale and Cut Scale use faint gray captions that resemble disabled text, despite their dark icons and apparently active controls. | Use normal foreground contrast for enabled captions and reserve subdued styling for disabled controls. |

## IMPROVEMENTS

| Time / screenshot | Severity | Finding | Suggested fix |
|---|---|---|---|
| `20-start-prompt.png` | **High** | The rejection tells the student how much space the job needs, but gives neither the available space nor a corrective action. | Report the offending axis, available travel and required travel. Offer **Show limits** and **Choose start corner**. |
| `12-connected-sim.png` | **High** | The artwork is centered around X632 Y386, while the machine head is at X0 Y0. The relationship between artwork placement, REF0 and Start Corner is difficult to establish visually. | Draw a dashed job footprint at the actual proposed machine position with its starting corner marked. |
| 02:48–02:51 | **High** | **Go Scale** and **Cut Scale** are nearly identical-looking neighboring buttons with very different consequences. The laser-off distinction becomes clear only through the tooltip, and laser firing is explained in the confirmation dialog. | Retain the familiar RDWorks terms, but add permanently visible **Laser off** and **Laser on** captions and a distinct firing icon. |
| `15-cut-scale.png` | **High** | The confirmation explains that the laser fires, but omits rectangle dimensions, selected corner and starting coordinates. | Show the proposed footprint, starting position and dimensions before confirmation. Label the red action **Cut outline**. |
| `12-connected-sim.png` | **High** | Start, Pause and Stop are icon-only controls in a narrow column immediately beside the directional arrows. Stop is a small red glyph on a white button. | Separate job execution from jogging, add visible action labels and give Stop stronger visual prominence. |
| 00:15–00:30; 02:16–02:28 | **Med** | The machine dropdown selects a profile, connection type lives under Device, and hostname and ports live under General. Establishing a connection requires navigating several different places. | Put transport, endpoint, connection status and a connection test together under **Device → Connection**. Add a shortcut from the machine header. |
| `12-connected-sim.png` | **Med** | Home occupies the center of the eight-direction jog pad. It is easy to mistake it for a jog-related center or stop action. | Move Home into a separate homing group with an explicit **Home machine** label. |
| `12-connected-sim.png` | **Med** | Move To, Start Corner and Zero Axes use several small, similar arrow and crosshair symbols. A beginner has to infer which changes the reference system and which physically moves the head. | Use a miniature bed diagram for corner selection and explicit labels such as **Move to origin**, **Zero X**, **Zero Y** and **Zero XY**. |
| `12-connected-sim.png` | **Med** | The head is represented by a tiny red dot that almost disappears at the intersection of the red bed boundaries. | Use a contrasting crosshair with a halo, a persistent center dot and an optional coordinate label. |
| `12-connected-sim.png` | **Med** | Jog speed and distance are separated from the arrows by the other machine settings. The current increments are easy to overlook. | Place distance presets such as 0.1, 1, 10 and 50 mm directly beside the jog pad, with the active increment highlighted. |
| `12-connected-sim.png` | **Low** | The lower-left layer area has substantial unused horizontal space while the machine controls are densely packed into the right side. | Allow a draggable divider and give the machine panel more width by default at 1440 × 900. |

**Highest priority:** reconcile the displayed bed with the controller limits, visualize the actual job footprint, and make laser-firing actions unmistakable. Those three changes would address the most consequential confusion visible in this session.
