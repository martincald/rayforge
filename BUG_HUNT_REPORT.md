# SwiftCut 0.4.0 bug hunt

## Not done, and still broken

1. **Which way up is a job? (JOB-01.) Not settled, and only you can settle
   it**, with one letter F on scrap (check 1 below). I changed no bytes.
2. **27 S1 bugs are known and not fixed.** Each needs your decision, a
   real controller or a newer raygeo, or was found too late in this round to
   be fixed with care. The ones I would worry about:

   | What happens | Id |
   |---|---|
   | A job larger than the bed, or placed over its edge, starts anyway | owner decision |
   | A hidden layer is still cut | owner decision |
   | Holes are cut after the outline, so the part can drop first | JOB-12 |
   | After a cable bump SwiftCut says idle while the laser cuts, and takes a new Start | LNK-05, LNK-08 |
   | Start pressed while Home still drives the head to its corner cuts the job on the way | LNK-24 |
   | A Start waits through a lost connection and then moves and cuts | LNK-23 |
   | Of two outlines in a PDF that touch at a corner, one is not cut | IMP-56 |
   | LightBurn layers with Output off are cut; a LightBurn cut's Min Power is dropped | IMP-05, IMP-52 |
   | A material test grid of 12 x 12 or more is a job the controller cannot read | ENC-02 |

3. **New with my fixes, and left in: neither fixed nor reverted.**
   - A speck finer than the laser's dot can shift where an engraving starts
     by a few mm (RAS-12, S3).
   - Two S1 cases in SVG files with CSS I would expect from web pages, not
     from drawing programs: a layer of invisible clones is cut (IMP-57), a
     stretched circle loses its color rule (IMP-58).
   - Small ones around saving and the second window: FIL-19, FIL-20, PLT-18,
     PLT-19.

   The two S1 cases were found after the code was frozen for the final proof;
   I left the others because they are rare and do little harm. Reverting the
   fixes would bring back bugs that are far easier to hit: mirrored
   photo rows (RAS-01), clones left out or cut unseen (IMP-48, IMP-49) and
   ovals cut as circles (IMP-50).
4. **Never tried:** a real laser, a Mac, Windows. The most important fix for
   the lab, sketch dimensions on the Mac (PLT-01), needs a new Mac build to
   be proven.
5. **The last fixes were read by a weaker second pair of eyes.** GPT 6.3 astra
   read the complete diff up to `84e2c5ef1`. It then hit its usage limit half
   way through its read of the fixes that followed (back at 6:23). What it
   had found by then is fixed, but for RAS-12. A Claude Opus 5.6
   agent that wrote none of the code read the rest.

## Safe to merge?

- **`bughunt/0.4.x`: safe to merge, not yet to ship.** It cures 118 faults, the
  whole suite and all UI files pass, and nothing I know of is worse than
  0.4.0 in a normal lesson. What is new and wrong is rare (item 3
  above). Before a build goes to the lab: cut the F (JOB-01), approve
  the changed job content, and try sketch dimensions on a Mac (PLT-01).
- **`ui/smoother` (`390b54854`): do not ship without this branch.** It still
  has the undo fault (UIS-04): 6 of 6 tests for it fail there.
- **Both together: safe to merge.** One conflict, in `STATUS.md`: keep both
  texts. The undo fix `8e04213c7` works in the merged code (the same 6 tests
  pass). Merge this branch first, then `ui/smoother`. The trial merge is in a
  scratch folder and committed nowhere.

| Severity | Fixed | Reported |
|---|---|---|
| S1 | 56 | 27 |
| S2 | 28 | 7 |
| S3 | 30 | 22 |
| S4 | 4 | 28 |
| All | 118 | 84 |

- Branch `bughunt/0.4.x`, from `783677c3a`. The code of 0.4.0 (`30ccfbf8b`)
  is the same as of that commit; only documents differ. Local, nothing
  pushed.
- Work by Claude Opus 5.6 in Claude Code. Reviews by GPT 6.3 astra (Codex)
  and, where it says so, Claude Opus 5.6.
- No laser and no Mac were used: only fakes, the simulator and bytes.

## What this means for the released 0.4.0

I ran the tests of the findings on the code of the tag `v0.4.0`. **All S1 and
S2 findings in the tables below are in the shipped PKG**, with these
exceptions: EDT-21, IMP-57 and IMP-58 came with my fixes; so did the machine
switch in JOB-18 (a project opened before the driver is ready had the fault
before; no test shows that half); and UIS-06 is
a bug of GTK on Linux, not seen on a Mac.

### Tell the lab now

0.4.0 has not reached the lab yet as far as `STATUS.md` says. If it has, or
if it must be used before a new build, these are worth a note on the wall.
The first five spoil parts in a normal lesson.

| Tell them | Because |
|---|---|
| **Do not set sizes in the sketcher.** Draw in another program, or measure the result with calipers before cutting material that matters. | PLT-01: the Mac app lacks a library, so dimensions and constraints are never applied |
| **For photos, set Scan Mode to Full Sweep.** | RAS-01: every other row is burnt mirrored. Tried on the code of 0.4.0: 25 of 50 rows mirrored with the default, none with Full Sweep |
| **Do not use tabs or perforation on imported drawings.** | EDT-01: the laser cuts across the part |
| **Switch Optimize off for plates with holes.** | JOB-12: holes are cut after the outline. Tried on 0.4.0: with Optimize off they come first |
| **After changing the layer order, an engraving setting, or Undo: save, quit, open again, then Start.** | JOB-04, JOB-05, THR-01, UIS-04: Start can send the job from before the change |
| **Check power, speed and operation of every layer after a LightBurn import**, and count the shapes after a DXF import. | IMP-01, IMP-02, IMP-05, IMP-06, IMP-07 |
| **In a PDF or AI, leave a small gap between outlines, or save the drawing as SVG.** | IMP-56: of two outlines that touch at a corner, one may not be cut. Tried on 0.4.0: 80 of 160 mm as PDF, all of it as SVG or with a gap of 0.5 mm |
| **After opening a saved project, or Undo of a recipe, look at Min Power** before Start and before raising Power. | RAS-02, RAS-10, RAS-11 |
| **While a job runs, touch only Stop. After Move To or Home, wait until the head stands still before Start.** | LNK-02, LNK-03, LNK-04, LNK-24 |
| **Stop pressed before the head moves does not cancel the job.** Watch the machine; press Stop again, or the machine's own stop. | LNK-01 |
| **If the USB cable came loose, do not press Start until the machine itself is still.** | LNK-05, LNK-08 |
| **Press Finish in the sketcher before New, Open or closing the window.** | FIL-02: the drawing is lost without a question |
| **Hidden layers are cut, and a job over the edge of the bed starts.** Delete what must not be cut; look at Go Scale first. | owner decisions |

### How likely?

The S1 bugs a normal lesson runs into: **JOB-01**, JOB-04, JOB-05, **JOB-12**,
RAS-01, RAS-02, **RAS-03**, RAS-04, RAS-07, EDT-01, IMP-01, IMP-02, IMP-06,
IMP-07, IMP-08, IMP-15 and PLT-01; of the S2 ones IMP-11, IMP-35 and
**FIL-02**. Bold ids are not fixed on the branch either. All others, by
likelihood, are under "Every S1 and S2 bug in 0.4.0" further down.

## JOB-01: what is known, and the test that settles it

**The finding.** On both lab profiles the job's bytes carry the drawing turned
by 180° against the direction the jog keys, Home, Go Scale and Test Cut move
the head: screen right is +X in a job and −X for the jog keys, and the same
for up and down. The controller only sees coordinates from the job's own
corner, so this shows as a part that comes out turned, never mirrored.

**Is that consistent with 0.2.0 and 0.4.0 cutting correctly on the real 614
and 626?** Yes, it can be, and the history does not refute it:

- 0.2.0 (`292bd2ae4`) sends the same orientation as 0.4.0: the same tests
  fail there. So nothing broke in between.
- Your start-corner checks tell something, if they were made with a **cut**
  job: the box of a job lands beside the head as its start corner says only
  if the job's axes run the way the jog keys move the head. If one axis ran
  the other way, the job would land a whole width or height off
  (`test_pipeline_orientation.py`). So the box is in the right place, and the
  "origin setting makes both agree" explanation is out: what is *inside* the
  box is then turned.
- A turned part is still a right part. A box, a gear or a coaster looks the
  same, and lettering is right as soon as you pick it up. It would not have
  been noticed unless someone compared it with the screen before lifting it.
- `rdworks_reference.rd` cannot decide it: it holds one oval of 17.04 x
  19.96 mm, which looks the same turned by 180°.
- If the corners were only checked with Go Scale, none of this follows: Go
  Scale is moves of the head, not a job.

I have not seen notes of how the October and November checks were made, so
the second point rests on an "if".

**The test.** An F of about 40 mm, on scrap, on both lasers. Jog the head to
the middle, Go Scale, Start, and look **before lifting it**. The jog panel's
right arrow says which way "right" is.

| The F, seen with the right arrow's direction as right | It means |
|---|---|
| Inside the Go Scale trace, turned upside down | The finding is real. Parts are right but turned; material with a grain, a print or an edge to match comes out wrong, and Test Cut's Choose Spot can land on the part |
| Inside the trace, as on the screen | My model of the machine is wrong and JOB-01 is no bug |
| A whole width and height away from the trace, as on the screen | The job's axes run against the jog keys: the start corner is wrong |

Until then nothing in the bytes should be changed.

## What my own fixes had broken

Three rounds of reviews found these. All are repaired, with the rests named in
the table; no fix was reverted, because each cured something worse than it
broke and the repair was small.

| What went wrong | Came with | Now |
|---|---|---|
| Opening a sketch again before Finish lost what was drawn | FIL-01 | fixed `f96e15aea` |
| A project in a folder that takes no new files could not be saved; one with two names was saved under one | FIL-03 | fixed `f45f58aea` |
| Four ways to a second window (read-only lock file, four ports taken, an answer in two pieces, two Windows accounts with one name; the last is older) | PLT fixes on the port and lock file | fixed `1c1b4a862`, `5ee42be63` |
| "Load failed" though the project was open (only with a made-up error) | the fix that keeps the old project | fixed `5a9cf0a6c`; one path left, FIL-18 |
| A picked Min Power lost on save when Power **equals** it | RAS-02 | fixed `f92b18ebe` (RAS-10) |
| Undo of a recipe forgot that Min Power was picked | RAS-02 | fixed `142d51f2f` |
| Ungroup put a tab on the neighbour's outline | EDT-06 | fixed `b5ff3c97d` (EDT-21) |
| A long formula in a sketch was refused | the limit on powers | fixed `c2b98440f`, `bf598e543` |
| A renamed sketch set its parts back to its own size; then, with the first repair, a changed fill did not reach them | FIL-01 | fixed `74f1b0257`, `e604ae24f` |
| A color with an Engrave rule was cut | IMP-15 | fixed `54a412dd3` |
| A turned engraving started up to 14 mm off its corner | RAS-01 | fixed `f7c839d0f`; specks left, RAS-12 |
| Clones that show were dropped, clones that do not were cut | IMP-48, IMP-49 | fixed `7d1977fdd`, `1d82660af`; one case left, IMP-57 |
| A stretched circle took on the CSS for paths; then, with the first repair, lost its color | IMP-50 | fixed `6f858e589`, `7c9b24dbf`; one case left, IMP-58 |

**The two S1 claims you asked about.**
(a) *Min Power lost on save:* real, both ways. With Power equal to the pick
it came with my RAS-02 fix; with Power below the pick it is in 0.4.0 too.
(b) *Ungroup puts a tab on the wrong outline:* real, and came with my EDT-06
fix. 0.4.0 dropped both tabs instead. Both are fixed, with tests that failed
before.

**The three SVG claims of the unfinished review.** All three are real and as
old as 0.4.0 (16 of 21 new tests fail on its code): a layer of only clones
is left out (IMP-48), what a clone hides is cut (IMP-49), a stretched circle
is cut as a circle (IMP-50). Fixed.


## Job content that is different now: please approve

No opcode was added and no number is scaled differently. The one change in
`ruida_encoder.py` cuts Bezier curves as short lines, the way it already did
arcs. The tests against `rdworks_reference.rd` pass unchanged, and the four
job hashes of `docs/perf/many-shapes-baseline.json` are the same on the final
head: no difference, so nothing to approve there.
What changed is what a job holds, where 0.4.0 cut something else than the
screen showed. Same document, before and after, measured again on
`ec8bf994c`, ilab-614 (ilab-626 gives the same differences where it ran; the
four SVG files ran on 614 only). The documents are in
`tests/hunt/job_corpus.py`.

| Document | Bytes | Laser on, mm | Head path, mm | Highest power | SHA-256 before, after | Because of |
|---|---|---|---|---|---|---|
| plain, settings, far_apart, engrave_constant, engrave_dither, engrave_invert, reopened_min_power, svg_round_circle | same | same | same | same | identical | |
| shear | 705, 705 | 339.8, 341.5 | 340, 342 | 45 % | `9d571294`, `54a5b336` | JOB-03: the shear was left out |
| nested_groups | 695, 695 | 302.9, 330.3 | 303, 330 | 45 % | `7bd68c8d`, `3bbfdff5` | JOB-03: turned part in a stretched group |
| tabs | 15990, 15974 | 386.4, 330.6 | 386, 331 | 45 % | `1456e680`, `f81535fb` | EDT-01: 56 mm of cuts across the part are gone |
| ungrouped_tab | 611, 625 | 600.0, 597.0 | 600, 597 | 45 % | `6d20c368`, `89d13bff` | EDT-06, EDT-21: the 3 mm tab is kept |
| engrave_default | 3494, 3880 | 1908.0, 1908.2 | 1920, 2919 | 20.8, 20.0 % | `9ce2cd9e`, `83e30e1f` | RAS-01 rows, ENC-01 power |
| engrave_power_51 | 3494, 3880 | 1908.0, 1908.2 | 1920, 2919 | 50.2, 51.0 % | `0b017f99`, `133a9e89` | RAS-01, ENC-01 |
| engrave_cross_hatch | 5291, 6973 | 3828.0, 3828.1 | 3840, 5837 | 20.8, 20.0 % | `2d510d41`, `eadf4ead` | RAS-01, ENC-01 |
| engrave_45 | 6454, 6156 | 1884.2, 1886.8 | 1915, 2893 | 20.8, 20.0 % | `e8343442`, `2944eb82` | RAS-01, ENC-01 |
| two_layers | 7398, 8604 | 5122.3, 5123.7 | 5152, 7603 | 60 % | `452b69f4`, `5ddf9e61` | RAS-01, ENC-01; the traced outline is 32.01 instead of 32.05 mm wide (true: 32) |
| material_test | 7168, 17271 | 1379.1, 1676.7 | 1379, 1677 | 100 % | `6d1a54a9`, `e436795a` | RAS-04: the labels have their curves back |
| svg_stretched_circle | 9931, 11657 | 188.5, 222.6 | 188, 223 | 45 % | `d1960cd1`, `3b849981` | IMP-50: an oval on screen is cut as that oval, not as a circle |
| svg_hidden_in_symbol | 669, 614 | 396.0, 196.0 | 396, 196 | 45 % | `012797d7`, `556bc992` | IMP-49: an invisible box is no longer cut |
| svg_clone_layer | 614, 831 | 196.0, 256.0 | 196, 256 | 45 % | `f316b0fe`, `69e98938` | IMP-48: **adds** cuts: a layer of clones that 0.4.0 left out without a word |

**The price of RAS-01.** raygeo 1.38 mirrors every other row of a photo in
the default engraving mode. Its full sweep does not, so that mode always
sweeps now, over the outline around all that is burnt. The laser is on for the
same length, but the head also travels over the white inside that outline:
2919 mm instead of 1920 mm in `engrave_default`, a drawing with much white.
Photos that fill their box cost little. If that is too slow for line art,
Constant Power still skips the white. A raygeo with the row fixed would give
the speed back.

**Settings that changed a job only in some cases** have no row above:

| Finding | In the job before | Now |
|---|---|---|
| RAS-02, power raised from 65 to 90 % after reopening | minimum `C6 31`, `C6 01` 65 %, maximum 90 % | 90 % in all four; a Min Power you picked stays |
| JOB-04 to JOB-10, JOB-15, JOB-17, UIS-04, FIL-01, EDT-02 to EDT-06 | the job of the drawing or setting before the last change | the job a fresh start of SwiftCut gives for the same drawing |

**What goes to the laser outside a job.** The bytes of each command are the
same. Some are no longer sent:

| Finding | Before | Now |
|---|---|---|
| LNK-01 Stop while the job is prepared | `D8 01`, then the whole job | `D8 01` |
| LNK-02 Home during a job or Go Scale | `C9 02`, `D8 2A` into the running job | nothing |
| LNK-03 Move To, Zero Here during a job | `D9 10` or the work-zero registers | the buttons are off |
| LNK-04 Start during a Move To | job anchored at a point on the way | Start is refused until the head has landed |
| LNK-06 homing nobody saw end | `D8 2A`, then `C9 02`, `D9 10` | `D8 2A` |
| LNK-07 Stop just before a move | `D8 01`, `D9 10` | `D8 01` |
| LNK-17 Stop during an Ethernet upload | `D8 01`, then the last block again | `D8 01` |
| THR-02 Stop over USB while a drawing is worked out | `D8 01` up to 3.5 s late | at once |

## Checks only you can do

Most dangerous first. Stay next to the laser with the lid closed and a hand
at the stop button.

1. **Which way up is a job? (JOB-01, before any other cut.)** The section
   above has the test: an F of 40 mm on scrap, looked at before it is lifted.
   An imported `.rd` file (JOB-02) follows the same answer.
2. **Stop.** Press Stop while a large drawing is still being prepared, while
   the head moves to the start, and during the cut. Nothing may move or
   burn afterwards. Do it over USB and, if you use it, over Ethernet.
3. **Pull the USB cable during a job at low power (LNK-05, LNK-08).** Note
   what the machine does and what SwiftCut shows. SwiftCut may say idle
   while the laser is still cutting. I did not change this, because the
   right answer depends on what the controller reports.
4. **Home and Move To.** Press Home during a job: nothing may happen. Press
   Move To and then Start before the head arrives: Start must refuse.
5. **Engraving edges (RAS-08 and the run-up item under Suspected).**
   Engrave a black rectangle and look at its left and right edges. Dark
   edges mean the controller gives no run-up.
6. **A photo with writing in it (RAS-01).** Engrave it in the default mode:
   the rows must line up, and nothing may be above the power you set.
7. **A gray scale card in Dither (RAS-03).** Light gray burns nothing with
   the default Dot Width Correction.
8. **A part with holes (JOB-12).** With the default settings the outline is
   cut before the holes, so the part can drop and shift. Decide whether
   Optimize may stay on by default.
9. **Frame with a Frame Power above 0 (ENC-03).** Both machines ship with 0.
   The bytes have no job header. Do not raise it before trying on scrap.
10. **A new Mac build (PLT-01).** Open the sketcher, draw a 100 mm line, set
    it to 80 and finish: the canvas must show 80. Until then, **do not use
    sketch dimensions in the released 0.4.0 app**: they are not applied.
    Check the Windows build the same way.

## Every S1 and S2 bug in 0.4.0, by likelihood

"Common" is a normal lesson, "occasional" some students in a term, "rare"
needs bad luck. This is my judgement from what it takes to get there, not a
count. Bold ids are **not fixed** on the branch either.

| S1: how likely | Finding |
|---|---|
| common | **JOB-01** Job content is sent 180 degrees turned from the direction the jog keys, Home, Go Scale and Test Cut use |
| common | JOB-04 Reordering layers does not change the job: Start cuts in the old layer order |
| common | JOB-05 Six Engrave settings do not reach the job once it has been generated |
| common | **JOB-12** Holes are cut after the outline although Cut Order is Inside-Outside |
| common | RAS-01 Every other row of a photo engraving is burnt mirrored (default engraving mode) |
| common | RAS-02 Raising Power after reopening a project or applying a shipped recipe leaves Min Power at the old value, and no step setting shows it |
| common | **RAS-03** Dither mode loses the light and middle tones: a 29 % gray burns nothing at all |
| common | RAS-04 The labels of a material test grid lose every curve and get stray straight lines |
| common | RAS-07 Constant Power and Multiple Depths burn ghost lines in the white beside every black edge |
| common | EDT-01 Tabs or perforation make the laser cut across the part and leave a side uncut |
| common | IMP-01 LightBurn Fill layers (type Scan and Scan+Cut) are imported as Cut |
| common | IMP-02 The first layer of a LightBurn project loses its power, speed and operation |
| common | IMP-06 DXF shapes inside a block vanish when the block draws on another layer than its insert |
| common | IMP-07 What a DXF block draws on layer 0 does not take the layer of its insert |
| common | IMP-08 Engraving one layer of a PDF or AI also engraves what the other layers draw there |
| common | IMP-15 An SVG shape with a fill and another stroke colour is cut twice |
| common | PLT-01 The Mac app has no scipy, so sketch dimensions and constraints are never applied |
| occasional | LNK-01 Stop pressed while the job is still being prepared does not cancel Start: the job is cut anyway |
| occasional | LNK-02 The jog panel's Home button sends a home into a running job, and into a running Go Scale |
| occasional | LNK-03 Move To and Zero Here in the bottom panel work during a job: a rapid move or a work-zero write goes into the running job |
| occasional | LNK-04 Start pressed while a Move To is still travelling cuts the job at a place on the way |
| occasional | **LNK-05** After a cable bump mid-job the app treats the still-cutting machine as free: it polls positions, says idle, and a new Start is sent into the running job |
| occasional | **JOB-02** An imported .rd file is cut as its mirror image |
| occasional | JOB-03 A sheared part, or a turned part in a stretched selection or group, is cut without the shear |
| occasional | JOB-09 Opening another version of a project cuts the shapes of the version opened before |
| occasional | **JOB-13** Inside-Outside looks at one nesting level only: a part inside a hole is cut after the hole |
| occasional | ENC-01 Engraving pixels are sent above the power that was set (51 % with 2 power levels goes out as 100 %) |
| occasional | **ENC-02** A material test grid of 12 x 12 or more becomes a job the controller cannot read |
| occasional | **RAS-05** Material test grid 'Speed vs Offset' burns far above its Fixed Power |
| occasional | **RAS-06** More than 128 parts is reachable from the UI; the first unreadable grid is 8 x 16 with labels |
| occasional | **RAS-08** Multiple Depths and the Engrave-type material grid get no overscan run-up |
| occasional | EDT-02 Deleting a line in vector edit mode adds a cut that was never drawn |
| occasional | EDT-03 A shape whose lines were all deleted is still cut |
| occasional | EDT-04 A step copied to another layer shares its post-processing settings with the original |
| occasional | EDT-05 Tabs move to another line or stop working when lines are deleted |
| occasional | EDT-06 Split and Ungroup into paths drop every tab without a word |
| occasional | IMP-03 A picture in a LightBurn project is engraved as a solid rectangle |
| occasional | IMP-04 The power of a LightBurn image layer is applied twice |
| occasional | **IMP-05** LightBurn layers with Output off, and tool layers, are cut |
| occasional | IMP-14 SVG lengths with a unit in a shape's attributes are read as 0 |
| occasional | **IMP-40** Map to Existing puts the second layer of a file on the document's second layer, whatever that does |
| occasional | **IMP-45** All layers of an .rd file become one shape on one Cut layer |
| occasional | THR-01 A setting changed while the job is being worked out never reaches the laser |
| occasional | FIL-01 Cancel in the sketch editor keeps the edits, and they are cut |
| occasional | UIS-04 Undo 0.1 to 1 s after a resize: the job engraves the old size until the next edit |
| occasional | JOB-18 A project opened before the machine's driver is ready: the engraving lands 22.5 mm off (the half of JOB-18 that is in 0.4.0; not shown by a test) |
| occasional | IMP-49 What a cloned group or symbol hides is cut, an Illustrator symbol's invisible box for one |
| occasional | IMP-50 A circle, arc or rounded corner that an SVG stretches is cut as a circle, though the screen shows an oval |
| occasional | **LNK-24** Start is taken while Home still drives the head to the start corner: the job is cut on the way there, up to 700 mm off |
| occasional | **RAS-11** Undo of a recipe leaves Min Power at the recipe's Power when that is the lower one: a step at 80 % comes back as 65 to 80 % |
| occasional | **RAS-13** See-through black in a PNG is burnt about half as strong as the gray it looks like |
| occasional | **IMP-52** The Min Power of a LightBurn Cut layer is not read: 80 to 80 % instead of 15 to 80 % |
| occasional | **IMP-56** Of two outlines in a PDF or AI that touch at a corner, one is not cut, without a word (two triangles side by side: 80 of 160 mm). Half a millimetre apart, both are |
| rare | LNK-06 Home parks the head with a rapid move even when it never learned that the homing ended |
| rare | LNK-07 A head move can still go out after Stop was pressed, when Stop lands just before the move is sent |
| rare | **LNK-08** One failed USB read during a job greys out Stop while the laser is still cutting, and later the job is reported as finished |
| rare | JOB-06 Rescan Content and Tracing Threshold on a Cut do not reach the job once it has been generated |
| rare | JOB-07 Moving a combined group keeps the crop of its old place |
| rare | JOB-08 Switching to the other laser keeps the first laser's crop |
| rare | JOB-15 One tab switches the perforation off: the line is cut right through |
| rare | EDT-07 Convert to Stock turns a turned shape twice and moves a mirrored one |
| rare | IMP-39 HPGL: the text of a comment (CO"...") is read as instructions |
| rare | THR-02 Stop waits until the drawing has been worked out (USB) |
| rare | JOB-17 The engraving made before a change of the head's spot size is sent |
| rare | LNK-20 Stop pressed while Home is still sending its speed: the head homes after the Stop |
| rare | LNK-21 Home, Stop, Move To, Start: the job starts on the way to the place. Stop, Start, Stop while a reply is lost: the second Stop is swallowed |
| rare | RAS-10 A Min Power the student picked is lost when Power is at or below it while the project is saved and opened again |
| rare | IMP-51 In a PDF or AI, a line after a closed outline in the same path is joined to it: the laser burns the way there |
| rare | **LNK-23** A Start outlives a lost connection while the job is prepared: after the reconnect the head moves and the job is cut |
| rare | **JOB-21** A circle sheared on the canvas is cut 0.15 to 0.7 mm off its oval. 0.4.0: 3 to 70 mm off (JOB-03) |
| rare | **EDT-22** A sketch copied from a newer version of a project and pasted into an older one is drawn as the older one |
| rare | **IMP-54** A stretched arc or rounded corner with one radius of 0 is drawn as a curve or cut short |
| needs unusual steps or settings | LNK-17 Over Ethernet, a job chunk whose reply was lost is sent again after Stop |
| needs unusual steps or settings | JOB-10 Choosing another laser head keeps the first head in the job |
| needs unusual steps or settings | JOB-11 With Auto-update operations off, Export .rd writes the job from before the last edits and reports success |
| needs unusual steps or settings | **ENC-03** Machine > Frame sends moves and laser-on cuts with no job header |
| needs unusual steps or settings | THR-03 After a failed build Start waits for ever, and a later edit starts the laser by itself (reached by fault injection only) |
| needs unusual steps or settings | JOB-19 A resize, group or combine on the canvas leaves Start on offer, and it cuts the old outline |
| needs unusual steps or settings | JOB-20 The jog panel's Start is never greyed out and cuts the job from before the edit (80 % after the step was set to 20 %) |
| needs unusual steps or settings | **JOB-22** An edit made while F5 works the job out is not in the job Start then sends (80 % after 35 % was set) |

| S2: how likely | Finding |
|---|---|
| common | IMP-11 A .pdf gives none of the warnings an .ai gives (text not outlined, hidden layers) |
| common | IMP-35 LightBurn circles are imported as 32 straight lines |
| common | **FIL-02** An open sketch is not unsaved work: closing the window, New or Open drops the drawing without asking |
| occasional | **JOB-16** Lead-In/Out makes three parts of every outline: 86 shapes give no job at all, 43 pass the 128-part limit |
| occasional | EDT-08 Deleted lines come back in Export and in Convert to Stock |
| occasional | EDT-09 Undo of a sketch parameter loses the size the student had set |
| occasional | IMP-09 A closed four-line shape in a PDF or AI is dropped |
| occasional | IMP-10 A dashed rectangle stops the import of the whole PDF or AI |
| occasional | IMP-12 What is on no layer of a layered PDF or AI is left out silently |
| occasional | IMP-17 SVG width="100%" height="100%" is read as 100 px |
| occasional | IMP-21 SVG: nested <svg>, symbol viewBox, CSS transform, transform-origin and <switch> are not applied |
| occasional | **IMP-23** A clip path on a drawn SVG shape is ignored without a word |
| occasional | IMP-26 A DXF layer that is not in the LAYER table is left out silently |
| occasional | IMP-27 A DXF block array (INSERT with rows and columns) gives only its first copy |
| occasional | IMP-28 A DXF without a HEADER section is read as metres |
| occasional | **IMP-30** DXF layers that are off or frozen, and invisible entities, are cut |
| occasional | IMP-31 DXF MTEXT and block attributes are dropped without a word |
| occasional | IMP-33 LightBurn polygons and text without a backup path are dropped without a word |
| occasional | IMP-37 Importer warnings never reach the student (HPGL scaling is not applied and nobody is told) |
| occasional | IMP-48 An SVG layer that holds only clones (`<use>`) is left out without a word |
| rare | **EDT-10** Cut in the asset browser leaves shapes with nothing in them |
| rare | IMP-16 An SVG viewBox with commas is not read |
| rare | IMP-19 An SVG whose width/height and viewBox have different proportions is scaled by the width only |
| rare | IMP-22 SVG shapes hidden by a CSS rule on an id or a descendant are cut |
| rare | IMP-24 Two SVG layers with the same id each get the shapes of both |
| rare | IMP-32 DXF gaps are closed up to 0.01 drawing units, not 0.01 mm |
| rare | IMP-34 Paths of an older LightBurn project (.lbrn) are dropped |
| rare | IMP-38 HPGL: a label swallows the rest of the file when DT changes its terminator |
| rare | FIL-03 A save that fails halfway destroys the project that was there |
| rare | FIL-04 Quitting while the settings cannot be written closes the window without the unsaved question |
| rare | **FIL-17** If SwiftCut is killed in the middle of a save in a folder that takes no new files, or of a project with two names, the project is destroyed |
| needs unusual steps or settings | IMP-44 Tracing a drawing gives the wrong size for an SVG without viewBox, a PDF page with UserUnit and a LightBurn picture |
| needs unusual steps or settings | PLT-10 Opening a sketch or project calls any Python function the file names |
| needs unusual steps or settings | PLT-12 An SVG with very many nested groups crashes SwiftCut |

## Findings

S1 wrong laser output, fire or safety. S2 lost data or a crash. S3 a hang or
a wrong state on screen. S4 minor. Tests are in `tests/hunt` and, marked
"ui", in `tests/ui_gtk/hunt`. A REPORTED finding has a strict xfail there:
run it with `--runxfail` to see it fail. Ids: LNK machine link, JOB job
path, ENC encoder, RAS engraving, EDT edits, IMP import, THR threads, FIL
files, PLT platform, UIS found by the UI session or by the lead.

| Id | Sev | Likelihood | Finding | How to reproduce | Test | Status |
|---|---|---|---|---|---|---|
| LNK-01 | S1 | occasional | Stop pressed while the job is still being prepared does not cancel Start: the job is cut anyway | Open a drawing that takes a moment to compute, press Start, then press Stop before the head has moved. | `test_link_stop.py::test_a_stop_while_the_job_is_prepared_cuts_nothing` | FIXED `cf76f0046` |
| LNK-02 | S1 | occasional | The jog panel's Home button sends a home into a running job, and into a running Go Scale | Start a job, then press Home in the jog panel while it cuts. The button stays enabled whenever the machine is connected (swiftcut/ui_gtk/machine/jog_widget.py:457). | `ui: test_link_panel.py::test_the_panel_sends_nothing_into_a_running_job[home_all_btn]` | FIXED `f68fbe431` |
| LNK-03 | S1 | occasional | Move To and Zero Here in the bottom panel work during a job: a rapid move or a work-zero write goes into the running job | Start a job, then press one of the four Move To buttons, or Zero X / Zero Y / Zero Here, in the bottom panel while it cuts. | `ui: test_link_panel.py::test_the_panel_sends_nothing_into_a_running_job[move_origin_btn]` | FIXED `91a656443`, `f002c099d` |
| LNK-04 | S1 | occasional | Start pressed while a Move To is still travelling cuts the job at a place on the way | Press a Move To button (for example Move to Lower-Left of Selection), then press Start before the head has arrived. The lab profiles' maximum travel speed is 3000 mm/min, 50 mm/s, so a 1000 mm move leaves about 20 s for this. | `test_link_stop.py::test_a_start_during_a_move_to_is_not_cut_on_the_way` | FIXED `f002c099d` |
| LNK-05 | S1 | occasional | After a cable bump mid-job the app treats the still-cutting machine as free: it polls positions, says idle, and a new Start is sent into the running job | While a job is cutting, the USB cable loses contact and comes back. The controller cuts on by itself. The app shows a failed send, reconnects, and the student presses Start again. | `test_link_lost.py::test_a_replugged_cable_reads_no_position_during_the_job` | REPORTED, xfail. Not one clearly right answer: whether a machine that comes back after a cable bump is still cutting can only be read from a real controller. |
| LNK-06 | S1 | rare | Home parks the head with a rapid move even when it never learned that the homing ended | Press Home while the controller stops answering status reads for about 20 s, for example because it is busy seeking its switches or the link is bad in one direction. | `test_link_lost.py::test_a_home_nobody_saw_end_is_not_followed_by_a_move` | FIXED `1a952fb6b` |
| LNK-07 | S1 | rare | A head move can still go out after Stop was pressed, when Stop lands just before the move is sent | Press Start or a jog arrow right after a job, a home, a Stop or a reconnect, when the head position has to be read first, and press Stop at once. Or press Stop while a very large job is being encoded. | `test_link_stop.py::test_a_stop_while_the_start_corner_reads_the_head` | FIXED `e11d80d82` |
| LNK-08 | S1 | rare | One failed USB read during a job greys out Stop while the laser is still cutting, and later the job is reported as finished | A job is cutting and a single USB read fails while the port itself still works. | `test_link_usb.py::test_one_failed_read_does_not_take_stop_away` | REPORTED, xfail. Same root as LNK-05: how many failed reads mean a lost machine needs a real controller to settle. |
| LNK-09 | S3 | rare | When the controller stops answering during a job, the app ends the job without a word, as if it had finished | A job is cutting and the controller stops answering status reads for about 20 s. | `test_link_lost.py::test_a_job_nobody_saw_end_is_reported` | REPORTED, xfail. Same root as LNK-05. |
| LNK-10 | S3 | occasional | A Start the driver refuses ends in silence: no job, no message | Press Start, then click another window while the head goes to the start corner. Or press Start when the head position cannot be read. On both lab profiles every Start begins with that move. | `test_link_lost.py::test_a_refused_start_says_so` | REPORTED, xfail. New message to the student (wording is the owner's). |
| LNK-11 | S4 | occasional | A refused Start adds the whole job's time to the machine hours | Press Start when the driver refuses the job, for example with an unreadable head position. | `test_link_lost.py::test_a_refused_start_adds_no_machine_hours` | REPORTED, xfail. S4. |
| LNK-12 | S3 | rare | A refused Start replaces the remembered "last job's start position" | Cut a job, move the head, press Start and have that job refused or stopped before it is sent, then start again from the last job's start position. | `test_link_lost.py::test_a_refused_start_is_not_the_last_jobs_start` | REPORTED, xfail. Protected path, and only an S3. |
| LNK-13 | S3 | occasional | With a slow jog speed a wide job never starts: the move to the start corner is given 15 s, whatever its length | Set the jog speed to 20 mm/s for careful positioning, then press Start on a 400 mm wide job. Any job wider than 15 s times the jog speed does it. | `test_link_lost.py::test_a_slow_start_corner_move_is_waited_out` | REPORTED, xfail. Protected path, and only an S3. Raise the 15 s to fit the distance and speed. |
| LNK-14 | S3 | common | A paused job cannot be resumed from the app | During a job press Pause in the jog panel, then look for a way to go on: press Pause again, or Job > "Pause / Resume Job". | `ui: test_link_panel.py::test_a_paused_job_can_be_resumed` | REPORTED, xfail. Owner decision: a Resume button is a new feature in the protected Start/Pause/Stop. |
| LNK-15 | S3 | common | After the USB cable is plugged back in, the link connects, drops again and connects a second time | Pull the USB cable of an idle machine and plug it back in. | `test_link_lost.py::test_a_replugged_cable_connects_once` | REPORTED, xfail. Protected path, and only an S3. |
| LNK-16 | S3 | rare | Known leak reproduced: a D2XX open that fails after FT_Open keeps the device handle, so every retry fails | On Windows, connect while FT_ResetDevice, or any later setup call of the open sequence, fails once. | `test_link_usb.py::test_a_failed_open_closes_the_handle_it_opened` | REPORTED, xfail. Protected path, and only an S3; needs the Windows FTDI driver to prove a cure. |
| LNK-17 | S1 | needs unusual steps | Over Ethernet, a job chunk whose reply was lost is sent again after Stop | On a machine set to Ethernet (both lab profiles use USB), one reply is lost during the upload and Stop is pressed while the app waits for it. | `test_link_udp.py::test_a_stop_during_the_upload_is_the_last_word` | FIXED `abb3dede6` |
| LNK-18 | S4 | needs unusual steps | The USB parser throws away a raw 0xCF or 0xCD rejection, so a rejected job would count as accepted | A controller rejects a USB job with an unscrambled CF or CD byte. No capture or document here shows one doing that. | `test_link_usb.py::test_a_raw_reject_fails_the_job` | REPORTED, xfail. S4. |
| JOB-01 | S1 | common | Job content is sent 180 degrees turned from the direction the jog keys, Home, Go Scale and Test Cut use | Draw anything without half-turn symmetry (a letter F) on ilab-614 or ilab-626 and press Start. If the controller's job axes have the same sign as its jog axes, the part comes out turned 180 degrees against the screen. | `test_pipeline_orientation.py::test_a_letter_f_is_cut_the_way_it_is_drawn` | REPORTED, xfail. NEEDS-OWNER before anything else: see the check list. Nothing was changed. |
| JOB-02 | S1 | occasional | An imported .rd file is cut as its mirror image | Open a .rd file (from SwiftCut's own export or RDWorks) and press Start. | `test_pipeline_orientation.py::test_an_imported_rd_cuts_the_job_that_is_in_the_file` | REPORTED, xfail. Depends on the answer to JOB-01: which way is up in an .rd file. |
| JOB-03 | S1 | occasional | A sheared part, or a turned part in a stretched selection or group, is cut without the shear | Set Shear on an item; or select two parts of which one is turned (or group them) and change the width of the selection or group. | `test_pipeline_geometry.py::test_a_turned_part_in_a_stretched_selection_is_cut_as_drawn` | FIXED `264adeaf6` |
| JOB-04 | S1 | common | Reordering layers does not change the job: Start cuts in the old layer order | Two layers with steps. Drag one above the other in the Layers tab, then press Start without any other edit. | `test_pipeline_warm_cache.py::test_the_layers_are_cut_in_the_order_they_are_listed` | FIXED `d303197e6` |
| JOB-05 | S1 | common | Six Engrave settings do not reach the job once it has been generated | Engrave a picture. Change Invert, Auto Levels, Black Point, White Point, Threshold (Constant Power) or the dither algorithm, then press Start. | `test_pipeline_warm_cache.py::test_an_engraving_tone_setting_reaches_the_job` | FIXED `50ab110f7` |
| JOB-06 | S1 | rare | Rescan Content and Tracing Threshold on a Cut do not reach the job once it has been generated | Cut a picture, switch on Rescan Content or move Tracing Threshold, press Start. | `test_pipeline_warm_cache.py::test_rescan_content_reaches_the_cut` | FIXED `c12a7c2da` |
| JOB-07 | S1 | rare | Moving a combined group keeps the crop of its old place | Combine parts, switch on Crop to Stock, let the job generate, then move or flip the group so a part crosses the stock or bed edge. Press Start. | `test_pipeline_warm_cache.py::test_a_moved_group_is_cropped_where_it_is_now` | FIXED `9adb73bdf` |
| JOB-08 | S1 | rare | Switching to the other laser keeps the first laser's crop | No stock, Crop to Stock on, a part near the right edge of the ilab-614's bed. Switch to ilab-626 and press Start. | `test_pipeline_warm_cache.py::test_the_other_laser_crops_to_its_own_bed` | FIXED `29bcb76e4` |
| JOB-09 | S1 | occasional | Opening another version of a project cuts the shapes of the version opened before | Save v1. Delete a hole, save as v2. Open v1, let it generate, open v2, press Start. | `test_pipeline_warm_cache.py::test_a_newer_copy_of_a_project_cuts_what_is_in_it` | FIXED `4bb99fc5f` |
| JOB-10 | S1 | needs unusual steps | Choosing another laser head keeps the first head in the job | On a machine with two heads of the same spot size, generate a job, pick the other head in the step, press Start. Both shop profiles have one head, so this needs a changed machine. | `test_pipeline_warm_cache.py::test_the_other_laser_head_is_selected` | FIXED `cd47dc6ec` |
| JOB-11 | S1 | needs unusual steps | With Auto-update operations off, Export .rd writes the job from before the last edits and reports success | Preferences: switch Auto-update operations off. Generate, resize a part, export the .rd without pressing F5, run the file. | `test_pipeline_warm_cache.py::test_an_exported_job_is_the_document_on_the_canvas` | FIXED `e502a2098` (the job is worked out again first) |
| JOB-12 | S1 | common | Holes are cut after the outline although Cut Order is Inside-Outside | New Cut step, all defaults, on a plate with two or more holes. Press Start. | `test_pipeline_post_processing.py::test_the_holes_are_cut_before_the_plate_falls_out` | REPORTED, xfail. Owner decision: Optimize is on by default and undoes Inside-Outside. |
| JOB-13 | S1 | occasional | Inside-Outside looks at one nesting level only: a part inside a hole is cut after the hole | Three outlines inside each other in one part (a small part nested in the hole of a plate). Cut, also with Optimize off. | `test_pipeline_post_processing.py::test_a_part_inside_a_hole_is_cut_before_the_hole` | REPORTED, xfail. In raygeo 1.38 (upgrade is the owner's). |
| JOB-14 | S4 | occasional | Smooth together with the default Merge Lines cuts one outline as hundreds of pieces | Switch on Smooth in a Cut's post-processing and press Start. | `test_pipeline_post_processing.py::test_a_smoothed_outline_is_one_stroke` | REPORTED, xfail. S4. |
| JOB-15 | S1 | rare | One tab switches the perforation off: the line is cut right through | Switch on Perforation for a Cut and add one tab to the part (Tabs is on by default). Press Start. | `test_pipeline_post_processing.py::test_a_perforated_line_stays_perforated_with_a_tab` | FIXED `a3eea128f` |
| JOB-16 | S2 | occasional | Lead-In/Out makes three parts of every outline: 86 shapes give no job at all, 43 pass the 128-part limit | Switch on Lead-In/Out for a Cut on a sheet of 86 small parts and press Start or Export. With 43 to 85 parts a job is made, but with part numbers above 127. | `test_pipeline_post_processing.py::test_eighty_six_shapes_with_lead_ins_make_a_job` | REPORTED, xfail. In raygeo 1.38, and the 128-part limit; see ENC-02. |
| ENC-01 | S1 | occasional | Engraving pixels are sent above the power that was set (51 % with 2 power levels goes out as 100 %) | Engrave a black shape in the default Power Modulation mode and lower Power Levels (the page allows 2 to 256), for example power 51 % with 2 levels. With the default 25 levels the overshoot is there too, but small. | `test_encoder_production.py::test_no_pixel_is_burnt_above_the_power_that_was_set` | FIXED `9c011028b` |
| ENC-02 | S1 | occasional | A material test grid of 12 x 12 or more becomes a job the controller cannot read | Create Material Test Grid, set 12 columns and 12 rows (the page allows up to 20 x 20), Start or export. | `test_encoder_production.py::test_a_material_test_grid_is_a_readable_job_or_none` | REPORTED, xfail. Owner decision: refuse, merge parts or split the job. Protected encoder. |
| ENC-03 | S1 | needs unusual steps | Machine > Frame sends moves and laser-on cuts with no job header | Set Frame Power above 0 in the machine's head settings (it is 0 in both bundled profiles, which disables the menu item), then choose Machine > Frame. | `test_encoder_frame_and_bed.py::test_frame_sends_a_whole_job` | REPORTED, xfail. Needs a real controller: what a Frame without a job header should send is not in the reference file. |
| ENC-04 | S3 | common | The Travel Speed of a step never reaches a job | Set Travel Speed on any cut or engrave step, or use a recipe that carries one, and press Start. | `test_encoder_production.py::test_the_travel_speed_of_a_step_reaches_its_part` | REPORTED, xfail. Owner decision: send the travel speed (what opcode the controller honours needs a real laser) or take the setting away. |
| ENC-05 | S3 | rare | The bed check adds the raster run-up to X even when the rows run along Y | Engrave with Scan angle 90 close to a bed edge and press Start. | `test_encoder_frame_and_bed.py::test_a_run_up_down_the_bed_past_the_edge_is_warned_about` | FIXED `b9291264a` |
| RAS-01 | S1 | common | R1: Every other row of a photo engraving is burnt mirrored (default engraving mode) | Import a photo or any picture whose gray changes along a row, add an Engrave step, leave Mode on Power Modulation and Scan Mode on Segmented (both defaults), send. A picture of one solid black is not affected. | `test_raster_engrave.py::test_every_row_is_darker_where_the_picture_is` | FIXED `307dc4b76` |
| RAS-02 | S1 | common | R5: Raising Power after reopening a project or applying a shipped recipe leaves Min Power at the old value, and no step setting shows it | Pick the shipped recipe MDF 6 mm Cut (65 % at 12.5 mm/s), or save and reopen a project. The cut does not go through, so raise Power to 90 % and send again. | `test_raster_min_power.py::test_a_power_raised_after_reopening_the_project_is_all_the_power` | FIXED `3c705efe2` |
| RAS-03 | S1 | common | R8: Dither mode loses the light and middle tones: a 29 % gray burns nothing at all | Engrave a photo, set Mode to Dither, leave Dot Width Correction as it is, send. | `test_raster_engrave.py::test_a_dithered_gray_covers_its_share_of_the_area` | REPORTED, xfail. Owner decision: Dot Width Correction is on by default; what tone a dot should give needs a burnt test card. |
| RAS-04 | S1 | common | R3: The labels of a material test grid lose every curve and get stray straight lines | Tools > Create Material Test Grid, keep Include Labels on (the default), send. | `test_raster_grid.py::test_the_labels_of_a_grid_are_engraved_whole` | FIXED `90478533c` |
| RAS-05 | S1 | occasional | R2: Material test grid 'Speed vs Offset' burns far above its Fixed Power | Create a material test grid, set Grid Mode to Speed vs Offset, set Fixed Power to 10 % and speeds 50 to 300 mm/s, send. | `test_raster_grid.py::test_a_grid_burns_at_the_fixed_power_that_was_set` | REPORTED, xfail. Owner decision: what Fixed Power means on this grid; the segments come from raygeo. |
| RAS-06 | S1 | occasional | R4: More than 128 parts is reachable from the UI; the first unreadable grid is 8 x 16 with labels | Create a material test grid with 8 columns and 16 rows (the page allows 2 to 20 each) and send. Or: two contour steps with Multi-Pass 65 each (the setting goes to 100). | `test_raster_grid.py::test_every_part_of_a_grid_is_named_in_the_stream` | REPORTED, xfail. Same as ENC-02. |
| RAS-07 | S1 | common | R7: Constant Power and Multiple Depths burn ghost lines in the white beside every black edge | Engrave a black and white logo or bar whose resolution is not exactly the raster's, set Mode to Constant Power (threshold stays at the default 254), send. | `test_raster_engrave.py::test_pure_white_beside_a_bar_is_not_burnt` | FIXED `da7c77247` |
| RAS-08 | S1 | occasional | R9: Multiple Depths and the Engrave-type material grid get no overscan run-up | Engrave with Mode set to Multiple Depths, or a material test grid with Test Type Engrave, at 300 mm/s. | `test_raster_engrave.py::test_every_engraved_row_has_a_run_up` | REPORTED, xfail. In raygeo 1.38: these modes ignore the run-up. How visible the burnt edges are needs a real laser. |
| RAS-09 | S3 | rare | R6: A low power engraves nothing in the default mode, without a word | Engrave a black picture with an Engrave step as created and Power set to 2 %. | `test_raster_engrave.py::test_black_is_engraved_at_a_low_power` | FIXED `9c011028b` |
| EDT-01 | S1 | common | Tabs or perforation make the laser cut across the part and leave a side uncut | Import a circle, a rectangle or a plate with a hole from SVG, keep the default Contour step, Add Tabs (4 x 3 mm), send. The same happens with Perforation on. | `test_edits_tabs.py::test_tabs_only_leave_gaps_in_an_imported_drawing` | FIXED `a3eea128f` |
| EDT-02 | S1 | occasional | Deleting a line in vector edit mode adds a cut that was never drawn | Double-click a shape to edit its lines, click one side, press Delete, send. | `test_edits_segments.py::test_deleting_one_side_adds_no_cut` | FIXED `0749348a4` |
| EDT-03 | S1 | occasional | A shape whose lines were all deleted is still cut | Import an SVG, open it for line editing, Ctrl+A, Delete, leave the shape in the document, send. | `test_edits_segments.py::test_a_shape_without_lines_is_not_cut` | FIXED `888a10ddd`, `9ff9b733b` |
| EDT-04 | S1 | occasional | A step copied to another layer shares its post-processing settings with the original | Ctrl+drag a step from one layer to another, then set 3 passes on the copy. | `test_edits_copies.py::test_changing_a_copied_step_leaves_the_original` | FIXED `8c974f02f` |
| EDT-05 | S1 | occasional | Tabs move to another line or stop working when lines are deleted | Put a tab on a hole, delete the outline in vector edit mode, send. Or put a tab on side 3 and delete side 2. | `test_edits_tabs.py::test_a_tab_stays_where_it_is_when_lines_are_deleted` | FIXED `0749348a4` |
| EDT-06 | S1 | occasional | Split and Ungroup into paths drop every tab without a word | Import a drawing with two parts, add tabs, choose Split or Ungroup, send. | `test_edits_tabs.py::test_the_pieces_of_a_split_shape_keep_the_tabs` | FIXED `40651488b` |
| EDT-07 | S1 | rare | Convert to Stock turns a turned shape twice and moves a mirrored one | Draw or import the sheet outline, turn or flip it, right-click, Convert to Stock. For wrong output also switch on Crop to Stock (off by default). | `test_edits_undo.py::test_convert_to_stock_keeps_the_place` | FIXED `e6fe23d93` |
| EDT-08 | S2 | occasional | Deleted lines come back in Export and in Convert to Stock | Import an SVG plate with a hole, delete the hole in vector edit mode, then export the object as SVG or convert it to stock. | `test_edits_segments.py::test_a_deleted_hole_stays_deleted` | FIXED `888a10ddd` |
| EDT-09 | S2 | occasional | Undo of a sketch parameter loses the size the student had set | Resize a parametric sketch on the canvas (100 x 50 to 200 x 100), change W in the properties, Undo. | `test_edits_undo.py::test_undo_of_a_sketch_parameter_restores_a_resized_sketch` | FIXED `a65275e43` |
| EDT-10 | S2 | rare | Cut in the asset browser leaves shapes with nothing in them | Right-click a sketch in the asset browser, Cut, save, reopen the project. | `ui: test_edits_clipboard.py::test_cutting_an_asset_leaves_no_empty_shape_behind` | REPORTED, xfail. Not one answer: refuse Cut for assets in use, or keep a copy. |
| EDT-11 | S3 | common | Undo puts shapes back at the end, which changes the cutting order | Move the first shape to another layer, Undo. Or Combine two shapes, Undo. Or delete an asset, Undo. | `test_edits_undo.py::test_undo_of_move_to_layer_restores_the_cutting_order` | FIXED `6a56e0e37` |
| EDT-12 | S3 | occasional | Shapes dragged in the Layers list land one row too low, or in reverse order | Drag shape A to the gap above C in a layer card, or select A and B and drag them to the end. | `ui: test_edits_layer_drop.py::test_dragged_shapes_land_in_the_marked_gap` | FIXED `2a58adb21` |
| EDT-13 | S3 | occasional | A picture or sketch pasted after File > New or Open is empty | Copy an imported photo, File > New, Paste, add an Engrave step, send. | `test_edits_copies.py::test_an_image_pasted_into_a_new_document_keeps_its_picture` | FIXED `26bf720e8` |
| EDT-14 | S3 | occasional | Copied stock is lost when pasted, and a duplicate leaves an asset behind after Undo | Select the stock on the canvas, Ctrl+C, Ctrl+V, save, reopen. Or Ctrl+D, Undo. | `test_edits_copies.py::test_stock_pasted_from_the_clipboard_is_kept_in_the_project` | FIXED `26bf720e8`, `9666cc089` |
| EDT-15 | S3 | occasional | A picture on the system clipboard wins over SwiftCut's own Copy | Copy a screenshot or a picture in a browser, then copy or cut a shape in SwiftCut and paste. | `ui: test_edits_clipboard.py::test_a_shape_copied_after_a_picture_is_what_is_pasted` | FIXED `bd3d0caee` |
| EDT-16 | S4 | common | Tabs on a curve are sent as more than a thousand tiny strokes | Add 4 tabs to a circle, default Contour step, send. | `test_edits_tabs.py::test_a_circle_with_tabs_is_cut_in_whole_arcs` | REPORTED, xfail. S4. |
| EDT-17 | S4 | occasional | Undo of deleting the active layer leaves another layer active | Delete the active layer, Undo, then paste or import something. | `test_edits_undo.py::test_undo_of_deleting_the_active_layer_makes_it_active_again` | REPORTED, xfail. S4. |
| EDT-18 | S4 | occasional | Undo steps that do nothing, or that take back two actions | Click a layer's eye off and on quickly, then Undo. Or drop a shape on its own place in the list. Or nudge and flip a shape within half a second, then Undo. | `test_edits_undo.py::test_every_action_is_one_undo_step` | REPORTED, xfail. S4. |
| EDT-19 | S4 | occasional | Splitting a grouped shape takes its pieces out of the group | Group a two-part shape with another shape, select the first one inside the group, Split. | `test_edits_copies.py::test_the_pieces_of_a_grouped_shape_stay_in_its_group` | REPORTED, xfail. S4. |
| EDT-20 | S4 | common | The tabs of a copy keep the uids of the original's tabs | Duplicate or paste a shape that has tabs. | `test_edits_copies.py::test_the_tabs_of_a_copy_have_uids_of_their_own` | REPORTED, xfail. S4. |
| IMP-01 | S1 | common | LightBurn Fill layers (type Scan and Scan+Cut) are imported as Cut | Import a .lbrn2 project that has a Fill layer (any engraved logo or text) with the dialog's defaults and start the job. | `test_import_lightburn.py::test_a_fill_layer_engraves` | FIXED `4cdecf6b0` |
| IMP-02 | S1 | common | The first layer of a LightBurn project loses its power, speed and operation | Import any .lbrn2 with the dialog's defaults (Map to Existing) into a new document and start the job. | `test_import_lightburn.py::test_every_layer_keeps_its_settings` | FIXED `2c6c630ac` |
| IMP-03 | S1 | occasional | A picture in a LightBurn project is engraved as a solid rectangle | Import a .lbrn2 with a vector layer and a picture on an Image layer, start the job. | `test_import_lightburn.py::test_a_picture_engraves_its_ink` | FIXED `7c1164f35` |
| IMP-04 | S1 | occasional | The power of a LightBurn image layer is applied twice | Import a .lbrn2 with an Image layer at 40 % and engrave it. | `test_import_lightburn.py::test_a_picture_has_the_power_of_its_layer` | FIXED `4cdecf6b0` |
| IMP-05 | S1 | occasional | LightBurn layers with Output off, and tool layers, are cut | Import a project in which a layer's Output switch is off or that has a tool layer (T1/T2) with guide lines, start the job. | `test_import_lightburn.py::test_a_layer_without_output_is_not_cut` | REPORTED, xfail. Owner decision: import the layers hidden, leave them out or cut them (same question as hidden layers). |
| IMP-06 | S1 | common | DXF shapes inside a block vanish when the block draws on another layer than its insert | Import a CAD drawing in which parts are blocks (INSERT) and the block's lines are on another layer than the insert, with the dialog's defaults. | `test_import_dxf.py::test_a_block_is_cut_whatever_its_layers` | FIXED `3866d515d` |
| IMP-07 | S1 | common | What a DXF block draws on layer 0 does not take the layer of its insert | Draw a logo as a block on layer 0 (the CAD default), insert it on layer ENGRAVE, import, start the job. | `test_import_dxf.py::test_a_block_on_layer_0_takes_the_layer_of_its_insert` | FIXED `cf84a82d7` |
| IMP-08 | S1 | common | Engraving one layer of a PDF or AI also engraves what the other layers draw there | Make an .ai or .pdf with layers named Cut and Engrave, as docs/importing.md says, with a cut line inside the engraved area. Import and start the job. | `test_import_pdf.py::test_engraving_a_layer_leaves_the_others_out` | FIXED `0981c434c` |
| IMP-09 | S2 | occasional | A closed four-line shape in a PDF or AI is dropped | Import a .pdf or .ai with a turned square, or any quadrilateral whose last line goes back to its start point. | `test_import_pdf.py::test_a_turned_square_is_cut` | FIXED `179bb5ac1` |
| IMP-10 | S2 | occasional | A dashed rectangle stops the import of the whole PDF or AI | Import a .pdf or .ai that contains a rectangle with a dashed stroke. | `test_import_pdf.py::test_a_dashed_rectangle_does_not_stop_the_import` | FIXED `179bb5ac1` |
| IMP-11 | S2 | common | A .pdf gives none of the warnings an .ai gives (text not outlined, hidden layers) | Export a design with live text as PDF and import it. | `test_import_pdf.py::test_text_that_is_not_imported_is_reported` | FIXED `5ca833410` |
| IMP-12 | S2 | occasional | What is on no layer of a layered PDF or AI is left out silently | Import a PDF/AI with layers in which one shape lies outside every layer (optional content group). | `test_import_pdf.py::test_what_is_on_no_layer_is_imported_or_reported` | FIXED `485ba6aae` (named in a warning) |
| IMP-13 | S3 | occasional | Only the first page of a PDF is imported, silently | Import a PDF with two pages of parts. | `test_import_pdf.py::test_further_pages_are_reported` | REPORTED, xfail. Owner decision: a page picker is a new feature. |
| IMP-14 | S1 | occasional | SVG lengths with a unit in a shape's attributes are read as 0 | Import an SVG written by a program or script that puts units on shapes: <rect x="50px" ...>, width="40mm", 25%. | `test_import_svg.py::test_a_shape_is_where_its_attributes_say` | FIXED `cee3d489e` |
| IMP-15 | S1 | common | An SVG shape with a fill and another stroke colour is cut twice | Draw a shape with a black stroke and a white or coloured fill in Inkscape (one layer), import with the defaults, start the job. | `test_import_svg.py::test_a_shape_is_cut_once` | FIXED `a09da355b` (New Layers still gives each colour its own layer, on purpose) |
| IMP-16 | S2 | rare | An SVG viewBox with commas is not read | Import an SVG with viewBox="0,0,120,80". | `test_import_svg.py::test_the_drawing_is_cut_at_its_size` | FIXED `dcd60cd3a` |
| IMP-17 | S2 | occasional | SVG width="100%" height="100%" is read as 100 px | Import an SVG from a web tool or Illustrator's 'responsive' export with width="100%". | `test_import_svg.py::test_the_drawing_is_cut_at_its_size` | FIXED `59374cd4a` |
| IMP-18 | S3 | occasional | An SVG with only a width or only a height is refused | Import an SVG with width="120mm" and a viewBox but no height. | `test_import_svg.py::test_the_drawing_is_cut_at_its_size` | FIXED `0f593feed` |
| IMP-19 | S2 | rare | An SVG whose width/height and viewBox have different proportions is scaled by the width only | Import an SVG with width="240mm" height="80mm" viewBox="0 0 120 80". | `test_import_svg.py::test_the_drawing_is_cut_at_its_size` | FIXED `c8a602c12`, `25f508bd6` |
| IMP-20 | S4 | rare | The SVG unit Q (quarter millimetre) is read as px | Import an SVG with width="480Q". | `test_import_svg.py::test_the_drawing_is_cut_at_its_size` | FIXED `a561c2840` |
| IMP-21 | S2 | occasional | SVG: nested <svg>, symbol viewBox, CSS transform, transform-origin and <switch> are not applied | Import an SVG that places parts with a nested <svg x y viewBox>, a <symbol viewBox>, style="transform:...", transform-origin, or <switch> (Illustrator writes one). | `test_import_svg.py::test_a_shape_is_where_its_place_in_the_file_says` | FIXED `6023572ea`, `5bfae97f1`, `8318189d2`, `1b091718b` |
| IMP-22 | S2 | rare | SVG shapes hidden by a CSS rule on an id or a descendant are cut | Import an SVG with <style>#off{display:none}</style> or g.off path{display:none}. | `test_import_svg.py::test_a_hidden_shape_is_not_cut` | FIXED `fd020257a`, `e852befdf` |
| IMP-23 | S2 | occasional | A clip path on a drawn SVG shape is ignored without a word | Import an SVG in which a long shape is clipped to a small window (Illustrator clipping mask). | `test_import_svg.py::test_a_clipped_shape_is_cut_as_drawn_or_reported` | REPORTED, xfail. Not one answer: cut the clip's edge, or only what is inside it. |
| IMP-24 | S2 | rare | Two SVG layers with the same id each get the shapes of both | Import an SVG in which two top-level groups share an id (layers copied between files or by a script). | `test_import_svg.py::test_two_layers_with_one_id_are_cut_once` | FIXED `8c3586552` |
| IMP-25 | S3 | rare | An SVG in UTF-16 or ISO-8859-1 is refused as empty | Import an SVG whose XML declaration gives encoding="UTF-16" or "ISO-8859-1" (with a non-ASCII letter). | `test_import_svg.py::test_the_declared_encoding_is_read` | FIXED `f89c49359`, `e4adc6f23` |
| IMP-26 | S2 | occasional | A DXF layer that is not in the LAYER table is left out silently | Import a DXF from a script or a simple exporter that uses a layer without declaring it. | `test_import_dxf.py::test_a_layer_missing_from_the_table_is_cut` | FIXED `3fdbb14d3` |
| IMP-27 | S2 | occasional | A DXF block array (INSERT with rows and columns) gives only its first copy | Import a DXF with an array made with MINSERT or an insert with a row and column count. | `test_import_dxf.py::test_an_array_of_blocks_is_cut_whole` | FIXED `26504b293` |
| IMP-28 | S2 | occasional | A DXF without a HEADER section is read as metres | Import a minimal DXF (only an ENTITIES section, as many scripts and small tools write). | `test_import_dxf.py::test_a_file_without_units_is_in_mm` | FIXED `ae967014c` |
| IMP-29 | S3 | rare | DXF $INSUNITS codes 13, 14 and 21 count as millimetres | Import a DXF in decimetres (14), microns (13) or US survey feet (21). | `test_import_dxf.py::test_the_drawing_unit_is_read` | FIXED `048cc3365` |
| IMP-30 | S2 | occasional | DXF layers that are off or frozen, and invisible entities, are cut | Import a CAD drawing with construction lines on a layer that is switched off. | `test_import_dxf.py::test_what_the_drawing_hides_is_not_cut` | REPORTED, xfail. Owner decision: same question as IMP-05. |
| IMP-31 | S2 | occasional | DXF MTEXT and block attributes are dropped without a word | Import a DXF with multi-line text or a block with an attribute (a part label). | `test_import_dxf.py::test_text_is_converted_to_paths_or_reported` | FIXED `f132ff5e2` |
| IMP-32 | S2 | rare | DXF gaps are closed up to 0.01 drawing units, not 0.01 mm | Import a drawing in inches or metres with cuts that end close to each other. | `test_import_dxf.py::test_the_shape_does_not_depend_on_the_unit` | FIXED `664f1409e` |
| IMP-33 | S2 | occasional | LightBurn polygons and text without a backup path are dropped without a word | Import a project with a Polygon tool shape, or text saved without its backup path. | `test_import_lightburn.py::test_a_shape_that_is_not_imported_is_reported` | FIXED `3c4a68add` (the shapes are named in a warning; they cannot be read) |
| IMP-34 | S2 | rare | Paths of an older LightBurn project (.lbrn) are dropped | Import a .lbrn (LightBurn Legacy Project) with drawn or imported paths and a rectangle. | `test_import_lightburn.py::test_a_path_of_a_legacy_project_is_cut` | FIXED `3c4a68add` (named in a warning, not imported: no real .lbrn file to check the format against) |
| IMP-35 | S2 | common | LightBurn circles are imported as 32 straight lines | Import a project with a circle of 100 mm or more, for example a clock face. | `test_import_lightburn.py::test_a_circle_is_round` | FIXED `c584daf2f` |
| IMP-36 | S3 | occasional | In a LightBurn project with a picture every shape is drawn as the picture | Import a project with a picture and vector shapes, look at the canvas. | `test_import_lightburn.py::test_a_shape_beside_a_picture_looks_the_same` | FIXED `7c1164f35` |
| IMP-37 | S2 | occasional | Importer warnings never reach the student (HPGL scaling is not applied and nobody is told) | Import a .plt that uses IP and SC user units (common in CAD plots). | `test_import_hpgl.py::test_a_scale_that_is_not_applied_is_reported` | FIXED `64e714221` |
| IMP-38 | S2 | rare | HPGL: a label swallows the rest of the file when DT changes its terminator | Import a plot with DT#;...LBpart 1#... | `test_import_hpgl.py::test_a_label_ends_where_dt_says` | FIXED `fc2ce86a1` |
| IMP-39 | S1 | rare | HPGL: the text of a comment (CO"...") is read as instructions | Import a plot whose comment contains something that reads as an instruction, for example CO"test plot, PD 0,0,4000,4000". | `test_import_hpgl.py::test_a_comment_draws_nothing` | FIXED `fc2ce86a1` |
| IMP-40 | S1 | occasional | Map to Existing puts the second layer of a file on the document's second layer, whatever that does | Import an SVG with Engrave and Cut layers, then a two-pen .plt (or a two-layer .lbrn2, or a .pdf with unnamed layers) with the dialog's defaults, start the job. | `test_import_hpgl.py::test_the_pens_of_a_plot_are_cut_alike` | REPORTED, xfail. Owner decision: match by name, colour or place. The same question: a color with an Engrave rule that lands on a layer with an Engrave and a Cut step is engraved and cut. |
| IMP-41 | S3 | common | The orientation a camera writes in a photo is not applied | Import a portrait photo from a phone. | `test_import_pictures.py::test_a_photo_is_the_way_up_it_was_taken` | FIXED `b38c7475e` |
| IMP-42 | S3 | common | A picture over 1.2 megapixels is traced too large | Trace a scan or photo of 360 mm width. | `test_import_pictures.py::test_a_large_picture_is_traced_at_its_size` | FIXED `b38c7475e` |
| IMP-43 | S4 | occasional | A picture without a resolution has another size as PNG or JPEG than as GIF or BMP | Import the same screenshot once as PNG and once as BMP. | `test_import_pictures.py::test_the_file_type_does_not_change_the_size` | REPORTED, xfail. S4. |
| IMP-44 | S2 | needs unusual steps | Tracing a drawing gives the wrong size for an SVG without viewBox, a PDF page with UserUnit and a LightBurn picture | In the import dialog switch from vectors to tracing for one of these files. | `test_import_pictures.py::test_a_traced_drawing_keeps_its_size` | FIXED `7c1164f35`, `2140f7d0c`, `d573cbcae` |
| IMP-45 | S1 | occasional | All layers of an .rd file become one shape on one Cut layer | Open an .rd job with an engraving and a cut, start it again. | `test_import_rd.py::test_the_layers_come_back` | REPORTED, xfail. Not one answer: an .rd file has no layer names or operations; depends on JOB-01 too. |
| THR-01 | S1 | occasional | A setting changed while the job is being worked out never reaches the laser | With a drawing that has several engraved shapes (or a few hundred cut shapes), change the power or speed a few times in a row, then press Start. A change that lands while the previous one is still being worked out is lost. | `test_threads_edit_during_build.py::test_a_power_set_during_the_build_reaches_the_job` | FIXED `8e04213c7` |
| THR-02 | S1 | rare | Stop waits until the drawing has been worked out (USB) | Over USB, start a job, change something on the canvas while it runs (the canvas stays editable) in a drawing with many engraved shapes, then press Stop straight away. | `test_threads_stop_while_busy.py::test_stop_does_not_wait_for_the_drawing` | FIXED `6419fa9cf` |
| THR-03 | S1 | needs unusual steps | After a failed build Start waits for ever, and a later edit starts the laser by itself (reached by fault injection only) | No natural route was found. If working out the job ever raises (the test injects MemoryError), Start seems to do nothing; when the student later edits the drawing, the finished job is handed to that old request. | `test_threads_start_after_failure.py::test_an_edit_long_after_does_not_start_the_laser` | FIXED `f84a0e6f6` |
| THR-04 | S3 | rare | After an unlucky quit the process never ends and SwiftCut cannot be opened again | Quit while a drawing with many steps is still being worked out, then open SwiftCut again. | `test_threads_quit_during_build.py::test_the_process_ends_after_a_quit_between_two_steps` | FIXED `ab4e43bf3` |
| THR-05 | S3 | rare | An array dialog outlives its project: Apply writes into the project that is gone | Open Grid Array (it does not lock the window), leave it open, open another project, then click Apply. | `ui: test_threads_array_dialog.py::test_an_array_applied_after_another_project_opened` | FIXED `81f6d2b14` |
| THR-06 | S3 | rare | An Auto Layout that fails says nothing | Run Auto Layout on a big drawing when its helper process dies (for example out of memory). | `test_threads_layout_failure.py::test_a_layout_that_dies_is_reported` | FIXED `806cae1f0` |
| THR-07 | S4 | occasional | The asset browser rebuilds every card for every shape added, removed or undone (the hang is known; new here: root cause, test, tried fix) | Work in a project with many assets and add, delete or undo shapes one after another. | `ui: test_threads_asset_browser.py::test_adding_shapes_leaves_the_cards_alone` | FIXED `eb34235b8` |
| THR-08 | S4 | occasional | The stock rectangles are worked out again for every shape of every step (known; new here: count, cost, test, tried fix) | Have stock in the project and many shapes; every edit rebuilds the job. | `test_threads_stock_work.py::test_a_build_works_out_each_stock_once` | REPORTED, xfail. S4, performance only. |
| THR-09 | S4 | rare | A killed app leaves its helper processes behind (known; new here: when it happens, test, tried fix) | Force Quit SwiftCut, or have it crash, while Auto Layout is running. | `test_threads_orphans.py::test_a_killed_app_leaves_no_process_behind` | REPORTED, xfail. S4. A cure was proven in the test (the helper ends with its parent). |
| THR-10 | S4 | occasional | Quitting does not stop the job being worked out | Quit just after an edit in a drawing with many engraved shapes, then open SwiftCut again at once. | `test_threads_quit_during_build.py::test_quitting_stops_the_job_being_worked_out` | FIXED `ab4e43bf3` |
| THR-11 | S4 | occasional | Home can be pressed with no laser connected | Press Home while the laser is not connected. | `ui: test_threads_home_offline.py::test_home_is_grey_without_a_laser` | REPORTED, xfail. S4. |
| THR-12 | S4 | needs unusual steps | The same file imported twice in quick succession gives one copy, without a message | Drop the same file on the canvas twice before the first import is in. | `test_threads_import_twice.py::test_the_same_file_imported_twice_at_once` | REPORTED, xfail. S4. |
| FIL-01 | S1 | occasional | Cancel in the sketch editor keeps the edits, and they are cut | Open a project with a sketch on the canvas, choose Edit Sketch, draw something to try it out, press Cancel, then send or export. | `ui: test_files_sketch.py::test_cancel_leaves_the_sketch_as_it_was` | FIXED `743fd8015` |
| FIL-02 | S2 | common | An open sketch is not unsaved work: closing the window, New or Open drops the drawing without asking | Draw in the sketch editor for a while, then close the window before pressing Finish. The same happens through New or Open, which stay enabled in the sketch editor. | `ui: test_files_sketch.py::test_closing_asks_about_an_open_sketch` | REPORTED, xfail. Owner decision: ask, finish or forbid. Recommended: ask, as for a changed project. |
| FIL-03 | S2 | rare | A save that fails halfway destroys the project that was there | Save over an existing project when the disk or USB stick runs full, or the stick is pulled out during the save. | `test_files_saving.py::test_a_failed_save_keeps_the_project_that_was_there` | FIXED `a24431f79` |
| FIL-04 | S2 | rare | Quitting while the settings cannot be written closes the window without the unsaved question | Have unsaved work, resize the window, and close it while the disk is full or the settings folder is read-only. | `ui: test_files_quit.py::test_quit_asks_before_unsaved_work_is_dropped[not written]` | FIXED `f0e68ea2a` |
| FIL-05 | S3 | common | Undo after Finish does not take a sketch edit back | Edit a sketch, add lines, press Finish, then press Ctrl+Z. | `ui: test_files_sketch.py::test_undo_takes_a_finished_sketch_edit_back` | FIXED `743fd8015` |
| FIL-06 | S3 | common | Double-clicking a project while SwiftCut is running does not open it | On Windows, with SwiftCut open, double-click a .ryp, .rfs or .rd file in Explorer. | `test_files_second_launch.py::test_a_project_double_clicked_meanwhile_reaches_the_running_app` | REPORTED, xfail. Not one answer on Windows (single instance): needs a Windows build to prove. |
| FIL-07 | S3 | needs unusual steps | A project that fails to open replaces the open one and keeps the old file name | With mine.ryp open, open a project with a damaged value in it, see 'Load failed', then press Ctrl+S. | `test_files_loading.py::test_a_project_that_fails_to_open_does_not_take_the_open_ones_place` | FIXED `0c2781b39` |
| FIL-08 | S3 | occasional | Closing over the 'Restore Unsaved Changes?' question discards the work | Start SwiftCut after a crash and close the window over the restore question without pressing either button. | `ui: test_files_quit.py::test_closing_over_the_restore_offer_keeps_the_offer` | REPORTED, xfail. Owner decision: closing over the question can mean Discard or Ask again. Recommended: ask again at the next start. |
| FIL-09 | S3 | rare | New or Open leaves the sketch editor open on a project that is gone, and Finish does nothing | Edit a sketch, press Ctrl+N, then press Finish. | `ui: test_files_sketch.py::test_new_project_ends_the_sketch_editor` | REPORTED, xfail. Goes with FIL-02. |
| FIL-10 | S3 | rare | Engravings and frames in files from before step types were saved load as steps that do nothing | Open an old Rayforge project (from before about February 2026) that has an engraving or a frame. | `test_files_old_projects.py::test_an_old_engraving_opens_as_an_engraving` | FIXED `77a4814d1` |
| FIL-11 | S3 | rare | A picture pasted into another project is missing from that project's file for good | Import a photo, copy it, File > New, paste, add an engraving, save, and open the project again later. | `test_files_pasted_picture.py::test_a_picture_pasted_into_a_new_project_is_saved_with_it` | FIXED `26bf720e8` |
| FIL-12 | S3 | rare | A recipe that could not be written looks saved until the next start | Add, edit or delete a recipe while the disk is full or the settings folder is read-only, then restart SwiftCut. | `test_files_recipes.py::test_a_recipe_change_that_is_not_kept_is_told` | REPORTED, xfail. Needs a message in several dialogs (wording is the owner's). |
| FIL-13 | S4 | common | 'Save' in the quit question saves a new project but does not quit | Draw something in a new project, close the window, press Save and choose a name. | `ui: test_files_quit.py::test_save_and_quit_quits_for_a_new_project_too` | REPORTED, xfail. S4. |
| FIL-14 | S4 | occasional | Layer colour and coordinate system changes are lost at quit without a question | In a saved project, change a layer's colour or coordinate system in Layer Settings, then close SwiftCut. | `ui: test_files_quit.py::test_a_new_layer_colour_is_an_unsaved_change` | REPORTED, xfail. S4. |
| FIL-15 | S4 | occasional | A project saved under a name without .ryp does not show up in Open or Open Recent | File > Save As, type 'robot plate' over the suggested name, save, and look for it in File > Open. | `ui: test_files_quit.py::test_a_project_saved_by_a_bare_name_can_be_opened_again` | REPORTED, xfail. S4. |
| FIL-16 | S4 | rare | 'Open last project' opens an older project than the one just saved | Set Startup behavior to 'Open last project', make a new project, save it, quit and start again. | `ui: test_files_quit.py::test_a_new_project_just_saved_is_the_last_project` | REPORTED, xfail. S4. |
| PLT-01 | S1 | common | The Mac app has no scipy, so sketch dimensions and constraints are never applied | In the installed Mac app: open the sketcher, draw a 100 mm line, set its dimension to 80, finish the sketch and cut it. | `test_platform_bundle.py::test_the_mac_app_has_every_package_an_addon_imports` | FIXED `7443574f7` (shown on Linux with PyInstaller; a real Mac build still has to be checked) |
| PLT-02 | S3 | common | A pasted picture is gone if the import dialog stays open longer than 5 seconds | Copy a screenshot, paste it in SwiftCut, look at the options in the import dialog for more than 5 s, press Import. | `ui: test_platform_pasted_picture.py::test_a_pasted_picture_is_imported_when_the_dialog_is_confirmed[30]` | FIXED `4d5a3c47c` |
| PLT-03 | S3 | rare | SwiftCut opens no window when its settings cannot be written (full disk, foreign folder) | The disk is full, the quota on a network home is used up, or the settings folder belongs to another user; start SwiftCut. | `ui: test_platform_startup.py::test_the_window_opens_when_a_folder_cannot_be_written[config]` | FIXED `e07685e06` |
| PLT-04 | S3 | rare | SwiftCut exits without a message when its log file cannot be created | The log folder is not writable, for example made by an administrator's first run; start SwiftCut. | `ui: test_platform_startup.py::test_the_window_opens_when_a_folder_cannot_be_written[state/swiftcut/log]` | FIXED `0c30ed2de` |
| PLT-05 | S3 | occasional | SwiftCut exits silently when another user or program has its port | On a shared Mac, student A leaves SwiftCut open and student B logs in with fast user switching and starts SwiftCut. Any other program on port 51987 does the same. | `ui: test_platform_startup.py::test_the_window_opens_when_someone_else_has_the_port` | FIXED `f78f83fbc` |
| PLT-06 | S4 | rare | SwiftCut may refuse to open for up to a minute after it was opened twice and closed | Start SwiftCut while it is already running, close the window, start it again within a minute. | `test_platform_single_instance.py::test_swiftcut_opens_again_once_it_was_closed[True]` | FIXED `f78f83fbc` |
| PLT-07 | S4 | rare | Restarting the packaged app opens the program itself as a file | In the installed app, change the language in Settings and press Restart. | `ui: test_platform_startup.py::test_a_restart_of_the_packaged_app_opens_no_extra_file` | REPORTED, xfail. S4. |
| PLT-08 | S3 | occasional | {today()} and {now()} in a sketch text burn the UTC date, not the local one | Put {today()} in a sketch text and engrave it late in the day in the Americas (from 16:00 in California, 19:00 on the US East Coast, in winter). | `test_platform_dates.py::test_a_date_stamp_is_the_date_where_the_laser_is` | FIXED `6b49cfe0c` |
| PLT-09 | S3 | occasional | A decimal comma in the sketcher's Edit Constraint dialog is accepted and ignored | On a computer set to German, Spanish or another language with a decimal comma: edit a dimension, type 80,5 and press OK. | `ui: test_platform_sketch_dimension.py::test_a_typed_dimension_is_applied_or_refused[80,5]` | FIXED `54456b71f` |
| PLT-10 | S2 | needs unusual steps | Opening a sketch or project calls any Python function the file names | Open a .rfs or .ryp file prepared by someone with bad intentions. | `test_platform_untrusted_files.py::test_a_parameter_type_is_not_a_function_to_call[project]` | FIXED `41026b2ab` |
| PLT-11 | S3 | needs unusual steps | The formula 9**9**9 in a sketch freezes SwiftCut for good | Type 9**9**9 as a sketch dimension, or open a file that has it. | `test_platform_untrusted_files.py::test_a_formula_is_given_up_when_it_never_ends` | FIXED `a3afa77a4` |
| PLT-12 | S2 | needs unusual steps | An SVG with very many nested groups crashes SwiftCut | Import an SVG with tens of thousands of nested <g> elements (a made-up or damaged file, not a normal drawing). | `test_platform_untrusted_files.py::test_a_deeply_nested_drawing_does_not_end_the_program` | FIXED `5fba6803e` |
| PLT-13 | S4 | rare | The running session's log is deleted when older logs have a later date | The Mac's clock was ahead for five sessions (flat battery, wrong date) and was then corrected; start SwiftCut and have a problem. | `test_platform_logging.py::test_a_session_keeps_its_log_when_the_clock_was_ahead` | REPORTED, xfail. S4. |
| PLT-14 | S4 | occasional | A session's log file has no size limit | Leave SwiftCut open for a long time, send many photo engravings over USB, or meet an error that repeats in a timer or redraw. | `test_platform_logging.py::test_a_session_log_stops_growing` | REPORTED, xfail. S4. |
| PLT-15 | S4 | rare | Undo joins moves made minutes apart after the clock is set back | Move a shape, the computer's clock is corrected backwards, move it again, press Undo once. | `test_platform_dates.py::test_moves_far_apart_stay_apart_when_the_clock_is_set_back` | REPORTED, xfail. S4. |

Found outside the hunters' lists, by the lead or from
`BUGS_FOR_HUNTER.md`:

| Id | Sev | Likelihood | Finding | Test | Status |
|---|---|---|---|---|---|
| JOB-17 | S1 | rare | The engraving made before a change of the head's spot size is sent | `test_pipeline_warm_cache.py` | FIXED `40212ef28` |
| UIS-01 | S3 | common | View menu: Snapping, Trackpad-Flick Inertia and Trackpad Haptics are never shown | `tests/ui_gtk/test_main_menu.py` | FIXED `94fbfe50f` |
| UIS-02 | S3 | occasional | A shape taken out of a frame leaves a pale copy at its old place on the canvas. The job is right. | `test_lead_split_shapes.py` | FIXED for what is left after a deletion `3cfcff2f7`. REPORTED for the rest: a piece still shows its neighbours |
| UIS-03 | S3 | common | With Auto-update off, Start stays grey after Recalculate (F5) | `test_lead_auto_update_off.py` | FIXED `bb4add29a` |
| UIS-04 | S1 | occasional | Undo 0.1 to 1 s after a resize: the job engraves the old size until the next edit | `test_lead_edit_during_build.py`, `test_lead_undo_during_engrave.py` | FIXED `8e04213c7` and `7d8d694ad` |
| UIS-05 | - | - | Job bytes differed once at N=100 in the smoother's session | none | SUSPECTED. Not reproduced here in any run of the four hashes |
| UIS-06 | S2 | needs unusual steps | On Linux, a Save dialog closed within a split second of opening can end the program. A bug in GTK 4: 40 lines of plain GTK without SwiftCut crash the same way (`gtk_box_remove: assertion 'GTK_IS_BOX'`). A Mac uses the system's own dialog. | seen once by monkey seed 43 | REPORTED, not SwiftCut's |
| JOB-18 | S1 | occasional | First switch to the other laser in a session, or a project opened before the machine's driver is ready: every engraved row has two run-ups, the job's box begins 22.5 mm early and the engraving lands 22.5 mm off | `test_pipeline_machine_switch.py` | FIXED `9922c489a` |
| JOB-19 | S1 | needs Auto-update off | A resize, group or combine on the canvas leaves Start on offer, and it cuts the old outline | `test_job_manual_update.py` | FIXED `277a93185` |
| JOB-20 | S1 | needs Auto-update off | The jog panel's Start is never greyed out and cuts the job from before the edit (80 % after the step was set to 20 %) | `test_job_manual_update.py`, `tests/ui_gtk/hunt/test_panel_start_manual_update.py` | FIXED `e502a2098` |
| LNK-20 | S1 | rare | Stop pressed while Home is still sending its speed: the head homes after the Stop | `test_link_interlock.py` | FIXED `e022c6882` |
| LNK-21 | S1 | rare | Home, Stop, Move To, Start: the job starts on the way to the place (LNK-04 again). Stop, Start, Stop while a position reply is lost: the second Stop is swallowed and the job is cut | `test_link_interlock.py` | FIXED `e022c6882` |
| LNK-22 | S3 | Ethernet only | A Stop waits up to 4 s behind a lost reply to a job chunk | `test_link_udp.py` | REPORTED. Whether the controller takes a Stop before that has to be seen on a real one |
| IMP-47 | S3 | occasional | An SVG from an older Illustrator that names its namespaces in the DOCTYPE is refused ("SVG contains no geometry or dimensions.") | `test_import_svg_open.py` | REPORTED. Old behaviour; reading its entities safely is more than a small change |
| IMP-46 | S4 | rare | An SVG without width, height and viewBox is refused | `test_import_svg_open.py` | REPORTED |
| PLT-16 | S4 | needs unusual input | `factorial(9**9)` in a sketch dimension freezes the program. Powers have a limit now, other functions do not | `test_platform_untrusted_files.py` | REPORTED |
| PLT-17 | S4 | needs a crafted file | A project's drawing recipe may name any Python function; it is called with fixed arguments | `test_platform_untrusted_files.py` | REPORTED. Which recipes older projects use decides what may be allowed |

Found while closing out. "Final" is `test_final_review.py`, where each has a
strict xfail; "script" means it was shown once by a reviewer's script, kept
in the notes folder.

| Id | Sev | Likelihood | Finding | Test | Status |
|---|---|---|---|---|---|
| RAS-10 | S1 | rare | A Min Power the student picked is lost when Power is at or below it while the project is saved and opened again | `test_raster_min_power.py` | FIXED `f92b18ebe` |
| EDT-21 | S1 | rare | Ungroup puts a tab on the other outline where two share an edge. Not in 0.4.0, which dropped both tabs | `test_edits_tabs.py` | FIXED `b5ff3c97d` |
| IMP-48 | S2 | occasional | An SVG layer that holds only clones (`<use>`) is left out without a word | `test_import_svg_clones.py` | FIXED `7988b36f2` |
| IMP-49 | S1 | occasional | What a cloned group or symbol hides is cut, an Illustrator symbol's invisible box for one | `test_import_svg_clones.py` | FIXED `7522610be` |
| IMP-50 | S1 | occasional | A circle, arc or rounded corner that an SVG stretches is cut as a circle, though the screen shows an oval | `test_import_svg_curves.py` | FIXED `ba33856e0` |
| IMP-51 | S1 | rare | In a PDF or AI, a line after a closed outline in the same path is joined to it: the laser burns the way there | `test_import_pdf.py` | FIXED `6e104703d` |
| LNK-23 | S1 | rare | A Start outlives a lost connection while the job is prepared: after the reconnect the head moves and the job is cut | final | REPORTED, xfail. Protected path; needs care, not haste |
| LNK-24 | S1 | occasional | Start is taken while Home still drives the head to the start corner: the job is cut on the way there, up to 700 mm off | final | REPORTED, xfail. As above. Home should hold Start back until the head has landed, as Move To does since LNK-04 |
| JOB-22 | S1 | needs Auto-update off | An edit made while F5 works the job out is not in the job Start then sends (80 % after 35 % was set) | final | REPORTED, xfail |
| JOB-21 | S1 | rare | A circle sheared on the canvas is cut 0.15 to 0.7 mm off its oval. 0.4.0: 3 to 70 mm off (JOB-03) | final | REPORTED, xfail. raygeo's arcs |
| RAS-11 | S1 | occasional | Undo of a recipe leaves Min Power at the recipe's Power when that is the lower one: a step at 80 % comes back as 65 to 80 % | final | REPORTED, xfail. Undo sets Power last. A small fix, found too late |
| RAS-13 | S1 | occasional | See-through black in a PNG is burnt about half as strong as the gray it looks like | final | REPORTED, xfail. Not one answer: some may use it as it is |
| RAS-12 | S3 | rare | A speck finer than the laser's dot counts to the outline of an engraving but is not burnt: the engraving starts a few mm off its corner. New with RAS-01 | final | REPORTED, xfail |
| EDT-22 | S1 | rare | A sketch copied from a newer version of a project and pasted into an older one is drawn as the older one | final | REPORTED, xfail |
| EDT-23 | S3 | rare | New Sketch, then Cancel, throws away the steps left to redo | final | REPORTED, xfail |
| IMP-52 | S1 | occasional | The Min Power of a LightBurn Cut layer is not read: 80 to 80 % instead of 15 to 80 % | final | REPORTED, xfail. Do this one first: a small change in the importer |
| IMP-53 | S3 | rare | The dashes of a dashed PDF rectangle start at another corner than in the drawing | final | REPORTED, xfail |
| IMP-54 | S1 | rare | A stretched arc or rounded corner with one radius of 0 is drawn as a curve or cut short | final | REPORTED, xfail. raygeo |
| IMP-55 | S3 | rare | A shape that one clone shows and another hides is cut in both places; a clone of a clone that shows nothing is cut | script | REPORTED. raygeo reads one shape for all its places |
| IMP-56 | S1 | occasional | Of two outlines in a PDF or AI that touch at a corner, one is not cut, without a word (two triangles side by side: 80 of 160 mm). Half a millimetre apart, both are | final | REPORTED, xfail. Cause not found yet |
| IMP-57 | S1 | rare | An SVG with a CSS rule SwiftCut cannot read (`a:hover`) keeps clones that show nothing, and they are cut. New with IMP-48, for a layer of only such clones | final | REPORTED, xfail |
| IMP-58 | S1 | rare | A stretched circle loses its color rule in an SVG whose CSS says `!important` about paths. New with IMP-50 | final | REPORTED, xfail |
| LNK-25 | S3 | rare | Stop pressed in the instant the job is encoded: the head still makes its move to the start corner, laser off, and nothing is cut. Seen once in the merged suite, not in 800 more tries | `test_link_stop.py::test_a_stop_while_the_job_is_encoded_moves_nothing` | REPORTED. A matter of a moment: it takes a Stop just as the encoding ends |
| FIL-17 | S2 | rare | If SwiftCut is killed in the middle of a save in a folder that takes no new files, or of a project with two names, the project is destroyed | script | REPORTED. Everywhere else FIL-03 protects it |
| FIL-18 | S3 | needs a made-up error | Open says "Load failed" though the project is open, when the first redraw fails | script | REPORTED |
| FIL-19 | S4 | rare | A project with two names that may be written but not read can no longer be saved. New with FIL-03 | script | REPORTED. It cannot be opened either |
| FIL-20 | S4 | occasional | A save drops extra file attributes, such as Finder tags. New with FIL-03 | script | REPORTED. Shown on Linux |
| PLT-18 | S3 | rare | A second window opens when the lock file is made unreadable while SwiftCut runs; with a read-only one a second launch may not bring the first window to the front. New with the port fixes | script | REPORTED |
| PLT-19 | S4 | rare | Another program that sits on SwiftCut's port and says nothing is taken for a running 0.4.0, so SwiftCut does not open. The price of recognising a 0.4.0 | script | REPORTED |
| THR-13 | S4 | not reached | A background task given a named argument fails. No code in SwiftCut does that | script | REPORTED |

## Left to the owner

Your task file said to report these and not fix them. The first four have
a strict xfail in `tests/hunt/test_owner_decisions.py`.

| Question | What happens to a student | Reproduce |
|---|---|---|
| Hidden layers are still cut | Hides last week's part with the eye, presses Start: both parts are cut, the hidden one over whatever lies there. | `test_what_is_not_on_screen_is_not_cut`: 8 cuts instead of 4 |
| Tab Power does nothing | Sets 10 % so tabs are scored and snap off cleanly. The bytes are the same as with 0 %. No danger, but the test card lies. | `test_tab_power_is_the_power_in_the_tabs` |
| Bidirectional Scan Offset does nothing | Measures a comb edge on a test card, types the offset in, engraves again: the same bytes. | `test_the_scan_offset_moves_every_other_row` |
| A job past the bed starts anyway | The notice and the first move come together, so the head runs into the end of the axis with the laser on. This is the one I would decide first. | `test_a_job_that_leaves_the_bed_does_not_start` |
| raygeo upgrade | 1.38.3 causes JOB-13, JOB-16, RAS-05, RAS-08; RAS-01 and EDT-01 are worked around in SwiftCut. Not tried with a newer version. | the xfails of those ids |
| Licences | SwiftCut is MIT. It uses pymupdf (AGPL-3.0 or a paid licence) for `.ai` and `.pdf`, and the environment holds poppler, fftw and x265 (GPL-2.0) and ghostscript (AGPL-3.0). Giving the app out may bring their terms with it. I did not check what the packaged app contains. | `importlib.metadata`, `.pixi/envs/default/conda-meta` |
| Wording | New messages were needed for some fixes (list below); please read them. | |

More decisions came out of the hunt. They are in the table as "Owner
decision", most urgent first: JOB-01, JOB-12, RAS-03, ENC-02, FIL-02,
IMP-05 with IMP-30, LNK-14.

## Hunted and found right

These were attacked and held. "Scratch" means the check was run once and is
not kept as a test.

- **Place, size, turn and mirror of parts.** Random parts and evenly
  scaled groups, 2000 cases on each machine: the bytes match the canvas
  within 0.01 mm (shapes under 0.3 mm within 0.03 mm). Crop to Stock
  against an independent clip: 400 cases, within 0.004 mm.
- **Power, speed, air and order.** Random jobs with settings changed in any
  order: every cut has the last setting made before it. Layer order, step
  order, passes and hidden steps are right in the bytes.
- **Coordinates.** No drift over 20,000 small steps, the jump at 8192 µm is
  right on both axes, NaN and infinity raise an error and never become
  bytes. Checksums and command lengths hold in every decoded job.
- **Sending.** Blocks of at most 1000 bytes that hold whole commands, over
  USB and UDP. The exported file is what is sent. Ten cable pulls in a row
  leak no port and no reader. A failed job is never sent again by itself.
- **Undo and redo.** Editor actions in random order, 2000 kept cases and
  16,000 scratch ones: exact, apart from the findings in the table.
- **Save and open.** 2000 random step settings, 400 random documents, 189
  imports and 30 projects written by 0.1.0. A disk that fills up, odd file
  names and links were tried too.
- **Import sizes.** SVG in mm, cm, in, pt, pc and px; seven DXF units;
  turned and cropped PDF pages; HPGL; PNG, JPG, BMP and TIFF resolution.
- **Threads.** The import dialog driven faster than its previews, quitting
  during a step or Auto Layout, crash recovery after a kill.
- **Hostile files.** XML bombs and links to local files in an SVG are
  refused. 50 projects opened in a row leave nothing behind.

## Suspected, not proven

Nothing was changed for these.

- **An engraving may get no run-up from the controller.** SwiftCut writes
  `CA 01 00` for scan parts. An outside project (ruida-pa 0.24.0) reads
  that as "overscan off". Look at the edges of the first engraving.
- **A lost reply over Ethernet** makes SwiftCut send a block again. Whether
  the controller then cuts it twice needs a real one. USB never re-sends.
- **A USB device that stops taking bytes** during an upload is waited on
  without end. Stop ends it.
- **Quitting during a job** asks nothing and sends no Stop.
- **Half a job** may stay in the controller after a cable is pulled during
  an upload; the next Start might be read as its continuation.
- **A speed above the machine's maximum** reaches the wire. The code calls
  the wide range deliberate; please confirm.
- **HPGL** `BL`, `WD`, `CO` without quotes and `PE` data are read as
  drawing instructions and can burn a line.
- **DXF**: dimensions, leaders and multi-lines are left out without a word;
  blocks that insert each other end in an error.
- **Prepared files**: an SVG with 10 million copies of a shape blocks the
  import, and a small `.ryp` can unpack to 1 GB.
- **A closed outline can be cut the other way round** from one build to the
  next when it comes from a rendered picture. Same line, other direction.
- **Restart after a language change**, then Cancel in the unsaved question:
  the next normal quit may start SwiftCut again (read only).
- **Export Object** proposes the imported file's own name, so one Save can
  overwrite the original drawing (read only).

## Not covered

- Nothing ran on a real laser, a Mac or Windows. The packaged Mac app was
  only unpacked and read.
- What a real controller does with each command: only the bytes and their
  order are proven.
- Files made by the real programs (Illustrator, CorelDRAW, Fusion, Onshape,
  current LightBurn). Tests use the files in the repository and hand-written
  ones.
- Two-head machines beyond one probe, rotary layers, reversed axes, CO2
  frequency and pulse width.
- Changing connection settings or the coordinate system during a job, and
  jobs started at the machine's panel.
- Damaged machine profiles and material libraries beyond the settings
  folder of 0.1.0, network drives, power loss right after a save.
- Sessions of several hours.
- Known vulnerabilities of the dependencies.

## Astra's reading against the hunt

GPT 6.3 Astra (through Codex) read three areas on its own before the hunt.
Every claim was then tried with a test.

| Astra's claim | Outcome |
|---|---|
| Job 1: raster power goes above the step's power | True, ENC-01 |
| Job 2: the job is sent in the wrong coordinate space | True that it is turned; its diagnosis (a mirror) is wrong, it is 180°. JOB-01 |
| Job 3: raster edits leave the old engraving | True, JOB-05 |
| Job 4: a moved group keeps its old crop | True, JOB-07 |
| Job 5: shear is lost | True, JOB-03 |
| Job 6: another head keeps the first head | True, JOB-10. The second half (`CA 10`) has no source, so unproven |
| Job 7: Tracing Threshold leaves old paths | True, JOB-06 |
| Job 8: work area changes keep old crops | True, JOB-08 |
| Job 9: Travel Speed and PWM never reach a job | True for Travel Speed, ENC-04; PWM has no row on these diode heads |
| Job 10: Frame sends no job header | True, ENC-03 |
| Link 1: UDP sends job data after Stop | True, LNK-17 |
| Link 2: Stop does not cancel a Start being prepared | True, LNK-01 |
| Link 3: Home interrupts a running job | True, LNK-02 |
| Link 4: a move goes out after Stop | True, LNK-07 |
| Link 5: a homing timeout causes a parking move | True, LNK-06 |
| Link 6: a lost reply uploads a block twice | The second send is real; what the controller does is suspected only |
| Link 7: a lost link ends the job as finished | True, LNK-08 and LNK-09 |
| Link 8: USB drops a raw rejection byte | True, LNK-18 |
| Link 9: errors leave stale waiters | True for the part that can be reached: LNK-15 |
| Link 10: a USB upload can wait for ever | Reproduced; Stop ends it. Suspected list |
| Link 11: reconnecting reports idle | True, LNK-05 |
| Link 12: Pause waits behind the upload | Refuted: documented design |
| Link 13: refused jobs add machine hours | True, LNK-11 |
| Data 1 to 11 | All true: EDT-02, EDT-05, EDT-06, IMP-38, FIL-03, FIL-11, FIL-12, IMP-39, EDT-11, EDT-17, EDT-15 |

How independent was it? Less than planned. The link and pipeline hunters
opened Astra's file before their own hunt, so for those areas I cannot say
who would have found what. Found by both without knowing of each other:
ENC-03, ENC-04, IMP-38 and FIL-03.

What only the hunt found is most of the list, with JOB-04 (layer order),
JOB-12 (holes after the outline), EDT-01 (tabs cut across the part),
RAS-01 (rows mirrored) and PLT-01 (no scipy on the Mac) as the worst.

Two of our own hunters were wrong as well. One reported that 300 random tab
cases held while EDT-01 was there (it only looked at simple outlines), and
one called the head spot size clean while JOB-17 was there.

## Proof

On `ec8bf994c`, the last commit that changes SwiftCut's code; what came after
is tests, `STATUS.md` and this report. The full suite ran once more on
`79739b14f`, which has all the tests.

| Check | Result |
|---|---|
| Full suite, as `pixi run test` runs it | 8661 passed, 0 failed, 12 skipped, 105 expected failures (99 on `ec8bf994c`) |
| Every UI test file | 184 of 184: the 144 marked files of `tests/ui_gtk` and 20 of the add-ons, one display each, and the 20 files of `tests/ui_gtk` without the "ui" mark, which neither `pixi run test` nor `pixi run uitest` runs (460 tests) |
| Four job hashes against `many-shapes-baseline.json` | All the same: 100, 300, 1000 and 3000 shapes |
| 21 documents against 0.4.0 | 8 the same, 13 different: the table above, each with its reason |
| Monkey, 4 GB cap, saved seeds | 33,395 steps over all 26 saved seeds. No crash, no run killed for memory, highest peak 3837 MB. 24 seeds ran to the end; two stopped early, see below |
| Review of the complete diff `783677c3a..84e2c5ef1` | GPT 6.3 astra (Codex, effort high), in two halves. Verdict of both: hold the merge. 23 findings: 12 fixed (of two of them a rest is listed), 11 listed |
| Read of the fixes after it | GPT 6.3 astra up to `9e31be801`, cut off by its usage limit before it could write its answer. Its scripts and notes showed four regressions: three fixed, one listed (RAS-12) |
| Read of the last fixes, `150635f2b..ec8bf994c` | Claude Opus 5.6, an agent that wrote none of them. Two rare regressions (IMP-57, IMP-58) and two older bugs (IMP-56, and a wider case of RAS-11), all listed. Between `84e2c5ef1` and `150635f2b` only a test file changed, so all code was read by one of the two. Not reached: the sketch window on a real screen, and the second-window check with real processes |

**What the monkey met.** The two early stops and the freezes are the same on
the code of 0.4.0, where I ran the three seeds again:

- Seed 101 stopped at step 827: a burst of duplicates makes 305 large pieces
  and passes the monkey's own line of 3.5 GB. With the line at 3.95 GB it ran
  to the end on this branch, under the 4 GB cap.
- Seed 65 stopped at step 964: emptying a project of 3000 shapes froze the
  window for over 30 s, in the asset browser. Known, see
  `SMOOTH_AND_LEAN_REPORT.md`. The same seed froze for about 10 s at step 596.
- Seed 64 froze for about 10 s at step 1921, when 18,000 shapes were pasted,
  and went on.
- In the log: hostile files that were refused, Home without a machine, GTK
  size warnings, and `InvalidStateError` in the background loop. The last is an
  import that was cancelled and answered late (`run_on_main_thread` in
  `shared/tasker/manager.py`); the answer is dropped, nothing else happens.
  0.4.0 does the same.

**The trial merge with `ui/smoother` (`390b54854`)**, on the same commit:

| Check | Result |
|---|---|
| Conflicts | `STATUS.md` only |
| Full suite | 8669 passed, 0 failed, 12 skipped, 99 expected failures; the six expected failures added since fail there too, as they should. A first run had one failure, LNK-25, which 800 repeats under load did not show again |
| Every UI test file | 187 of 187 (167 with the "ui" mark, 20 without) |
| Undo within a second of a resize | 6 of 6 pass; on `ui/smoother` alone 6 of 6 fail |


## Texts a student can now see

Please check the wording:

- "Auto Layout failed. Nothing was moved."
- "Some LightBurn shapes could not be read and were left out: {names}.
  Convert them to paths in LightBurn and save the project again."
- "Shapes that are on no layer were not imported. Put them on a layer in the
  drawing program."
- "the drawing could not be worked out" (the reason in the Start error)
- "Add asset" (the name of an undo step)
- "Changes to settings cannot be saved. The disk may be full, or the settings
  folder is read-only."
- "This SVG file has more than {levels} groups inside each other, too many to
  import."
- "more than one value"

One control changed: an engraving in Power Modulation no longer shows Scan
Mode, because that mode now always sweeps whole rows (RAS-01).

## Older tests I changed

| Test | Why |
|---|---|
| `tests/doceditor/import_golden.json`, 6 numbers of circle.dxf | IMP-28: the file has no header and came in as 900 mm; it is 100 mm |
| `tests/image/test_dxf_tree.py`, one line | IMP-07: a block's shapes on layer 0 belong to the layer of the insert |
| `tests/image/lightburn/test_lightburn_importer.py`, four checks | IMP-04: they expected the power of a picture layer twice, so 40 % burnt at 16.9 % |
| `tests/doceditor/test_job_history.py`, one label | FIL-10: old engraving steps load as "Engrave" now |
| `test_slider_entries.py`, `test_smooth_group.py` | They were red before my work: the app says "Enter a number" since `f69fd9660` |
| `tests/ui_gtk/test_sketch_mode_reentry.py` | It used a mock sketch, which the undo fix cannot copy |
| `test_raster_step.py`, one entry | JOB-17: the spot size is part of what is checked for changes |
| `test_sketch_text_templates.py::test_resolve_date_today` | PLT-08: `{today()}` is the local date, as the manual says |
| `tests/image/test_svg_tree.py`, one xfail removed | IMP-21: a symbol's viewBox is read now |

## How it was done

- The commits are local. Nothing was pushed, and `main` was not touched.
- The machine has no git identity, so the commits carry the name and address
  of commit `783677c3a`, set for each command only.
- Each fix is one commit with the test that failed before it, except where
  two findings had one cause.
- The fixes were made by Claude Opus 5.6 helpers and by me, never more than
  three at once, and I read and tested each one before keeping it.
- Notes, scripts and all reviews are kept in
  `~/projects/.worktrees/swiftcut/bughunt-notes`; the final one in
  `final-review`.
