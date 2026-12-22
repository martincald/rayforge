# flake8: noqa: E402
import argparse
import gettext
import locale
import logging
import mimetypes
import os
import sys
import traceback
import warnings
from gettext import gettext as _
from pathlib import Path
from typing import cast

# Parse --config early before any rayforge imports, as they may
# import config.py which computes CONFIG_DIR at module load time
for i, arg in enumerate(sys.argv):
    if arg == "--config" and i + 1 < len(sys.argv):
        os.environ["RAYFORGE_CONFIG_DIR"] = sys.argv[i + 1]
        break

from swiftcut import splash
from swiftcut.config import LOG_DIR
from swiftcut.logging_setup import setup_logging

# ===================================================================
# SECTION 1: SAFE, MODULE-LEVEL SETUP
# This code will run for the main app AND all subprocesses.
# ===================================================================

logger = logging.getLogger(__name__)
_unhandled_exception = False


# Suppress NumPy longdouble UserWarning when run under mingw on Windows
warnings.filterwarnings(
    "ignore",
    message="Signature.*for <class 'numpy.longdouble'> does not"
    " match any known type",
)

# Gettext MUST be initialized before importing app modules.
if hasattr(sys, "_MEIPASS"):
    # In a PyInstaller bundle, the project root is in a temporary
    # directory stored in sys._MEIPASS.
    base_dir = Path(sys._MEIPASS)  # type: ignore
else:
    base_dir = Path(__file__).parent.parent

# Set the locale from environment so Python's locale module (e.g.
# locale.format_string) respects LC_NUMERIC for decimal separators.
try:
    locale.setlocale(locale.LC_ALL, "")
except locale.Error:
    pass


# Read the language preference from the config file before initializing
# gettext. This avoids importing the full Config class (which would
# create circular dependencies at this early stage). None or missing
# means "use the system default language".
def _read_language_from_config() -> str | None:
    import yaml

    from swiftcut.config import CONFIG_FILE

    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, yaml.YAMLError) as e:
        # ValueError covers UnicodeDecodeError: a damaged config.yaml
        # must not stop the app from starting.
        logger.warning(f"Could not read language from config: {e}")
        return None
    if isinstance(data, dict) and isinstance(data.get("language"), str):
        return data["language"] or None
    return None


_configured_language = _read_language_from_config()
if _configured_language:
    os.environ["LANGUAGE"] = _configured_language

# Configure gettext with the locale directory
locale_dir = base_dir / "swiftcut" / "locale"
gettext.bindtextdomain("rayforge", str(locale_dir))
gettext.textdomain("rayforge")

# --------------------------------------------------------
# GObject Introspection Repository (gi)
# --------------------------------------------------------
# When running in a PyInstaller bundle, we need to set the GI_TYPELIB_PATH
# environment variable to point to the bundled typelib files.
if hasattr(sys, "_MEIPASS"):
    if sys.platform == "darwin":
        # macOS PyInstaller bundles use a Frameworks directory structure
        # that requires specific environment variables for dynamic linking
        # and GObject Introspection to work correctly.
        frameworks_dir = Path(sys._MEIPASS).parent / "Frameworks"
        bundled_typelibs = frameworks_dir / "gi_typelibs"
        bundled_gio_modules = frameworks_dir / "gio_modules"
        lib_path = str(frameworks_dir)
        # DYLD_LIBRARY_PATH: Directories for dynamic linker to search
        existing_dyld = os.environ.get("DYLD_LIBRARY_PATH")
        os.environ["DYLD_LIBRARY_PATH"] = (
            lib_path if not existing_dyld else f"{lib_path}:{existing_dyld}"
        )
        # DYLD_FALLBACK_LIBRARY_PATH: Fallback if DYLD_LIBRARY_PATH fails
        os.environ.setdefault("DYLD_FALLBACK_LIBRARY_PATH", lib_path)
        # GI_TYPELIB_PATH: Path to GObject Introspection typelib files
        seen = set()
        candidates = []
        for path in [bundled_typelibs]:
            if path.exists():
                resolved = str(path.resolve())
                if resolved not in seen:
                    seen.add(resolved)
                    candidates.append(resolved)
        if candidates:
            os.environ["GI_TYPELIB_PATH"] = ":".join(candidates)
            logger.info(f"GI_TYPELIB_PATH is {os.environ['GI_TYPELIB_PATH']}")
        else:
            logger.warning("No GI typelibs found for bundled build.")
        # GIO_EXTRA_MODULES: Path to additional GIO modules
        if bundled_gio_modules.exists():
            os.environ.setdefault(
                "GIO_EXTRA_MODULES", str(bundled_gio_modules)
            )
    else:
        # Non-macOS platforms use the standard gi/repository structure
        typelib_path = base_dir / "gi" / "repository"
        logger.info(f"GI_TYPELIB_PATH is {typelib_path}")
        os.environ["GI_TYPELIB_PATH"] = str(typelib_path)
        files = [p.name for p in typelib_path.iterdir()]
        logger.info(f"Files in typelib path: {files}")

        # On Windows, subprocesses need explicit DLL search path.
        # This must be at module level to run during worker import.
        if sys.platform == "win32":
            logger.info(
                f"Windows build detected. Adding '{base_dir}' "
                "to DLL search path."
            )
            try:
                os.add_dll_directory(str(base_dir))
            except OSError:
                pass


def _show_error_dialog(title, message):
    """
    Shows a native Windows message box. Best effort: it must never raise,
    because its only caller is the excepthook.

    Deliberately not GTK-based: main() installs sys.excepthook before
    `import gi`, so this can be reached with GTK never imported (a missing
    typelib or a bad DLL path in a bundle), and it can be reached off the
    main thread, where touching GTK is illegal.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes

        # MB_OK | MB_ICONERROR | MB_SETFOREGROUND
        ctypes.windll.user32.MessageBoxW(
            None, message, title, 0x0 | 0x10 | 0x10000
        )
    except Exception:
        pass


def _close_splash():
    """
    Closes the splash: swiftcut.splash on macOS, otherwise the PyInstaller
    splash screen, if this is a bundle that has one.

    Also stops worker subprocesses from raising a splash of their own: they
    re-execute this same executable via multiprocessing 'spawn', so their
    bootloader would start a second splash. The variable is read by the
    bootloader only, so it has to be set here, in the parent, for the
    children to inherit it.
    """
    os.environ["PYINSTALLER_SUPPRESS_SPLASH_SCREEN"] = "1"
    splash.close()
    # PyInstaller has no splash screen on macOS, and importing
    # pyi_splash in a bundle without one logs a traceback.
    if sys.platform == "darwin":
        return
    try:
        import pyi_splash

        pyi_splash.close()
    except Exception:
        pass


def handle_exception(exc_type, exc_value, exc_traceback):
    """
    Catches unhandled exceptions, logs them, and shows a user-friendly dialog.
    This is crucial for --noconsole builds.
    """
    global _unhandled_exception

    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return

    _unhandled_exception = True

    # Log first, so the session log is written even if the dialog fails.
    logger.error(
        "Unhandled exception", exc_info=(exc_type, exc_value, exc_traceback)
    )
    # A splash left up would hide that startup failed.
    splash.close()

    from swiftcut.shared.util import safety_net

    if safety_net.is_active():
        # Past startup: a callback failed, the app carries on. Tell the
        # user once, calmly, and keep the log open (logging.shutdown()
        # below would close the session log for good).
        safety_net.notify_user()
        for handler in logging.getLogger().handlers:
            handler.flush()
        return

    # Format rather than print: in a windowed launch sys.stderr can be None,
    # and traceback.print_exception then writes the traceback nowhere.
    text = "".join(
        traceback.format_exception(exc_type, exc_value, exc_traceback)
    )
    if sys.stderr is not None:
        sys.stderr.write(text)

    _show_error_dialog(
        "SwiftCut - Unexpected Error",
        f"SwiftCut hit an unexpected error and must close.\n\n"
        f"{exc_type.__name__}: {exc_value}\n\n"
        f"Details were written to:\n{LOG_DIR}",
    )
    logging.shutdown()


def main():
    # ===================================================================
    # SECTION 2: MAIN APPLICATION ENTRY POINT
    # This function contains all logic that should ONLY run in the
    # main process.
    # ===================================================================

    global _unhandled_exception

    _unhandled_exception = False

    # Set the global exception handler.
    sys.excepthook = handle_exception
    from swiftcut.shared.util import safety_net

    safety_net.install()

    # A document with thousands of shapes is hundreds of thousands of
    # live objects; the default thresholds collect them over and over.
    from swiftcut.shared.util.gc_tuning import tune_gc

    tune_gc()

    # Before raygeo loads: its allocator reads these once.
    from swiftcut.shared.util.memory import configure_allocators

    configure_allocators()

    # The macOS splash goes up before the heavy imports below; the main
    # window's map handler takes it down again. In the bundle the first
    # runtime hook has already spawned it, and this spawns nothing.
    if not {"-h", "--help", "--version"} & set(sys.argv[1:]):
        splash.spawn(base_dir / "swiftcut_splash.png")

    # Libraries only an image or a PDF needs load when one is handled,
    # not before the window is up.
    from swiftcut.shared.util.lazy_import import defer_startup_imports

    defer_startup_imports()

    # GL is GTK's macOS default and measured fastest on an M1; pinned
    # so a GTK update cannot move the canvas to a slower renderer
    # (docs/PERF_AUDIT_M1.md). GSK_RENDERER set by the user still wins.
    if sys.platform == "darwin":
        os.environ.setdefault("GSK_RENDERER", "opengl")

    # We need Adw for the class definition, so this one import is okay here.
    import gi

    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio, GLib, Gtk

    # SWIFTCUT_DEBUG_THREADS=1: report widgets used off the main thread.
    from swiftcut.shared.util import thread_guard

    thread_guard.install()

    if os.environ.get("SNAP"):
        settings = Gtk.Settings.get_default()
        if settings:
            settings.set_property("gtk-icon-theme-name", "Adwaita")

    from swiftcut.context import get_context

    class App(Adw.Application):
        def __init__(self, args):
            super().__init__(application_id="org.ilab.SwiftCut")
            from swiftcut.ui_gtk.shared.keyboard import PRIMARY_ACCEL

            self.args = args
            self.win = None
            self._restart_requested = False
            self.recovery = None
            self.autosaver = None
            self._recovery_candidate = None
            self._register_app_actions()
            self.set_accels_for_action("app.quit", [f"{PRIMARY_ACCEL}q"])
            self.set_accels_for_action(
                "app.preferences", [f"{PRIMARY_ACCEL}comma"]
            )

        def _install_safety_net(self):
            """
            From here on an unexpected error in a callback, a thread or
            a task is logged and shown once as a toast on the window.
            """
            from swiftcut.shared.tasker import task_mgr
            from swiftcut.shared.util import safety_net
            from swiftcut.ui_gtk.shared.toast import show_toast

            win = self.win
            safety_net.set_notifier(
                lambda text: show_toast(win.toast_overlay, text)
            )
            task_mgr.loop.set_exception_handler(safety_net.asyncio_handler)

        def _register_app_actions(self):
            action_specs = (
                ("about", self._on_app_about),
                ("preferences", self._on_app_preferences),
                ("quit", self._on_app_quit),
            )
            for name, callback in action_specs:
                action = Gio.SimpleAction.new(name, None)
                action.connect("activate", callback)
                self.add_action(action)

        def _get_main_window(self):
            from swiftcut.ui_gtk.mainwindow import MainWindow

            window = self.get_active_window()
            if isinstance(window, MainWindow):
                return window
            if isinstance(self.win, MainWindow):
                return self.win
            return None

        def request_restart(self):
            """Mark the app for restart and initiate shutdown.

            Closes the main window, which triggers the unsaved-changes
            dialog if needed. After the main loop exits, the process
            is re-executed with the same arguments so the new language
            takes effect.
            """
            self._restart_requested = True
            if self.win is not None:
                self.win.close()
            else:
                GLib.idle_add(self.quit)

        def _on_app_about(self, action, param):
            window = self._get_main_window()
            if window is None:
                return
            window.show_about_dialog(None, None)

        def _on_app_preferences(self, action, param):
            window = self._get_main_window()
            if window is None:
                return
            window.show_settings(None, None)

        def _on_app_quit(self, action, param):
            logger.debug("_on_app_quit called.")
            window = self._get_main_window()
            if window is None:
                self.quit()
                return
            window.on_quit_action(None, None)

        def do_shutdown(self):
            logger.info("App.do_shutdown called.")
            Adw.Application.do_shutdown(self)
            logger.info("App.do_shutdown completed. Calling self.quit().")
            self.quit()

        def do_activate(self):
            if self.win is not None:
                self.win.present()
                return

            # Import the window here to avoid module-level side-effects
            from swiftcut.ui_gtk.mainwindow import MainWindow

            self.win = MainWindow(application=self)
            self._install_safety_net()
            # Scripted runs (benches, the monkey) neither snapshot nor
            # offer a restore, as they skip the guide.
            if not (self.args.uiscript or self.args.exit):
                self._start_recovery()

            # Short of memory, the render caches give way.
            from swiftcut.shared.util.memory_pressure import pressure

            pressure.start()

            # Take the splash down once the window is actually on screen.
            self.win.connect("map", self._on_window_mapped)

            # Don't load files until the window is fully mapped and
            # allocated on screen. The 'map' signal guarantees this.
            if self.args.filenames:
                # We connect a one-shot handler to the 'map' event.
                self.win.connect("map", self._load_initial_files)
            else:
                # No files specified on command line, check config for
                # startup behavior
                self.win.connect("map", self._load_startup_files)

            if self.args.uiscript:
                self.win.connect("map", self._run_uiscript)

            # After the startup files: a restore replaces what they opened.
            if self._recovery_candidate is not None:
                self.win.connect("map", self._on_window_mapped_recovery)

            # After the startup files, so the guide opens over them.
            self.win.connect("map", self._on_window_mapped_guide)

            self.win.present()

            # Now that the UI is active, trigger the initial machine
            # connections.
            context = get_context()
            if context.machine_mgr:
                context.machine_mgr.initialize_connections()

            self._ensure_firewall_rule()

        def _ensure_firewall_rule(self):
            """
            Best-effort: add the Ruida response port's inbound UDP
            firewall rule, off the UI thread so this never delays
            first paint. Does nothing (and never prompts for
            elevation) if the process is not already elevated -- see
            swiftcut.machine.transport.firewall.
            """
            from swiftcut.machine.driver.ruida.ruida_driver import (
                RuidaDriver,
            )
            from swiftcut.machine.transport.firewall import (
                ensure_udp_inbound_rule,
            )
            from swiftcut.shared.tasker import task_mgr

            async def _run(ctx):
                await task_mgr.run_in_executor(
                    ensure_udp_inbound_rule, RuidaDriver.RESPONSE_PORT
                )

            task_mgr.add_coroutine(_run)

        def _on_window_mapped(self, widget):
            """Runs once, when the main window is first mapped on screen."""
            widget.disconnect_by_func(self._on_window_mapped)
            _close_splash()
            # A second on, once the first frames are out: what startup
            # deferred loads before the user opens a file.
            GLib.timeout_add_seconds(1, self._warm_up)

        def _warm_up(self):
            from swiftcut.warm_up import warm_up_in_background

            warm_up_in_background()
            return GLib.SOURCE_REMOVE

        def _start_recovery(self):
            """
            Crash recovery: this session's snapshots of unsaved work, and
            the claim on the snapshot of a session that did not close
            normally, offered once the window is up. Never stops startup.
            """
            from swiftcut.doceditor import recovery

            assert self.win is not None
            try:
                store = recovery.RecoveryStore(recovery.recovery_dir())
            except OSError as e:
                logger.warning(f"Crash recovery is off: {e}")
                return
            self.recovery = store
            # The capture's slices at idle priority, after redraws.
            self.autosaver = recovery.Autosaver(
                self.win.doc_editor, store, schedule=GLib.idle_add
            )
            GLib.timeout_add_seconds(recovery.TICK_S, self._recovery_tick)
            try:
                self._recovery_candidate = store.claim_orphan()
            except OSError as e:
                logger.warning(f"Could not look for unsaved work: {e}")

        def _recovery_tick(self):
            if self.autosaver is None:
                return GLib.SOURCE_REMOVE
            self.autosaver.tick()
            return GLib.SOURCE_CONTINUE

        def _on_window_mapped_recovery(self, widget):
            widget.disconnect_by_func(self._on_window_mapped_recovery)
            GLib.idle_add(self._offer_recovery)

        def _offer_recovery(self):
            from swiftcut.ui_gtk.recovery_offer import offer_recovery

            candidate, self._recovery_candidate = (
                self._recovery_candidate,
                None,
            )
            assert self.win is not None
            if candidate is not None and self.recovery is not None:
                offer_recovery(self.win, self.recovery, candidate)
            return GLib.SOURCE_REMOVE

        def finish_recovery(self):
            """A clean exit: this session's recovery files go."""
            if self.recovery is None:
                return
            autosaver, self.autosaver = self.autosaver, None
            try:
                if autosaver is not None:
                    autosaver.stop()
                self.recovery.finish()
            except OSError as e:
                logger.warning(f"Could not remove the recovery files: {e}")

        def _on_window_mapped_guide(self, widget):
            """Opens the first-run guide once the window is up."""
            widget.disconnect_by_func(self._on_window_mapped_guide)
            scripted = bool(self.args.uiscript or self.args.exit)
            GLib.idle_add(widget.maybe_show_getting_started, scripted)

        def _load_initial_files(self, widget):
            """
            Loads files passed via the command line. This is called from the
            'map' signal handler to ensure the main window is fully
            initialized.
            Command line files always override the startup behavior setting.
            """
            # These imports must be inside the method.
            from swiftcut.core.vectorization_spec import (
                PassthroughSpec,
                TraceSpec,
            )
            from swiftcut.image import ImporterFeature

            assert self.win is not None
            editor = self.win.doc_editor

            # self.args.filenames will be a list of paths
            for filename in self.args.filenames:
                file_path = Path(filename)

                if file_path.suffix.lower() == ".ryp":
                    self.win.load_project(file_path)
                    continue

                mime_type, __ = mimetypes.guess_type(file_path)

                importer_cls, features = editor.file.get_importer_info(
                    file_path, mime_type
                )
                if not importer_cls:
                    logger.warning(
                        f"No importer found for '{file_path.name}'. Skipping."
                    )

                    editor.notification_requested.send(
                        self,
                        message=_(
                            "Cannot open '{file}'. The required addon "
                            "may be disabled."
                        ).format(file=file_path.name),
                    )
                    continue

                vectorization_spec = None
                if self.args.trace:
                    if ImporterFeature.BITMAP_TRACING not in features:
                        logger.error(
                            f"Error: The importer for '{file_path.name}' does "
                            "not support tracing."
                        )
                        sys.exit(1)
                    vectorization_spec = TraceSpec()
                elif self.args.vector:
                    if ImporterFeature.DIRECT_VECTOR not in features:
                        logger.warning(
                            f"Warning: The importer for '{file_path.name}' "
                            "may not support direct vector import."
                        )
                    vectorization_spec = PassthroughSpec()

                # If no flag is passed, vectorization_spec remains None,
                # allowing the importer to use its smart default.
                editor.file.load_file_from_path(
                    filename=file_path,
                    mime_type=mime_type,
                    vectorization_spec=vectorization_spec,
                )

            if self.args.exit and not self.args.uiscript:
                self._setup_exit_watch()

            return GLib.SOURCE_REMOVE

        def _setup_exit_watch(self):
            """
            Arms the --exit watcher so the app quits once the editor
            settles. Deferred until after the uiscript has started so the
            script gets a chance to kick off the pipeline.
            """
            get_context().exit_after_settle = True
            assert self.win is not None
            self.win.doc_editor.document_settled.connect(
                self._on_document_settled_exit
            )

        def _on_document_settled_exit(self, sender):
            ctx = get_context()
            if ctx.exit_pending:
                return
            ctx.exit_pending = True
            assert self.win is not None
            if self.win.doc_editor.is_processing:
                ctx.exit_pending = False
                return
            logger.info("Document settled, exiting due to --exit flag.")
            self.quit()

        def quit_idle(self):
            """Thread-safe quit for use from background threads."""
            GLib.idle_add(self.quit)

        def _run_uiscript(self, widget):
            """Schedule UI script execution after window is mapped."""
            from swiftcut.uiscript import run_script

            run_script(Path(self.args.uiscript), self, self.win)

            if self.args.exit:
                self._setup_exit_watch()

            return GLib.SOURCE_REMOVE

        def _load_startup_files(self, widget):
            """
            Loads files based on the startup behavior setting when no files
            are specified on the command line.
            """
            from swiftcut.core.config import StartupBehavior

            assert self.win is not None
            context = get_context()
            config = context.config

            startup_behavior = config.startup_behavior
            project_path = None

            if startup_behavior == StartupBehavior.LAST_PROJECT.value:
                project_path = config.last_opened_project
            elif startup_behavior == StartupBehavior.SPECIFIC_PROJECT.value:
                project_path = config.startup_project_path

            if project_path and project_path.exists():
                if project_path.suffix.lower() == ".ryp":
                    logger.info(f"Loading startup project from {project_path}")
                    self.win.load_project(project_path)
                else:
                    logger.warning(
                        f"Startup project path {project_path} "
                        "is not a .ryp file"
                    )
            elif project_path:
                logger.warning(
                    f"Startup project path {project_path} does not exist"
                )

            if self.args.exit and not self.args.uiscript:
                self._setup_exit_watch()

            return GLib.SOURCE_REMOVE

    # Import version for the --version flag.
    from swiftcut import __version__, const

    parser = argparse.ArgumentParser(
        description=_("A GCode generator for laser cutters.")
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    parser.add_argument(
        "filenames",
        help=_("Paths to one or more input SVG or image files."),
        nargs="*",
    )

    # Create a mutually exclusive group for import mode flags
    import_mode_group = parser.add_mutually_exclusive_group()
    import_mode_group.add_argument(
        "--vector",
        action="store_true",
        help=_(
            "Force import as direct vectors. This is the default for "
            "supported files."
        ),
    )
    import_mode_group.add_argument(
        "--trace",
        action="store_true",
        help=_(
            "Force import by tracing the file's bitmap representation. "
            "Aborts if not supported."
        ),
    )

    parser.add_argument(
        "--loglevel",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        help=_("Set the logging level (default: INFO)"),
    )

    parser.add_argument(
        "--exit",
        action="store_true",
        help=_(
            "Exit after importing documents and the editor has settled. "
            "Useful for testing."
        ),
    )

    parser.add_argument(
        "--uiscript",
        metavar="SCRIPT",
        help=_(
            "Path to a Python script to execute after the main window "
            "is fully loaded. Useful for automation and testing."
        ),
    )

    parser.add_argument(
        "--config",
        metavar="DIR",
        help=_(
            "Path to a custom configuration directory. "
            "Useful for testing with isolated configs."
        ),
    )

    args = parser.parse_args()

    # Set logging level based on the command-line argument.
    setup_logging(args.loglevel)
    logger.info(
        f"{const.APP_NAME} {__version__} starting with log level "
        f"{args.loglevel.upper()}"
    )

    # ===================================================================
    # SECTION 3: PLATFORM SPECIFIC INITIALIZATION
    # ===================================================================

    # Print PyCairo version
    import cairo

    logger.info(f"PyCairo version: {cairo.version}")

    # Register the standalone 'cairo' module
    # as a foreign type *before* the GObject-introspected cairo is loaded.
    gi.require_foreign("cairo")

    # Now, when gi.repository.cairo is loaded, it will know how to
    # interact with the already-imported standalone module.
    gi.require_version("cairo", "1.0")
    gi.require_version("Pango", "1.0")
    gi.require_version("PangoCairo", "1.0")
    gi.require_version("Gtk", "4.0")
    gi.require_version("GdkPixbuf", "2.0")

    # Import modules that depend on GTK or manage global state
    import swiftcut.shared.tasker
    from swiftcut.shared.tasker.manager import TaskManagerProxy
    from swiftcut.shared.util.idle_scheduler import idle_scheduler
    from swiftcut.worker_init import initialize_worker

    # Get the context first to ensure the ArtifactStore is created
    # before the TaskManager is initialized. This breaks the circular
    # dependency chain (app -> config -> machine -> task_manager).
    get_context()

    # Initialize the TaskManager with the worker initializer.
    # This MUST happen before accessing addon_mgr because the
    # MachineManager creates machines which import task_mgr, which
    # would trigger the creation of the TaskManager. Its main-thread
    # callbacks run in time-budgeted slices (a burst of pipeline results
    # is not one long freeze).
    task_mgr_proxy = cast(TaskManagerProxy, swiftcut.shared.tasker.task_mgr)
    task_mgr_proxy.initialize(
        worker_initializer=initialize_worker,
        main_thread_scheduler=idle_scheduler.call_soon,
    )

    # Single-instance guard: GApplication's own D-Bus-based uniqueness
    # does not work on this Windows build (probed separately -- see
    # swiftcut.single_instance), so a second launch is detected here
    # instead, before any GTK app or window is created.
    from swiftcut.single_instance import SingleInstanceGuard

    instance_guard = SingleInstanceGuard()
    if not instance_guard.acquire():
        logger.info(
            "Another SwiftCut instance is already running; asking it "
            "to come to the front and exiting."
        )
        instance_guard.notify_primary()
        splash.close()
        return 0

    # Run application
    app = App(args)
    instance_guard.listen(
        lambda: GLib.idle_add(
            lambda: app.win.present() if app.win is not None else None
        )
    )
    exit_code = app.run(None)
    logger.info("app.run() returned with exit_code=%s", exit_code)
    if app.win is None:
        splash.close()
        if _unhandled_exception:
            logger.error(
                "Application startup failed before creating a window."
            )
            return exit_code or 1
        logger.info(
            "No window created (another instance is likely running). Exiting."
        )
        return exit_code

    # ===================================================================
    # SECTION 4: SHUTDOWN SEQUENCE
    # ===================================================================

    logger.info("Application exiting.")
    # The window closed through its unsaved-changes question: a clean
    # exit, whatever happens during the shutdown below.
    app.finish_recovery()
    context = get_context()

    # 1. Define an async function to shut down high-level components.
    async def shutdown_async():
        logger.info("Starting graceful async shutdown...")
        # The context now handles shutting down all its owned managers
        # (machine_mgr, artifact_store) in the correct order.
        await context.shutdown()
        logger.info("Async shutdown complete.")

    # 2. Run the async shutdown on the TaskManager's event loop and
    # wait for it.
    loop = swiftcut.shared.tasker.task_mgr.loop
    if loop.is_running():
        # Imported here: at the top it would delay the splash.
        import asyncio

        logger.info(f"Running async shutdown on loop {loop}...")
        future = asyncio.run_coroutine_threadsafe(shutdown_async(), loop)
        try:
            # Block until the async cleanup is finished.
            future.result(timeout=10)
        except Exception as e:  # noqa: BLE001 - graceful shutdown boundary
            logger.error(f"Error during graceful shutdown: {e}")
    else:
        logger.warning(
            "Task manager loop not running, skipping async shutdown."
        )

    # 3. Save configuration. This happens AFTER async tasks are done.
    logger.info("Saving configuration")
    if context.config_mgr:
        try:
            context.config_mgr.save()
            logger.info("Saved config.")
        except OSError as e:
            logger.error(f"Could not save config: {e}")
    else:
        logger.info("No config manager to save.")

    # 4. As the final step, clean up the document editor,
    # and shut down the task manager itself.
    # The context shutdown (including artifact store) now happens in the async
    # part above, so we only need to clean up the editor here.
    logger.info("Cleaning up DocEditor")
    app.win.doc_editor.cleanup()
    logger.info("DocEditor cleaned up.")

    logger.info("Shutting down TaskManager")
    swiftcut.shared.tasker.task_mgr.shutdown()
    logger.info("Task manager shut down.")

    # If the user requested a restart (e.g. after changing the
    # language), re-exec the process with the same arguments.
    if app._restart_requested:
        logger.info("Restart requested, re-executing process.")
        os.execv(sys.executable, [sys.executable] + sys.argv)

    return exit_code


if __name__ == "__main__":
    from multiprocessing import freeze_support

    freeze_support()  # needed to use multiprocessing in PyInstaller bundles
    sys.exit(main())
