"""The path of Beanie 2 `beanie.odm.views`.

It still works and warns. Use the new import named in the warning.
"""

from beanie import View
from beanie._deprecation import warn_old_module

warn_old_module("beanie.odm.views")

__all__ = [
    "View",
]
