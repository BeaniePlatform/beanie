"""The path of Beanie 2 `beanie.odm.operators.find.logical`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.operators import (
    And,
    Nor,
    Not,
    Or,
)

warn_old_module("beanie.odm.operators.find.logical")

__all__ = [
    "And",
    "Nor",
    "Not",
    "Or",
]
