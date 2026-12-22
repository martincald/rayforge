# flake8: noqa: E402
"""
The import dialog driven at random, faster than its previews follow:
every switch, list and number in it, then Import. The monkey opens the
dialog and closes it, or presses Import, and touches nothing in it.

Whatever was chosen: the last preview shown is of the last choice, the
wait for it ends, and Import brings in shapes when it could be pressed.
"""

import mimetypes
import random
import shutil
import time
from pathlib import Path

import gi
import pytest

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk

from swiftcut.doceditor.editor import DocEditor
from swiftcut.ui_gtk.doceditor.import_dialog import ImportDialog

pytestmark = pytest.mark.ui
FIXTURES = Path(__file__).parents[2] / "fixtures" / "import"
WAIT_S = 20


def wait_for(done):
    context = GLib.main_context_default()
    deadline = time.monotonic() + WAIT_S
    while time.monotonic() < deadline:
        while context.pending():
            context.iteration(False)
        if done():
            return True
        time.sleep(0.005)
    return False


def controls(widget):
    """Every switch, list and number of the dialog a hand can reach."""
    found = []
    child = widget.get_first_child()
    while child is not None:
        if (
            isinstance(child, (Gtk.Switch, Adw.ComboRow, Gtk.SpinButton))
            and child.is_sensitive()
            and child.get_visible()
        ):
            found.append(child)
        found += controls(child)
        child = child.get_next_sibling()
    return found


def touch(r, control):
    if isinstance(control, Gtk.Switch):
        control.set_active(not control.get_active())
    elif isinstance(control, Adw.ComboRow):
        model = control.get_model()
        if model is not None and model.get_n_items():
            control.set_selected(r.randrange(model.get_n_items()))
    else:
        low, high = control.get_range()
        control.set_value(r.uniform(low, min(high, low + 500)))


@pytest.fixture
def editor(ui_context_initializer, ui_task_mgr):
    editor = DocEditor(
        task_manager=ui_task_mgr, context=ui_context_initializer
    )
    yield editor
    editor.cleanup()


@pytest.mark.parametrize("seed", range(3))
@pytest.mark.parametrize(
    "name", ["layer_names.svg", "illustrator_two_layers.svg", "cad_plate.dxf"]
)
def test_any_choices_then_import(editor, tmp_path, monkeypatch, name, seed):
    r = random.Random(f"{name}:{seed}")
    path = tmp_path / name
    shutil.copy(FIXTURES / name, path)
    mime = mimetypes.guess_type(name)[0] or "image/vnd.dxf"
    previews = {}
    generate = editor.file._generate_preview_impl

    def generating(data, filename, mime_type, spec, size):
        result = generate(data, filename, mime_type, spec, size)
        previews[id(result)] = spec
        return result

    monkeypatch.setattr(editor.file, "_generate_preview_impl", generating)
    window = Adw.Window(default_width=1100, default_height=800)
    window.present()
    _importer, features = editor.file.get_importer_info(path, mime)
    dialog = ImportDialog(
        parent=window,
        editor=editor,
        file_path=path,
        mime_type=mime,
        features=features,
    )
    context = GLib.main_context_default()
    dialog.present(window)
    wait_for(lambda: controls(dialog))
    touched = 0
    for _ in range(25):
        reachable = controls(dialog)
        if reachable:
            touch(r, r.choice(reachable))
            touched += 1
        until = time.monotonic() + r.choice((0, 0, 0.01, 0.1))
        while time.monotonic() < until or context.pending():
            if not context.iteration(False):
                time.sleep(0.001)
    assert touched
    quiet = wait_for(
        lambda: (
            not dialog.status_spinner.get_spinning()
            and not editor.task_manager.has_tasks()
        )
    )
    assert quiet, "the wait for the preview never ends"
    result, chosen = dialog._preview_result, dialog._get_current_spec()
    if result is not None:
        assert previews[id(result)] == chosen
    assert dialog.import_button.get_sensitive() == (result is not None)
    if result is None or not (result.payload and result.payload.items):
        return
    answers = []

    def on_response(sender, **kwargs):
        answers.append(kwargs)

    dialog.response.connect(on_response, weak=False)
    dialog.import_button.emit("clicked")
    answer = answers[0]
    editor.file.load_file_from_path(
        path,
        mime,
        answer["spec"],
        None,
        split_paths=answer["split_paths"],
        options=answer["options"],
    )
    assert wait_for(lambda: not editor.task_manager.has_tasks())
    assert editor.doc.all_workpieces
    window.destroy()
