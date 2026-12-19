"""
Undo/Redo Framework Module

This package provides a transactional undo/redo history manager based on the
Command pattern.
"""

from .children_cmd import AddItemsCommand, RemoveItemsCommand
from .command import Command
from .composite_cmd import CompositeCommand
from .dict_cmd import DictItemCommand
from .history import HistoryManager
from .list_cmd import ListItemCommand, ReorderListCommand
from .property_cmd import ChangePropertyCommand
from .setter_cmd import SetterCommand

__all__ = [
    "AddItemsCommand",
    "ChangePropertyCommand",
    "Command",
    "CompositeCommand",
    "DictItemCommand",
    "HistoryManager",
    "ListItemCommand",
    "RemoveItemsCommand",
    "ReorderListCommand",
    "SetterCommand",
]
