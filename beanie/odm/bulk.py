"""The path of Beanie 2 `beanie.odm.bulk`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.bulk import BulkWriter

warn_old_module("beanie.odm.bulk")

__all__ = [
    "BulkWriter",
]
