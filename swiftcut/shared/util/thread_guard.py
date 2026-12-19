"""
A debug mode that reports GTK widgets touched off the main thread.

GTK is not thread safe: a widget made or changed on a worker or asyncio
thread corrupts GTK's state and crashes the app at some later, unrelated
point (the toast crash was exactly this). Everything a worker wants to
show goes through GLib.idle_add / the main-thread helper
(swiftcut.shared.util.glib.idle_add, TaskManager callbacks).

Set SWIFTCUT_DEBUG_THREADS=1 to log every call of a method of a Gtk or
Adw widget (or Adw.Toast, Gtk.TextBuffer) made off the main thread, with
the stack; =raise also raises RuntimeError at the call. The patch is
applied once, by :func:`install`, and only when the variable is set, so
the mode costs nothing when it is off.

Violations are kept in :data:`violations` for tests.
"""

import logging
import os
import threading
import traceback
from functools import wraps

logger = logging.getLogger(__name__)

ENV = "SWIFTCUT_DEBUG_THREADS"

#: (thread name, method, stack) of each distinct violation seen.
violations: list[tuple[str, str, str]] = []
_seen: set[tuple[str, str]] = set()
_main_ident = threading.main_thread().ident
_raise = False
_installed = False

# Methods that are safe anywhere (reference counting, signal plumbing).
_SAFE = frozenset(
    {
        "connect",
        "connect_after",
        "connect_object",
        "disconnect",
        "handler_block",
        "handler_unblock",
        "handler_disconnect",
        "emit",
        "ref",
        "unref",
        "freeze_notify",
        "thaw_notify",
        "notify",
        "get_data",
        "set_data",
        "is_floating",
        "list_properties",
        "weak_ref",
    }
)


def _check(owner: str, name: str):
    if threading.get_ident() == _main_ident:
        return
    stack = "".join(traceback.format_stack(limit=12)[:-2])
    thread = threading.current_thread().name
    key = (owner + "." + name, stack.splitlines()[-2] if stack else "")
    message = (
        f"DEBUG_THREADS: {owner}.{name} called off the main thread "
        f"({thread})\n{stack}"
    )
    if key not in _seen:
        _seen.add(key)
        violations.append((thread, f"{owner}.{name}", stack))
        logger.error(message)
    if _raise:
        raise RuntimeError(message)


def _wrap(owner: str, name: str, func):
    @wraps(func)
    def guarded(*args, **kwargs):
        _check(owner, name)
        return func(*args, **kwargs)

    guarded._thread_guarded = True  # type: ignore[attr-defined]
    return guarded


def _guard_class(cls):
    info = getattr(cls, "__info__", None)
    if info is None or not hasattr(info, "get_methods"):
        return 0
    count = 0
    for method in info.get_methods():
        name = method.get_name()
        if name.startswith("_") or name in _SAFE:
            continue
        if name in cls.__dict__ and getattr(
            cls.__dict__[name], "_thread_guarded", False
        ):
            continue
        try:
            func = getattr(cls, name)
        except AttributeError:
            continue
        if not callable(func):
            continue
        try:
            guarded = _wrap(cls.__name__, name, func)
            if method.is_constructor():
                guarded = staticmethod(guarded)
            setattr(cls, name, guarded)
        except (TypeError, AttributeError):
            continue
        count += 1
    return count


def install() -> int:
    """
    Patches the widget classes when SWIFTCUT_DEBUG_THREADS is set.
    Returns the number of methods wrapped (0 when off or done).
    """
    global _installed, _raise, _main_ident
    mode = os.environ.get(ENV, "")
    if not mode or mode == "0" or _installed:
        return 0
    _installed = True
    _raise = mode == "raise"
    _main_ident = threading.get_ident()

    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, GObject, Gtk

    wrapped = 0
    for module in (Gtk, Adw):
        for attr in dir(module):
            cls = getattr(module, attr, None)
            if not isinstance(cls, type):
                continue
            try:
                is_widget = issubclass(cls, Gtk.Widget)
            except TypeError:
                continue
            if (
                is_widget
                or cls in (Adw.Toast, Gtk.TextBuffer, Gtk.EntryBuffer)
                or issubclass(cls, (Gtk.Window,))
            ):
                wrapped += _guard_class(cls)

    def guard_property_access(name):
        original = getattr(GObject.Object, name)

        @wraps(original)
        def guarded(self, *args, **kwargs):
            if isinstance(self, (Gtk.Widget, Adw.Toast)):
                _check(type(self).__name__, name)
            return original(self, *args, **kwargs)

        setattr(GObject.Object, name, guarded)

    for name in ("set_property", "get_property"):
        guard_property_access(name)

    # Making a widget off the main thread is as bad as using one.
    original_init = GObject.Object.__init__

    @wraps(original_init)
    def guarded_init(self, *args, **kwargs):
        if isinstance(self, (Gtk.Widget, Adw.Toast)):
            _check(type(self).__name__, "__init__")
        return original_init(self, *args, **kwargs)

    GObject.Object.__init__ = guarded_init
    logger.warning(
        "%s is on: %d methods are checked for the main thread.",
        ENV,
        wrapped,
    )
    return wrapped
