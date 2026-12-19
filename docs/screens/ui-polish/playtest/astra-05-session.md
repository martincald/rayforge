# Astra (GPT 6.3 astra via Codex) raw answer, session 05

_Verbatim final answer. Question and attachments: the session clip and the listed full-size shots (see FINDINGS.md). Not yet verified; verification is in FINDINGS.md._

Reviewed the full 00:48 recording and both supplied screenshots. The biggest concern is that the position readouts become difficult to reconcile with the canvas after rotation and shear.

## BUGS

| Time / screenshot | Severity | Finding | Suggested fix |
|---|---|---|---|
| 00:37–00:38 | High | After rotating 45°, Y reads **−16.87 mm**, although the selected diamond appears entirely inside the bed, below the zero line. | Make position fields correspond to a clearly defined, visible selection anchor. Verify transformed coordinate calculations. |
| `07-shear80.png` | High | At 80° shear, the selection starts at the canvas origin, but properties report **X = 0.00, Y = −128.72 mm**. A student cannot reconcile those values with the visible placement. | Display the actual reference point on the canvas and calculate its coordinates consistently across transforms. |
| 00:26–00:28 | Med | Oversized width input (`99999`) reverts to **135.81 mm** with “Max 10000 mm,” whereas negative width changes to **1.00 mm**. The two limits produce inconsistent outcomes. | Apply one predictable validation policy to both limits and explain whether the value was rejected or adjusted. |
| `05-negative-width.png` | Med | The **“Min 1 mm”** validation popup completely obscures the Height value and its stepper. The maximum-width message does the same at 00:26. | Put validation feedback alongside the affected field or in reserved inline space. |
| 00:27–00:36 | Med | Clamping Width to 1 mm reduces the nested rectangles to an almost invisible vertical line. The validation message disappears while the extreme geometry remains. | Retain the previous valid dimension on invalid entry, or show persistent adjustment feedback with an Undo action. |
| `07-shear80.png` | Low | The degree symbols beside Angle and Shear are extremely small and faint compared with the millimetre labels. | Increase unit contrast and use consistent unit typography and alignment. |

## IMPROVEMENTS

| Time / screenshot | Severity | Finding | Suggested fix |
|---|---|---|---|
| 00:27–00:28 | High | Changing Width from 135.81 to 1 mm also changes X from **100.00 to 167.40 mm**. The resize is evidently centre-based, but there is no visible resize-anchor control in Properties. | Add an RDWorks-style nine-point reference selector controlling numeric resizing and positioning. |
| 00:37–00:39 | High | After rotation and shear, Width and Height still read **135.81 × 128.72 mm**, even though the selection spans roughly **730 × 550 mm** on the bed. Students checking material fit could easily misinterpret these numbers. | Distinguish local dimensions from the transformed footprint. Show the actual bounding-box dimensions. |
| 00:38–00:39 | Med | Applying 80° shear dramatically stretches the object and relocates it against the origin. There is no visible explanation for the relocation. | Show a transform pivot and explicitly indicate when placement is adjusted to keep artwork inside the bed. |
| 00:22–00:25 | Med | The numeric entry area is narrow, with the minus/plus controls consuming a large share of each field. The pointer also obscures digits during editing. | Widen the editable portion and select the entire value on intentional field activation. |
| `05-negative-width.png` | Med | **Fixed Ratio** is a separate switch above the dimensions, with little visual connection to Width and Height. | Place a linked/unlinked chain control between the dimension rows and label it “Lock aspect ratio.” |
| 00:24–00:38 | Med | Each property has the same curved-arrow reset icon. It is unclear whether resetting restores the imported value, the previous edit, or zero. | Provide property-specific tooltips such as “Restore original width (135.81 mm)” and “Reset rotation to 0°.” |
| `07-shear80.png` | Low | “Relative to REF0 origin” appears twice, while the meaning of the position anchor remains unspecified. | Group X and Y under a single reference-origin heading and use the recovered space for an anchor indicator. |
| `07-shear80.png` | Low | At extreme shear, the magenta cut paths, dashed selection outline and blue handles become difficult to distinguish. | Increase selected-path contrast and provide a convenient Zoom to Selection command. |

**Priority:** Resolve the coordinate/anchor ambiguity first, followed by consistent numeric validation and a transformed-footprint readout. Those have the greatest potential to prevent incorrect placement and sizing.
