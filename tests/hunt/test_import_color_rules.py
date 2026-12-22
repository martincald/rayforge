"""Color rules on import: what a rule engraves is not cut, next to a
document's own Cut layer or not."""

import pytest
from import_files import write_svg
from import_harness import import_file
from pipeline_harness import add_step

from swiftcut.core import color_preset
from swiftcut.core.color_preset import ColorPreset, ColorPresetManager
from swiftcut.core.vectorization_spec import LayerSource, PassthroughSpec
from swiftcut.doceditor.import_materializer import (
    ImportGrouping,
    ImportOptions,
)

PAGE = 'width="100mm" height="60mm" viewBox="0 0 100 60"'
RED, GREEN, BLUE = "#ff0000", "#008000", "#0000ff"


@pytest.fixture
def rules(tmp_path, monkeypatch):
    manager = ColorPresetManager(tmp_path / "rules")
    monkeypatch.setattr(color_preset, "_color_preset_mgr_instance", manager)
    return manager


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operations", "expected"),
    [
        pytest.param(
            {GREEN: "EngraveStep", RED: "ContourStep"},
            {GREEN: "EngraveStep", RED: "ContourStep"},
            id="no rule for the fill",
        ),
        pytest.param(
            {BLUE: "EngraveStep", RED: "ContourStep"},
            {BLUE: "EngraveStep", RED: "ContourStep"},
            id="a rule for the fill",
        ),
    ],
)
async def test_a_color_rule_gives_the_operation(
    doc_editor, context_initializer, tmp_path, rules, operations, expected
):
    """A red outline filled blue, and a green square, into a project whose
    first layer has a Cut."""
    for color, operation in operations.items():
        rules.add_preset(ColorPreset(color, operation))
    layer = doc_editor.doc.layers[0]
    layer.workflow.set_steps([])
    add_step(context_initializer, layer)
    path = write_svg(
        tmp_path / "f.svg",
        f'<rect x="5" y="5" width="50" height="50" stroke="{RED}" '
        f'fill="{BLUE}"/>'
        f'<rect x="65" y="5" width="20" height="20" fill="{GREEN}"/>',
        PAGE,
    )
    spec = PassthroughSpec(
        layer_source=LayerSource.COLORS,
        active_layer_ids=[RED, GREEN, BLUE],
        fill_layers=[c for c in (RED, GREEN, BLUE) if c in operations],
    )

    found = await import_file(
        doc_editor,
        path,
        (spec, ImportOptions(grouping=ImportGrouping.PIECES)),
    )

    steps = {
        part.source_segment.layer_id: [
            type(step).__name__ for step in layer.workflow.steps
        ]
        for layer in found.doc.layers
        for part in layer.all_workpieces
    }
    for color, operation in expected.items():
        assert steps[color] == [operation], steps
