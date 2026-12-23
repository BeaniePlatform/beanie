"""The path of Beanie 2 `beanie.odm.operators.find.element`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.operators import Exists, Type

warn_old_module("beanie.odm.operators.find.element")

__all__ = [
    "Exists",
    "Type",
]
