"""A copy is its own thing: changing it leaves the original alone, and
it brings what it needs with it.
"""

import cairo
import pytest
from edits_harness import (
    add_shape,
    add_step,
    burnt_length,
    job_bytes,
    lab_machine,
    place,
    polygons,
    snapshot,
)

from swiftcut.core.doc import Doc
from swiftcut.core.layer import Layer
from swiftcut.core.tab import Tab
from swiftcut.core.vectorization_spec import TraceSpec


@pytest.fixture
def bench(doc_editor, context_initializer):
    """The editor, a lab machine and one layer with one Contour step."""
    machine = lab_machine(context_initializer)
    layer = doc_editor.doc.layers[0]
    layer.workflow.set_steps([])
    add_step(context_initializer, layer)
    return doc_editor, machine, layer


def _setting(step, name):
    (found,) = (
        d for d in step.per_step_transformers_dicts if d["name"] == name
    )
    return found


@pytest.mark.xfail(
    strict=True, reason="a copied step shares its post-processing settings"
)
def test_changing_a_copied_step_leaves_the_original(bench):
    """Ctrl+drag a step to another layer, then set 3 passes there."""
    editor, machine, layer = bench
    other = Layer("other")
    editor.doc.add_layer(other)
    add_shape(layer, "one", place(100, 100, 50, 50))
    add_shape(other, "two", place(200, 100, 50, 50))
    (original,) = layer.workflow.steps
    copy = editor.layer.move_step_to_layer(original, other, copy=True)

    editor.step.set_step_param(
        _setting(copy, "MultiPassTransformer"), "passes", 3, "Passes"
    )

    assert _setting(original, "MultiPassTransformer")["passes"] == 1
    assert burnt_length(job_bytes(editor.doc, machine)) == pytest.approx(
        200 + 3 * 200, abs=0.5
    )


@pytest.mark.parametrize("how", ["duplicate", "paste", "array"])
def test_a_copied_shape_shares_nothing_that_can_change(bench, how):
    from swiftcut.doceditor.array import ArrayParams, GridArrayParams

    editor, _machine, layer = bench
    shape = add_shape(layer, "one", place(100, 100, 50, 50, 20, 10))
    shape.tabs = [Tab(width=3.0, segment_index=2, pos=0.25)]
    shape.tabs_enabled = False
    before = shape.to_dict()
    if how == "duplicate":
        (copy,) = editor.edit.duplicate_items([shape])
    elif how == "paste":
        editor.edit.copy_items([shape])
        (copy,) = editor.edit.paste_items()
    else:
        (copy,) = editor.array.create_array(
            [shape], ArrayParams(grid=GridArrayParams(rows=1, cols=2))
        )

    assert copy.uid != shape.uid
    assert (copy.name, copy.tabs_enabled) == (shape.name, False)
    assert [(t.width, t.segment_index, t.pos) for t in copy.tabs] == [
        (3.0, 2, 0.25)
    ]
    assert copy.get_world_transform().get_scale() == pytest.approx(
        shape.get_world_transform().get_scale()
    )
    copy.tabs[0].width = 9.0
    copy.geometry_provider_params["W"] = 1
    editor.edit.delete_segments(copy, {1})
    assert shape.to_dict() == before


@pytest.mark.xfail(strict=True, reason="the picture is not copied")
@pytest.mark.asyncio
async def test_an_image_pasted_into_a_new_document_keeps_its_picture(
    bench, context_initializer, tmp_path
):
    editor, _machine, _layer = bench
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 100, 100)
    ctx = cairo.Context(surface)
    ctx.set_source_rgb(1, 1, 1)
    ctx.paint()
    ctx.set_source_rgb(0, 0, 0)
    ctx.rectangle(20, 20, 60, 60)
    ctx.fill()
    path = tmp_path / "photo.png"
    surface.write_to_png(str(path))
    await editor.import_file_from_path(
        path, mime_type="image/png", vectorization_spec=TraceSpec()
    )
    await editor.wait_until_settled(timeout=20)
    editor.edit.copy_items(editor.doc.all_workpieces)

    editor.set_doc(Doc())
    (pasted,) = editor.edit.paste_items()

    assert pasted.source is not None


@pytest.mark.xfail(strict=True, reason="pasted stock goes on a layer")
def test_stock_pasted_from_the_clipboard_is_kept_in_the_project(bench):
    editor, _machine, _layer = bench
    editor.stock.add_stock()
    editor.edit.copy_items(editor.doc.stock_items)

    pasted = editor.edit.paste_items()

    reopened = Doc.from_dict(snapshot(editor.doc))
    uids = {item.uid for item in reopened.get_descendants()}
    assert {item.uid for item in pasted} <= uids


@pytest.mark.xfail(strict=True, reason="tabs are copied with their uid")
@pytest.mark.parametrize("how", ["duplicate", "paste"])
def test_the_tabs_of_a_copy_have_uids_of_their_own(bench, how):
    editor, _machine, layer = bench
    shape = add_shape(layer, "one", place(100, 100, 50, 50))
    shape.tabs = [Tab(width=3.0, segment_index=2, pos=0.25)]

    if how == "duplicate":
        (copy,) = editor.edit.duplicate_items([shape])
    else:
        editor.edit.copy_items([shape])
        (copy,) = editor.edit.paste_items()

    assert copy.tabs[0].uid != shape.tabs[0].uid


@pytest.mark.xfail(strict=True, reason="only the shape was in the group")
def test_the_pieces_of_a_grouped_shape_stay_in_its_group(bench):
    editor, _machine, layer = bench
    pair = add_shape(
        layer,
        "pair",
        place(100, 100, 100, 100),
        polygons(
            ((0.0, 0.0), (0.4, 0.0), (0.4, 1.0), (0.0, 1.0)),
            ((0.6, 0.0), (1.0, 0.0), (1.0, 1.0), (0.6, 1.0)),
        ),
    )
    other = add_shape(layer, "other", place(300, 100, 50, 50))
    editor.group.group_items([pair, other])

    pieces = editor.split.split_items([pair])

    groups = editor.doc.item_groups
    assert len(pieces) == 2
    assert groups.parent_of(other.uid) is not None
    for piece in pieces:
        assert groups.parent_of(piece.uid) is groups.parent_of(other.uid)
