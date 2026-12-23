"""The path of Beanie 2 `beanie.odm.operators.find.bitwise`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.operators import (
    BitsAllClear,
    BitsAllSet,
    BitsAnyClear,
    BitsAnySet,
)

warn_old_module("beanie.odm.operators.find.bitwise")

__all__ = [
    "BitsAllClear",
    "BitsAllSet",
    "BitsAnyClear",
    "BitsAnySet",
]
