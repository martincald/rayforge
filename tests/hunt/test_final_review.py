"""What the final reviews of the bug hunt found and left as it is.

GPT 6.3 astra read the whole diff, and Claude Opus 5.6 the last fixes.
older() marks what 0.4.0 does as well, newer() what came with a fix.
"""

import asyncio
import io
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest
import pytest_asyncio
from edits_harness import add_step as add_cut
from edits_harness import burnt_length, job_bytes
from encoder_production import job_ops
from import_files import (
    PT,
    SVG_NS,
    lightburn_cut,
    lightburn_f,
    svg_f,
    write_lightburn,
    write_pdf,
    write_svg,
)
from import_harness import box, import_file, length, letter_f, wrong
from job_corpus import _circle, _place, _vector
from link_fakes import (
    HOME_XY,
    RAPID,
    StartCorner,
    rapid_target,
    running_rig,
    start_cmd,
    until,
)
from PIL import Image
from pipeline_harness import (
    add_step,
    difference,
    empty_doc,
    job_strokes,
    lab_machine,
)
from raster_harness import add_picture, send
from raster_harness import add_step as raster_step
from raygeo.ops import Ops
from test_import_pdf import path_of
from test_raster_min_power import SHIPPED_RECIPES, _doc, _powers
from test_threads_edit_during_build import _start

from swiftcut.core.asset_registry import asset_type_registry
from swiftcut.core.doc import Doc
from swiftcut.core.recipe_manager import RecipeManager
from swiftcut.core.undo import ChangePropertyCommand
from swiftcut.core.vectorization_spec import TraceSpec
from swiftcut.doceditor.asset_cmd import UpdateAssetCommand
from swiftcut.doceditor.step_cmd import StepCmd
from swiftcut.image.png.importer import PngImporter
from swiftcut.image.svg.importer import SvgImporter
from swiftcut.pipeline import intent_controller


def older(reason):
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=reason)


newer = older


@older("a job being worked out by F5 is sent without the edit after it")
@pytest.mark.asyncio
async def test_without_auto_update_start_has_the_edit_made_during_f5(
    task_mgr, context_initializer, monkeypatch, zero_debounce_delay
):
    _, bench = await _start(
        task_mgr, context_initializer, monkeypatch, "ContourStep"
    )
    pipeline = bench.editor.pipeline
    context_initializer.config.set_auto_pipeline(False)
    while pipeline.is_busy:
        await asyncio.sleep(0.01)
    working, release = threading.Event(), threading.Event()
    original = intent_controller.run_intent

    def gated(*args, **kwargs):
        working.set()
        release.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(intent_controller, "run_intent", gated)
    bench.resize_shapes()
    pipeline.recalculate()
    for _ in range(250):
        if working.is_set():
            break
        await asyncio.sleep(0.01)
    assert working.is_set()

    bench.set("power", 0.35)
    asyncio.get_running_loop().call_later(0.15, release.set)

    assert await asyncio.wait_for(bench.powers(), 5) == {35}


@pytest_asyncio.fixture
async def rig(lite_context, task_mgr, machine, monkeypatch):
    async with running_rig(lite_context, task_mgr, machine, monkeypatch) as r:
        ops = Ops()
        ops.job_start()
        ops.layer_start("cut")
        ops.set_power(0.5)
        ops.set_feed_rate(1200)
        ops.move_to(0, 0, 0)
        ops.line_to(20, 0, 0)
        ops.line_to(20, 10, 0)
        ops.layer_end("cut")
        ops.job_end()
        r.cmd = start_cmd(task_mgr, ops)
        yield r


@older("a Start outlives a lost connection while the job is worked out")
@pytest.mark.asyncio
async def test_a_start_does_not_outlive_its_connection(rig):
    preparing, release = threading.Event(), threading.Event()

    async def build():
        preparing.set()
        while not release.is_set():
            await asyncio.sleep(0.005)
        return MagicMock()

    rig.pipeline.generate_job_artifact_async = build
    rig.cmd.run_send_job(rig.machine)
    await until(preparing.is_set)
    await rig.driver._disconnect_transports()
    rig.fake.plug()
    await rig.driver._client.connect()
    rig.fake.position = [900000, 200000]
    release.set()
    await asyncio.sleep(0.7)

    moves = [rapid_target(c) for c in rig.fake.sent if c.startswith(RAPID)]
    rig.fake.finish_job()
    assert not moves
    assert not rig.fake.chunks()


@older("Start is taken while Home still drives the head to its corner")
@pytest.mark.asyncio
async def test_a_start_during_homes_last_move_is_not_cut_on_the_way(rig):
    corner = next(
        c
        for c in StartCorner
        if rig.machine.panel.start_corner_offset(c, 20, 10) == (0, 0)
    )
    rig.machine.set_start_corner(corner)
    rig.fake.travelling = True
    rig.cmd.home(rig.machine)
    await until(lambda: HOME_XY in rig.fake.sent)
    rig.fake.finish_homing()
    await until(lambda: any(c.startswith(RAPID) for c in rig.fake.sent))
    await asyncio.sleep(0.05)
    rig.fake.position = [v // 2 for v in rig.fake.target]

    rig.cmd.run_send_job(rig.machine)
    await asyncio.sleep(0.6)

    rig.fake.finish_job()
    assert not rig.fake.chunks()


@older("the pasted sketch draws what the open project's older one draws")
def test_a_sketch_pasted_into_an_older_version_is_the_copied_one(
    doc_editor, context_initializer
):
    from sketcher.core.sketch import Sketch

    asset_type_registry.register(Sketch, "sketch")
    machine = lab_machine(context_initializer, "ilab-614")
    add_cut(context_initializer, doc_editor.doc.active_layer)
    plate = Sketch(name="plate")
    a = plate.origin_id
    b, c, d = (plate.add_point(*p) for p in ((60, 0), (60, 40), (0, 40)))
    for ends in ((a, b), (b, c), (c, d), (d, a)):
        plate.add_line(*ends)
    doc_editor.doc.add_asset(plate)
    shape = doc_editor.edit.add_geometry_provider_instance(
        plate.uid, (100, 100)
    )
    saved = doc_editor.doc.to_dict()
    changed = Sketch.from_dict(plate.to_dict())
    changed.add_line(a, c)
    UpdateAssetCommand(doc_editor.doc, plate.uid, changed.to_dict()).execute()
    copied = burnt_length(job_bytes(doc_editor.doc, machine))
    doc_editor.edit.copy_items([shape])
    doc_editor.set_doc(Doc.from_dict(saved))
    (original,) = doc_editor.doc.all_workpieces

    doc_editor.edit.paste_items()
    doc_editor.doc.active_layer.remove_child(original)

    pasted = burnt_length(job_bytes(doc_editor.doc, machine))
    assert pasted == pytest.approx(copied, abs=0.1)


@older("a LightBurn cut layer's Min Power is not read")
@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["Cut", "Scan+Cut"])
async def test_a_lightburn_cut_keeps_its_min_power(doc_editor, tmp_path, kind):
    path = write_lightburn(
        tmp_path / "f.lbrn2",
        lightburn_cut(0, kind, maxPower=80, minPower=15, speed=10),
        lightburn_f(0, 10, 10),
    )
    found = await import_file(doc_editor, path)
    job, _burns = send(found.doc, found.machine)
    powers = {
        (round(c.min_power / 163.83), round(c.max_power / 163.83))
        for c in job.cuts
        if c.imd_power is None
    }
    assert powers == {(15, 80)}


@older("the dashes of a rectangle start at another corner than it does")
@pytest.mark.asyncio
async def test_a_dashed_pdf_rectangle_starts_with_a_dash(doc_editor, tmp_path):
    content = "[10 10] 0 d 10 10 100 60 re S"
    path = write_pdf(tmp_path / "f.pdf", content)
    lines = (await import_file(doc_editor, path)).strokes()
    x, y = np.vstack(lines).min(axis=0)
    bottom = [s[:, 0] for s in lines if max(s[:, 1]) < y + 0.01]
    starts = sorted((min(xs) - x) * PT for xs in bottom)
    assert starts == pytest.approx([0, 20, 40, 60, 80], abs=0.1)


@older("raygeo draws a corner or arc with one radius of 0 as a curve")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "shape",
    [
        '<path transform="scale(2 1)" d="M10 10A0 5 0 0 1 20 10V20H10Z"/>',
        (
            '<rect transform="scale(2 1)" x="10" y="10" width="10" '
            'height="10" rx="0" ry="5"/>'
        ),
    ],
    ids=["arc", "corners"],
)
async def test_a_radius_of_nothing_is_a_corner(doc_editor, tmp_path, shape):
    path = write_svg(tmp_path / "f.svg", shape)
    found = await import_file(doc_editor, path)
    assert wrong(found.strokes(), [box(0, 0, 20, 10)]) is None


@older("raygeo shears an arc coarsely: 0.15 to 0.7 mm off, once 3 to 70")
@pytest.mark.parametrize(
    ("width", "height", "skew"), [(50, 25, 20), (100, 50, 40), (200, 75, 45)]
)
def test_a_sheared_circle_is_cut_as_drawn(
    context_initializer, width, height, skew
):
    machine = lab_machine(context_initializer, "ilab-614")
    doc = empty_doc()
    add_step(context_initializer, doc.active_layer)
    matrix = _place(100, 100, width, height, skew=skew)
    part = _vector(doc, doc.active_layer, _circle(), matrix)
    world = part.get_world_transform()
    drawn = [
        world.transform_point((0.5 + np.cos(t) / 2, 0.5 + np.sin(t) / 2))
        for t in np.linspace(0, 2 * np.pi, 720)
    ]

    assert difference([np.array(drawn)], job_strokes(doc, machine)) < 0.1


@older("Undo sets Power last, so Min Power stays at the recipe's Power")
def test_undo_of_a_recipe_with_less_power_than_the_picked_min(
    doc_editor, tmp_path
):
    machine = lab_machine(doc_editor.context, "ilab-614")
    recipes = RecipeManager(tmp_path / "recipes")
    recipes.sync_builtins(SHIPPED_RECIPES)
    doc, step = _doc(doc_editor.context)
    step.set_power(0.8)
    step.set_min_power(0.6)
    history = doc_editor.history_manager
    with history.transaction("recipe") as t:
        StepCmd(doc_editor).apply_recipe(step, recipes.recipes["mdf-3-cut"], t)

    history.undo()

    assert _powers(doc, machine) == {(60, 80)}


@older("see-through black is burnt weaker than the gray it looks like")
def test_see_through_black_is_burnt_like_the_gray_it_shows(
    context_initializer,
):
    machine = lab_machine(context_initializer, "ilab-614")
    pixels = np.empty((60, 100, 4), np.uint8)
    pixels[:30] = [0, 0, 0, 127]
    pixels[30:] = [128, 128, 128, 255]
    stream = io.BytesIO()
    Image.fromarray(pixels).save(stream, "PNG", dpi=(254, 254))
    found = PngImporter(stream.getvalue()).get_doc_items(
        TraceSpec(threshold=1.0, auto_threshold=False)
    )
    assert found is not None and found.payload is not None
    doc = empty_doc()
    doc.add_asset(found.payload.source)
    (part,) = found.payload.items
    doc.active_layer.add_workpiece(part)
    part.set_size(10, 6)
    part.pos = 100, 200
    raster_step(
        context_initializer,
        doc,
        "EngraveStep",
        auto_levels=False,
        line_interval_mm=0.1,
    )

    _job, burns = send(doc, machine)

    top, bottom = (
        sum(b.length * b.power for b in burns if (b.y0 > 203) == is_top)
        for is_top in (True, False)
    )
    assert top == pytest.approx(bottom, rel=0.05)


@older("New Sketch and Cancel throw away the steps left to redo")
def test_cancel_of_a_new_sketch_leaves_redo_as_it_was(monkeypatch):
    pytest.importorskip("gi").require_version("Adw", "1")
    from sketcher.ui_gtk import sketch_mode_cmd

    doc = Doc()
    history = doc.history_manager
    studio = MagicMock()
    monkeypatch.setattr(sketch_mode_cmd, "_get_sketch_studio", lambda: studio)
    editor = SimpleNamespace(doc=doc, history_manager=history)
    cmd = sketch_mode_cmd.SketchModeCmd(MagicMock(), editor)
    layer = doc.active_layer
    history.execute(ChangePropertyCommand(layer, "name", "renamed"))
    history.undo()

    cmd.on_new_sketch()
    cmd.on_sketch_cancelled(studio)
    history.redo()

    assert layer.name == "renamed"


@older("Undo sets Power last, so Min Power stays at the recipe's Power")
def test_undo_of_a_recipe_brings_back_a_power_without_a_min(
    doc_editor, tmp_path
):
    """The same for a step whose Min Power nobody picked."""
    machine = lab_machine(doc_editor.context, "ilab-614")
    recipes = RecipeManager(tmp_path / "recipes")
    recipes.sync_builtins(SHIPPED_RECIPES)
    doc, step = _doc(doc_editor.context)
    step.set_power(0.8)
    assert _powers(doc, machine) == {(80, 80)}
    history = doc_editor.history_manager
    with history.transaction("recipe") as t:
        StepCmd(doc_editor).apply_recipe(step, recipes.recipes["mdf-6-cut"], t)

    history.undo()

    assert _powers(doc, machine) == {(80, 80)}


@older("of two outlines that touch at a corner, one is not cut")
@pytest.mark.asyncio
async def test_two_triangles_side_by_side_in_a_pdf_are_both_cut(
    doc_editor, tmp_path
):
    """They share the corner at 40 mm; half a millimetre apart, both are."""

    def triangle(x):
        points = (x, 10), (x + 15, 30), (x + 30, 10)
        return path_of(points, "h ")

    path = write_pdf(tmp_path / "f.pdf", f"{triangle(10)}{triangle(40)}S")

    found = await import_file(doc_editor, path)

    assert length(found.strokes()) == pytest.approx(160, abs=0.5)


@newer("a rule SwiftCut cannot read keeps all clones, those of nothing too")
@pytest.mark.asyncio
async def test_a_rule_for_links_shows_no_hidden_clone(doc_editor, tmp_path):
    """0.4.0 left out a layer of clones, so this one was not cut."""
    body = (
        "<style>a:hover{fill:red}</style>"
        '<defs><rect id="s" width="20" height="10" fill="none"/></defs>'
        f'<g id="Cut">{svg_f(10, 10)}</g>'
        '<g id="Slots"><use href="#s" x="60" y="20"/></g>'
    )
    path = write_svg(tmp_path / "f.svg", body)

    found = await import_file(doc_editor, path)

    assert wrong(found.strokes(), [letter_f(0, 0)]) is None


@newer("raygeo reads no color that is marked !important")
def test_a_stretched_circle_keeps_its_color_beside_important_rules():
    body = (
        "<style>path{stroke:#0000ff!important}</style>"
        '<circle cx="20" cy="30" r="10" transform="scale(2 1)" '
        'fill="none" stroke="#ff0000"/>'
    )
    page = 'width="100mm" height="60mm" viewBox="0 0 100 60"'
    data = f"<svg {SVG_NS} {page}>{body}</svg>".encode()

    layers = SvgImporter(data).scan().color_layers

    assert [layer.id for layer in layers] == ["#ff0000"]


@newer("a speck finer than the laser's dot counts, but is not burnt")
def test_a_speck_that_is_not_burnt_does_not_move_the_corner(
    context_initializer,
):
    """New with the fix of the mirrored rows (RAS-01)."""
    machine = lab_machine(context_initializer, "ilab-614")
    doc = empty_doc()
    pixels = np.full((100, 200), 255, np.uint8)
    pixels[20:50, 130:160] = 0
    pixels[91, 10] = 0
    add_picture(doc, pixels, (20, 10))
    raster_step(
        context_initializer,
        doc,
        "EngraveStep",
        line_interval_mm=0.1,
        scan_angle=45.0,
    )

    left, bottom, _right, _top = job_ops(doc, machine).rect()
    _job, burns = send(doc, machine)

    corner = [
        min(x for b in burns for x in (b.x0, b.x1)),
        min(y for b in burns for y in (b.y0, b.y1)),
    ]
    assert corner == pytest.approx([left, bottom], abs=0.3)
