"""Raising a step's Power, after its Min Power was filled in unseen.

The step settings show one power, "Power". Min Power is "Equal to Max
Power by default" (its text in the recipe editor), and the controller
burns with it when it moves slowly. So where nobody has picked a Min
Power, the two a job states for a part have to stay equal.
"""

import pytest
from raster_harness import (
    add_picture,
    add_step,
    bundled_machine,
    empty_doc,
    job_ops,
    read_job,
)

from swiftcut.config import BUILTIN_RECIPES_FILE
from swiftcut.core.doc import Doc
from swiftcut.core.recipe_manager import RecipeManager
from swiftcut.doceditor.step_cmd import StepCmd
from swiftcut.machine.driver.ruida.ruida_encoder import build_rd_bytes

# Read at import: a fixture clears it for each test.
SHIPPED_RECIPES = BUILTIN_RECIPES_FILE


@pytest.fixture
def machine(context_initializer):
    return bundled_machine(context_initializer, "ilab-614")


def _powers(doc, machine) -> set[tuple[int, int]]:
    """(min, max) in percent, as the header and the body state them."""
    job = read_job(build_rd_bytes(job_ops(doc, machine), machine, doc))
    assert job.cuts
    header = {(p["31"], p["32"]) for p in job.parts}
    body = {(m.min_power, m.max_power) for m in job.cuts}
    assert header == body
    return {(round(a / 163.83), round(b / 163.83)) for a, b in body}


def _doc(context):
    doc = empty_doc()
    add_picture(doc, [[0] * 20] * 20, (20, 20))
    return doc, add_step(context, doc, "ContourStep")


def test_a_new_step_keeps_the_two_powers_equal(machine, context_initializer):
    doc, step = _doc(context_initializer)
    step.set_power(0.9)
    assert _powers(doc, machine) == {(90, 90)}


def test_a_power_raised_after_reopening_the_project_is_all_the_power(
    machine, context_initializer
):
    doc, step = _doc(context_initializer)
    step.set_power(0.65)
    opened = Doc.from_dict(doc.to_dict())
    (step,) = opened.active_layer.workflow.steps
    assert _powers(opened, machine) == {(65, 65)}
    step.set_power(0.9)
    assert _powers(opened, machine) == {(90, 90)}


def test_a_power_raised_after_a_shipped_recipe_is_all_the_power(
    machine, doc_editor, tmp_path, monkeypatch
):
    """The shipped "MDF 6 mm - Cut", 65 % at 12.5 mm/s, turned up to 90 %."""
    recipes = RecipeManager(tmp_path / "recipes")
    recipes.sync_builtins(SHIPPED_RECIPES)
    doc, step = _doc(doc_editor.context)
    with doc_editor.history_manager.transaction("recipe") as t:
        StepCmd(doc_editor).apply_recipe(step, recipes.recipes["mdf-6-cut"], t)
    assert _powers(doc, machine) == {(65, 65)}
    step.set_power(0.9)
    assert _powers(doc, machine) == {(90, 90)}


def test_a_min_power_that_was_picked_stays(machine, context_initializer):
    doc, step = _doc(context_initializer)
    step.set_power(0.65)
    step.set_min_power(0.4)
    opened = Doc.from_dict(doc.to_dict())
    (step,) = opened.active_layer.workflow.steps
    step.set_power(0.9)
    assert _powers(opened, machine) == {(40, 90)}


@pytest.mark.parametrize("way", ["down", "up"])
def test_a_picked_min_power_stays_when_power_passes_it(
    machine, context_initializer, way
):
    """Power goes through the value of Min Power and back, as a slider or
    an Undo does."""
    doc, step = _doc(context_initializer)
    step.set_power(0.8)
    step.set_min_power(0.2)
    for power in (0.2, 0.8) if way == "down" else (0.1, 0.2, 0.8):
        step.set_power(power)
    assert _powers(doc, machine) == {(20, 80)}


@pytest.mark.parametrize("power", [0.2, 0.1], ids=["at it", "below it"])
@pytest.mark.parametrize("copy", ["reopened", "duplicated"])
def test_a_picked_min_power_outlives_a_save_at_its_value(
    machine, context_initializer, copy, power
):
    """Saved while Power is at, or below, the picked Min Power: raising
    Power after reopening finds the pick again, as without a save."""
    doc, step = _doc(context_initializer)
    step.set_power(0.8)
    step.set_min_power(0.2)
    step.set_power(power)
    if copy == "reopened":
        doc = Doc.from_dict(doc.to_dict())
        (step,) = doc.active_layer.workflow.steps
    else:
        twin = step.duplicate()
        doc.active_layer.workflow.set_steps([twin])
        step = twin
    percent = round(power * 100)
    assert _powers(doc, machine) == {(percent, percent)}
    step.set_power(0.8)
    assert _powers(doc, machine) == {(20, 80)}


def test_an_older_swiftcut_has_the_last_word_on_min_power(
    machine, context_initializer
):
    """0.4.0 hands on what it does not know. The powers it states win over
    a pick that no longer fits them."""
    doc, step = _doc(context_initializer)
    step.set_power(0.8)
    step.set_min_power(0.2)
    step.set_power(0.2)
    data = doc.to_dict()
    (saved,) = data["children"][0]["children"][0]["children"]
    saved.update(power=0.9, min_power=0.9)
    assert _powers(Doc.from_dict(data), machine) == {(90, 90)}


@pytest.mark.parametrize("power", [0.2, 0.1, 0.8])
@pytest.mark.parametrize("copy", ["reopened", "as it was"])
def test_a_picked_min_power_is_back_after_undoing_a_recipe(
    doc_editor, tmp_path, copy, power
):
    machine = bundled_machine(doc_editor.context, "ilab-614")
    recipes = RecipeManager(tmp_path / "recipes")
    recipes.sync_builtins(SHIPPED_RECIPES)
    doc, step = _doc(doc_editor.context)
    step.set_power(0.8)
    step.set_min_power(0.2)
    step.set_power(power)
    if copy == "reopened":
        doc = Doc.from_dict(doc.to_dict())
        (step,) = doc.active_layer.workflow.steps
    history = doc_editor.history_manager

    with history.transaction("recipe") as t:
        StepCmd(doc_editor).apply_recipe(step, recipes.recipes["mdf-6-cut"], t)
    assert _powers(doc, machine) == {(65, 65)}
    history.undo()
    step.set_power(0.8)

    assert _powers(doc, machine) == {(20, 80)}
