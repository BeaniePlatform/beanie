"""The path of Beanie 2 `beanie.odm.queries.delete`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.queries import DeleteMany, DeleteOne

warn_old_module("beanie.odm.queries.delete")

__all__ = [
    "DeleteMany",
    "DeleteOne",
]
