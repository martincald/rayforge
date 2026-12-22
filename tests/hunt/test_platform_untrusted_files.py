"""Opening a file from someone else runs nothing that the file names.

Projects and sketches are passed around in class. Their formulas are
checked before they are evaluated (core/expression/evaluator.py); these
are the other places where a file can name a piece of Python.
"""

import json
import subprocess
import sys

import pytest
from sketcher.core import Sketch
from sketcher.image.importer import SketchImporter

from swiftcut.core.doc import Doc


def _sketch_with_parameter(var_type: str, value: str) -> dict:
    sketch = Sketch(name="gift")
    sketch.add_line(sketch.origin_id, sketch.add_point(100, 0))
    data = sketch.to_dict()
    data["input_parameters"]["vars"] = [
        {
            "class": "Var",
            "key": "a",
            "label": "a",
            "var_type": var_type,
            "value": value,
        }
    ]
    return data


@pytest.mark.xfail(strict=True, reason="a parameter's type is any function")
@pytest.mark.parametrize("kind", ["sketch file", "project"])
def test_a_parameter_type_is_not_a_function_to_call(
    context_initializer, tmp_path, kind
):
    """os.mkdir stands for os.system, which runs any command."""
    made = tmp_path / "made by the file"
    data = _sketch_with_parameter("os.mkdir", str(made))

    if kind == "sketch file":
        SketchImporter(json.dumps(data).encode()).get_doc_items(None)
    else:
        doc = Doc()
        doc.add_asset(Sketch(name="gift"))
        project = json.loads(json.dumps(doc.to_dict()))
        (asset,) = project["assets"]
        asset.update(data, uid=asset["uid"])
        Doc.from_dict(project)

    assert not made.exists()


@pytest.mark.xfail(strict=True, reason="a power of a power never ends")
def test_a_formula_is_given_up_when_it_never_ends():
    """The number fields refuse "**" (numeric_entry.evaluate); a sketch
    dimension or parameter works on it with the interpreter locked."""
    code = (
        "from swiftcut.core.expression import safe_evaluate\n"
        "try:\n"
        "    safe_evaluate('9**9**9', {})\n"
        "except ValueError:\n"
        "    pass\n"
    )
    try:
        subprocess.run([sys.executable, "-c", code], timeout=4, check=True)
    except subprocess.TimeoutExpired:
        pytest.fail("still working on 9**9**9 after 4 s")


@pytest.mark.xfail(strict=True, reason="the SVG reader runs out of stack")
def test_a_deeply_nested_drawing_does_not_end_the_program():
    """In a process of its own: today it dies of a segmentation fault,
    and with it whatever the student had not saved."""
    code = (
        "import resource\n"
        "resource.setrlimit(resource.RLIMIT_CORE, (0, 0))\n"
        "from pathlib import Path\n"
        "from swiftcut.image.svg.importer import SvgImporter\n"
        'svg = \'<svg xmlns="http://www.w3.org/2000/svg" width="9mm"\'\n'
        "svg += ' height=\"9mm\">' + '<g>' * 50000 + '</g>' * 50000\n"
        "data = (svg + '</svg>').encode()\n"
        "SvgImporter(data, source_file=Path('deep.svg')).scan()\n"
    )
    command = [sys.executable, "-c", code]
    done = subprocess.run(command, timeout=60, check=False)
    assert done.returncode >= 0  # negative: ended by a signal
