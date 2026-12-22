"""Save and open again gives the same document and the same job.

Every kind of step with every setting the file holds, on shapes with
tabs, in groups and on several layers. The settings are set on the step
itself, so a setting that is not written, not read or changed on the
way shows.
"""

import copy
import json

import hypothesis.strategies as st
from files_harness import add_shape, add_step, job_bytes, lab_machine
from hypothesis import HealthCheck, given, reject, settings
from raygeo.ops.state import CoolantMode

from swiftcut.core.doc import Doc
from swiftcut.core.group import Group
from swiftcut.core.layer import Layer
from swiftcut.core.step_registry import step_registry
from swiftcut.core.tab import Tab
from swiftcut.image.dither import DitherAlgorithm

KINDS = (
    "ContourStep",
    "EngraveStep",
    "ScanStep",
    "FrameStep",
    "MaterialTestStep",
)
# What names the step or belongs to its machine, not a setting.
NOT_A_SETTING = {
    "uid",
    "type",
    "step_type",
    "typelabel",
    "matrix",
    "children",
    "selected_head_uid",
    "generated_workpiece_uid",
    "pixels_per_mm",
}
CHOICES = {
    "cut_side": ["CENTERLINE", "INSIDE", "OUTSIDE"],
    "cut_order": ["INSIDE_OUTSIDE", "OUTSIDE_INSIDE"],
    "depth_mode": [
        "POWER_MODULATION",
        "CONSTANT_POWER",
        "DITHER",
        "MULTI_PASS",
    ],
    "scan_mode": ["SEGMENTED", "FULL_SWEEP"],
    "engrave_mode": ["AS_DRAWN", "FILL", "OUTLINE", "BOTH"],
    "coolant_method": [
        CoolantMode.OFF,
        CoolantMode.FLOOD,
        CoolantMode.MIST,
    ],
    "dither_algorithm": [None, *DitherAlgorithm],
    "test_type": ["Cut", "Engrave"],
    "name": ["Cut", "Découpe 切割 \U0001f525", 'a "b" \\ </c>', " "],
    "applied_recipe_uid": [None, "recipe-1"],
}
finite = st.floats(allow_nan=False, allow_infinity=False)
# Shares of the step's power. More than the whole is read as the whole:
# the oldest files have the machine's highest power there.
SHARES = {"min_power_level", "max_power_level"}


def _like(value):
    """Any value of the kind of *value*."""
    if isinstance(value, bool):
        return st.booleans()
    if isinstance(value, int):
        return st.integers(-(10**9), 10**9)
    if isinstance(value, float):
        return finite
    if isinstance(value, (list, tuple)) and value:
        return st.tuples(*(_like(v) for v in value))
    if value is None:
        return st.none() | finite
    return st.just(value)


@st.composite
def _changes(draw, step):
    """(setting, value) pairs for some of a step's settings."""
    known = {k: v for k, v in step.to_dict().items() if k not in NOT_A_SETTING}
    changes = {}
    for key in draw(st.sets(st.sampled_from(sorted(known)), max_size=8)):
        if key.endswith("_transformers_dicts"):
            blocks = copy.deepcopy(known[key])
            for block in blocks:
                for name in block:
                    if name != "name" and draw(st.booleans()):
                        block[name] = draw(_like(block[name]))
            changes[key] = blocks
        elif key in CHOICES:
            changes[key] = draw(st.sampled_from(CHOICES[key]))
        elif key in SHARES:
            changes[key] = draw(st.floats(0.0, 1.0))
        else:
            changes[key] = draw(_like(known[key]))
    return changes


def _reopened(doc) -> Doc:
    return Doc.from_dict(json.loads(json.dumps(doc.to_dict())))


def _as_saved(doc) -> dict:
    return json.loads(json.dumps(doc.to_dict()))


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(st.data())
def test_every_setting_of_every_step_is_kept(context_initializer, data):
    if context_initializer.machine is None:
        lab_machine(context_initializer)
    doc = Doc()
    workflow = doc.active_layer.workflow
    steps = []
    for kind in data.draw(st.lists(st.sampled_from(KINDS), min_size=1)):
        step = step_registry.get(kind).create(context_initializer)
        for key, value in data.draw(_changes(step)).items():
            setattr(step, key, value)
        step._unify_shared_transformers()  # One Optimize block for both.
        steps.append(step)
    workflow.set_steps(steps)

    again = _reopened(doc)

    assert _as_saved(again) == _as_saved(doc)
    assert _as_saved(_reopened(again)) == _as_saved(doc)


def _job_values(kind):
    """Settings a student can give, for a job that runs quickly."""
    common = {
        "power": st.floats(0.05, 1.0),
        "min_power": st.floats(0.0, 1.0),
        "cut_speed": st.integers(60, 18000),
        "air_assist": st.booleans(),
    }
    cut = {
        "cut_side": st.sampled_from(CHOICES["cut_side"]),
        "offset_mm": st.floats(0.0, 1.0),
    }
    order = {
        "cut_order": st.sampled_from(CHOICES["cut_order"]),
        "remove_inner_paths": st.booleans(),
        "overcut": st.floats(0.0, 3.0),
    }
    engrave = {
        "engrave_mode": st.sampled_from(CHOICES["engrave_mode"]),
        "depth_mode": st.sampled_from(CHOICES["depth_mode"]),
        "scan_angle": st.sampled_from([0.0, 90.0, 33.3]),
        "line_interval_mm": st.floats(0.5, 2.0),
        "sample_interval_mm": st.floats(0.5, 2.0),
        "invert": st.booleans(),
        "cross_hatch": st.booleans(),
        "threshold": st.integers(0, 255),
        "num_power_levels": st.integers(2, 60),
        "scan_mode": st.sampled_from(CHOICES["scan_mode"]),
    }
    return {
        "ContourStep": common | cut | order,
        "ScanStep": common | cut | order,
        "FrameStep": common | cut,
        "EngraveStep": common | engrave,
    }[kind]


@st.composite
def _drawing(draw, context):
    """A document as a student leaves it: layers, groups, tabs, steps."""
    doc = Doc()
    for i in range(draw(st.integers(0, 2))):
        doc.add_layer(Layer(f"L{i}"))
    size = st.floats(3.0, 60.0)
    for layer in doc.layers:
        layer.workflow.set_steps([])
        kinds = st.lists(st.sampled_from(KINDS[:4]), min_size=1, max_size=2)
        for kind in draw(kinds):
            step = add_step(context, layer, kind)
            for key, values in _job_values(kind).items():
                if draw(st.booleans()):
                    setattr(step, key, draw(values))
            for block in step.per_workpiece_transformers_dicts:
                if draw(st.integers(0, 3)) == 0:
                    block["enabled"] = not block["enabled"]
        parent = layer
        for i in range(draw(st.integers(1, 3))):
            if draw(st.integers(0, 2)) == 0:
                group = Group(name="g")
                group.angle = draw(st.floats(-180, 180))
                layer.add_child(group)
                parent = group
            shape = add_shape(
                parent, f"s{i}", draw(size), draw(size), draw(size), draw(size)
            )
            shape.angle = draw(st.floats(-180.0, 180.0))
            for segment in draw(st.sets(st.integers(1, 4))):
                pos = draw(st.floats(0.1, 0.9))
                shape.tabs = [*shape.tabs, Tab(1.0, segment, pos)]
        layer.set_visible(draw(st.booleans()))
    return doc


@settings(
    max_examples=40,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(st.data())
def test_a_reopened_project_makes_the_same_job(context_initializer, data):
    machine = context_initializer.machine or lab_machine(context_initializer)
    doc = data.draw(_drawing(context_initializer))

    again = _reopened(doc)

    assert _as_saved(again) == _as_saved(doc)
    try:
        job = job_bytes(doc, machine)
    except ValueError:
        # Over 256 parts there is no job, a finding with its own test
        # (test_pipeline_post_processing.py).
        reject()
    assert job_bytes(again, machine) == job
