"""Plot files with known geometry (40 plotter units a mm), imported
with the dialog's defaults."""

import pytest
from import_files import svg_f, write_svg
from import_harness import F_MM, import_file, letter_f, wrong

pytestmark = pytest.mark.asyncio


def bug(reason):
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=reason)


def plot_f(x=0, y=0, units=40, between=","):
    first, *rest = (
        f"{round((px + x) * units)}{between}{round((py + y) * units)}"
        for px, py in F_MM
    )
    return f"PU{first};PD{','.join([*rest, first])};PU;"


async def burnt(doc_editor, tmp_path, data):
    path = tmp_path / "f.plt"
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    return await import_file(doc_editor, path)


@pytest.mark.parametrize(
    "data",
    [
        f"IN;SP1;{plot_f()}SP0;",
        f"IN;\r\nSP1;\r\n{plot_f()}".replace(";PD", ";\r\nPD"),
        f"IN;SP1;{plot_f()}".lower(),
        f"IN;SP1;{plot_f(between=' ')}",
        f"IN;SP1;{plot_f(-90, -90)}",
        f"IN SP1 {plot_f()}".replace(";", "\n"),
        b"\xef\xbb\xbf" + f"IN;SP1;{plot_f()}".encode(),
        b"\x1b%-12345X@PJL ENTER LANGUAGE=HPGL2\r\n\x1b%1B"
        + f"IN;SP1;{plot_f()}\x1b%0A\x1bE".encode(),
    ],
    ids=[
        "plain",
        "crlf",
        "lower case",
        "spaces",
        "negative",
        "no semicolons",
        "bom",
        "printer job",
    ],
)
async def test_a_plot_is_cut_at_its_size(doc_editor, tmp_path, data):
    found = await burnt(doc_editor, tmp_path, data)

    assert wrong(found.strokes(), [letter_f()]) is None


async def test_each_pen_is_a_layer(doc_editor, tmp_path):
    data = f"IN;SP1;{plot_f()}SP2;{plot_f(60)}SP0;"

    found = await burnt(doc_editor, tmp_path, data)

    assert wrong(found.strokes(), [letter_f(), letter_f(60)]) is None
    assert len([la for la in found.doc.layers if la.all_workpieces]) == 2


@bug("the importer's warning about scaling is shown nowhere")
async def test_a_scale_that_is_not_applied_is_reported(doc_editor, tmp_path):
    """IP and SC map 0..100 user units on 0..4000 plotter units: the F
    is 32 x 50 mm. It comes in at 1/40. The importer knows (it warns
    about SC), the student does not."""
    data = f"IN;IP0,0,4000,4000;SC0,100,0,100;SP1;{plot_f(units=1)}"

    found = await burnt(doc_editor, tmp_path, data)

    assert found.told or wrong(found.strokes(), [letter_f()]) is None


@bug("a label runs to the end of the file when DT changes its terminator")
async def test_a_label_ends_where_dt_says(doc_editor, tmp_path):
    data = f"IN;SP1;DT#;{plot_f()}PU3000,0;LBpart 1#PU;{plot_f(60)}SP0;"

    found = await burnt(doc_editor, tmp_path, data)

    assert found.told or (
        wrong(found.strokes(), [letter_f(), letter_f(60)]) is None
    )


@bug("the text of a comment is read as instructions")
@pytest.mark.parametrize(
    "comment", ["test plot, PD 0,0,4000,4000", "speed 10 mm/s"]
)
async def test_a_comment_draws_nothing(doc_editor, tmp_path, comment):
    """HP-GL/2: CO"..." is a comment, up to the closing quote."""
    data = f'IN;SP1;CO"{comment}";{plot_f()}SP0;'

    found = await burnt(doc_editor, tmp_path, data)

    assert wrong(found.strokes(), [letter_f()]) is None


@bug("Map to Existing puts the second pen on the document's second layer")
async def test_the_pens_of_a_plot_are_cut_alike(doc_editor, tmp_path):
    """The document has an Engrave and a Cut layer from an SVG. Nothing
    in the plot says that its second pen is for engraving."""
    layers = write_svg(
        tmp_path / "f.svg",
        f'<g id="Engrave">{svg_f(10, 10)}</g><g id="Cut">{svg_f(60, 10)}</g>',
    )
    await import_file(doc_editor, layers)
    before = set(doc_editor.doc.all_workpieces)

    data = f"IN;SP1;{plot_f()}SP2;{plot_f(60)}SP0;"
    found = await burnt(doc_editor, tmp_path, data)

    steps = {
        workpiece.layer.name: [s.typelabel for s in workpiece.layer.workflow]
        for workpiece in found.doc.all_workpieces
        if workpiece not in before
    }
    assert list(steps.values()) == [["Cut"], ["Cut"]], steps
