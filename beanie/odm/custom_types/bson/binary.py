"""The path of Beanie 2 `beanie.odm.custom_types.bson.binary`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.fields import BsonBinary

warn_old_module("beanie.odm.custom_types.bson.binary")

__all__ = [
    "BsonBinary",
]
