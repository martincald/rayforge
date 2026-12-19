# Astra (GPT 6.3 astra via Codex) raw answer, session 02

_Verbatim final answer. Question and attachments: the session clip and the listed full-size shots (see FINDINGS.md). Not yet verified; verification is in FINDINGS.md._

I reviewed sampled frames across the full **02:58 recording** and inspected the full-resolution screenshots. The recording ends before the corrupt-file tests, so those findings use screenshots 17–19.

## BUGS

| Time / screenshot | Severity | Finding and suggested fix |
|---|---|---|
| 01:40, 02:35 | **High** | **New project retains the previous selection.** The artwork disappears, but blue selection handles and the Multiple Items inspector remain. At 01:40 it still reports four items measuring 110 × 70 mm. Clear selection and reset the inspector when replacing the document. |
| 01:40, 02:35, 02:58 | **High** | **Stale machining time on an empty project.** Preview reads ~02:22, ~01:23 and ~00:28 respectively, despite the new project having no operations. Invalidate the previous job estimate and hide Preview until a valid job exists. |
| `17-trunc-svg-dialog.png` | **High** | A malformed SVG produces two competing diagnoses. The XML parser reports an unclosed token, then SwiftCut recommends converting text to paths and switching to Trace Mode. Suppress the generic vector fallback when parsing fails. |
| `10-dxf-dialog.png`, `11-dxf-result.png` | **Med** | All three DXF layers show **No operation** before import. Afterwards the imported layer cards have operation icons and Preview reports ~06:49. Make the effective operation assignments explicit before confirmation and consistent afterwards. |
| `03-import-dialog.png`, `10-dxf-dialog.png`, `17-trunc-svg-dialog.png` | **Med** | The selected **Import as** value is truncated to “By source layers and …” despite considerable unused space in the row. Let the dropdown expand or shorten the option label. |
| `11-dxf-result.png` | **Med** | The floating Workflow and Multiple Items panels obscure the right-hand portion of the DXF selection and its bounding box. Reserve space for inspectors when fitting artwork, or allow them to dock outside the bed. |
| `11-dxf-result.png` | **Med** | The empty **Layer 1** remains highlighted and its Workflow shows zero steps while 200 imported objects are selected in other layers. Activate the imported layer or show a clearly labelled multi-layer selection state. |
| `18-empty-dxf-dialog.png` | **Med** | A spinner is visible beside Cancel while the invalid-DXF error is already displayed. End the busy indication when reporting a terminal import failure. The still cannot establish how long it persists. |
| `03-import-dialog.png`, `17-trunc-svg-dialog.png` | **Low** | The settings pane cuts off at the Threshold controls without an obvious visible scroll indicator. The error banner reduces the available height further. Show a persistent scroll affordance or collapse unavailable sections. |
| `03-import-dialog.png` | **Low** | Disabled Trace Settings switches remain pale blue and visibly switched on while Original Vectors is active. This makes mutually exclusive processing modes look simultaneously active. Hide the inactive mode’s settings or use a clearer disabled appearance. |
| `11-dxf-result.png` | **Low** | The layer headers truncate their secondary labels to “…” even for short names such as LAYER1. Reallocate header space or move secondary information onto a second line. |

## IMPROVEMENTS

| Time / screenshot | Severity | Finding and suggested fix |
|---|---|---|
| 00:10, 01:00, 01:25, 01:50, 02:20, 02:42 | **High** | **No visible physical dimensions in the import preview.** Students need to verify real-world size before accepting SVG, DXF, AI or PNG artwork. Show width × height in mm, detected source units, scale and whether the artwork fits the laser bed. |
| 01:50 / `10-dxf-dialog.png` | **High** | The DXF preview contains tiny colored specks against a relatively strong checkerboard. Individual geometry is practically impossible to inspect. Add zoom, pan, Fit All, Fit Layer and a solid-background option. |
| 01:50 / `10-dxf-dialog.png` | **High** | The preview uses green, orange and cyan, but the layer rows have no matching color swatches. An RDWorks user cannot readily associate geometry with its operation. Add matching swatches and highlight the corresponding preview geometry on hover. |
| 00:20, 01:05, 01:30, 02:25, 02:45 | **Med** | Small imported designs appear near the center of a nearly empty bed. Their details become hard to verify immediately after import. Offer **Zoom to imported objects**, with a one-click return to the full bed. |
| 01:55–02:05 | **Med** | The DXF creates long lists of identically named `shapes200.dxf` objects. With 200 objects selected, the lists provide little identification. Group them under collapsible source-file entries with object counts and meaningful child names. |
| 01:55–02:05 | **Med** | Only three layer cards fit beside the machine controls, including the empty default layer. The third imported DXF layer requires horizontal scrolling. Reuse the empty initial layer and provide an obvious overflow indicator or compact layer list. |
| `03-import-dialog.png` | **Med** | **Import as**, **Create a SwiftCut layer per source layer**, and the disabled **Layer Source** control present overlapping concepts. Consolidate these into a clear grouping choice and a destination-layer choice. |
| 02:42 | **Med** | PNG import puts **Import Whole Image** inside Trace Settings, with tracing controls disabled underneath. Present two explicit choices, **Import as raster** and **Trace to vectors**, then expose only the relevant settings. |
| `17-trunc-svg-dialog.png`, `18-empty-dxf-dialog.png` | **Med** | Error messages expose XML parser details and `DXFStructureError: missing EOF tag` without a straightforward recovery path. Lead with a plain-language explanation, offer **Choose Another File**, and put technical details in an expandable section. |
| `19-trunc-ai-dialog.png` | **Med** | The truncated-AI test shows an ordinary preview, enabled Import button and no warning. If the importer recovered partial artwork, disclose that and ask the student to verify completeness. The screenshot alone cannot establish whether geometry was lost. |
| `03-import-dialog.png`, `10-dxf-dialog.png`, `19-trunc-ai-dialog.png` | **Low** | The generic **Import Image** title provides no filename or format confirmation. Include the selected filename in the header, particularly useful when comparing several versions of a design. |
| 00:00–02:58 | **Low** | The persistent **Laser disconnected. Retrying…** banner occupies a full-width row throughout offline design work. Use a compact connection indicator in the Machine panel and reserve the prominent banner for actions requiring a connection. |

**Fix first:** the stale document selection and machining estimate, contradictory SVG error guidance, and ambiguous DXF operation assignments. Those are the issues most likely to undermine confidence in what SwiftCut is actually going to cut.
