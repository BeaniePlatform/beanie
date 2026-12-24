"""The path of Beanie 2 `beanie.odm.actions`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.actions import (
    ActionDirections,
    After,
    Before,
    Delete,
    EventTypes,
    Insert,
    Replace,
    Save,
    SaveChanges,
    Update,
    ValidateOnSave,
    after_event,
    before_event,
    register_action,
)

warn_old_module("beanie.odm.actions")

__all__ = [
    "ActionDirections",
    "After",
    "Before",
    "Delete",
    "EventTypes",
    "Insert",
    "Replace",
    "Save",
    "SaveChanges",
    "Update",
    "ValidateOnSave",
    "after_event",
    "before_event",
    "register_action",
]
