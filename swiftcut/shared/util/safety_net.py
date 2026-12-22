"""
The safety net: an unexpected exception anywhere (a GTK callback, a
worker thread, the asyncio loop, a task) is logged with its traceback to
the session log and the user sees one calm message, instead of a
traceback on a console nobody reads or, with a closed log, nothing.

PyGObject does not let a callback's exception kill the app: it prints it
through ``sys.excepthook`` and carries on. That hook is the app's
(``swiftcut.app.handle_exception``), which calls :func:`report` once the
window is up. Threads and the asyncio loop are covered here.

The message is rate limited: a callback that fails on every redraw would
otherwise fill the window with toasts. Every exception still reaches the
log; only the toast is limited.
"""

import asyncio
import logging
import sys
import threading
import time
from collections.abc import Callable
from gettext import gettext as _

logger = logging.getLogger(__name__)

#: Seconds between two messages to the user.
MIN_INTERVAL_S = 60.0

_notifier: Callable[[str], None] | None = None
_settings_failed = False
_settings_told = False
_last_notice = float("-inf")
_suppressed = 0
_clock: Callable[[], float] = time.monotonic
_installed = False
_lock = threading.Lock()


def message() -> str:
    return _(
        "Something unexpected went wrong. SwiftCut is still running; "
        "if it misbehaves, save your work and restart. The details are "
        "in the log."
    )


def settings_message() -> str:
    return _(
        "Changes to settings cannot be saved. The disk may be full, or "
        "the settings folder is read-only."
    )


def set_notifier(notifier: Callable[[str], None] | None) -> None:
    """
    Sets what shows a message to the user (a toast on the main window);
    it may be called from any thread. None turns the messages off.
    Settings that could not be saved during startup are told now.
    """
    global _notifier
    _notifier = notifier
    _tell_settings_not_saved()


def is_active() -> bool:
    """Whether there is a window to tell: the app is past its startup."""
    return _notifier is not None


def report(exc_type, exc, tb, where: str = "a callback") -> None:
    """
    Logs the exception with its traceback and, at most once per
    MIN_INTERVAL_S, tells the user. Never raises.
    """
    try:
        logger.error(
            "Unexpected error in %s", where, exc_info=(exc_type, exc, tb)
        )
        notify_user()
    except Exception:  # noqa: BLE001 - the net must not tear
        try:
            sys.stderr.write("safety net failed to report an error\n")
        except Exception:  # noqa: BLE001, S110
            pass


def notify_user() -> None:
    """Tells the user about an error already logged (rate limited)."""
    global _last_notice, _suppressed
    notifier = _notifier
    if notifier is None:
        return
    with _lock:
        now = _clock()
        if now - _last_notice < MIN_INTERVAL_S:
            _suppressed += 1
            return
        _last_notice = now
        suppressed, _suppressed = _suppressed, 0
    if suppressed:
        logger.info("%d further error messages were not shown", suppressed)
    notifier(message())


def settings_not_saved(error: OSError) -> None:
    """
    Logs that a change of the settings could not be written and tells
    the user, once: the next changes fail the same way.
    """
    global _settings_failed
    logger.error("Could not save the settings: %s", error)
    _settings_failed = True
    _tell_settings_not_saved()


def _tell_settings_not_saved() -> None:
    global _settings_told
    with _lock:
        notifier = _notifier
        if notifier is None or not _settings_failed or _settings_told:
            return
        _settings_told = True
    notifier(settings_message())


def report_current(where: str) -> None:
    """Reports the exception being handled (call inside an except)."""
    exc_type, exc, tb = sys.exc_info()
    if exc is not None:
        report(exc_type, exc, tb, where)


def _thread_hook(args: "threading.ExceptHookArgs") -> None:
    if args.exc_type is SystemExit:
        return
    name = args.thread.name if args.thread else "a thread"
    report(args.exc_type, args.exc_value, args.exc_traceback, name)


def _unraisable_hook(args) -> None:
    report(
        args.exc_type,
        args.exc_value,
        args.exc_traceback,
        f"{args.object!r}" if args.object is not None else "cleanup",
    )


def asyncio_handler(loop: asyncio.AbstractEventLoop, context: dict) -> None:
    """The asyncio loop's exception handler."""
    exc = context.get("exception")
    if exc is None:
        logger.error("asyncio: %s", context.get("message"))
        return
    report(type(exc), exc, exc.__traceback__, "the background loop")


def install() -> None:
    """Installs the thread and unraisable hooks. Idempotent."""
    global _installed
    if _installed:
        return
    _installed = True
    threading.excepthook = _thread_hook
    sys.unraisablehook = _unraisable_hook
