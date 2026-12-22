from __future__ import annotations

import re
from gettext import gettext as _
from typing import (
    TYPE_CHECKING,
    Any,
    Protocol,
    cast,
)

import cairo
import numpy as np
from raygeo.cnc.execution.specs import ComputePayload
from raygeo.geo import Geometry
from raygeo.image.scan import ScanMode
from raygeo.ops.assembly import Assembler
from raygeo.ops.assembly.raster import RasterSpec
from raygeo.ops.part import Part
from raygeo.ops.part.image_source import WholeImageSource
from raygeo.ops.transform.clip import CropSpec

from swiftcut.core.capability import MachineCapability
from swiftcut.core.path_fills import PathFills, paths_of
from swiftcut.core.step import legacy_producer_params
from swiftcut.core.varset import (
    BoolVar,
    FloatVar,
    LabeledChoiceVar,
    SliderFloatVar,
    VarSet,
)
from swiftcut.core.vectorization_spec import TraceSpec
from swiftcut.image.dither import DitherAlgorithm
from swiftcut.image.geo_renderer import geometry_to_cairo
from swiftcut.image.lightburn.renderer import (
    PICTURE_LAYERS,
    shown_picture_layers,
)
from swiftcut.machine.models.laser import LaserHead
from swiftcut.pipeline.stage.assembler_helpers import (
    DepthMode,
    compute_raster_auto_levels,
    preprocess_raster_image,
)
from swiftcut.pipeline.transformer.registry import transformer_registry

from .laser_step import LaserStep

if TYPE_CHECKING:
    from swiftcut.context import RayforgeContext
    from swiftcut.core.workpiece import WorkPiece
    from swiftcut.machine.models.machine import Machine

    class OverscanTransformerType(Protocol):
        @staticmethod
        def calculate_auto_distance(
            step_speed: int, max_acceleration: int
        ) -> float: ...


# How vector shapes are engraved: as the file draws them (filled
# paths filled, the others traced), fill closed shapes, trace every
# path, or both.
ENGRAVE_MODES = ("AS_DRAWN", "FILL", "OUTLINE", "BOTH")

# Cairo's fill rule for each SVG fill-rule.
_FILL_RULES = {
    "nonzero": cairo.FILL_RULE_WINDING,
    "evenodd": cairo.FILL_RULE_EVEN_ODD,
}

# Narrowest line a vector outline is engraved with; the head's spot
# size wins when it is wider.
MIN_ENGRAVE_STROKE_MM = 0.2

# As fine as raygeo's samples go; the image already holds the step's own
# number of levels, see _reduce_to_power_levels.
RAYGEO_POWER_LEVELS = 256


class EngraveStep(LaserStep):
    TYPELABEL = _("Engrave")
    ICON = "step-raster-symbolic"
    REQUIRED_MACHINE_CAPS = frozenset({MachineCapability.LASER})
    ASSEMBLER_NAME = "raster"

    @classmethod
    def recipe_varset(cls) -> VarSet:
        return VarSet(
            vars=[
                *LaserStep.recipe_varset().vars,
                LabeledChoiceVar(
                    key="engrave_mode",
                    label=_("Engrave"),
                    choices=[
                        (_("As drawn"), "AS_DRAWN"),
                        (_("Fill"), "FILL"),
                        (_("Outline"), "OUTLINE"),
                        (_("Both"), "BOTH"),
                    ],
                    default="AS_DRAWN",
                ),
                FloatVar(
                    key="scan_angle",
                    label=_("Scan Angle"),
                    default=0.0,
                    min_val=0.0,
                    max_val=360.0,
                ),
                LabeledChoiceVar(
                    key="depth_mode",
                    label=_("Depth Mode"),
                    choices=[(m.display_name, m.name) for m in DepthMode],
                    default="POWER_MODULATION",
                ),
                BoolVar(
                    key="invert",
                    label=_("Invert"),
                    default=False,
                ),
                SliderFloatVar(
                    key="min_power_level",
                    label=_("Min Power Level"),
                    default=0.0,
                    min_val=0.0,
                    max_val=1.0,
                    show_value=True,
                    format_suffix="%",
                ),
                SliderFloatVar(
                    key="max_power_level",
                    label=_("Max Power Level"),
                    default=1.0,
                    min_val=0.0,
                    max_val=1.0,
                    show_value=True,
                    format_suffix="%",
                ),
            ]
        )

    def __init__(self, name: str | None = None, typelabel: str | None = None):
        super().__init__(typelabel=typelabel or self.TYPELABEL, name=name)
        self.power = 0.2
        self.scan_angle = 0.0
        self.depth_mode = "POWER_MODULATION"
        self.invert = False
        self.auto_levels = True
        self.black_point = 0
        self.white_point = 255
        self.threshold = 254
        self.line_interval_mm = None
        self.sample_interval_mm = None
        self.dot_width_correction_mm = None
        self.min_power_level = 0.0
        self.max_power_level = 1.0
        self.num_power_levels = 25
        self.offset_x_mm = 0.0
        self.offset_y_mm = 0.0
        self.scan_mode = "SEGMENTED"
        self.cross_hatch = False
        self.num_depth_levels = 5
        self.z_step_down = 0.0
        self.angle_increment = 0.0
        self.dither_algorithm = None
        self.bidir_x_offset_mm = 0.0
        self.engrave_mode = "AS_DRAWN"

    def get_operation_mode_short(self):
        if not self.depth_mode:
            return None
        try:
            return DepthMode[self.depth_mode].short_name
        except KeyError:
            return None

    def get_operation_color(self, head) -> str | None:
        """The head's raster color, used to represent engraving."""
        if isinstance(head, LaserHead):
            return head.raster_color
        return None

    def is_position_sensitive(self) -> bool:
        """The raster assembler bakes ``workpiece.bbox`` into its
        output via ``offset_x_mm`` / ``offset_y_mm`` so the compute
        result depends on the workpiece's absolute world position
        (not just on per-workpiece transformers like CropTransformer).
        Returning True ensures the compute token folds in
        ``transform_revision`` so a pure move invalidates the
        workpiece compute cache rather than leaving stale,
        wrong-position ops to be re-displaced by the aggregate's new
        placement matrix."""
        return True

    def get_assembler_kwargs(
        self,
        machine: Machine,
        workpiece: WorkPiece,
    ) -> dict:
        spot_x, spot_y = LaserHead.get_spot_size(
            self.get_selected_laser(machine)
        )
        line_interval = (
            self.line_interval_mm
            if self.line_interval_mm is not None
            else spot_y
        )
        return {
            "mode": DepthMode[self.depth_mode].raygeo_name,
            "line_interval_mm": line_interval,
            "sample_interval_mm": self.sample_interval_mm,
            "dot_width_correction_mm": self.dot_width_correction_mm,
            "min_power": self.min_power_level,
            "max_power": self.max_power_level,
            "step_power": self.power,
            "num_power_levels": self.num_power_levels,
            "angle": self.scan_angle,
            "offset_x_mm": self.offset_x_mm,
            "offset_y_mm": self.offset_y_mm,
            "scan_mode": self.scan_mode.lower(),
            "cross_hatch": self.cross_hatch,
            "num_depth_levels": self.num_depth_levels,
            "z_step_down": self.z_step_down,
            "angle_increment": self.angle_increment,
            "engrave_mode": self.engrave_mode,
            "stroke_width_mm": max(spot_x, spot_y, MIN_ENGRAVE_STROKE_MM),
            "spot_size_mm": (spot_x, spot_y),
        }

    def apply_import_settings(self, settings: dict[str, Any]) -> None:
        """Apply importer-provided raster settings this step owns."""
        super().apply_import_settings(settings)
        for key in (
            "engrave_mode",
            "min_power_level",
            "max_power_level",
            "dot_width_correction_mm",
            "line_interval_mm",
            "scan_angle",
        ):
            if key in settings:
                setattr(self, key, settings[key])

    def build_compute_payload(
        self,
        machine: Machine,
        workpiece: WorkPiece,
    ) -> tuple[Part, ComputePayload]:
        """Build a :class:`Part` with the preprocessed raster image
        attached as a :class:`WholeImageSource`, and a
        :class:`ComputePayload` carrying a :class:`RasterSpec`.

        Rendering and preprocessing (dither / auto-levels / depth
        mode) happen here, on the calling thread, so the Rust
        assembler on the rayon worker only reads slabs from the
        attached image source.
        """
        spot_x, spot_y = LaserHead.get_spot_size(
            self.get_selected_laser(machine)
        )
        part, alpha = _build_raster_part(self, machine, workpiece)
        kwargs = self.get_assembler_kwargs(machine, workpiece)
        depth_mode = DepthMode[self.depth_mode]
        if depth_mode is DepthMode.POWER_MODULATION and part.image_source:
            part.image_source = _reduce_to_power_levels(
                part.image_source,
                self.num_power_levels,
                self.min_power_level,
            )
        line_interval = kwargs["line_interval_mm"] or spot_y
        sample_interval = kwargs["sample_interval_mm"] or spot_x / 2.0
        dot_width = (
            kwargs["dot_width_correction_mm"]
            if kwargs["dot_width_correction_mm"] is not None
            else spot_x / 2.0
        )
        scan_mode = kwargs["scan_mode"]
        crop = []
        if depth_mode is DepthMode.POWER_MODULATION:
            # raygeo 1.38 turns the samples of every other segmented
            # row around, but not the row: it was burnt mirrored. The
            # other modes burn a run at one power, so it does not show.
            scan_mode = ScanMode.FULL_SWEEP.name.lower()
            # The sweep crosses the white margins too, which would move
            # the corner the job is placed by.
            if self.scan_mode == ScanMode.SEGMENTED.name:
                crop = _crop_to_ink(part, alpha)
        x_off, y_off, _w, _h = workpiece.bbox
        alpha_arr = (
            (alpha * 255).astype(np.uint8).tobytes()
            if alpha is not None
            else None
        )
        spec = RasterSpec(
            mode=depth_mode.raygeo_name,
            line_interval_mm=line_interval,
            sample_interval_mm=sample_interval,
            min_power=kwargs["min_power"],
            max_power=kwargs["max_power"],
            step_power=kwargs["step_power"],
            num_power_levels=RAYGEO_POWER_LEVELS,
            angle=kwargs["angle"],
            offset_x_mm=x_off,
            offset_y_mm=y_off,
            scan_mode=scan_mode,
            cross_hatch=kwargs["cross_hatch"],
            num_depth_levels=kwargs["num_depth_levels"],
            z_step_down=kwargs["z_step_down"],
            angle_increment=kwargs["angle_increment"],
            dot_width_correction_mm=dot_width,
            alpha=alpha_arr,
        )
        return part, ComputePayload(
            assembler=Assembler(spec), transformers=crop
        )

    def assembler_token_params(
        self,
        machine: Machine,
        workpiece: WorkPiece,
    ) -> dict | None:
        return self.get_assembler_kwargs(machine, workpiece)

    def get_cache_params(self) -> dict[str, Any]:
        """Adds the settings that shape the image before assembly.

        They are baked into the image source, not passed to the
        assembler, so its kwargs do not hold them.
        """
        params = super().get_cache_params()
        params.update(
            {
                "invert": self.invert,
                "auto_levels": self.auto_levels,
                "black_point": self.black_point,
                "white_point": self.white_point,
                "threshold": self.threshold,
                "dither_algorithm": (
                    self.dither_algorithm.value
                    if self.dither_algorithm
                    else None
                ),
            }
        )
        return params

    def to_dict(self) -> dict:
        result = super().to_dict()
        result["scan_angle"] = self.scan_angle
        result["depth_mode"] = self.depth_mode
        result["invert"] = self.invert
        result["auto_levels"] = self.auto_levels
        result["black_point"] = self.black_point
        result["white_point"] = self.white_point
        result["threshold"] = self.threshold
        result["line_interval_mm"] = self.line_interval_mm
        result["sample_interval_mm"] = self.sample_interval_mm
        result["dot_width_correction_mm"] = self.dot_width_correction_mm
        result["min_power_level"] = self.min_power_level
        result["max_power_level"] = self.max_power_level
        result["num_power_levels"] = self.num_power_levels
        result["offset_x_mm"] = self.offset_x_mm
        result["offset_y_mm"] = self.offset_y_mm
        result["scan_mode"] = self.scan_mode
        result["cross_hatch"] = self.cross_hatch
        result["num_depth_levels"] = self.num_depth_levels
        result["z_step_down"] = self.z_step_down
        result["angle_increment"] = self.angle_increment
        result["dither_algorithm"] = (
            self.dither_algorithm.value if self.dither_algorithm else None
        )
        result["bidir_x_offset_mm"] = self.bidir_x_offset_mm
        result["engrave_mode"] = self.engrave_mode
        return result

    @classmethod
    def from_dict(cls, data: dict) -> EngraveStep:
        step = cast("EngraveStep", super().from_dict(data))
        legacy = legacy_producer_params(data)
        # Legacy type names implied a depth mode when none was saved.
        old_type = data.get("opsproducer_dict", {}).get("type")
        if old_type == "Rasterizer" and "depth_mode" not in legacy:
            legacy["depth_mode"] = "CONSTANT_POWER"
            if "direction_degrees" in legacy:
                legacy["scan_angle"] = legacy.pop("direction_degrees")
        elif old_type == "DitherRasterizer":
            legacy["depth_mode"] = "DITHER"
        step.scan_angle = data.get("scan_angle", legacy.get("scan_angle", 0.0))
        step.depth_mode = data.get(
            "depth_mode", legacy.get("depth_mode", "POWER_MODULATION")
        )
        step.invert = data.get("invert", legacy.get("invert", False))
        step.auto_levels = data.get(
            "auto_levels", legacy.get("auto_levels", True)
        )
        step.black_point = data.get(
            "black_point", legacy.get("black_point", 0)
        )
        step.white_point = data.get(
            "white_point", legacy.get("white_point", 255)
        )
        step.threshold = data.get("threshold", legacy.get("threshold", 128))
        step.line_interval_mm = data.get(
            "line_interval_mm", legacy.get("line_interval_mm", None)
        )
        step.sample_interval_mm = data.get(
            "sample_interval_mm", legacy.get("sample_interval_mm", None)
        )
        step.dot_width_correction_mm = data.get(
            "dot_width_correction_mm", None
        )
        step.min_power_level = data.get(
            "min_power_level",
            legacy.get("min_power", data.get("min_power", 0.0)),
        )
        step.max_power_level = data.get(
            "max_power_level",
            legacy.get("max_power", data.get("max_power", 1.0)),
        )
        if step.max_power_level > 1:
            # The oldest files have the machine's highest power there.
            step.max_power_level = 1.0
        if "max_power_level" not in data:
            # Legacy engrave files stored the raster ceiling under the
            # max_power key; don't let it leak into the hardware max slot.
            step.max_power = 1000
        step.num_power_levels = int(
            data.get("num_power_levels", legacy.get("num_power_levels", 25))
        )
        step.offset_x_mm = data.get(
            "offset_x_mm", legacy.get("offset_x_mm", 0.0)
        )
        step.offset_y_mm = data.get(
            "offset_y_mm", legacy.get("offset_y_mm", 0.0)
        )
        scan_mode_str = data.get(
            "scan_mode", legacy.get("scan_mode", "SEGMENTED")
        )
        scan_mode_map = {
            "SEGMENTED": "SEGMENTED",
            "FULL_SWEEP": "FULL_SWEEP",
            "Segmented": "SEGMENTED",
            "FullSweep": "FULL_SWEEP",
        }
        step.scan_mode = scan_mode_map.get(scan_mode_str, "SEGMENTED")
        step.cross_hatch = data.get(
            "cross_hatch", legacy.get("cross_hatch", False)
        )
        step.num_depth_levels = int(
            data.get("num_depth_levels", legacy.get("num_depth_levels", 5))
        )
        step.z_step_down = data.get(
            "z_step_down", legacy.get("z_step_down", 0.0)
        )
        step.angle_increment = data.get(
            "angle_increment", legacy.get("angle_increment", 0.0)
        )
        dither_val = data.get(
            "dither_algorithm", legacy.get("dither_algorithm")
        )
        if dither_val is not None:
            try:
                step.dither_algorithm = DitherAlgorithm(dither_val)
            except ValueError:
                step.dither_algorithm = DitherAlgorithm.FLOYD_STEINBERG
        step.bidir_x_offset_mm = data.get("bidir_x_offset_mm", 0.0)
        engrave_mode = data.get("engrave_mode", "BOTH")
        step.engrave_mode = (
            engrave_mode if engrave_mode in ENGRAVE_MODES else "BOTH"
        )
        return step

    @classmethod
    def _serialized_keys(cls) -> frozenset[str]:
        return super()._serialized_keys() | frozenset(
            {
                "scan_angle",
                "depth_mode",
                "invert",
                "auto_levels",
                "black_point",
                "white_point",
                "threshold",
                "line_interval_mm",
                "sample_interval_mm",
                "dot_width_correction_mm",
                "min_power_level",
                "max_power_level",
                "num_power_levels",
                "offset_x_mm",
                "offset_y_mm",
                "scan_mode",
                "cross_hatch",
                "num_depth_levels",
                "z_step_down",
                "angle_increment",
                "dither_algorithm",
                "bidir_x_offset_mm",
                "engrave_mode",
                "min_power",
                "max_power",
            }
        )

    @classmethod
    def get_default_transformers_dicts(cls) -> tuple[list, list]:
        OverscanTransformer = transformer_registry.get("OverscanTransformer")
        Optimize = transformer_registry.get("Optimize")
        MultiPassTransformer = transformer_registry.get("MultiPassTransformer")
        BidirScanOffsetTransformer = transformer_registry.get(
            "BidirScanOffsetTransformer"
        )
        assert OverscanTransformer is not None
        assert Optimize is not None
        assert MultiPassTransformer is not None
        assert BidirScanOffsetTransformer is not None
        optimize_dict = Optimize().to_dict()
        return [
            OverscanTransformer(
                enabled=True, distance_mm=0, auto=True
            ).to_dict(),
            optimize_dict,
            BidirScanOffsetTransformer(enabled=True).to_dict(),
        ], [
            optimize_dict,
            MultiPassTransformer(passes=1, z_step_down=0.0).to_dict(),
        ]

    @classmethod
    def create(
        cls,
        context: RayforgeContext,
        name: str | None = None,
        **kwargs,
    ) -> EngraveStep:
        machine = context.machine
        assert machine is not None
        default_head = machine.get_default_laser_head()
        if default_head is None:
            raise ValueError("Machine has no laser heads configured.")

        step = cls(name=name)
        per_wp, per_step = cls.get_default_transformers_dicts()

        step.per_workpiece_transformers_dicts = per_wp
        step.per_step_transformers_dicts = per_step
        step.selected_head_uid = default_head.uid
        step.max_cut_speed = machine.max_cut_speed
        step.max_travel_speed = machine.max_travel_speed
        # Operating feed defaults are machine-derived: the machine only
        # exposes its ceiling, so the default is that ceiling, bounded by
        # the operation's typical feed rate (engraving is faster than
        # cutting).
        step.cut_speed = min(machine.max_cut_speed, 18000)
        params = machine.get_pwm_params(default_head)
        if params is not None:
            step.frequency = params.frequency
            step.pulse_width = params.pulse_width

        OverscanTransformer = cast(
            "OverscanTransformerType",
            transformer_registry.get("OverscanTransformer"),
        )
        assert OverscanTransformer is not None
        auto_distance = OverscanTransformer.calculate_auto_distance(
            step.cut_speed, machine.acceleration
        )
        for t in per_wp:
            if t.get("name") == "OverscanTransformer":
                t["distance_mm"] = auto_distance

        return step


def _build_raster_part(
    step: EngraveStep,
    machine: Machine,
    workpiece: WorkPiece,
) -> tuple[Part, np.ndarray | None]:
    """Render and preprocess the workpiece into a :class:`Part`
    carrying a :class:`WholeImageSource`, and return the alpha
    channel separately so the caller can fold it into the
    :class:`RasterSpec`.

    The rendering resolution is clamped to
    :data:`MAX_RASTER_RENDER_PIXELS` to bound memory.  Auto-levels
    are precomputed here (see target-architecture.md B3.3) so all
    slabs see consistent black/white points.
    """
    size = workpiece.size
    if size[0] <= 0 or size[1] <= 0:
        return Part(size_mm=size), None
    if workpiece.all_lines_deleted and _holds_only_lines(workpiece):
        # Its picture still shows them. One white pixel burns nothing;
        # a part without an image would fail the whole job.
        part = Part(size_mm=size, pixels_per_mm=(1 / size[0], 1 / size[1]))
        part.image_source = WholeImageSource(np.full((1, 1), 255, np.uint8))
        return part, None

    spot_x, spot_y = LaserHead.get_spot_size(step.get_selected_laser(machine))
    px_per_mm_x = 1.0 / (step.sample_interval_mm or spot_x / 2.0)
    px_per_mm_y = 1.0 / spot_y

    target_w = max(1, int(size[0] * px_per_mm_x))
    target_h = max(1, int(size[1] * px_per_mm_y))
    num_pixels = target_w * target_h
    if num_pixels > MAX_RASTER_RENDER_PIXELS:
        scale = (MAX_RASTER_RENDER_PIXELS / num_pixels) ** 0.5
        target_w = max(1, int(target_w * scale))
        target_h = max(1, int(target_h * scale))

    # Recompute pixels-per-mm from the actual integer target dimensions so
    # that the rendered image pixels exactly cover the workpiece size.
    # Without this, the int() truncation above leaves the image slightly
    # smaller than size_mm, shrinking the raster by up to one pixel.
    px_per_mm_x = target_w / size[0]
    px_per_mm_y = target_h / size[1]

    surface = workpiece.render_to_pixels(target_w, target_h)
    is_vector = _is_vector_workpiece(workpiece)
    if is_vector:
        # The source render draws lines as hairlines that the scan
        # grid samples into dashes; paint the shapes as real ink.
        if surface is None:
            surface = cairo.ImageSurface(
                cairo.FORMAT_ARGB32, target_w, target_h
            )
        _paint_vector_ink(
            surface,
            cast("Geometry", workpiece.boundaries),
            size,
            (px_per_mm_x, px_per_mm_y),
            step.engrave_mode,
            max(spot_x, spot_y, MIN_ENGRAVE_STROKE_MM),
            getattr(workpiece.source_segment, "path_fills", None),
        )
        surface.flush()
    if surface is None:
        return Part(size_mm=size), None

    depth_mode = DepthMode[step.depth_mode]

    computed_auto_levels = None
    if step.auto_levels and is_vector:
        # Ink is solid black with antialiased edges; stretching the
        # levels would turn the edge coverage into hard steps.
        computed_auto_levels = (0, 255)
    elif step.auto_levels:
        computed_auto_levels = compute_raster_auto_levels(
            workpiece,
            (px_per_mm_x, px_per_mm_y),
            invert=step.invert,
        )

    image, alpha = preprocess_raster_image(
        surface,
        mode=depth_mode,
        invert=step.invert,
        auto_levels=step.auto_levels,
        computed_auto_levels=computed_auto_levels,
        black_point=step.black_point,
        white_point=step.white_point,
        threshold=step.threshold,
        dither_algorithm=step.dither_algorithm,
        laser_spot_x_mm=spot_x,
        pixels_per_mm_x=px_per_mm_x,
    )
    surface.flush()
    if image is None:
        return Part(size_mm=size), None

    part = Part(
        size_mm=size,
        pixels_per_mm=(px_per_mm_x, px_per_mm_y),
    )
    part.image_source = WholeImageSource(image)
    return part, alpha


def _reduce_to_power_levels(
    source: WholeImageSource, levels: int, min_power_level: float
) -> WholeImageSource:
    """Round a gray image to the step's number of power levels.

    raygeo spreads the levels it is given over 0 to 100 % and rounds
    the power to the nearest, which burnt black above the step's power,
    or not at all. Here black is the step's power and white its floor.
    """
    steps = max(1, levels - 1)
    gray = np.arange(256)
    dark = np.rint((255 - gray) / 255 * steps) / steps
    table = np.rint(255 * (1 - dark)).astype(np.uint8)
    if min_power_level > 0:
        # Pure white is off; any other gray gets at least the floor.
        table[:255] = np.minimum(table[:255], 254)
    image = np.frombuffer(cast("bytes", source.read_all()), np.uint8)
    return WholeImageSource(table[image.reshape(source.height, source.width)])


def _crop_to_ink(part: Part, alpha: np.ndarray | None) -> list[CropSpec]:
    """Cuts the rows to the outline drawn tight around all that is burnt,
    one pixel wider so that the rows on its edge are inside. A box would
    stand out past the ink once the picture is turned."""
    source, density = part.image_source, part.pixels_per_mm
    if source is None or density is None:
        return []
    image = np.frombuffer(cast("bytes", source.read_all()), np.uint8)
    ink = image.reshape(source.height, source.width) < 255
    if alpha is not None:
        ink &= alpha > 0
    rows = np.flatnonzero(ink.any(axis=1))
    if not rows.size:
        return []
    left = ink[rows].argmax(axis=1) - 1
    right = ink.shape[1] - ink[rows][:, ::-1].argmax(axis=1) + 1
    corners = np.concatenate(
        [
            np.column_stack([columns, edge])
            for columns in (left, right)
            for edge in (rows - 1, rows + 2)
        ]
    )
    outline = [
        (x / density[0], part.size_mm[1] - y / density[1])
        for x, y in _hull(corners)
    ]
    return [CropSpec(0.0, 0.0, [outline])]


def _hull(points: np.ndarray) -> list[tuple[float, float]]:
    """The convex outline around points."""

    def half(ordered):
        kept = []
        for x, y in ordered:
            while len(kept) > 1:
                (ax, ay), (bx, by) = kept[-2:]
                if (bx - ax) * (y - ay) > (by - ay) * (x - ax):
                    break
                kept.pop()
            kept.append((x, y))
        return kept[:-1]

    ordered = np.unique(points, axis=0).tolist()
    return half(ordered) + half(ordered[::-1])


def _holds_only_lines(workpiece: WorkPiece) -> bool:
    """False for a file with a photo or text of its own, which stays
    to be engraved when its lines are deleted."""
    source = workpiece.source
    vspec = getattr(workpiece.source_segment, "vectorization_spec", None)
    if isinstance(vspec, TraceSpec):
        return False
    if source is not None and PICTURE_LAYERS in source.metadata:
        return not _is_lightburn_picture(workpiece)
    data = workpiece.data or b""
    return not (
        data.startswith(b"%PDF")
        or re.search(rb"<(?:\w+:)?(?:image|text)\b", data)
    )


def _is_vector_workpiece(workpiece: WorkPiece) -> bool:
    """True for shapes drawn from vector geometry. A traced bitmap
    also has boundaries, but its pixels are the content to engrave."""
    boundaries = workpiece.boundaries
    if boundaries is None or boundaries.is_empty():
        return False
    vspec = getattr(workpiece.source_segment, "vectorization_spec", None)
    return not (
        isinstance(vspec, TraceSpec) or _is_lightburn_picture(workpiece)
    )


def _is_lightburn_picture(workpiece: WorkPiece) -> bool:
    """Its boundaries are the box around the picture, not ink."""
    source = workpiece.source
    return source is not None and bool(
        shown_picture_layers(workpiece.source_segment, source.metadata)
    )


def _paint_vector_ink(
    surface: cairo.ImageSurface,
    boundaries: Geometry,
    size_mm: tuple[float, float],
    pixels_per_mm: tuple[float, float],
    engrave_mode: str,
    stroke_width_mm: float,
    path_fills: PathFills | None = None,
) -> None:
    """Paint the workpiece's normalized (0-1, Y-up) boundaries onto
    its raster render in solid black, over what is already there.

    FILL and BOTH fill the closed contours even-odd, so a shape inside
    another is a hole. OUTLINE and BOTH stroke every path, open or
    closed, ``stroke_width_mm`` wide in both axes, antialiased.
    AS_DRAWN paints the source paths as ``path_fills`` says the file
    draws them: each filled path filled on its own, by its own fill
    rule, the rest stroked (the paths without a fill, and the open
    contours of filled ones). Without path fills it is BOTH.

    The image ends at the bounding box, so a stroke lying on it would
    keep only its inner half, which the scan's dot-width trim then
    removes. Strokes are therefore drawn on the shape inset by half
    their width, landing fully inside; fills keep the exact shape.
    """
    width_mm, height_mm = size_mm
    ctx = cairo.Context(surface)
    ctx.set_source_rgba(0, 0, 0, 1)
    # User space is millimetres, Y-down, from here on.
    ctx.scale(*pixels_per_mm)

    def add_path(geometry: Geometry, inset: float = 0.0) -> None:
        # A quarter of the size at most, so a sliver of a shape keeps
        # an invertible, non-flipped scale.
        ix = min(inset, width_mm / 4)
        iy = min(inset, height_mm / 4)
        ctx.save()
        ctx.translate(ix, height_mm - iy)
        ctx.scale(width_mm - 2 * ix, -(height_mm - 2 * iy))
        geometry_to_cairo(geometry, ctx)
        ctx.restore()

    fills, strokes = _ink(boundaries, engrave_mode, path_fills)
    for contours, rule in fills:
        ctx.new_path()
        for contour in contours:
            add_path(contour)
        ctx.set_fill_rule(_FILL_RULES[rule])
        ctx.fill()

    if strokes is not None:
        ctx.new_path()
        add_path(strokes, stroke_width_mm / 2)
        ctx.set_line_width(stroke_width_mm)
        ctx.set_line_cap(cairo.LINE_CAP_ROUND)
        ctx.set_line_join(cairo.LINE_JOIN_ROUND)
        ctx.stroke()


def _ink(
    boundaries: Geometry, engrave_mode: str, path_fills: PathFills | None
) -> tuple[list[tuple[list[Geometry], str]], Geometry | None]:
    """What an Engrave mode inks: the areas it fills, each as its
    contours and fill rule, and what it strokes (None: nothing)."""
    if engrave_mode == "AS_DRAWN":
        paths = paths_of(boundaries, path_fills)
        if paths is not None:
            return _as_drawn(paths)
        engrave_mode = "BOTH"
    fills = []
    if engrave_mode in ("FILL", "BOTH"):
        closed = [c for c in boundaries.split_into_contours() if c.is_closed()]
        fills.append((closed, "evenodd"))
    strokes = boundaries if engrave_mode in ("OUTLINE", "BOTH") else None
    return fills, strokes


def _as_drawn(
    paths: list[tuple[list[Geometry], str | None]],
) -> tuple[list[tuple[list[Geometry], str]], Geometry | None]:
    """AS_DRAWN's ink: each filled path an area of its own; the
    paths without a fill, and the open contours of filled ones, as
    strokes."""
    fills = []
    strokes = Geometry()
    for contours, rule in paths:
        if rule is not None:
            fills.append((contours, rule))
        for contour in contours:
            if rule is None or not contour.is_closed():
                strokes.extend(contour)
    return fills, None if strokes.is_empty() else strokes


MAX_RASTER_RENDER_PIXELS = 16 * 1024 * 1024
