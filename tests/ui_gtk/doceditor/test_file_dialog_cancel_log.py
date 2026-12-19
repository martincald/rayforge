"""
A user who closes a Save or Open dialog is not an error in the log.
"""

import logging

import pytest
from gi.repository import GLib, Gtk

from swiftcut.ui_gtk.doceditor import file_dialogs

pytestmark = pytest.mark.ui

_LOGGER = "swiftcut.ui_gtk.doceditor.file_dialogs"


def _error(code):
    return GLib.Error.new_literal(Gtk.dialog_error_quark(), "x", int(code))


def test_dismissed_is_not_logged_as_an_error(caplog):
    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        file_dialogs.log_dialog_error(
            _error(Gtk.DialogError.DISMISSED), "Error saving file"
        )
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_a_real_failure_is_still_an_error(caplog):
    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        file_dialogs.log_dialog_error(
            _error(Gtk.DialogError.FAILED), "Error saving file"
        )
    assert [r for r in caplog.records if r.levelno == logging.ERROR]
