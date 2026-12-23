"""The path of Beanie 2 `beanie.odm.operators.find.array`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.operators import All, ElemMatch, Size

warn_old_module("beanie.odm.operators.find.array")

__all__ = [
    "All",
    "ElemMatch",
    "Size",
]
