"""The path of Beanie 2 `beanie.odm.operators.update.array`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.operators import (
    AddToSet,
    Pop,
    Pull,
    PullAll,
    Push,
)

warn_old_module("beanie.odm.operators.update.array")

__all__ = [
    "AddToSet",
    "Pop",
    "Pull",
    "PullAll",
    "Push",
]
