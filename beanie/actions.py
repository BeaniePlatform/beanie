"""
Hooks, their event names and the options that belong to hooks.

    from beanie.actions import before_event, Insert
"""

from beanie._moved import old_names, publish
from beanie._odm.actions import (
    ActionDirections,
    After,
    Before,
    Delete,
    EventTypes,
    Insert,
    Replace,
    Restore,
    Save,
    SaveChanges,
    SkipActionsOn,
    Update,
    ValidateOnSave,
    after_event,
    before_event,
    before_field_change,
    register_action,
)

__all__ = [
    "ActionDirections",
    "After",
    "Before",
    "Delete",
    "EventTypes",
    "Insert",
    "Replace",
    "Restore",
    "Save",
    "SaveChanges",
    "SkipActionsOn",
    "Update",
    "ValidateOnSave",
    "after_event",
    "before_event",
    "before_field_change",
    "register_action",
]

publish(__name__, __all__)

__getattr__ = old_names(__name__)
