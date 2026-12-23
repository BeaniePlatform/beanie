"""The path of Beanie 2 `beanie.migrations.controllers.free_fall`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.migrations import free_fall_migration

warn_old_module("beanie.migrations.controllers.free_fall")

__all__ = [
    "free_fall_migration",
]
