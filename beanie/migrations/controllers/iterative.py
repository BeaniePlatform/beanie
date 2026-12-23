"""The path of Beanie 2 `beanie.migrations.controllers.iterative`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.migrations import iterative_migration

warn_old_module("beanie.migrations.controllers.iterative")

__all__ = [
    "iterative_migration",
]
