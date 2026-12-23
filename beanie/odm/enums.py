"""The path of Beanie 2 `beanie.odm.enums`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.queries import SortDirection

warn_old_module("beanie.odm.enums")

__all__ = [
    "SortDirection",
]
