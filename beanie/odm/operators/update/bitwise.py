"""The path of Beanie 2 `beanie.odm.operators.update.bitwise`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.operators import Bit

warn_old_module("beanie.odm.operators.update.bitwise")

__all__ = [
    "Bit",
]
