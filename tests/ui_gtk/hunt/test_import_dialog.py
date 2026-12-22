"""The import tests send what the import dialog sends.

tests/hunt/test_import_* import files with import_harness.dialog_choice,
without a window. This holds that function to the real dialog, opened
and confirmed without touching anything.
"""

import mimetypes
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.ui

sys.path.insert(0, str(Path(__file__).parents[2] / "hunt"))

import import_files as files  # noqa: E402
from import_harness import dialog_choice  # noqa: E402


def _two_layers_svg(path):
    return files.write_svg(
        path,
        f'<g id="Cut">{files.svg_f(10, 10)}</g>'
        f'<g id="Engrave">{files.svg_f(60, 10)}</g>',
    )


def _filled_and_stroked_svg(path):
    return files.write_svg(
        path, files.svg_f(10, 10, 'fill="#fff" stroke="#000"')
    )


def _inkscape_svg(path):
    inkscape = "http://www.inkscape.org/namespaces/inkscape"
    return files.write_svg(
        path,
        f'<g xmlns:i="{inkscape}" i:groupmode="layer" i:label="Layer 1" '
        f'id="layer1">{files.svg_f(10, 10, "style=" + chr(34) + "fill:#0ff;stroke:#000" + chr(34))}'
        f"{files.svg_f(60, 10)}</g>",
    )


def _plain_dxf(path):
    drawing, space = files.dxf_drawing()
    files.add_f(space)
    drawing.saveas(path)
    return path


def _block_dxf(path):
    drawing, space = files.dxf_drawing()
    drawing.layers.add("Engrave")
    files.add_f(space)
    files.add_f(drawing.blocks.new("PART"))
    space.add_blockref("PART", (60, 0), dxfattribs={"layer": "Engrave"})
    drawing.saveas(path)
    return path


def _lightburn(path):
    return files.write_lightburn(
        path,
        files.lightburn_cut(0),
        files.lightburn_cut(1, "Scan"),
        files.lightburn_f(0, 10, 10),
        files.lightburn_f(1, 60, 10),
    )


def _hpgl(path):
    path.write_text("IN;SP1;PU0,0;PD800,0,800,400,0,0;SP2;PU900,0;PD999,9;")
    return path


def _text_page(path):
    text = "BT /F1 24 Tf 60 200 Td (Name) Tj ET"
    font = "/Font << /F1 << /Type /Font /Subtype /Type1 " + (
        "/BaseFont /Helvetica >> >>"
    )
    return files.write_pdf(path, files.pdf_f(5, 5) + text, resources=font)


def _scaled_plot(path):
    path.write_text("IN;IP0,0,4000,4000;SC0,100,0,100;SP1;PU0,0;PD50,50;")
    return path


def _picture(path):
    from PIL import Image

    Image.new("L", (300, 200), 128).save(path, dpi=(254, 254))
    return path


@pytest.mark.parametrize(
    ("name", "make"),
    [
        ("layers.svg", _two_layers_svg),
        ("filled.svg", _filled_and_stroked_svg),
        ("inkscape.svg", _inkscape_svg),
        ("plain.dxf", _plain_dxf),
        ("block.dxf", _block_dxf),
        ("page.pdf", lambda path: files.write_pdf(path, files.pdf_f(5, 5))),
        ("page.ai", lambda path: files.write_pdf(path, files.pdf_f(5, 5))),
        ("project.lbrn2", _lightburn),
        ("plot.plt", _hpgl),
        ("picture.png", _picture),
        ("text.ai", _text_page),
        ("text.pdf", _text_page),
        ("scaled.plt", _scaled_plot),
    ],
)
def test_the_dialog_sends_what_the_import_tests_send(
    ui_context_initializer, ui_task_mgr, tmp_path, name, make
):
    import gi

    gi.require_version("Gtk", "4.0")
    from gi.repository import GLib, Gtk

    from swiftcut.doceditor.editor import DocEditor
    from swiftcut.ui_gtk.doceditor.import_dialog import ImportDialog

    path = make(tmp_path / name)
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    mime = mimetypes.guess_type(name)[0]
    _importer, features = editor.file.get_importer_info(path, mime)
    dialog = ImportDialog(
        parent=Gtk.Window(),
        editor=editor,
        file_path=path,
        mime_type=mime,
        features=features,
    )
    responses = []
    dialog.response.connect(
        lambda _sender, **kwargs: responses.append(kwargs), weak=False
    )
    loop = GLib.main_context_default()
    deadline = time.monotonic() + 30
    settled = 0
    while settled < 5:
        assert time.monotonic() < deadline, "the preview did not settle"
        while loop.pending():
            loop.iteration(False)
        ready = dialog.import_button.get_sensitive()
        settled = settled + 1 if ready and not ui_task_mgr.has_tasks() else 0
        time.sleep(0.02)

    banner = dialog.import_warning_banner
    shown = banner.get_title() if banner.get_revealed() else ""
    dialog._on_import_clicked(None)
    spec, options, warnings = dialog_choice(editor, path)
    dialog.force_close()
    editor.cleanup()

    (sent,) = responses
    assert sent["spec"] == spec
    assert sent["options"] == options
    assert shown == "\n".join(warnings)
    assert bool(shown) == (name.startswith("text.") or name == "scaled.plt")
