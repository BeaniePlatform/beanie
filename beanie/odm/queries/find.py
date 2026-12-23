"""The path of Beanie 2 `beanie.odm.queries.find`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.queries import FindMany, FindOne

warn_old_module("beanie.odm.queries.find")

__all__ = [
    "FindMany",
    "FindOne",
]
