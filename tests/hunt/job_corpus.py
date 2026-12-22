"""The job bytes of a fixed set of documents, for before/after checks.

Not collected by the suite (floating point differs between platforms).
Run it on two revisions and compare the folders:

    JOB_CORPUS_OUT=/tmp/before pixi run test tests/hunt/job_corpus.py -n 0

Every document goes through the real pipeline and build_rd_bytes, the
call a send makes, on the bundled lab machine profiles.
"""

import asyncio
import math
import os
from pathlib import Path

import pytest
from import_files import LINE, svg_f, write_svg
from import_harness import import_file
from pipeline_harness import cold_ops, lab_machine
from raygeo.geo import Geometry, Matrix

from swiftcut.core.doc import Doc
from swiftcut.core.group import Group
from swiftcut.core.layer import Layer
from swiftcut.core.source_asset import SourceAsset
from swiftcut.core.source_asset_segment import SourceAssetSegment
from swiftcut.core.step_registry import step_registry
from swiftcut.core.tab import Tab
from swiftcut.core.vectorization_spec import PassthroughSpec
from swiftcut.core.workpiece import WorkPiece
from swiftcut.image import SVG_RENDERER
from swiftcut.machine.driver.ruida.ruida_encoder import build_rd_bytes
from swiftcut.pipeline.pipeline import Pipeline

OUT = os.environ.get("JOB_CORPUS_OUT")

F_SHAPE = [
    (0, 0),
    (0, 1),
    (0.8, 1),
    (0.8, 0.8),
    (0.2, 0.8),
    (0.2, 0.6),
    (0.6, 0.6),
    (0.6, 0.4),
    (0.2, 0.4),
    (0.2, 0),
]

SVG_F = (
    b'<svg width="40mm" height="30mm" viewBox="0 0 40 30" '
    b'xmlns="http://www.w3.org/2000/svg"><path fill="#000" d="'
    b'M0 0 H32 V6 H8 V12 H24 V18 H8 V30 H0 Z"/></svg>'
)


def _geometry(points) -> Geometry:
    geo = Geometry()
    geo.move_to(*points[0])
    for x, y in points[1:]:
        geo.line_to(x, y)
    geo.close_path()
    return geo


def _circle() -> Geometry:
    geo = Geometry()
    geo.move_to(1.0, 0.5)
    geo.arc_to(0.0, 0.5, -0.5, 0.0, clockwise=False)
    geo.arc_to(1.0, 0.5, 0.5, 0.0, clockwise=False)
    geo.close_path()
    return geo


def _vector(doc, layer, geo, matrix, tabs=()) -> WorkPiece:
    wp = WorkPiece(name="shape")
    wp._edited_boundaries = geo
    wp.matrix = matrix
    wp.tabs = list(tabs)
    wp.tabs_enabled = bool(tabs)
    layer.add_child(wp)
    return wp


def _filled(doc, layer, matrix) -> WorkPiece:
    wp = WorkPiece(name="f.svg")
    source = SourceAsset(
        Path(wp.name), original_data=SVG_F, renderer=SVG_RENDERER
    )
    doc.add_asset(source)
    wp.source_segment = SourceAssetSegment(
        source_asset_uid=source.uid,
        pristine_geometry=Geometry(),
        vectorization_spec=PassthroughSpec(),
    )
    layer.add_child(wp)
    wp.matrix = matrix
    return wp


def _step(context, layer, name, **values):
    step = step_registry.get(name).create(context, name=name)
    for key, value in values.items():
        setter = getattr(step, f"set_{key}", None)
        if setter:
            setter(value)
        else:
            setattr(step, key, value)
    layer.workflow.add_step(step)
    return step


def _place(x, y, w, h, angle=0.0, sign=1.0, skew=0.0) -> Matrix:
    return Matrix.compose(x, y, angle, w, sign * h, skew)


def _contours(context, doc, layer, **step):
    _step(context, layer, "ContourStep", **step)
    f = _geometry(F_SHAPE)
    _vector(doc, layer, f.copy(), _place(20, 30, 40, 50))
    _vector(doc, layer, f.copy(), _place(120, 40, 30, 60, angle=30))
    _vector(doc, layer, f.copy(), _place(220, 140, 30, 60, sign=-1))
    _vector(doc, layer, _circle(), _place(300, 40, 50, 50))
    _vector(doc, layer, f.copy(), _place(400, 40, 0.4, 0.3))


def plain(context, doc, layer):
    _contours(context, doc, layer)


def settings(context, doc, layer):
    _contours(context, doc, layer, cut_speed=1230, power=0.37, min_power=0.11)


def shear(context, doc, layer):
    _step(context, layer, "ContourStep")
    f = _geometry(F_SHAPE)
    _vector(doc, layer, f.copy(), _place(20, 30, 40, 50, skew=20))
    _vector(doc, layer, f, _place(120, 30, 40, 20, angle=30, skew=-15))


def nested_groups(context, doc, layer):
    _step(context, layer, "ContourStep")
    outer, inner = Group(name="outer"), Group(name="inner")
    layer.add_child(outer)
    outer.add_child(inner)
    outer.matrix = Matrix.compose(200, 100, 25, 1.5, 0.5, 0)
    inner.matrix = Matrix.compose(10, 5, -40, 1, 1, 0)
    f = _geometry(F_SHAPE)
    _vector(doc, inner, f.copy(), _place(0, 0, 30, 40))
    _vector(doc, inner, f, _place(50, 0, 30, 40, angle=15))


def tabs(context, doc, layer):
    _step(context, layer, "ContourStep")
    _vector(
        doc,
        layer,
        _geometry(F_SHAPE),
        _place(20, 30, 40, 50),
        [
            Tab(width=2.0, segment_index=1, pos=0.5),
            Tab(width=3.0, segment_index=9, pos=0.25),
        ],
    )
    _vector(
        doc,
        layer,
        _circle(),
        _place(100, 30, 50, 50),
        [Tab(width=2.0, segment_index=1, pos=0.5)],
    )


def two_layers(context, doc, layer):
    _step(context, layer, "EngraveStep", cut_speed=12000, power=0.2)
    _step(context, layer, "ContourStep", cut_speed=600, power=0.6)
    _filled(doc, layer, _place(20, 30, 40, 30))
    second = Layer(name="second")
    doc.add_child(second)
    second.workflow.set_steps([])
    _step(context, second, "ContourStep", cut_speed=900, power=0.45)
    _vector(doc, second, _geometry(F_SHAPE), _place(90, 30, 40, 50))


def _engrave(**values):
    def build(context, doc, layer):
        _step(context, layer, "EngraveStep", line_interval_mm=0.5, **values)
        _filled(doc, layer, _place(20, 30, 40, 30))
        _filled(doc, layer, _place(120, 60, 40, 30, angle=30))

    return build


def far_apart(context, doc, layer):
    _step(context, layer, "ContourStep")
    for x, y in ((0, 0), (1350, 0), (0, 850), (1350, 850)):
        _vector(doc, layer, _geometry(F_SHAPE), _place(x, y, 40, 50))


def material_test(context, doc, layer):
    step = _step(context, layer, "MaterialTestStep")
    assert step is not None
    wp = _vector(doc, layer, _geometry(F_SHAPE), _place(10, 10, 80, 80))
    assert not math.isnan(wp.size[0])


DOCUMENTS = {
    "plain": plain,
    "settings": settings,
    "shear": shear,
    "nested_groups": nested_groups,
    "tabs": tabs,
    "two_layers": two_layers,
    "far_apart": far_apart,
    "material_test": material_test,
    "engrave_default": _engrave(),
    "engrave_power_51": _engrave(power=0.51),
    "engrave_constant": _engrave(depth_mode="CONSTANT_POWER"),
    "engrave_dither": _engrave(depth_mode="DITHER"),
    "engrave_cross_hatch": _engrave(cross_hatch=True),
    "engrave_45": _engrave(scan_angle=45.0),
    "engrave_invert": _engrave(invert=True),
}


@pytest.fixture(autouse=True)
def _zero_debounce(zero_debounce_delay):
    """Rebuild on the next main-loop turn instead of 200 ms later."""


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["ilab-614", "ilab-626"])
@pytest.mark.parametrize("name", list(DOCUMENTS))
async def test_job(name, profile, task_mgr, context_initializer):
    from swiftcut.machine.models.machine import Machine

    if not OUT:
        pytest.skip("JOB_CORPUS_OUT is not set")
    import yaml

    import swiftcut

    path = (
        Path(swiftcut.__file__).parent
        / "resources"
        / "profiles"
        / f"{profile}.yaml"
    )
    machine = Machine.from_dict(yaml.safe_load(path.read_text()))
    machine.auto_connect = False
    context_initializer.machine_mgr.machines.clear()
    context_initializer.machine_mgr.add_machine(machine)
    context_initializer.config.set_machine(machine)
    machine.hydrate()
    doc = Doc()
    layer = doc.active_layer
    layer.workflow.set_steps([])
    DOCUMENTS[name](context_initializer, doc, layer)
    pipeline = Pipeline(
        doc, task_mgr, context_initializer.artifact_store, machine
    )
    try:
        handle = await asyncio.wait_for(
            pipeline.generate_job_artifact_async(), timeout=60
        )
        store = pipeline.artifact_store
        with store.checkout_handle(handle) as artifact:
            blob = build_rd_bytes(artifact.ops, machine, doc)
    finally:
        await asyncio.to_thread(task_mgr.wait_until_settled, 5000)
        pipeline.shutdown()
    out = Path(OUT)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{profile}-{name}.rd").write_bytes(blob)
    assert len(blob) > 100


def reopened_min_power(editor, machine):
    """A Min Power picked at 20 %, saved with Power at 20 % as well."""
    layer = editor.doc.active_layer
    layer.workflow.set_steps([])
    _step(editor.context, layer, "ContourStep", power=0.8, min_power=0.2)
    _vector(editor.doc, layer, _geometry(F_SHAPE), _place(20, 30, 40, 50))
    layer.workflow.steps[0].set_power(0.2)
    opened = Doc.from_dict(editor.doc.to_dict())
    opened.active_layer.workflow.steps[0].set_power(0.8)
    return opened


def ungrouped_tab(editor, machine):
    """Two plates that share an edge, the right one held there by a tab,
    apart and moved 20 mm away from each other."""
    layer = editor.doc.active_layer
    layer.workflow.set_steps([])
    _step(editor.context, layer, "ContourStep")
    pair = _geometry([(0.5, 0), (0.5, 1), (0, 1), (0, 0)])
    pair.extend(_geometry([(0.5, 0), (0.5, 1), (1, 1), (1, 0)]))
    tab = Tab(width=3.0, segment_index=6, pos=0.5)
    pair = _vector(editor.doc, layer, pair, _place(100, 100, 100, 100), [tab])
    pieces = editor.group.ungroup_items([pair])
    right = max(pieces, key=lambda piece: piece.pos[0])
    right.matrix = Matrix.translation(20, 0) @ right.matrix
    return editor.doc


SVGS = {
    "svg_clone_layer": (
        f'<defs><rect id="r" width="20" height="10" {LINE}/></defs>'
        f'<g id="Cut">{svg_f(10, 10)}</g>'
        '<g id="Slots"><use href="#r" x="60" y="20"/></g>'
    ),
    "svg_hidden_in_symbol": (
        f'<symbol id="part">{svg_f(10, 10)}<rect x="8" y="8" width="40" '
        'height="60" fill="none"/></symbol><use href="#part"/>'
    ),
    "svg_stretched_circle": (
        f'<g transform="scale(1 .5)"><circle cx="80" cy="60" r="20" {LINE}/>'
        f'</g><circle cx="30" cy="30" r="20" {LINE}/>'
    ),
    "svg_round_circle": f'<circle cx="30" cy="30" r="20" {LINE}/>',
}


@pytest.mark.parametrize("profile", ["ilab-614", "ilab-626"])
@pytest.mark.parametrize("build", [reopened_min_power, ungrouped_tab])
def test_edited(build, profile, doc_editor, context_initializer):
    if not OUT:
        pytest.skip("JOB_CORPUS_OUT is not set")
    machine = lab_machine(context_initializer, profile)
    doc = build(doc_editor, machine)
    blob = build_rd_bytes(cold_ops(doc, machine), machine, doc)
    _write(f"{profile}-{build.__name__}", blob)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", list(SVGS))
async def test_imported(name, doc_editor, tmp_path):
    if not OUT:
        pytest.skip("JOB_CORPUS_OUT is not set")
    page = 'width="120mm" height="80mm" viewBox="0 0 120 80"'
    path = write_svg(tmp_path / "f.svg", SVGS[name], page)
    found = await import_file(doc_editor, path)
    _write(f"ilab-614-{name}", found.blob())


def _write(name: str, blob: bytes) -> None:
    out = Path(OUT or "")
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{name}.rd").write_bytes(blob)
