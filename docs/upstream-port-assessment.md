# Upstream port assessment: Rayforge 1.9.2 to 1.14.0

Package A of the upstream-port review. Branch `feat/upstream-ports`.
Nothing was ported and no test suite was run. Everything below was read
from code (ours and upstream), plus a few tiny import checks against the
pinned environment (raygeo 1.38.3).

## Sources and method

- Upstream remote `upstream`, fork point `c52fcbc` (= tag 1.9.1), stable
  source tag `1.14.0`. Betas of versions <= 1.14.0 were read for their
  changelog text only. Upstream pins raygeo 1.76.0; we pin 1.38.3.
- Changelog sections 1.9.2 to 1.14.0 (all read), then
  `git diff 1.9.1 1.14.0 -- rayforge/<path>` and `git show <hash>` per
  feature. Our side: `graphify query` (the graph is noisy; I used it to
  find the modules), then direct reads of `swiftcut/`.
- Upstream history was rebased: several commits in `1.9.1..1.14.0` are
  copies of work already inside 1.9.1 (cross-hatch, step context menu
  Delete, color rules, finer line spacing). Those rows say "have it".
  Always check the 1.9.1 tree, not only `git log`.
- Hash = short upstream hash of the commit that introduced the feature
  (first, then follow-ups). File paths are upstream `rayforge/...`; "Ours"
  is the `swiftcut/...` equivalent.

## How to read the verdicts

- PORT NOW: size S or M, no raygeo newer than 1.38.3 (or a trivial
  Python stand-in), no new GPL/AGPL dependency, not a removed feature,
  no edit inside a protected path, real student value.
- DEFER: worth keeping on the list but blocked (raygeo upgrade, protected
  path, owner decision, size L, or needs a repro first).
- SKIP: we have it, it was removed from SwiftCut, forbidden dependency,
  or no student value.
- Size S < ~150 changed lines, M < ~600, L above. Counts include the
  feature code but not translations.
- "Protected" = CLAUDE.md section 7 (Ruida driver, job path, jog panel,
  layer/step system, theme/layout tokens, MOTION_AUDIT).

## Key findings (read these first)

1. **Dead controls in our pipeline (needs owner OK, `intent_builder.py`
   is protected).** `IntentBuilder._transformer_settings()` takes no
   step, so (a) the step's *Bidirectional Scan Offset* field
   (`raster_page.py:392`) never reaches `BidirScanOffsetTransformer`
   (it reads `bidir_x_offset_mm` from settings, never set) and (b) the
   contour step's *Tab Power* slider never reaches the tab generator,
   so every tab is a plain gap. Upstream fixed both (013e9857d for #307,
   30856de74 for #667): pass `step` into `_transformer_settings`, add
   `cut_speed`, `power`, `tab_power`, `bidir_x_offset_mm`, and put the
   bidir inputs in the compute cache key. About 20 lines plus tests.
   No raygeo change. Row 27.
2. **F-03 confirmed by code.** Hidden layers are still cut:
   `intent_builder.py` only tests `step.visible` (lines 192, 201, 448,
   754) and stock/item visibility; nothing reads `layer.visible`.
   Characterization test:
   `tests/pipeline/test_intent_builder.py::test_hidden_layer_is_still_in_the_job_until_owner_approves_exclusion`.
   Upstream 1.14.0 behaves the same (no `layer.visible` in
   `rayforge/pipeline/`). Side effect found: `doceditor/job_history.py`
   `job_layers()` skips hidden layers, so the job history record says a
   hidden layer was not cut when it was. Upstream also dims a hidden
   layer in the list (87f0129e9, one line), which makes "hidden" look
   like "off". Do not port the dimming until F-03 is decided. Row 37.
3. **SVG files with a DOCTYPE fail to import in our tree** ("SVG contains
   no geometry or dimensions."), tested with a minimal Illustrator/Affinity
   style header. Upstream fixed it by bumping raygeo to 1.58.2 (de038c17c).
   Stripping a plain `<!DOCTYPE ...>` in `SvgImporter.__init__` makes the
   same file import (tested). Old Illustrator files declare entities in an
   internal subset; those would still need raygeo 1.58.2 or entity
   expansion (not tested, no sample file). Row 9.
4. **Recent-file names are shown wrong** (`main_menu.py:293`): a file
   `my_laser_job.ryp` shows as `mylaserjob.ryp` (underscores become
   mnemonics) and `&` shows as `&amp;`. Upstream fix ef7f7979f is 6 lines.
   Row 41.
5. **Config and machine files are written non-atomically**
   (`core/config.py:419`, `machine/models/manager.py:356`). A power cut
   during save truncates the file, and users cannot recreate machines.
   Upstream d31cbe07c adds `shared/util/atomic.py` (stdlib + yaml).
   Row 30.
6. **Perfectly horizontal/vertical workpieces cannot be selected**
   (`ui_gtk/canvas/element.py:1061`, height 0 fails `0 <= y < height`).
   Upstream d539cb727. Row 39.
7. Upstream's inline rename (double-click, F2, Rename in menu) renames
   workpieces and groups, **not layers**. Layer rename stays in the layer
   settings dialog upstream, as in ours. A double-click/F2 rename of the
   layer header would be a new SwiftCut feature (the layer name picks the
   step), not a port. Row 36.

## Table

| # | Feature | Up ver | Upstream files (commit) | Student value | Ours would touch | Newer raygeo? | New deps (license) | Size | Risk | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|
| | **Import** | | | | | | | | | |
| 1 | `.ai` (PDF-compatible only) | 1.13.0b1 | `image/postscript/importer.py` AiImporter (d0a009be9) | Illustrator files | `image/pdf/importer.py`, `image/__init__.py`, `data/*.desktop`+`.xml` mime | no | none (pymupdf existing, AGPL) | S | low; register `.ai`, accept only a `%PDF` header, clear error otherwise | PORT NOW: no Ghostscript, PDF path we already have |
| 2 | `.eps` `.ps`, pre-v9 `.ai` | 1.13.0b1 | same commit; `ghostscript.py` runs `gs -sDEVICE=pdfwrite` via subprocess | rare | n/a | no | Ghostscript (AGPL, external exe, not in pixi.toml) | M | forbidden dep, cannot be bundled in the Mac .app | SKIP: AGPL, optional external binary students would not have |
| 3 | SVGZ | 1.13.0b1 | `image/svg/importer.py` gzip unpack in `__init__` (d376651a7) | Inkscape saves | `image/svg/importer.py`, mime/desktop data | no | none (stdlib gzip) | S | low; our SvgImporter is changed (build_tree), the hook is in `__init__`, check merge | PORT NOW |
| 4 | HPGL `.plt` `.hpgl` | 1.13.0b1 | `image/hpgl/{importer,parser,renderer}.py` (1e3163406) | RDWorks/Corel `.plt` files | new `image/hpgl/`, `image/__init__.py`, dialog filter | no (raygeo `Geometry` only) | none (ezdxf existing, MIT) | M | HpglImporter subclasses DxfImporter; ours added `build_tree` (import tree), so override it (return None) or the DXF tree code runs on HPGL | PORT NOW |
| 5 | GIF, TIFF, WebP bitmaps | 1.13.0b1 | `image/bitmap/{importer,renderer}.py` (27c4bb7de) | photos/logos from web | new `image/bitmap/`, `image/__init__.py` | no | none new (pyvips/libvips existing, LGPL) | S | libvips has gif/tiff/webp loaders on linux (checked); NEEDS-OWNER: confirm on the osx-arm64 bundle | PORT NOW |
| 6 | Reload/relink changed source, watcher | 1.13.0b1 | `doceditor/{reload_cmd,source_watcher}.py`, `ui_gtk/doceditor/{source_changed_dialog,source_reload}.py` (4e3b90006, f8dee9efb, 0fa62b25d, 6dc0e4157) | re-save in Inkscape, see update | `core/source_asset.py`, `workpiece.py`, `doceditor/editor.py`, import tree, mainwindow | no | none | L (~1.1k lines) | ours has import tree, cross-layer groups, layer-name step mapping; reload must rebuild them | DEFER: L, needs design against our import tree |
| 7 | SVG color rules to step types | pre-1.9.1 | `ddaa0e5b1` is a rebased copy | color picks step | present: `doceditor/step_cmd.py:490`, `import_dialog.py:650` | n/a | n/a | n/a | n/a | SKIP: already in SwiftCut |
| 8 | Import dialog remembers last Layer Source | 1.14.0 | `core/config.py`, `import_dialog.py` (5f5dcd52f) | one less click per import | `core/config.py`, `ui_gtk/doceditor/import_dialog.py` | no | none | S | low; dialog is ours-modified, hand-merge | PORT NOW |
| 9 | SVG with `<!DOCTYPE>` imports | 1.12.0 | raygeo 1.58.2 bump (de038c17c) | Affinity/old exports fail today | `image/svg/importer.py` (strip DOCTYPE) | upstream fix = raygeo 1.58.2; Python strip works on 1.38.3 (tested) | none | S | low; entity-declaring internal subsets not covered | PORT NOW: Python strip + test; keep raygeo bump out |
| 10 | SVG viewBox-only, no width/height | 1.12.0b1 | `svg_base.py`, `svgutil.py` (c67cc0a27) | n/a | n/a | n/a | n/a | n/a | tested: ours imports it at 26.46x13.23 mm for 100x50 | SKIP: already works (DPI row) |
| 11 | LightBurn `.lbrn2` fixes (#664 #665 #666) | 1.14.0b1 | `image/lightburn/importer.py` (5029aac3c, b0926be1c), `image/assembler.py` (9a7c91404) | no silently dropped paths, distinct layer colors | `image/lightburn/importer.py` (identical to 1.9.1, applies clean), `image/assembler.py` (+6 lines), `core/color.py` has `pick_unused_color` | uses `Geometry.close_gaps(tolerance=)`, exists in 1.38.3 (kwarg not run) | none | S-M | low; assembler is diverged | PORT NOW |
| 12 | DXF "Flatten Z" switch | 1.13.2 | `image/dxf/importer.py`, `import_dialog.py` (b70d35845, 3193936b3, 9488bd582) | 3D CAD exports | `image/dxf/importer.py`, `import_dialog.py`, `structures.py` | no (`Geometry.transform` with a 4x4 works, tested) | none | S | adds a dialog row; our Ruida encoder does not use Z (read only) so value is low | DEFER: low value on 2D CO2; revisit if a student hits it |
| | **Laser, steps, optimizer** | | | | | | | | | |
| 13 | Raster default threshold 254 | 1.12.0b1 | `steps/raster_step.py` (87b0a6def) | only pure white stays unburned | `builtin_addons/rayforge-addon-laser/.../raster_step.py:141` | no | none | S | change only the new-step default, NOT the `from_dict` fallback (line 348) or old projects change output; threshold row only shows in constant-power mode | PORT NOW |
| 14 | Dithering: Atkinson, Stucki, JJN, Sierra x3, Burkes, Newsprint, Halftone, serpentine, Min Feature Size, Linear Light; sample interval mode-aware | 1.13.0b1, 1.14.0 | `image/dither.py`, `raster_step.py`, `raster_page.py` (6f5f647ab, ebe11ac15, 27cbfbd15, f9dbec18f, 3205c2416, 3ff82f694) | photo engraving | `image/dither.py`, raster step+page | YES: `apply_error_diffusion_dither`, `apply_halftone_dither`, `apply_newsprint_dither` missing in 1.38.3 (pin 1.61.0 when added; 1.74.0 for sRGB options) | none | M + raygeo bump | numpy per-pixel diffusion in Python is too slow to vendor | DEFER: needs raygeo >= 1.61 |
| 15 | Cross-hatch fill | pre-1.9.1 | `7af141649` rebased copy | | present: `raster_step.py:151` | n/a | n/a | n/a | n/a | SKIP: already in SwiftCut |
| 16 | Reorder Scan Lines default off (banding, #686) | 1.14.0 | `optimize_transformer.py` (b72ef13d8) | even raster rows | post addon `optimize_transformer.py` | YES: `OptimizeSpec` has no `reorder_scanlines` in 1.38.3 (raygeo 1.76) | none | S + raygeo bump | job content change; not verified whether our Optimize reorders raster rows | DEFER: raygeo >= 1.76; check for banding on the real machines first |
| 17 | Acceleration-aware scanline merging | 1.13.0b1 | `optimize_transformer.py` (77b668c1a) | faster raster/cut jobs | post addon optimizer | YES: `raygeo.ops.transform.merge_scanlines` absent (pin 1.59.0) | none | M | changes job output on the Ruida path | DEFER: raygeo bump + bench check |
| 18 | Optimize: Choose Best Start Point, Prefer Corners | 1.13.0b2 | `optimize_transformer.py`, `optimize_group.py` (215e76014) | hidden seam | post addon | YES: `OptimizeSpec` lacks both fields | none | S + raygeo bump | reorders cut starts; audit `docs/process-ordering-audit.md` | DEFER: raygeo bump |
| 19 | Offset Fill step | 1.13.0b2 | `steps/offset_fill_step.py`, `offset_fill.py`, `offset_fill_page.py` (91567aa04, 1729eeb77) | fill by rings | laser addon step registry, worker | no: `concentric_offsets(geom, step, max_passes, min_area)` exists and is positional-compatible | none | M | new step type = layer/step system and layer-name to step mapping; many cut lines on CO2 | DEFER: protected step system, low value next to raster fill |
| 20 | Perforation post-processor (Contour) | 1.13.0b1 | `perforation_transformer.py`, `perforation_group.py` (260cf5c95, e2e73efa8) | fold/tear lines in card, leather | post addon `transformers/`, `widgets/`, `worker.py` | no: uses `TabsSpec(clips, tab_power=0.0, original_power=1.0)` which 1.38.3 has | none | M (~210 lines) | per-workpiece transformer, not the step system; gaps go through the existing tab path to the Ruida encoder; check output in the simulator | PORT NOW |
| 21 | Frame at 0% power | 1.12.0b1 | `machine/cmd.py`, `machine/models/machine.py` (61563dffa) | position without firing | `machine/cmd.py:307`, `machine/models/machine.py:1259` (`can_frame`) | no | none | S | our frame goes through the Ruida encoder (min-power floor, Ruida job path); a 0% frame might still fire at the floor. Needs a simulator/bench check | DEFER: owner bench test, protected encoder behavior |
| 22 | Frame round corners (Frame step) | 1.12.0b1 | `frame_step.py` (feae2dcaf) | rare | frame step | YES: `FrameSpec` has only `offset_mm`, `cut_side` in 1.38.3 (pin 1.55) | none | S + bump | step system | DEFER: raygeo bump, low value |
| 23 | Frame "Include Overscan Margin" popover | 1.13.0b1 | `frame_popover.py` (87fe0b1d5, 4144ebc1c) | n/a (our frame is a bounding box) | n/a | YES (1.65 `powered_rect`) | none | S | n/a | SKIP: our Frame has no overscan |
| 24 | Crop to Stock offered on Engrave | 1.13.0b1 | `raster_step.py` (99dc3b263) | clip raster to sheet | raster step transformer list | no | none | S | step system | DEFER: low value |
| 25 | Material test: Line Interval 0 exhausts memory (#620) | 1.13.0b5 | `steps/material_test.py` (e3bad75d8) | no OOM crash | `.../steps/material_test.py:84` (`is not None` lets 0.0 through) | no | none | S (1 line + test) | low | PORT NOW |
| 26 | Scanline merge restores power (#639) | 1.13.1 | raygeo 1.67.2 only (21d333ff3) | n/a for Ruida encoder (unverified) | none (inside raygeo) | YES (1.67.2) | none | n/a | | DEFER: arrives with a raygeo upgrade |
| 27 | Forward step settings to transformers: Tab Power and Bidirectional Scan Offset were dead (#667, #307) | 1.13.0b1, 1.14.0b1 | `pipeline/intent_builder.py` (013e9857d, 30856de74) | two dead controls today | `swiftcut/pipeline/intent_builder.py` `_transformer_settings`, `_build_transformer_specs`, compute payload key | no | none | S (~20 lines + tests) | **protected path** (job path file) | DEFER: needs owner approval; highest value of the deferred set, do it first if approved |
| 28 | Speed-dependent bidirectional offset table | 1.13.0b1 | `machine/models/bidir_offset.py`, `machine.py`, `intent_builder.py`, advanced settings UI (a22d5c73f, 4f626b0ce) | CO2 skew grows with speed | machine model, intent_builder, advanced prefs | no | none | M | protected (intent_builder); Ruida controllers also have their own offset table | DEFER: protected; do row 27 first |
| | **Machine, canvas, UI** | | | | | | | | | |
| 29 | Move head to clicked point / typed X,Y, Ctrl+M | 1.12.0b1 | `ui_gtk/machine/move_to_popover.py`, `driver.py`, `cmd.py`, actions (dda71077d, 08727a150, 3986dc78b) | quick positioning | `bottom_panel.py:692` already calls `machine_cmd.move_to`; jog panel, canvas menu | no | none | M | **jog panel behavior is protected**; moves at jog speed with no soft-limit proof in ours; Ruida `move_to` exists (`ruida_driver.py:1518`) | DEFER: owner decision; it is a jog-panel change |
| 30 | Atomic saves with backups: config, machines, recipes | 1.12.0b1 | `shared/util/atomic.py` (new, 93 lines), `core/config.py`, `core/recipe.py`, `recipe_manager.py`, `machine/models/manager.py` (d31cbe07c) | a power cut cannot destroy machine config (users cannot create machines) | same four files | no | none (stdlib + yaml) | S-M (~250 lines with tests) | `machine/models/manager.py` is not under `machine/driver/ruida/**`; machine yaml format unchanged | PORT NOW |
| 31 | Path clean-up: Close Paths, Join Open Paths, Delete Duplicates, Break Apart | 1.13.0b1 | `core/path_cleanup.py` (pure Python, 321 lines), `doceditor/path_cleanup_cmd.py`, `ui_gtk/{actions.py, main_menu.py, canvas2d/context_menu.py, doceditor/path_tolerance_dialog.py}` (9849c7b01, 63748b273, 550e17603) | open DXF paths and doubled lines (double cuts) | `doceditor/`, `core/`, `ui_gtk/actions.py`, `main_menu.py` (Object menu has only Split), `canvas2d/context_menu.py` | no, if the original pure-Python version (9849c7b01) is ported; c4f43af60 later moved it to `Geometry.close_open_contours/join_open_contours/remove_duplicate_contours`, absent in 1.38.3 | none | M | adds menu items; keep them out of the toolbar to leave layout tokens alone | PORT NOW: take the pure-Python commits, not c4f43af60 |
| 32 | Sketcher: Polygon tool, boolean ops, arrays, offset | 1.11.0 to 1.13.0b2 | `rayforge-addon-sketcher/...` (97c96ce5c and many) | n/a | n/a | n/a | n/a | n/a | sketcher removed from SwiftCut | SKIP: removed feature |
| 33 | Node editing of imported paths | 1.13.0b2 | `doceditor/node_edit_cmd.py` (98), `ui_gtk/canvas2d/node_editing.py` (2975777f1, cc1d71ac9) | tweak a path | canvas2d, edit commands | YES: `move_node`, `delete_node`, `insert_node`, `set_segment_curve` absent from `Geometry` in 1.38.3 | none | L | canvas input, undo | DEFER: raygeo bump and L |
| 34 | Configurable mouse gestures page | 1.13.0b1 | `ui_gtk/gestures/*`, `settings/gesture_preferences_page.py` (1ef413511, 94383a693) | niche (missing middle button) | canvas input, settings | no | none | L | canvas input and settings layout | SKIP: simple beats powerful |
| 35 | Inline rename of workpieces/groups (double-click, F2, menu) and its crash fixes (#633, #571, #582) | 1.9.3, 1.13.0b2, 1.13.1 | `workpiece_row.py`, `group_row.py`, `layer_column.py`, `edit_cmd.rename_item` (59654db52, 85731eb31, f96819b93, bbd2ce7f4) | tidy names | the same files in `ui_gtk/doceditor/` (layer_column.py differs from 1.9.1 by 229 lines) | no | none | M | the crash fixes only matter once the editor exists; layer panel layout tokens | DEFER: low value, port as one bundle if wanted |
| 36 | Inline rename of **layers** | not in 1.9.2-1.14.0 | upstream renames items only; layers use the settings dialog (ours has `layer_settings_dialog.py`) | would help: layer name picks the step | `layer_column.py` header | n/a | n/a | n/a | would be new SwiftCut work | SKIP: nothing to port (suggest as an original feature) |
| 37 | Dim hidden layers | 1.10.0 | `layer_column.py` (87f0129e9, 2 lines) | shows layer is off | `layer_column.py:449` | no | none | S | makes "hidden" look like "off" while F-03 (hidden layers are cut) stands | DEFER: only with the F-03 owner decision |
| 38 | Step context menu (rename, delete) | pre-1.9.1 | `workflow_row.py` (636548ca3 is a rebased copy) | | present: Delete at `workflow_row.py:464`; step rename is in the step settings title (`step_settings/pages/base.py:73`); upstream has no rename in the menu | n/a | n/a | n/a | n/a | SKIP: have it |
| 39 | Flat (zero-height/width) elements selectable | 1.13.0b5 | `ui_gtk/canvas/element.py` (d539cb727) | straight cut lines can be clicked | `ui_gtk/canvas/element.py:1061` | no | none | S (~50 lines) | canvas hit test, no layout change; hand-merge (our file differs by 65 lines) | PORT NOW |
| 40 | Usable resize handles on flat elements | 1.13.0b5 | `canvas/region.py`, `overlays.py` (085e2dc87, 0f4a4570d) | | `canvas/region.py` (ours differs by 175 lines) | no | none | M | canvas input | DEFER: depends on row 39, diverged files |
| 41 | Recent-file menu labels: `_` and `&` shown wrong | 1.13.0b2 | `ui_gtk/main_menu.py` (ef7f7979f) | `my_file.ryp` shows `myfile.ryp` today | `ui_gtk/main_menu.py:293` | no | none | S (6 lines + test) | none | PORT NOW |
| 42 | Multi-select X/Y spin hang (#594) | 1.13.0b2 | `item_properties.py`, `pref_rows/{base,unit_spin_row}.py` (0cab65009) | possible app hang on nudge | `item_properties.py` (no idle deferral present) | no | none | S-M | not reproduced in ours | DEFER: reproduce first |
| 43 | Line Spacing arrows step 0.1 (#629) | 1.13.0 | `raster_step.py` (3e73e2521) | | present: `raster_page.py:329` already steps 0.01 | n/a | n/a | n/a | n/a | SKIP: have it |
| 44 | Pango text on canvas (#507) | 1.13.0b1 | several | non-Latin text | n/a | n/a | n/a | M | | SKIP: no student value |
| 45 | File chooser errors surfaced (#649) | 1.13.2 | 10 files (d56932c5b) | flatpak portal only | | no | none | S | | SKIP: flatpak case; Mac app uses native chooser |
| 46 | Job generation failure surfaced, no endless wait (#596) | 1.13.0b3, 1.10.2 | `pipeline/pipeline.py` etc. (24a325b7f) | avoids a stuck Send | `swiftcut/pipeline/` | no | none | S | **protected** job path; not reproduced in ours | DEFER: owner approval and repro |
| 47 | Workpiece X/Y relative to corner, center, or reference point | 1.13.0b2 | `core/workpiece.py`, `item_properties.py` (3472d6041, #587) | | properties panel, workpiece | no | none | M | overlaps our placement engine | DEFER: low value |
| 48 | Step settings "Workpieces" tab | 1.13.0b1 | `step_settings/pages/workpieces.py` (e4654cc42) | | | no | none | S | exposes generated-content filter we do not use | SKIP |
| 49 | Modifier-key resync after focus loss | 1.11.0b2 | `canvas/canvas.py` (9701fd4ba) | Shift/Ctrl stuck | `ui_gtk/canvas/canvas.py` (differs by 924 lines) | no | none | S | diverged file | DEFER: reproduce first |

Rows skipped in one line each:

- Machine/driver: Ruida RPA driver, TCP, USB VID:PID binding, Z home
  mode, power-mode toggles, connection-mode wizard, controller identity
  logging, WCS fixes, jog-limit and soft-limit fixes, park position,
  axis reversal, ETA smoothing, frame as driver capability, and all
  GRBL/Smoothie/Marlin/raydriver/remote-machine work: our Ruida driver
  stays, other drivers removed, SKIP.
- Profiles: new device profiles (Falcon, Sculpfun, OMTech SH-G570, NEJE,
  FoxAlien, Monport), machine notes, dialect cleanup, device discovery,
  profile review: users cannot create machines, SKIP.
- Addons: Automation, Image Editing, job hooks, update-check switches,
  community-addon warnings, addon install errors: addon manager removed,
  SKIP.
- Remote machines and raydriver (1.14.0 headline): removed drivers, SKIP.
- Windows/Linux/macOS packaging (installer, WinGet, AppImage, deb gettext,
  OpenCV DLL, macOS freetype/libhvf): we ship a Mac PyInstaller build,
  none of these apply, SKIP. (Note for the owner: the macOS freetype
  fix #659 is about a build-time gate for minimum macOS version; our
  conda-forge freetype is not Homebrew, but a deployment-target check in
  the spec would be cheap. Not assessed further.)
- CNC, 3D canvas/simulator, rotary, camera, AI, machine wizard: removed.
- Translations, docs, screenshots, website: SKIP.

## Verdict counts

- PORT NOW: 14 (rows 1, 3, 4, 5, 8, 9, 11, 13, 20, 25, 30, 31, 39, 41)
- DEFER: 22 (rows 6, 12, 14, 16, 17, 18, 19, 21, 22, 24, 26, 27, 28, 29,
  33, 35, 37, 40, 42, 46, 47, 49)
- SKIP: 13 (rows 2, 7, 10, 15, 23, 32, 34, 36, 38, 43, 44, 45, 48)
- 49 rows total. Of the SKIPs, rows 7, 10, 15, 38, 43 are "already in
  SwiftCut".

## PORT NOW order, cheapest student-visible first

1. Row 41, recent-file labels (6 lines, `main_menu.py`, visible every
   launch).
2. Row 9, SVG with DOCTYPE (strip it before raygeo; SVG is the
   recommended format and these files fail outright today).
3. Row 39, flat elements selectable (`element.py`).
4. Row 13, raster threshold default 254 (new steps only).
5. Row 25, material test Line Interval 0 (one line, avoids an OOM).
6. Row 3, SVGZ (gzip unpack).
7. Row 8, remember last import Layer Source.
8. Row 1, `.ai` files saved with PDF compatibility.
9. Row 5, GIF/TIFF/WebP (after the Mac bundle loader check).
10. Row 30, atomic saves with backups (invisible until a power cut, then
    it saves the machine config).
11. Row 4, HPGL `.plt` (RDWorks/Corel plotter files; override
    `build_tree`).
12. Row 11, LightBurn `.lbrn2` fixes.
13. Row 20, Perforation.
14. Row 31, path clean-up (pure-Python version).

Before 1 to 14, if the owner approves touching `intent_builder.py`: row
27 (dead Tab Power and Bidirectional Scan Offset controls).

## Needs raygeo newer than 1.38.3

Checked against the installed 1.38.3 (`raygeo.image.dither` has only
`apply_bayer_dither`, `apply_floyd_steinberg_dither`,
`apply_minimum_run_length`). Upstream's version when the feature landed
is the pin at that commit, so the real minimum may be a little lower.

| Feature | What is missing in 1.38.3 | Upstream pin then |
|---|---|---|
| Dithering kernels, halftone, newsprint (14) | `apply_error_diffusion_dither`, `apply_halftone_dither`, `apply_newsprint_dither` | 1.61.0; sRGB options 1.74.0 |
| Scanline merging (17) | `raygeo.ops.transform.merge_scanlines` | 1.59.0 / 1.60.0 |
| Best start, prefer corners, reorder flag (16, 18) | `OptimizeSpec` fields (it has only `allow_flip`, `preserve_first`, `preserve_order`) | 1.76.0 for reorder |
| Frame round corners / powered rect (22, 23) | `FrameSpec` has only `offset_mm`, `cut_side` | 1.55.0 / 1.65.0 |
| Node editing (33) | `Geometry.move_node`, `delete_node`, `insert_node`, `set_segment_curve` | about 1.66 |
| Path clean-up, raygeo version only (31) | `close_open_contours`, `join_open_contours`, `remove_duplicate_contours` | 1.61.0 (not needed for the pure-Python port) |
| SVG DOCTYPE (9) | fixed inside raygeo | 1.58.2 (Python strip works instead) |
| Scanline power restore (26) | fixed inside raygeo | 1.67.2 |

Works on 1.38.3 (checked): `Geometry.transform` with a 4x4 matrix (Z
flatten), `Geometry.close_gaps`, `Geometry.grow`, `concentric_offsets`,
`TabsSpec(clips, tab_power, original_power)`. A single raygeo bump to
about 1.76 would unlock rows 14, 16, 17, 18, 22, 26, 33 together, but it
is a separate, bench-tested project (same major, newer API; encoder and
job output must be re-verified against `rdworks_reference.rd`).

## Dependencies

- No PORT NOW row adds a dependency. They use: stdlib (gzip, os.replace),
  ezdxf (existing, MIT), pyvips/libvips (existing, LGPL), pymupdf and
  pypdf (existing), PyYAML (existing).
- Existing copyleft already in `pixi.toml` (noted, not treated as new):
  pymupdf 1.28.2 (AGPL), poppler 26.7.0 (GPL).
- Ghostscript (row 2): AGPL, conda-forge has `ghostscript` for linux-64
  and osx-arm64, but it is a forbidden new dependency, and upstream calls
  it as an external executable that is not bundled. SKIP.
- Row 5: gif/tiff/webp loaders are present in the linux libvips (checked
  with `pyvips.type_find`). `SwiftCut.macos.spec` bundles only
  `libvips.42.dylib`; whether PyInstaller pulls in libtiff/libwebp/giflib
  for osx-arm64 was not verified here.
- Mime/extension registration for new formats: `data/*.desktop`
  `MimeType=` and `data/org.ilab.SwiftCut.xml`. The macOS spec has no
  document-type declaration to update.

## Could not verify

- Mac bundle contents for gif/tiff/webp (row 5): no Mac build here.
- Old-Illustrator SVGs that declare entities in a DOCTYPE internal subset
  (row 9): no sample file; only the plain DOCTYPE case was tested.
- Whether a 0% frame would stay dark through the Ruida encoder's
  min-power floor (row 21): needs the simulator or the machine, not run.
- Whether our Optimize reorders raster rows and causes the banding
  upstream saw (row 16), and whether the multi-select spin hang and the
  stuck-modifier bug reproduce in ours (rows 42, 49).
- Whether the missing `layer.visible` check is intended: F-03 is still an
  owner decision; I only confirmed the behavior and found that upstream
  has the same.
- `Geometry.close_gaps(tolerance=...)` keyword use in the LightBurn fix
  (row 11): the method exists, the exact call was not run.
- Line counts for sizes are from upstream diffs; our diverged files
  (`layer_column.py`, `canvas/*`, `import_dialog.py`, `assembler.py`) will
  need hand merges, so treat S as "S plus merge".
