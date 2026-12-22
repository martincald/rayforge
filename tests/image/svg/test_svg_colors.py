"""By color, a shape with a stroke and a fill of two colors is on one
layer, or on two where each color has an operation of its own."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from swiftcut.core.layer import Layer
from swiftcut.core.vectorization_spec import (
    LayerImportMode,
    LayerSource,
    PassthroughSpec,
    VectorizationSpec,
)
from swiftcut.image.svg.importer import SvgImporter

BLUE, RED, GREEN = "#0000ff", "#ff0000", "#008000"
SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" width="100mm"
 height="100mm" viewBox="0 0 100 100">
<g fill="blue"><rect width="40" height="40" style="stroke:red"/>
<rect x="50" width="40" height="40"/></g>
<defs><circle id="c" r="10" fill="green" stroke="red"/></defs>
<use href="#c" x="20" y="70"/>
<circle cx="70" cy="70" r="10" fill="green" stroke="red" stroke-width="0"/>
</svg>"""


def _layers(mode=LayerImportMode.MAP_TO_EXISTING, **fields):
    """The workpiece of each color's layer, and the import's source."""
    spec = PassthroughSpec(
        layer_source=LayerSource.COLORS,
        layer_import_mode=mode,
        **{"active_layer_ids": [BLUE, GREEN, RED], **fields},
    )
    result = SvgImporter(SVG, Path("two.svg")).get_doc_items(spec)
    assert result is not None and result.payload is not None
    found = {}
    for item in result.payload.items:
        (wp,) = item.all_workpieces if isinstance(item, Layer) else [item]
        found[wp.source_segment.layer_id] = wp
    return found, result.payload.source


def _boxes(found):
    """The box of every shape on each layer."""
    boxes = {}
    for layer, wp in found.items():
        shapes = wp.source_segment.pristine_geometry.split_into_contours()
        boxes[layer] = sorted(tuple(map(round, s.rect())) for s in shapes)
    return boxes


def _colors(wp, source) -> set[tuple[int, ...]]:
    """The colors in the picture of a layer."""
    context = SimpleNamespace(data=source.base_render_data)
    spec = source.renderer.compute_render_spec(
        wp.source_segment, (100, 100), context
    )
    image = source.renderer.render_base_image(
        spec.data, spec.width, spec.height, **spec.kwargs
    )
    pixels = image.numpy().reshape(-1, 4)
    return {tuple(int(v) for v in p[:3]) for p in pixels if p[3] == 255}


def test_a_shape_is_on_the_layer_of_its_stroke():
    found, _source = _layers()

    assert _boxes(found) == {
        RED: [(0, 0, 40, 40), (10, 60, 30, 80)],
        BLUE: [(50, 0, 90, 40)],
        # A stroke 0 wide does not show.
        GREEN: [(60, 60, 80, 80)],
    }


def test_flatten_holds_each_shape_once():
    found, _source = _layers(LayerImportMode.FLATTEN)

    assert _boxes(found) == {
        None: [(0, 0, 40, 40), (10, 60, 30, 80), (50, 0, 90, 40)]
        + [(60, 60, 80, 80)]
    }


def test_without_its_strokes_color_a_shape_is_on_its_fills_layer():
    found, _source = _layers(active_layer_ids=[BLUE])

    assert _boxes(found) == {BLUE: [(0, 0, 40, 40), (50, 0, 90, 40)]}


def test_new_layers_hold_it_twice():
    found, _source = _layers(LayerImportMode.NEW_LAYERS)

    assert _boxes(found)[BLUE] == [(0, 0, 40, 40), (50, 0, 90, 40)]
    assert _boxes(found)[RED][:2] == [(0, 0, 40, 40), (10, 60, 30, 80)]


def test_a_fill_with_a_color_rule_has_its_layer():
    """Cut the red outline and engrave the blue inside."""
    found, _source = _layers(fill_layers=[BLUE])

    assert _boxes(found) == {
        RED: [(0, 0, 40, 40), (10, 60, 30, 80)],
        BLUE: [(0, 0, 40, 40), (50, 0, 90, 40)],
        GREEN: [(60, 60, 80, 80)],
    }


def test_the_picture_of_a_layer_has_the_shapes_of_the_layer():
    found, source = _layers()

    red, blue = _colors(found[RED], source), _colors(found[BLUE], source)

    assert (0, 0, 255) in red and (0, 128, 0) in red  # with their fills
    assert blue == {(0, 0, 255)}


@pytest.mark.parametrize("older", [True, False])
def test_a_layer_of_an_older_project_keeps_its_picture(older):
    """There the shape is on its fill's layer too, and stays."""
    found, source = _layers(LayerImportMode.NEW_LAYERS)
    wp = found[BLUE]
    saved = wp.source_segment.vectorization_spec.to_dict()
    saved["layer_import_mode"] = "map_to_existing"
    if older:
        del saved["fill_layers"]
    wp.source_segment.vectorization_spec = VectorizationSpec.from_dict(saved)

    assert ((255, 0, 0) in _colors(wp, source)) is older
