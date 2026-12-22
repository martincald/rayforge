"""Import a file as the dialog would and read the job back.

Not a test file. Used by the test_import_* files: a file with known
geometry goes through FileCmd.load_file_from_path with the choices the
import dialog starts on, the document's job is built and encoded, and
ruida-pa reads the bytes. Expected values come from the file's own
geometry, never from the importer.
"""

import asyncio
import mimetypes
import tempfile
import time
import types
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from pipeline_harness import cold_ops, difference, lab_machine
from ruida_pa.protocols.ruida.ruida_parser import RdParser
from ruida_pa.rpalib.rd_binary_reader import RdBinaryStream
from ruida_pa.rpalib.rpa_emitter import RpaEmitter

from swiftcut.core.vectorization_spec import (
    LayerImportMode,
    LayerSource,
    PassthroughSpec,
    TraceSpec,
    VectorizationSpec,
)
from swiftcut.doceditor.import_materializer import (
    ImportGrouping,
    ImportOptions,
)
from swiftcut.image.base_importer import Importer, ImporterFeature
from swiftcut.image.svg.importer import SvgImporter
from swiftcut.machine.driver.ruida.ruida_encoder import build_rd_bytes

# An F: no symmetry, so a mirrored or turned import cannot pass. In mm,
# Y up, from its own corner.
F_MM = (
    (0.0, 0.0),
    (0.0, 50.0),
    (32.0, 50.0),
    (32.0, 40.0),
    (8.0, 40.0),
    (8.0, 30.0),
    (24.0, 30.0),
    (24.0, 20.0),
    (8.0, 20.0),
    (8.0, 0.0),
)


@dataclass
class Imported:
    """A document after an import, and what the student was told."""

    editor: object
    machine: object
    notices: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def doc(self):
        return self.editor.doc

    @property
    def told(self) -> list[str]:
        """Every message shown, in the dialog or after the import."""
        return self.warnings + self.notices

    def blob(self) -> bytes:
        ops = cold_ops(self.doc, self.machine)
        assert ops is not None, "the document gives no job"
        return build_rd_bytes(ops, self.machine, self.doc)

    def strokes(self) -> list[np.ndarray]:
        return ruida_pa_strokes(self.blob())

    def canvas(self) -> list[np.ndarray]:
        """The outlines on the canvas, in mm, closed as drawn."""
        lines = []
        for wp in self.doc.all_workpieces:
            world = wp.get_world_transform()
            if wp.boundaries is None:
                continue
            geo = wp.boundaries.copy()
            geo.transform(world)
            for contour in geo.split_into_contours():
                lines.append(contour_points(contour))
        return [line for line in lines if len(line) > 1]


def contour_points(contour) -> np.ndarray:
    """A contour as points: its ends, its curves cut into short lines."""
    flat = contour.copy()
    if hasattr(flat, "linearize"):
        flat = flat.linearize(0.01) or flat
    points = []
    for i in range(len(flat)):
        x, y, _z = flat.get_command_at(i).end
        points.append((x, y))
    return np.array(points)


def dialog_choice(
    editor, path: Path
) -> tuple[VectorizationSpec, ImportOptions, list[str]]:
    """
    What the import dialog sends for path when nobody touches it, and
    the warnings it shows. test_import_dialog.py holds this to the
    real dialog.
    """
    mime = mimetypes.guess_type(str(path))[0]
    cls, features = editor.file.get_importer_info(path, mime)
    assert cls is not None, f"no importer for {path.name}"
    data = path.read_bytes()
    manifest = editor.file.scan_import_file(data, path, mime)
    if ImporterFeature.DIRECT_VECTOR not in features:
        spec = TraceSpec(
            threshold=1.0, auto_threshold=False, invert=False, ppi=None
        )
        return spec, ImportOptions(keep_images=False), []
    structured = cls.build_tree is not Importer.build_tree
    by_color = bool(manifest.color_layers) and len(manifest.layers) <= 1

    def spec_for(colors: bool, mode: LayerImportMode) -> PassthroughSpec:
        infos = manifest.color_layers if colors else manifest.layers
        listed = manifest.layers or manifest.color_layers
        ids = [i.id for i in infos if i.feature_count != 0]
        return PassthroughSpec(
            active_layer_ids=ids if listed and infos else None,
            layer_import_mode=mode,
            layer_source=(
                LayerSource.COLORS if colors else LayerSource.SVG_LAYERS
            ),
            ppi=None,
        )

    def preview(spec):
        return editor.file._generate_preview_impl(
            data, path.name, mime, spec, 256
        )

    spec = spec_for(
        by_color and not structured,
        LayerImportMode.NEW_LAYERS
        if structured
        else LayerImportMode.MAP_TO_EXISTING,
    )
    grouping = (
        ImportGrouping.BY_SOURCE if structured else (ImportGrouping.SINGLE)
    )
    result = preview(spec)
    if (
        structured
        and result is not None
        and (result.by_source_grouping is ImportGrouping.PIECES)
    ):
        grouping = ImportGrouping.PIECES
        spec = spec_for(by_color, LayerImportMode.MAP_TO_EXISTING)
        result = preview(spec)
    options = ImportOptions(
        grouping=grouping,
        keep_images=structured and issubclass(cls, SvgImporter),
    )
    return spec, options, list(result.warnings) if result else []


async def import_file(
    editor, path: Path, choice=None, timeout: float = 60.0
) -> Imported:
    """
    Imports path into the editor's document on ilab-614, with the
    dialog's defaults or the (spec, options) of choice.
    """
    editor.pipeline.auto_pipeline = False
    machine = editor.context.config.machine
    if machine is None or machine.name != "ilab-614":
        machine = lab_machine(editor.context, "ilab-614")
    found = Imported(editor, machine)
    editor.notification_requested.connect(
        lambda _sender, **kw: found.notices.append(str(kw.get("message"))),
        weak=False,
    )
    if choice is None:
        spec, options, found.warnings = dialog_choice(editor, path)
    else:
        spec, options = choice
    editor.file.load_file_from_path(
        path, mimetypes.guess_type(str(path))[0], spec, options=options
    )
    deadline = time.monotonic() + timeout
    while editor.task_manager.has_tasks():
        assert time.monotonic() < deadline, "the import did not finish"
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    return found


def ruida_pa_strokes(blob: bytes) -> list[np.ndarray]:
    """The burnt strokes of a job in mm, as ruida-pa reads them."""
    commands = []

    class Silent(RpaEmitter):
        def write(self, message: str) -> None:
            pass

    args = types.SimpleNamespace(
        output_file=None,
        quiet=True,
        stop_on_error=False,
        verbose=False,
        raw=False,
    )
    with tempfile.NamedTemporaryFile(suffix=".rd") as file:
        file.write(blob)
        file.flush()
        stream = RdBinaryStream(file.name, magic=0x88)
        parser = RdParser(Silent(args), file.name)
        parser.on_command = lambda **k: commands.append(
            (k["decoded"].split()[0], list(k["cmd_values"]))
        )
        while (b := stream.next_byte()) is not None:
            parser.step(
                b,
                is_reply=False,
                take=stream.take,
                remaining=stream.remaining,
            )
    return _join(commands)


def _join(commands) -> list[np.ndarray]:
    result, current = [], []
    x = y = 0.0
    for name, values in commands:
        kind, _sep, rest = name.partition("_")
        if kind not in ("MOVE", "CUT") or not rest.startswith(
            ("FAR_", "NEAR_")
        ):
            continue
        near, _sep, axes = rest.partition("_")
        base = (x, y) if near == "NEAR" else (0.0, 0.0)
        if axes == "XY":
            new = (base[0] + values[0], base[1] + values[1])
        elif axes == "X":
            new = (x + values[0], y)
        else:
            new = (x, y + values[0])
        if kind == "MOVE":
            if len(current) > 1:
                result.append(np.array(current))
            current = [new]
        else:
            current = current or [(x, y)]
            current.append(new)
        x, y = new
    if len(current) > 1:
        result.append(np.array(current))
    return result


def size(lines) -> tuple[float, float]:
    points = np.concatenate(lines)
    w, h = points.max(axis=0) - points.min(axis=0)
    return float(w), float(h)


def length(lines) -> float:
    return float(
        sum(np.hypot(*np.diff(line, axis=0).T).sum() for line in lines)
    )


def polygon(points, x: float = 0.0, y: float = 0.0) -> np.ndarray:
    """A closed outline in mm, moved by (x, y)."""
    moved = [(px + x, py + y) for px, py in points]
    return np.array([*moved, moved[0]])


def letter_f(x: float = 0.0, y: float = 0.0, scale: float = 1.0):
    return polygon([(px * scale, py * scale) for px, py in F_MM], x, y)


def box(x: float, y: float, w: float, h: float) -> np.ndarray:
    return polygon([(0, 0), (w, 0), (w, h), (0, h)], x, y)


def wrong(burnt, expected, tolerance: float = 0.02) -> str | None:
    """What is wrong with the burnt strokes against the expected ones
    (mm, y up, placed relative to each other), None if nothing is."""
    if not burnt:
        return "nothing is burnt"
    burnt_mm, expected_mm = length(burnt), length(expected)
    off = difference(burnt, expected)
    if off <= tolerance and abs(burnt_mm - expected_mm) <= 0.1:
        return None
    sizes = [
        "{:.2f} x {:.2f} mm".format(*size(lines))
        for lines in (burnt, expected)
    ]
    return (
        f"burnt {sizes[0]}, {burnt_mm:.2f} mm of line; the file is "
        f"{sizes[1]}, {expected_mm:.2f} mm of line; {off:.2f} mm apart"
    )
