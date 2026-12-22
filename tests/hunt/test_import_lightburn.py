"""LightBurn projects with known geometry and settings, imported with
the dialog's defaults."""

import base64
import io

import numpy as np
import pytest
from import_files import (
    lightburn_cut,
    lightburn_f,
    lightburn_shape,
    write_lightburn,
)
from import_harness import import_file, length, letter_f, wrong
from PIL import Image
from raster_harness import send

pytestmark = pytest.mark.asyncio


def bug(reason):
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=reason)


def steps_of(found) -> list[tuple[str, float, float]]:
    """Operation, power (0-1) and speed (mm/min) of each filled layer."""
    return [
        (step.typelabel, round(step.power, 3), round(step.cut_speed))
        for layer in found.doc.layers
        if layer.all_workpieces
        for step in layer.workflow.steps
    ]


async def test_shapes_and_groups_are_where_they_were(doc_editor, tmp_path):
    turned = lightburn_shape("Group", 0, 0, 0).replace(
        "<XForm>1 0 0 1 0 0</XForm>",
        "<XForm>0 1 -1 0 100 100</XForm>"
        f"<Children>{lightburn_f(1, 0, 0)}</Children>",
    )
    path = write_lightburn(
        tmp_path / "f.lbrn2",
        lightburn_cut(0),
        lightburn_cut(1),
        lightburn_f(0, 10, 10),
        turned,
    )

    found = await import_file(doc_editor, path)

    quarter = np.array([(100 - y, 100 + x) for x, y in letter_f()])
    assert wrong(found.strokes(), [letter_f(10, 10), quarter]) is None


@bug("the first layer goes to the open document's layer, without its step")
async def test_every_layer_keeps_its_settings(doc_editor, tmp_path):
    """20 % at 10 mm/s and 15 % at 200 mm/s."""
    path = write_lightburn(
        tmp_path / "f.lbrn2",
        lightburn_cut(0, maxPower=20, speed=10),
        lightburn_cut(1, maxPower=15, speed=200),
        lightburn_f(0, 10, 10),
        lightburn_f(1, 60, 10),
    )

    found = await import_file(doc_editor, path)

    assert steps_of(found) == [("Cut", 0.2, 600), ("Cut", 0.15, 12000)]


@bug("a Fill layer is imported as a cut")
@pytest.mark.parametrize("kind", ["Scan", "Scan+Cut"])
async def test_a_fill_layer_engraves(doc_editor, tmp_path, kind):
    """LightBurn's Fill, written as type="Scan": a logo to engrave, on
    the second layer beside the outline."""
    path = write_lightburn(
        tmp_path / "f.lbrn2",
        lightburn_cut(0),
        lightburn_cut(1, kind, interval=0.1),
        lightburn_f(0, 10, 10),
        lightburn_f(1, 60, 10),
    )

    found = await import_file(doc_editor, path)

    (logo,) = (
        layer
        for layer in found.doc.layers
        if layer.all_workpieces and layer.name == "C01"
    )
    kinds = [step.typelabel for step in logo.workflow.steps]
    assert found.told or "Engrave" in kinds or "Scan" in kinds, kinds


ignored = bug("the layer's switches are not read")


@pytest.mark.parametrize(
    "setting",
    [
        lightburn_cut(1),
        pytest.param(lightburn_cut(1, doOutput=0), marks=ignored),
        pytest.param(lightburn_cut(1, "Tool"), marks=ignored),
    ],
    ids=["output on", "output off", "tool layer"],
)
async def test_a_layer_without_output_is_not_cut(
    doc_editor, tmp_path, setting
):
    """LightBurn never sends a tool layer (T1, T2: guides) or a layer
    whose Output is off."""
    path = write_lightburn(
        tmp_path / "f.lbrn2",
        lightburn_cut(0),
        setting,
        lightburn_f(0, 10, 10),
        lightburn_f(1, 60, 10),
    )

    found = await import_file(doc_editor, path)

    expected = [letter_f()]
    if setting == lightburn_cut(1):
        expected.append(letter_f(50))
    assert found.told or wrong(found.strokes(), expected) is None


@bug("a shape type the importer does not know is dropped without a word")
@pytest.mark.parametrize(
    "shape",
    [
        lightburn_shape("Polygon", 0, 100, 30, N=6, Rx=20, Ry=20),
        lightburn_shape("Text", 0, 100, 30, Str="Name", H=20),
    ],
    ids=["polygon", "text"],
)
async def test_a_shape_that_is_not_imported_is_reported(
    doc_editor, tmp_path, shape
):
    path = write_lightburn(
        tmp_path / "f.lbrn2", lightburn_cut(0), lightburn_f(0, 10, 10), shape
    )

    found = await import_file(doc_editor, path)

    assert found.told or length(found.strokes()) > 200


coarse = bug("an ellipse is imported as 32 straight lines")


@pytest.mark.parametrize(
    "radius",
    [
        5,
        pytest.param(50, marks=coarse),
        pytest.param(200, marks=coarse),
    ],
)
async def test_a_circle_is_round(doc_editor, tmp_path, radius):
    """Within 0.05 mm, half the kerf of the lab's lasers. SwiftCut's
    own arcs are 0.01 mm true."""
    path = write_lightburn(
        tmp_path / "f.lbrn2",
        lightburn_cut(0),
        lightburn_shape("Ellipse", 0, 300, 300, Rx=radius, Ry=radius),
    )

    found = await import_file(doc_editor, path)

    (circle,) = found.strokes()
    middles = (circle[1:] + circle[:-1]) / 2
    center = (circle.min(axis=0) + circle.max(axis=0)) / 2
    flat = radius - np.hypot(*(middles - center).T).min()
    assert flat < 0.05


def lightburn_picture(cut: int, x: float, y: float) -> str:
    """A 40 x 30 mm picture centred on (x, y), black in its lower left
    10 x 10 mm. LightBurn stores the bottom row first."""
    pixels = np.full((300, 400), 255, np.uint8)
    pixels[:100, :100] = 0
    data = io.BytesIO()
    Image.fromarray(pixels).save(data, "PNG")
    text = base64.b64encode(data.getvalue()).decode()
    return lightburn_shape("Bitmap", cut, x, y, W=40, H=30, Data=text)


async def picture_burns(doc_editor, path):
    """What the picture's layer (C01) burns, the F's cut left out."""
    found = await import_file(doc_editor, path)
    for layer in found.doc.layers:
        if layer.name != "C01":
            for step in list(layer.workflow.steps):
                layer.workflow.remove_step(step)
    _job, burns = send(found.doc, found.machine)
    return burns


@bug("a picture is engraved as a solid rectangle of its size")
async def test_a_picture_engraves_its_ink(doc_editor, tmp_path):
    path = write_lightburn(
        tmp_path / "f.lbrn2",
        lightburn_cut(0),
        lightburn_cut(1, "Image", interval=0.1),
        lightburn_f(0, 0, 0),
        lightburn_picture(1, 80, 25),
    )

    burns = await picture_burns(doc_editor, path)

    x = [v for b in burns for v in (b.x0, b.x1)]
    y = [b.y0 for b in burns]
    ink = (max(x) - min(x), max(y) - min(y))
    assert ink == pytest.approx((10, 10), abs=0.2)


@bug("the power of an image layer is applied twice")
async def test_a_picture_has_the_power_of_its_layer(doc_editor, tmp_path):
    """40 % in LightBurn: black burns at 40 %."""
    path = write_lightburn(
        tmp_path / "f.lbrn2",
        lightburn_cut(0),
        lightburn_cut(1, "Image", interval=0.1, maxPower=40),
        lightburn_f(0, 0, 0),
        lightburn_picture(1, 80, 25),
    )

    burns = await picture_burns(doc_editor, path)

    assert max(b.power for b in burns) == pytest.approx(0.4, abs=0.01)


@bug("the first layer goes to the open document's layer, without its step")
async def test_a_project_with_only_a_picture_engraves_it(doc_editor, tmp_path):
    path = write_lightburn(
        tmp_path / "f.lbrn2",
        lightburn_cut(0, "Image", interval=0.1),
        lightburn_picture(0, 80, 25),
    )

    found = await import_file(doc_editor, path)

    assert [kind for kind, _power, _speed in steps_of(found)] == ["Engrave"]


@bug("every shape of a project with a picture is drawn with the picture")
async def test_a_shape_beside_a_picture_looks_the_same(doc_editor, tmp_path):
    """The canvas shows the picture, squeezed, in place of the shape."""
    from swiftcut.core.doc import Doc

    settings = (lightburn_cut(0), lightburn_cut(1, "Image"))
    looks = []
    for picture in ((), (lightburn_picture(1, 80, 25),)):
        path = write_lightburn(
            tmp_path / "f.lbrn2", *settings, lightburn_f(0, 0, 0), *picture
        )
        doc_editor.set_doc(Doc())
        found = await import_file(doc_editor, path)
        shape = next(wp for wp in found.doc.all_workpieces if wp.size[1] > 45)
        surface = shape.render_to_pixels(64, 100)
        looks.append(np.frombuffer(surface.get_data(), np.uint8).copy())

    assert np.array_equal(*looks)


@bug("a path of a .lbrn, written as <V> and <P> elements, is dropped")
async def test_a_path_of_a_legacy_project_is_cut(doc_editor, tmp_path):
    """The older .lbrn ("LightBurn Legacy Project") writes a vertex an
    element; .lbrn2 packs them in VertList and PrimList. Sample:
    forum.lightburnsoftware.com/t/42317."""
    corners = letter_f()[:-1]
    vertices = "".join(f'<V vx="{x}" vy="{y}"/>' for x, y in corners)
    lines = "".join(
        f'<P T="L" p0="{i}" p1="{(i + 1) % len(corners)}"/>'
        for i in range(len(corners))
    )
    path = write_lightburn(
        tmp_path / "f.lbrn",
        lightburn_cut(0),
        lightburn_shape("Path", 0, 0, 0, vertices + lines),
        lightburn_shape("Rect", 0, 60, 5, W=10, H=10),
    )

    found = await import_file(doc_editor, path)

    assert found.told or length(found.strokes()) == pytest.approx(
        196 + 40, abs=0.1
    )
