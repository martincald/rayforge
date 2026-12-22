import logging
import shutil
from dataclasses import dataclass, fields
from enum import Enum
from pathlib import Path
from typing import Any

import yaml
from blinker import Signal

from ..machine.models.machine import Machine
from ..shared.units.definitions import get_unit
from ..shared.util import safety_net
from ..shared.util.atomic import atomic_write_yaml, load_yaml_with_backup
from .vectorization_spec import LayerSource

logger = logging.getLogger(__name__)

# How far a guided tour got: skipped (or left with Esc) part way, or
# followed to its last step.
TOUR_SEEN = "seen"
TOUR_COMPLETED = "completed"
# The largest gap between pieces (Auto Layout, import) a setting takes,
# in mm.
MAX_GAP_MM = 20.0


class OpsColorMode(Enum):
    """Enum for ops color source options."""

    LASER = "laser"
    LAYER = "layer"


class StartupBehavior(Enum):
    """Enum for application startup behavior options."""

    NONE = "none"
    LAST_PROJECT = "last_project"
    SPECIFIC_PROJECT = "specific_project"


@dataclass
class CanvasViewState:
    """Persistent view toggle states for the 2D/3D canvases."""

    show_workpieces: bool = True
    show_travel_lines: bool = False
    show_nogo_zones: bool = True
    show_grid: bool = True
    show_tabs: bool = True
    pan_inertia_enabled: bool = True
    haptics_enabled: bool = True
    snapping_enabled: bool = True

    def to_dict(self) -> dict[str, bool]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CanvasViewState":
        valid_keys = {f.name for f in fields(cls)}
        filtered = {k: v for k, v in data.items() if k in valid_keys}
        return cls(**filtered)


class Config:
    def __init__(self):
        self.machine: Machine | None = None
        self.theme: str = "system"
        # Default user preferences for units. Key is quantity, value is
        # unit name.
        self.unit_preferences: dict[str, str] = {
            "length": "mm",
            "speed": "mm/s",
            "acceleration": "mm/s²",
        }
        # Startup behavior: "none", "last_project", or "specific_project"
        self.startup_behavior: str = StartupBehavior.NONE.value
        # Path to the specific project to open on startup (when
        # startup_behavior is SPECIFIC_PROJECT)
        self.startup_project_path: Path | None = None
        # Track the last opened project path
        self.last_opened_project: Path | None = None
        # UI visibility states
        self.bottom_panel: dict[str, Any] | None = None
        self.right_panel_visible: bool = True
        # Main window size, maximized state and position, per monitor
        # key (see ui_gtk.window_geometry.monitor_key).
        self.window_geometry: dict[str, dict[str, Any]] = {}
        self.canvas_view: CanvasViewState = CanvasViewState()
        self.auto_pipeline: bool = True
        # Start asks whether to run from here or from where the last
        # job started.
        self.crawford_mode: bool = False
        # The first-run guide shows until it is closed once. A config
        # file from before the guide has no key, so it shows once there
        # too.
        self.getting_started_seen: bool = False
        # Each guided tour that has ended, by tour id: TOUR_SEEN or
        # TOUR_COMPLETED. A tour with no entry has never ended.
        self.tours: dict[str, str] = {}
        self.ops_color_mode: OpsColorMode = OpsColorMode.LASER
        # The gap Auto Layout keeps between pieces, in mm; 0 packs them
        # flush, so shared edges are cut once.
        self.layout_gap_mm: float = 0.0
        # The gap kept around an imported piece, in mm.
        self.import_gap_mm: float = 1.0
        # The Layer Source last picked in the import dialog; None until
        # one is picked.
        self.import_layer_source: LayerSource | None = None
        # Cache budget for the raygeo pipeline (default 2 GiB)
        self.cache_budget_bytes: int = 2 * 1024 * 1024 * 1024
        # Language preference: None = system default, or a code like "de"
        self.language: str | None = None
        self.changed = Signal()

    def set_machine(self, machine: Machine | None):
        if self.machine == machine:
            return
        if self.machine:
            self.machine.changed.disconnect(self.changed.send)
        self.machine = machine
        self.changed.send(self)
        if self.machine:
            self.machine.changed.connect(self.changed.send)

    def set_theme(self, theme: str):
        """Sets the application theme preference."""
        if self.theme == theme:
            return
        self.theme = theme
        self.changed.send(self)

    def set_unit_preference(self, quantity: str, unit_name: str):
        """Sets the user's preferred display unit for a quantity."""
        if self.unit_preferences.get(quantity) == unit_name:
            return
        self.unit_preferences[quantity] = unit_name
        self.changed.send(self)

    def set_startup_behavior(self, behavior: StartupBehavior):
        """Sets the startup behavior preference."""
        behavior_value = behavior.value
        if self.startup_behavior == behavior_value:
            return
        self.startup_behavior = behavior_value
        self.changed.send(self)

    def set_startup_project_path(self, path: Path | None):
        """Sets the specific project path to open on startup."""
        if self.startup_project_path == path:
            return
        self.startup_project_path = path
        self.changed.send(self)

    def set_last_opened_project(self, path: Path | None):
        """Sets the last opened project path."""
        if self.last_opened_project == path:
            return
        self.last_opened_project = path
        self.changed.send(self)

    def set_bottom_panel(self, data: dict[str, Any] | None):
        if self.bottom_panel == data:
            return
        self.bottom_panel = data
        self.changed.send(self)

    def set_right_panel_visible(self, visible: bool):
        """Sets the right panel visibility state."""
        if self.right_panel_visible == visible:
            return
        self.right_panel_visible = visible
        self.changed.send(self)

    def set_window_geometry(self, monitor: str, state: dict[str, Any]):
        """Remembers the main window's geometry on one monitor."""
        merged = {**self.window_geometry.get(monitor, {}), **state}
        if self.window_geometry.get(monitor) == merged:
            return
        self.window_geometry = {**self.window_geometry, monitor: merged}
        self.changed.send(self)

    def set_layout_gap_mm(self, gap: float):
        """Sets the Auto Layout gap, limited to [0, MAX_GAP_MM]."""
        gap = min(max(gap, 0.0), MAX_GAP_MM)
        if self.layout_gap_mm == gap:
            return
        self.layout_gap_mm = gap
        self.changed.send(self)

    def set_import_gap_mm(self, gap: float):
        """Sets the gap kept at import, limited to [0, MAX_GAP_MM]."""
        gap = min(max(gap, 0.0), MAX_GAP_MM)
        if self.import_gap_mm == gap:
            return
        self.import_gap_mm = gap
        self.changed.send(self)

    def set_import_layer_source(self, source: LayerSource):
        """Remembers the Layer Source picked in the import dialog."""
        if self.import_layer_source == source:
            return
        self.import_layer_source = source
        self.changed.send(self)

    def set_cache_budget_bytes(self, budget: int):
        """Sets the pipeline cache budget in bytes."""
        if self.cache_budget_bytes == budget:
            return
        self.cache_budget_bytes = budget
        self.changed.send(self)

    def set_auto_pipeline(self, enabled: bool):
        """Sets whether the pipeline recalculates automatically."""
        if self.auto_pipeline == enabled:
            return
        self.auto_pipeline = enabled
        self.changed.send(self)

    def set_crawford_mode(self, enabled: bool):
        """Sets whether Start asks where to start the job from."""
        if self.crawford_mode == enabled:
            return
        self.crawford_mode = enabled
        self.changed.send(self)

    def set_getting_started_seen(self, seen: bool):
        """Sets whether the first-run guide has been closed."""
        if self.getting_started_seen == seen:
            return
        self.getting_started_seen = seen
        self.changed.send(self)

    def mark_tour(self, tour_id: str, state: str):
        """
        Records how a guided tour ended, TOUR_SEEN or TOUR_COMPLETED.

        A tour once completed stays completed: skipping it on a later
        run does not take that back.
        """
        if self.tours.get(tour_id) in (state, TOUR_COMPLETED):
            return
        self.tours = {**self.tours, tour_id: state}
        self.changed.send(self)

    def set_ops_color_mode(self, mode: OpsColorMode):
        """Sets the ops color mode."""
        if self.ops_color_mode == mode:
            return
        self.ops_color_mode = mode
        self.changed.send(self)

    def set_language(self, language: str | None):
        """Sets the UI language preference.

        Args:
            language: Language code (e.g. "de") or None for system default.
        """
        if self.language == language:
            return
        self.language = language
        self.changed.send(self)

    def to_dict(self) -> dict[str, Any]:
        return {
            "machine": self.machine.id if self.machine else None,
            "theme": self.theme,
            "unit_preferences": self.unit_preferences,
            "startup_behavior": self.startup_behavior,
            "startup_project_path": (
                str(self.startup_project_path)
                if self.startup_project_path
                else None
            ),
            "last_opened_project": (
                str(self.last_opened_project)
                if self.last_opened_project
                else None
            ),
            "bottom_panel": self.bottom_panel,
            "right_panel_visible": self.right_panel_visible,
            "window_geometry": self.window_geometry,
            "canvas_view": self.canvas_view.to_dict(),
            "auto_pipeline": self.auto_pipeline,
            "crawford_mode": self.crawford_mode,
            "getting_started_seen": self.getting_started_seen,
            "tours": dict(self.tours),
            "ops_color_mode": self.ops_color_mode.value,
            "layout_gap_mm": self.layout_gap_mm,
            "import_gap_mm": self.import_gap_mm,
            "import_layer_source": (
                self.import_layer_source.value
                if self.import_layer_source
                else None
            ),
            "cache_budget_bytes": self.cache_budget_bytes,
            "language": self.language,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], get_machine_by_id) -> "Config":
        config = cls()
        config.theme = data.get("theme", "system")

        # Load unit preferences, falling back to defaults for safety
        default_prefs = {
            "length": "mm",
            "speed": "mm/s",
            "acceleration": "mm/s²",
        }
        loaded_prefs = data.get("unit_preferences", default_prefs)
        # Ensure all default keys are present
        merged = dict(default_prefs)
        merged.update(loaded_prefs)
        # A preference naming a unit the UI no longer offers (e.g. the
        # mm/min speed base) falls back to that quantity's default.
        for quantity, unit_name in list(merged.items()):
            unit = get_unit(unit_name)
            if unit is None or not unit.selectable:
                merged[quantity] = default_prefs.get(quantity, unit_name)
        config.unit_preferences = merged

        # Load startup behavior
        default_behavior = StartupBehavior.NONE.value
        startup_behavior = data.get("startup_behavior", default_behavior)
        try:
            StartupBehavior(startup_behavior)
            config.startup_behavior = startup_behavior
        except ValueError:
            logger.warning(
                f"Invalid startup behavior in config: {startup_behavior}. "
                f"Using default: {default_behavior}"
            )
            config.startup_behavior = default_behavior

        # Load startup project path
        startup_project_path_str = data.get("startup_project_path")
        if startup_project_path_str:
            config.startup_project_path = Path(startup_project_path_str)

        # Load last opened project path
        last_opened_project_str = data.get("last_opened_project")
        if last_opened_project_str:
            config.last_opened_project = Path(last_opened_project_str)

        # Load UI visibility states
        config.bottom_panel = data.get("bottom_panel", None)
        config.right_panel_visible = data.get("right_panel_visible", True)
        window_geometry = data.get("window_geometry")
        if isinstance(window_geometry, dict):
            config.window_geometry = {
                key: dict(state)
                for key, state in window_geometry.items()
                if isinstance(state, dict)
            }
        config.canvas_view = CanvasViewState.from_dict(
            data.get("canvas_view", {})
        )
        config.auto_pipeline = data.get("auto_pipeline", True)
        config.crawford_mode = data.get("crawford_mode", False)
        config.getting_started_seen = data.get("getting_started_seen", False)
        tours = data.get("tours")
        if isinstance(tours, dict):
            config.tours = {
                str(tour_id): state
                for tour_id, state in tours.items()
                if state in (TOUR_SEEN, TOUR_COMPLETED)
            }

        ops_color_mode_str = data.get(
            "ops_color_mode", OpsColorMode.LASER.value
        )
        try:
            config.ops_color_mode = OpsColorMode(ops_color_mode_str)
        except ValueError:
            config.ops_color_mode = OpsColorMode.LASER

        config.layout_gap_mm = data.get("layout_gap_mm", 0.0)
        config.import_gap_mm = data.get("import_gap_mm", 1.0)
        try:
            config.import_layer_source = LayerSource(
                data.get("import_layer_source")
            )
        except ValueError:
            config.import_layer_source = None

        # Load cache budget
        config.cache_budget_bytes = data.get(
            "cache_budget_bytes", 2 * 1024 * 1024 * 1024
        )

        # Load language preference (None = system default)
        config.language = data.get("language", None)

        # Get the machine by ID. add fallbacks in case the machines
        # no longer exist.
        machine_id = data.get("machine")
        machine = None
        if machine_id is not None:
            machine = get_machine_by_id(machine_id)
            if machine is None:
                msg = f"config references unknown machine {machine_id}"
                logger.error(msg)
        if machine:
            config.set_machine(machine)

        return config


class ConfigManager:
    def __init__(self, filepath: Path, machine_mgr):
        self.filepath = filepath
        self.machine_mgr = machine_mgr
        self.config: Config = Config()

        # Load first, which may trigger 'changed' signals if defaults are set
        self.load()
        # Connect the auto-save handler *after* loading is complete.
        self.config.changed.connect(self._on_config_changed)
        # Listen to machine removal to update config if needed
        self.machine_mgr.machine_removed.connect(self._on_machine_removed)

    def _on_config_changed(self, sender, **kwargs):
        try:
            self.save()
        except OSError as e:
            safety_net.settings_not_saved(e)

    def _on_machine_removed(self, sender, machine_id):
        """Handle machine removal by clearing config reference if needed."""
        if self.config.machine and self.config.machine.id == machine_id:
            msg = f"Current machine {machine_id} removed, clearing config"
            logger.info(msg)
            # Clear the machine reference
            self.config.set_machine(None)
            # Pick the min-by-id machine that has a driver, if any
            new_machine = self.machine_mgr.pick_auto_machine()
            self.config.set_machine(new_machine)
            if new_machine is not None:
                logger.info(f"Selected new machine {new_machine.id}")

    def save(self):
        if not self.config:
            return
        self.filepath.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_yaml(self.filepath, self.config.to_dict())

    def load(self) -> "Config":
        if not self.filepath.exists():
            logger.info("Config file does not exist, creating default config.")
            self.config = Config()
            return self.config

        try:
            data, _ = load_yaml_with_backup(self.filepath)
            if data and not isinstance(data, dict):
                raise TypeError(
                    f"expected a mapping, found {type(data).__name__}"
                )
            if not data:
                logger.info("Config file is empty, creating default config.")
                self.config = Config()
            else:
                machine_id = data.get("machine")
                logger.info(f"Loading config with machine_id: {machine_id}")
                self.config = Config.from_dict(
                    data, self.machine_mgr.get_machine_by_id
                )
                if self.config.machine:
                    logger.info(
                        f"Config loaded with machine: "
                        f"{self.config.machine.id} "
                        f"({self.config.machine.name})"
                    )
                else:
                    logger.info("Config loaded but no machine set.")
        except (
            OSError,
            ValueError,  # includes UnicodeDecodeError
            TypeError,
            KeyError,
            AttributeError,
            yaml.YAMLError,
        ) as e:
            logger.error(
                f"Failed to load config file: {e}. Creating a default config."
            )
            self._keep_damaged_file()
            self.config = Config()

        return self.config

    def _keep_damaged_file(self) -> None:
        """Copy the unreadable file aside, before a save replaces it."""
        try:
            shutil.copy2(
                self.filepath,
                self.filepath.with_name(self.filepath.name + ".corrupt"),
            )
        except OSError:
            logger.debug("Could not keep the damaged config", exc_info=True)
