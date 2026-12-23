"""The path of Beanie 2 `beanie.odm.queries.update`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.queries import UpdateMany, UpdateOne, UpdateResponse

warn_old_module("beanie.odm.queries.update")

__all__ = [
    "UpdateMany",
    "UpdateOne",
    "UpdateResponse",
]
